# -*- coding: utf-8 -*-
"""仓位映射：MarketNode 三态 → 建议仓位。

换源后的唯一仓位口径（不再依赖 V10 / V10.1 / V10.7 的决策对象），
但保留三层保护的效果：

    P0 强制闸门：上证收盘跌破最近一个已确认的分形低点且未收复 → 目标 0 / 硬上限 0
    P1 波动率收紧：当日 20 日波动 > 近 60 日基准 × 1.5 时按比例收紧（只收紧不放宽）
    P1 单日变化上限：相邻交易日目标变动 ≤ max_daily_change（P0 闸门不受限）
    P2 动态建议区间：目标 × lo_ratio ~ 目标，lo_ratio 随确认强度/波动收紧下调

全部只用当日及历史数据，无未来函数。
"""
import os
import sqlite3

import numpy as np
import pandas as pd


DEFAULT_LEVELS = {"防守": 5, "观察": 20, "进攻": 50}


def _pos_cfg(cfg):
    return cfg.get("position", {}) or {}


# ---------------------------------------------------------------------------
# P0：日线级别关键低点（分形低点）跌破闸门
# ---------------------------------------------------------------------------

def _load_sh_index(db_path, trade_date, bars=400):
    """上证指数日线（截至 trade_date，按日期升序）。"""
    conn = sqlite3.connect(db_path)
    try:
        df = pd.read_sql_query(
            "SELECT trade_date, high, low, close FROM index_daily_cache "
            "WHERE ts_code='000001.SH' AND trade_date<=? "
            "ORDER BY trade_date DESC LIMIT ?",
            conn, params=[str(trade_date), int(bars)],
        )
    finally:
        conn.close()
    if df.empty:
        return None
    df["trade_date"] = df["trade_date"].astype(str)
    return df.sort_values("trade_date").reset_index(drop=True)


def key_low_gate(df, k=5):
    """跌破最近一个已确认分形低点且未收复 → active。

    分形低点：该K线 low 为其前 k 根、后 k 根的最低（后 k 根已出现才算确认）。
    解除：收盘重新站上关键低点，或出现底分型。
    """
    out = {"avail": False, "active": False, "key_low": None,
           "key_low_date": "", "close": None}
    if df is None or len(df) < 2 * k + 3:
        return out
    low = df["low"].astype(float).tolist()
    high = df["high"].astype(float).tolist()
    close = df["close"].astype(float).tolist()
    dts = df["trade_date"].tolist()
    n = len(low)
    out["avail"] = True
    out["close"] = round(close[-1], 2)

    swing = [i for i in range(k, n - k) if low[i] == min(low[i - k:i + k + 1])]
    if not swing:
        return out

    def bottom_fractal(j):
        return (1 <= j <= n - 2
                and low[j] < low[j - 1] and low[j] < low[j + 1]
                and high[j] < high[j - 1] and high[j] < high[j + 1])

    state, key_low, key_date = False, None, ""
    for t in range(1, n):
        confirmed = [i for i in swing if i <= t - k]
        if confirmed:
            ci = confirmed[-1]
            key_low, key_date = low[ci], dts[ci]
        if key_low is None:
            continue
        if close[t] < key_low:
            state = True
        elif state and (close[t] > key_low or bottom_fractal(t - 1)):
            state = False

    if key_low is not None:
        out["key_low"] = round(key_low, 2)
        out["key_low_date"] = key_date
    out["active"] = bool(state)
    return out


# ---------------------------------------------------------------------------
# P1：波动率因子（只收紧不放宽）
# ---------------------------------------------------------------------------

def volatility_factor(df, cfg):
    vcfg = _pos_cfg(cfg).get("volatility", {}) or {}
    window = int(vcfg.get("window", 20))
    base_win = int(vcfg.get("baseline_window", 60))
    activate = float(vcfg.get("activate_ratio", 1.5))
    fmin = float(vcfg.get("factor_min", 0.5))
    if df is None or len(df) < window + 20:
        return {"status": "UNKNOWN", "factor": 1.0, "note": "样本不足"}
    close = df["close"].astype(float).values
    ret = np.diff(close) / close[:-1]
    if len(ret) < window + 20:
        return {"status": "UNKNOWN", "factor": 1.0, "note": "样本不足"}
    vol_seq = pd.Series(ret).rolling(window).std().dropna().values
    vol_today = float(vol_seq[-1])
    prior = vol_seq[:-1][-base_win:]
    baseline = float(np.median(prior))
    if baseline <= 0 or vol_today <= 0:
        return {"status": "UNKNOWN", "factor": 1.0, "note": "波动率非正值"}
    if vol_today <= baseline * activate:
        return {"status": "OK", "factor": 1.0,
                "note": f"波动 {vol_today:.2%} ≤ 基准 {baseline:.2%}×{activate}"}
    factor = float(np.clip(baseline / vol_today, fmin, 1.0))
    return {"status": "TIGHTEN", "factor": round(factor, 3),
            "note": f"波动 {vol_today:.2%} 高于基准 {baseline:.2%}×{activate} → 收紧至 {factor:.0%}"}


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def _raw_target(engine, trade_date, cfg, cache):
    """未叠加单日变化上限的目标仓位。"""
    if trade_date in cache:
        return cache[trade_date]
    levels = _pos_cfg(cfg).get("levels", DEFAULT_LEVELS)
    det = engine.detect_date(trade_date)
    state = det["market_state"]
    df = _load_sh_index(cfg["data"]["db_path"], trade_date)
    vf = volatility_factor(df, cfg)
    target = int(round(float(levels.get(state, levels.get("观察", 20))) * vf["factor"]))
    cache[trade_date] = target
    return target


def compute(engine, trade_date, cfg):
    """返回 {target, low, high, hard_cap, allow_probe, gate, state, notes}。"""
    trade_date = str(trade_date)
    pcfg = _pos_cfg(cfg)
    levels = pcfg.get("levels", DEFAULT_LEVELS)
    max_chg = int(pcfg.get("max_daily_change", 20))

    det = engine.detect_date(trade_date)
    state = det["market_state"]
    db = cfg["data"]["db_path"]
    df = _load_sh_index(db, trade_date)
    vf = volatility_factor(df, cfg)

    cache = getattr(engine, "_pos_cache", None)
    if cache is None:
        cache = {}
        engine._pos_cache = cache

    target = _raw_target(engine, trade_date, cfg, cache)

    # P1 单日变化上限（相对上一交易日）
    prev_target = None
    idx = list(engine.feat.index)
    if trade_date in idx and idx.index(trade_date) > 0:
        prev_td = idx[idx.index(trade_date) - 1]
        prev_target = _raw_target(engine, prev_td, cfg, cache)
        if target - prev_target > max_chg:
            target = prev_target + max_chg
        elif prev_target - target > max_chg:
            target = prev_target - max_chg
    target = max(0, int(target))

    # P0 强制闸门（覆盖以上全部结果）
    gate = key_low_gate(df, int(pcfg.get("fractal_k", 5)))
    notes = []
    if gate["active"]:
        target = 0
        notes.append(f"强制0仓：收盘 {gate['close']} 跌破关键低点 {gate['key_low']}"
                     f"（{gate['key_low_date']}）未收复，等底分型或右侧信号")
    if vf["status"] == "TIGHTEN":
        notes.append(vf["note"])

    hard = 0 if gate["active"] else int(levels.get(state, levels.get("观察", 20)))

    # P2 动态建议区间：确认度/波动越低，下限越靠上（区间越窄）
    lo_ratio = float(pcfg.get("range_lo_ratio", 0.5))
    if det.get("confirmed") and vf["status"] != "TIGHTEN":
        lo_ratio = min(0.7, lo_ratio + 0.1)
    if not det.get("confirmed"):
        lo_ratio = max(0.3, lo_ratio - 0.1)
    low = int(round(target * lo_ratio))
    high = int(target)

    return {
        "trade_date": trade_date,
        "state": state,
        "node_type": det["node_type"],
        "confirmed": bool(det.get("confirmed")),
        "target": target,
        "low": low,
        "high": high,
        "hard_cap": hard,
        "prev_target": prev_target,
        "allow_probe": bool(state == "进攻" and det.get("confirmed")),
        "gate": gate,
        "vol_factor": vf,
        "notes": notes,
    }
