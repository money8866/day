# -*- coding: utf-8 -*-
"""
A股超跌反弹量化选股 V2.0 —— 深跌 · 放量 · 反转 · 质量

纪律：
  · 评分与交易信号分离：六项反转确认全部满足才 Confirm=1，绝不因高分放宽
  · 所有指标只用 <= 决策日 的数据（财务按 ann_date as-of 对齐）
  · 价格序列统一用「前复权」（daily_cache 为不复权价，按 adj_factor 本地还原）
  · 缺失数据一律标记 UNKNOWN 并降权，不编造

数据源（本地，无联网）：
  daily_cache / adj_factor_cache / daily_basic_cache / fina_indicator_cache
  sli.db leaderboard_v2（申万 l1/l2/l3 + 扣非 q_profit_yoy + ocf_to_profit）
  parquet balance（仅最终观察池补商誉）

用法：
  python oversold_rebound_v2.py
  python oversold_rebound_v2.py --date 20261127 --top 30
"""
import argparse
import os
import sqlite3
import sys
from datetime import datetime

import numpy as np
import pandas as pd

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from cache_config import STK_FACTOR_DB  # noqa: E402
from crr import data as cd             # noqa: E402

REPORT_DIR = os.path.join(BASE_DIR, "report_daily")

CFG = {
    "lookback": 320,              # 日线窗口（>=250 用于 5 年估值分位外的技术指标）
    "min_bars": 120,              # 上市不足 120 个交易日剔除
    "min_amt20_yi": 0.30,         # 20 日均成交额下限（亿元）= 3000 万
    "min_price": 2.0,
    "max_debt": 85.0,             # 资产负债率上限（%），超过视为重大财务风险
    "max_pos": 8,
    "pos_single": 0.05,
    "risk_per_trade": 0.003,
    "min_total": 75.0,
    "watch_min": 5,
    "watch_max": 10,
    "top_n": 30,
}

# 市场环境 → 总仓位上限
ENV_CAP = {"强势市场": 0.60, "中性市场": 0.35, "弱势市场": 0.15, "极端风险市场": 0.0}

# 跟踪池策略（stock_pick_db）
STRATEGY_ID = "osb_v2"
STRATEGY_NAME = "OSB 超跌反弹突破确认"


# ═════════════════════════════════════════════
# 行情矩阵
# ═════════════════════════════════════════════
def _read_sql(db, sql, params=()):
    with sqlite3.connect(db, timeout=60.0) as conn:
        return pd.read_sql_query(sql, conn, params=params)


def load_matrices(end_date: str, lookback: int) -> tuple:
    """返回 (dates, dict[字段]->宽表, 不复权收盘宽表)"""
    dates = cd.get_trade_dates("19900101", end_date)
    win = dates[-int(lookback):]
    start = win[0]
    df = _read_sql(
        STK_FACTOR_DB,
        "SELECT ts_code,trade_date,open,high,low,close,pct_chg,vol,amount "
        "FROM daily_cache WHERE trade_date>=? AND trade_date<=?",
        (start, end_date),
    )
    df["trade_date"] = df["trade_date"].astype(str)
    for c in ("open", "high", "low", "close", "pct_chg", "vol", "amount"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.drop_duplicates(subset=["trade_date", "ts_code"], keep="last")

    adj = _read_sql(
        STK_FACTOR_DB,
        "SELECT ts_code,trade_date,adj_factor FROM adj_factor_cache "
        "WHERE trade_date>=? AND trade_date<=?",
        (start, end_date),
    )
    adj["trade_date"] = adj["trade_date"].astype(str)
    adj["adj_factor"] = pd.to_numeric(adj["adj_factor"], errors="coerce")
    df = df.merge(adj, on=["ts_code", "trade_date"], how="left")
    df = df.sort_values(["ts_code", "trade_date"], kind="mergesort")
    df["adj_factor"] = df.groupby("ts_code")["adj_factor"].ffill().bfill().fillna(1.0)
    ratio = df["adj_factor"] / df.groupby("ts_code")["adj_factor"].transform("last")
    for c in ("open", "high", "low", "close"):
        df["q" + c] = df[c] * ratio

    mats = {}
    for c in ("qopen", "qhigh", "qlow", "qclose", "close", "pct_chg", "vol", "amount"):
        w = df.pivot(index="trade_date", columns="ts_code", values=c).reindex(win)
        mats[c] = w.astype("float64")
    return win, mats


def load_turnover(end_date: str, n: int = 20) -> pd.DataFrame:
    dates = cd.get_trade_dates("19900101", end_date)[-n:]
    df = _read_sql(
        STK_FACTOR_DB,
        "SELECT ts_code,trade_date,turnover_rate FROM daily_basic_cache "
        "WHERE trade_date>=? AND trade_date<=?",
        (dates[0], end_date),
    )
    df["trade_date"] = df["trade_date"].astype(str)
    return df.pivot(index="trade_date", columns="ts_code",
                    values="turnover_rate").reindex(dates).astype("float64")


def load_val_panel(end_date: str, years: int = 5) -> pd.DataFrame:
    """近 N 年 pe_ttm/pb 长表（用于个股历史分位）"""
    dates = cd.get_trade_dates("19900101", end_date)
    win = dates[-int(years * 250):]
    df = _read_sql(
        STK_FACTOR_DB,
        "SELECT ts_code,trade_date,pe_ttm,pb,total_mv FROM daily_basic_cache "
        "WHERE trade_date>=? AND trade_date<=?",
        (win[0], end_date),
    )
    df["trade_date"] = df["trade_date"].astype(str)
    for c in ("pe_ttm", "pb", "total_mv"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


# ═════════════════════════════════════════════
# 技术指标
# ═════════════════════════════════════════════
def _rsi(close: pd.DataFrame, n: int = 14) -> pd.DataFrame:
    d = close.diff()
    gain = d.clip(lower=0.0)
    loss = (-d).clip(lower=0.0)
    ag = gain.ewm(alpha=1.0 / n, adjust=False).mean()
    al = loss.ewm(alpha=1.0 / n, adjust=False).mean()
    rs = ag / al.replace(0, np.nan)
    return 100.0 - 100.0 / (1.0 + rs)


def _atr(high, low, close, n: int = 14) -> pd.DataFrame:
    pc = close.shift(1)
    tr = pd.concat([(high - low).stack(),
                    (high - pc).abs().stack(),
                    (low - pc).abs().stack()], axis=1).max(axis=1).unstack()
    return tr.ewm(alpha=1.0 / n, adjust=False).mean()


def tech_frame(mats: dict, turn: pd.DataFrame) -> pd.DataFrame:
    qc, qh, ql = mats["qclose"], mats["qhigh"], mats["qlow"]
    amt, pct = mats["amount"], mats["pct_chg"]
    raw_close = mats["close"]

    ma5, ma10, ma20 = (qc.rolling(w).mean() for w in (5, 10, 20))
    dd20 = qc / qh.rolling(20).max() - 1.0
    dd60 = qc / qh.rolling(60).max() - 1.0
    rsi = _rsi(qc)
    bias20 = qc / ma20 - 1.0

    vr3_20 = amt.rolling(3).mean() / amt.rolling(20).mean()
    amt_prev20 = amt.rolling(20).mean().shift(1)
    vr_break = amt / amt_prev20
    up_amt = amt.where(pct > 0)
    dn_amt = amt.where(pct < 0)
    udr = up_amt.tail(5).sum(min_count=1) / dn_amt.tail(5).sum(min_count=1)

    clv = (qc - ql) / (qh - ql).replace(0, np.nan)
    ma5_up = ma5.iloc[-1] > ma5.iloc[-3] if len(ma5) >= 3 else pd.Series(np.nan, index=qc.columns)
    brk3 = qc.iloc[-1] > qh.iloc[-4:-1].max()

    ema12 = qc.ewm(span=12, adjust=False).mean()
    ema26 = qc.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    hist = 2.0 * (dif - dea)
    macd_up = hist.iloc[-1] > hist.iloc[-2]

    r = rsi.iloc[-1]
    rsi_up = (r > rsi.iloc[-2]) & (r > 30)

    atr = _atr(qh, ql, qc, 14).iloc[-1]
    turn3 = turn.tail(3).mean()
    turn20 = turn.mean()

    out = pd.DataFrame({
        "close": raw_close.iloc[-1],
        "qclose": qc.iloc[-1],
        "dd20": dd20.iloc[-1],
        "dd60": dd60.iloc[-1],
        "rsi": r,
        "bias20": bias20.iloc[-1],
        "ma5": ma5.iloc[-1],
        "ma10": ma10.iloc[-1],
        "ma20": ma20.iloc[-1],
        "above_ma5": qc.iloc[-1] > ma5.iloc[-1],
        "above_ma10": qc.iloc[-1] > ma10.iloc[-1],
        "ma5_up": ma5_up,
        "brk3": brk3,
        "clv": clv.iloc[-1],
        "vr3_20": vr3_20.iloc[-1],
        "vr_break": vr_break.iloc[-1],
        "udr": udr,
        "macd_up": macd_up,
        "rsi_up": rsi_up,
        "atr14": atr,
        "turn3_to_20": turn3 / turn20,
        "amt20": amt.rolling(20).mean().iloc[-1] / 1e5,   # 千元 → 亿元
        "bars": qc.notna().sum(),
        "pct_today": pct.iloc[-1],
    })
    out["ret5"] = qc.iloc[-1] / qc.iloc[-6] - 1.0
    return out


# ═════════════════════════════════════════════
# 市场环境
# ═════════════════════════════════════════════
def market_env(mats: dict, basic: pd.DataFrame) -> dict:
    qc = mats["qclose"]
    ma5 = qc.rolling(5).mean().iloc[-1]
    ma20 = qc.rolling(20).mean().iloc[-1]
    last = qc.iloc[-1]
    valid = last.notna() & ma20.notna()
    n = int(valid.sum())
    above5 = float(((last > ma5) & valid).sum() / n) if n else 0.0
    above20 = float(((last > ma20) & valid).sum() / n) if n else 0.0

    pct = mats["pct_chg"].iloc[-1]
    up = int((pct > 0).sum())
    down = int((pct < 0).sum())
    board = {c: cd.get_board(c, basic.get(c, "")) for c in pct.index}
    thr = pd.Series({c: 19.0 if board[c] in ("创业板", "科创板") else
                     (29.0 if board[c] == "北交所" else 9.5) for c in pct.index})
    limit_down = int(((pct <= -thr) & (pct > -31)).sum())

    amt_today = float(mats["amount"].iloc[-1].sum(min_count=1))
    amt_prev5 = float(mats["amount"].iloc[-6:-1].sum(axis=1, min_count=1).mean())
    amt_chg = amt_today / amt_prev5 - 1.0 if amt_prev5 > 0 else 0.0

    s5 = _band(above5, [(0.20, 0), (0.30, 2), (0.45, 3), (0.60, 4), (9, 5)])
    s20 = _band(above20, [(0.20, 0), (0.30, 2), (0.45, 3), (0.60, 4), (9, 5)])
    up_ratio = up / max(up + down, 1)
    s_up = _band(up_ratio, [(0.40, 0), (0.50, 1), (0.60, 1.5), (9, 2)])
    s_ld = 1.5 if limit_down <= 10 else 1.0 if limit_down <= 30 else 0.5 if limit_down <= 60 else 0.0
    s_amt = 1.5 if amt_chg >= 0.05 else 1.0 if amt_chg >= -0.10 else 0.5 if amt_chg >= -0.20 else 0.0
    structure = min(s_up + s_ld + s_amt, 5.0)

    if limit_down >= 80 or (above20 < 0.20 and up_ratio < 0.25):
        state = "极端风险市场"
    elif above5 >= 0.60 and above20 >= 0.55 and limit_down <= 20:
        state = "强势市场"
    elif above5 < 0.30 or above20 < 0.30:
        state = "弱势市场"
    else:
        state = "中性市场"

    return {
        "above_ma5": above5, "above_ma20": above20, "n": n,
        "up": up, "down": down, "limit_down": limit_down,
        "ret_mean": float(pct.mean()) if len(pct) else np.nan,
        "amt_today_yi": amt_today / 1e5, "amt_chg": amt_chg,
        "score": round(s5 + s20 + structure, 1),
        "detail": {"ma5": s5, "ma20": s20, "structure": round(structure, 1),
                   "up": s_up, "limit_down": s_ld, "amount": s_amt},
        "state": state, "cap": ENV_CAP[state],
    }


def _band(v, bands):
    for hi, sc in bands:
        if v < hi:
            return sc
    return bands[-1][1]


# ═════════════════════════════════════════════
# 五因子评分
# ═════════════════════════════════════════════
def f_dd(r) -> tuple:
    d20, d60, rsi, bias = r["dd20"], r["dd60"], r["rsi"], r["bias20"]
    if pd.isna(d20):
        s1 = 0
    elif d20 > -0.05:
        s1 = 0
    elif d20 > -0.08:
        s1 = 2
    elif d20 > -0.18:
        s1 = 5
    elif d20 > -0.25:
        s1 = 3
    else:
        s1 = 1

    if pd.isna(d60):
        s2 = 0
    elif d60 > -0.10:
        s2 = 0
    elif d60 > -0.20:
        s2 = 2
    elif d60 > -0.35:
        s2 = 4
    elif d60 > -0.50:
        s2 = 3
    else:
        s2 = 1

    if pd.isna(rsi):
        s3 = 0
    elif rsi < 15:
        s3 = 2
    elif rsi < 35:
        s3 = 4
    elif rsi <= 45:
        s3 = 2
    else:
        s3 = 0

    s4 = 2 if (pd.notna(bias) and -0.12 <= bias <= -0.05) else (
        1 if (pd.notna(bias) and -0.18 <= bias < -0.12) else 0)
    return s1 + s2 + s3 + s4, {"dd20": s1, "dd60": s2, "rsi": s3, "bias": s4}


def f_flow(r) -> tuple:
    vr = r["vr3_20"]
    if pd.isna(vr) or vr < 0.8:
        s1 = 0
    elif vr < 1.1:
        s1 = 2
    elif vr < 1.5:
        s1 = 4
    elif vr <= 3.0:
        s1 = 6
    else:
        s1 = 3

    udr = r["udr"]
    if pd.isna(udr):
        s2 = 0
    elif udr < 0.7:
        s2 = 0
    elif udr < 1.0:
        s2 = 2
    elif udr <= 1.3:
        s2 = 4
    else:
        s2 = 5

    vb = r["vr_break"]
    if pd.isna(vb) or vb < 1.0:
        s3 = 0
    elif vb < 1.2:
        s3 = 2
    elif vb < 1.5:
        s3 = 4
    elif vb <= 3.0:
        s3 = 5
    else:
        s3 = 3

    tt = r["turn3_to_20"]
    if pd.isna(tt) or tt < 0.8:
        s4 = 0
    elif tt < 1.0:
        s4 = 1
    elif tt < 1.5:
        s4 = 3
    elif tt <= 2.5:
        s4 = 4
    else:
        s4 = 2
    return s1 + s2 + s3 + s4, {"vr3_20": s1, "udr": s2, "vr_break": s3, "turn": s4}


def f_rev(r) -> tuple:
    s1 = 7 if r["above_ma5"] else 0
    s2 = 7 if r["above_ma10"] else 0
    s3 = 6 if r["ma5_up"] else 0
    s4 = 10 if r["brk3"] else 0
    c = r["clv"]
    if pd.isna(c) or c < 0.3:
        s5 = 0
    elif c < 0.5:
        s5 = 1
    elif c < 0.7:
        s5 = 3
    else:
        s5 = 5
    s6 = (3 if r["macd_up"] else 0) + (2 if r["rsi_up"] else 0)
    return s1 + s2 + s3 + s4 + s5 + s6, {
        "ma5": s1, "ma10": s2, "ma5_slope": s3, "brk3": s4, "clv": s5, "momentum": s6}


def confirm(r) -> tuple:
    """六项硬条件：任一不满足 Confirm=0"""
    checks = {
        "收盘>MA5": bool(r["above_ma5"]),
        "收盘>MA10": bool(r["above_ma10"]),
        "MA5拐头向上": bool(r["ma5_up"]),
        "突破前3日最高": bool(r["brk3"]),
        "VR3/20≥1.2": bool(pd.notna(r["vr3_20"]) and r["vr3_20"] >= 1.2),
        "CLV≥0.6": bool(pd.notna(r["clv"]) and r["clv"] >= 0.6),
    }
    return int(all(checks.values())), checks


def f_fund(r, ind_med: dict) -> tuple:
    """基本面质量与估值 10 分（缺失项给中性半分并标记）"""
    flags = []
    # 1 ROE 3年中位数 vs 申万二级行业中位数
    roe_med, ind_roe = r.get("roe_3y"), ind_med.get("roe")
    if pd.isna(roe_med):
        s1 = 1.0
        flags.append("ROE缺失")
    elif pd.notna(ind_roe) and ind_roe > 0:
        s1 = 2.0 if roe_med >= ind_roe * 1.2 else 1.0 if roe_med >= ind_roe * 0.8 else 0.0
    else:
        s1 = 2.0 if roe_med >= 8 else 1.0 if roe_med >= 4 else 0.0

    # 2 扣非净利同比（SLI q_profit_yoy）
    q = r.get("q_profit_yoy")
    if pd.isna(q):
        s2 = 1.0
        flags.append("扣非增速缺失")
    elif q >= 20:
        s2 = 2.0
    elif q >= 0:
        s2 = 1.5
    elif q >= -20:
        s2 = 0.5
    else:
        s2 = 0.0

    # 3 CFO / 归母净利（SLI ocf_to_profit 为百分数，先换算成倍数）
    ocf_raw = r.get("ocf_to_profit")
    ocf = ocf_raw / 100.0 if pd.notna(ocf_raw) else np.nan
    ni_abs = r.get("n_income_attr_p")
    if pd.isna(ocf):
        s3 = 1.0
        flags.append("现金流缺失")
    elif pd.notna(ni_abs) and ni_abs <= 0:
        # 净利为负：比例失效，本地无 OCF 绝对值 → 中性处理并标记
        s3 = 1.0
        flags.append("净利为负·现金流中性")
    elif ocf >= 1.0:
        s3 = 2.0
    elif ocf >= 0.8:
        s3 = 1.0
    else:
        s3 = 0.0

    # 4 财务风险（资产负债率；商誉/利息保障 UNKNOWN）
    debt = r.get("debt_to_assets")
    if pd.isna(debt):
        s4 = 1.0
        flags.append("负债率缺失")
    elif debt <= 40:
        s4 = 2.0
    elif debt <= 55:
        s4 = 1.5
    elif debt <= 70:
        s4 = 1.0
    else:
        s4 = 0.5

    # 5 估值（个股 5 年 PE/PB 分位）
    pe_p, pb_p = r.get("pe_pct"), r.get("pb_pct")
    if pd.isna(pe_p) and pd.isna(pb_p):
        s5 = 1.0
        flags.append("估值分位缺失")
    elif (pd.notna(pe_p) and pe_p <= 0.30) and (pd.notna(pb_p) and pb_p <= 0.30):
        s5 = 2.0
    elif pd.notna(pe_p) and pe_p <= 0.50:
        s5 = 1.0
    else:
        s5 = 0.0
    return s1 + s2 + s3 + s4 + s5, {
        "roe": s1, "deduct": s2, "cf": s3, "risk": s4, "value": s5}, flags


def grade_of(total):
    if total >= 85:
        return "S"
    if total >= 75:
        return "A"
    if total >= 65:
        return "B"
    if total >= 55:
        return "C"
    return "D"


# ═════════════════════════════════════════════
# 主流程
# ═════════════════════════════════════════════
def run(end_date: str, cfg=CFG) -> dict:
    dates, mats = load_matrices(end_date, cfg["lookback"])
    end_date = dates[-1]
    turn = load_turnover(end_date, 20)
    tech = tech_frame(mats, turn)

    basic_df = cd.load_stock_basic()
    name_map = dict(zip(basic_df["ts_code"], basic_df["name"]))
    ind_map = cd.load_industry_map(end_date).set_index("ts_code")

    env = market_env(mats, name_map)

    # ---- 股票池过滤（逐项计数）----
    universe = sorted(set(basic_df["ts_code"]) | set(tech.index))
    today_bar = set(mats["qclose"].iloc[-1].dropna().index)
    stats = [("初始全A股（基础表∪当日行情）", len(universe))]

    in_pool = pd.Index(universe)
    st_mask = basic_df.set_index("ts_code")["name"].astype(str)
    st_codes = set(st_mask[st_mask.str.contains("ST|退", na=False)].index)
    in_pool = in_pool.difference(pd.Index(list(st_codes)))
    stats.append(("剔除 ST / 退市风险", len(st_codes)))

    suspend = [c for c in in_pool if c not in today_bar]
    in_pool = in_pool.difference(pd.Index(suspend))
    stats.append(("剔除停牌 / 无当日行情", len(suspend)))

    t = tech.reindex(in_pool)
    new_list = t.index[t["bars"] < cfg["min_bars"]]
    in_pool = in_pool.difference(new_list)
    stats.append((f"剔除上市不足 {cfg['min_bars']} 个交易日", len(new_list)))

    t = tech.reindex(in_pool)
    illiquid = t.index[(t["amt20"] < cfg["min_amt20_yi"]) | t["amt20"].isna()]
    in_pool = in_pool.difference(illiquid)
    stats.append((f"剔除 20日均成交额 < {cfg['min_amt20_yi'] * 10000:.0f}万", len(illiquid)))

    t = tech.reindex(in_pool)
    lowp = t.index[(t["close"] < cfg["min_price"]) | t["close"].isna()]
    in_pool = in_pool.difference(lowp)
    stats.append((f"剔除收盘价 < {cfg['min_price']}元", len(lowp)))

    # ---- 财务 as-of ----
    codes = list(in_pool)
    fina_all = cd.load_fina_series(codes, end_date, n=10)
    fina_last = (fina_all.drop_duplicates("ts_code", keep="last")
                 .set_index("ts_code"))
    annual = fina_all[fina_all["end_date"].astype(str).str.endswith("1231")]
    roe_med = annual.groupby("ts_code")["roe"].median().rename("roe_3y")

    sli = cd.load_sli_asof(codes, end_date).set_index("ts_code") if codes else pd.DataFrame()

    # 重大财务风险：资产负债率 > 上限
    debt = pd.to_numeric(fina_last["debt_to_assets"], errors="coerce")
    risky = debt[debt > cfg["max_debt"]].index
    in_pool = in_pool.difference(risky)
    stats.append((f"剔除资产负债率 > {cfg['max_debt']:.0f}%（重大财务风险）", len(risky)))
    stats.append(("最终有效股票池", len(in_pool)))

    # ---- 估值分位 ----
    val = load_val_panel(end_date, 5)
    last_val = val[val["trade_date"] == end_date].drop_duplicates("ts_code").set_index("ts_code")
    pct_map = {}
    for code, g in val.groupby("ts_code"):
        pe = g["pe_ttm"].dropna()
        pb = g["pb"].dropna()
        cur_pe = last_val["pe_ttm"].get(code, np.nan)
        cur_pb = last_val["pb"].get(code, np.nan)
        pct_map[code] = (
            float((pe <= cur_pe).mean()) if len(pe) >= 250 and pd.notna(cur_pe) else np.nan,
            float((pb <= cur_pb).mean()) if len(pb) >= 250 and pd.notna(cur_pb) else np.nan,
        )

    # ---- 组装 & 打分 ----
    df = tech.reindex(in_pool).copy()
    df["roe_3y"] = roe_med.reindex(df.index)
    for c in ("q_profit_yoy", "ocf_to_profit", "netprofit_yoy",
              "dt_netprofit_yoy", "n_income_attr_p"):
        df[c] = sli[c].reindex(df.index) if (not sli.empty and c in sli.columns) else np.nan
    df["debt_to_assets"] = debt.reindex(df.index)
    df["pe_ttm"] = last_val["pe_ttm"].reindex(df.index)
    df["pb"] = last_val["pb"].reindex(df.index)
    df["total_mv_yi"] = last_val["total_mv"].reindex(df.index) / 10000.0
    df["pe_pct"] = [pct_map.get(c, (np.nan, np.nan))[0] for c in df.index]
    df["pb_pct"] = [pct_map.get(c, (np.nan, np.nan))[1] for c in df.index]

    df["l1"] = ind_map["l1"].reindex(df.index).fillna("UNKNOWN")
    df["l2"] = ind_map["l2"].reindex(df.index).fillna("UNKNOWN")
    df["name"] = [name_map.get(c, "") for c in df.index]
    df["board"] = [cd.get_board(c, name_map.get(c, "")) for c in df.index]

    # 行业 ROE 中位数（申万二级，当日截面）
    ind_med = {k: {"roe": v["roe_3y"].median()} for k, v in df.groupby("l2")}
    df["ind_roe"] = df["l2"].map(lambda x: ind_med.get(x, {}).get("roe", np.nan))

    res = df.apply(lambda r: _score_row(r, env, ind_med), axis=1, result_type="expand")
    df = pd.concat([df, res], axis=1)
    df = df.sort_values(["total", "rev"], ascending=False)

    return {"date": end_date, "env": env, "stats": stats, "table": df,
            "universe": len(universe)}


def _score_row(r, env, ind_med):
    a, a_d = f_dd(r)
    b, b_d = f_flow(r)
    c, c_d = f_rev(r)
    d, d_d, flags = f_fund(r, ind_med.get(r["l2"], {}))
    conf, checks = confirm(r)
    total = a + b + c + d + env["score"]
    return {
        "dd": a, "flow": b, "rev": c, "fund": d, "market": env["score"],
        "total": round(total, 1), "grade": grade_of(total), "confirm": conf,
        "checks": ",".join(k for k, v in checks.items() if not v),
        "flags": "；".join(flags),
        "dd_d": str(a_d), "flow_d": str(b_d), "rev_d": str(c_d), "fund_d": str(d_d),
    }


# ═════════════════════════════════════════════
# 交易计划
# ═════════════════════════════════════════════
def trade_plan(r, env, goodwill_pct=np.nan) -> dict:
    entry = float(r["close"])
    atr_pct = r["atr14"] / r["qclose"] if pd.notna(r["atr14"]) and r["qclose"] else np.nan
    stop_pct = min(0.05, max(0.02, 1.2 * atr_pct)) if pd.notna(atr_pct) else 0.05
    stop = entry * (1 - stop_pct)
    r_unit = entry - stop
    pos = min(CFG["pos_single"], CFG["risk_per_trade"] / stop_pct)
    # 行业 25% 上限（单票 5%，即同行业最多 5 只）
    return {
        "entry_low": entry * 0.98, "entry_high": entry * 1.03,
        "stop": stop, "stop_pct": stop_pct, "atr_pct": atr_pct,
        "r1_5": entry + 1.5 * r_unit, "r2": entry + 2.0 * r_unit,
        "pos": pos, "r_unit": r_unit,
    }


def _pct(v, d=1):
    return f"{v * 100:.{d}f}%" if pd.notna(v) else "—"


def _num(v, d=2):
    return f"{v:.{d}f}" if pd.notna(v) else "—"


def select_watch(out: dict, cfg=CFG) -> pd.DataFrame:
    """最终交易观察池：总分≥75 + 六项确认 + 质量底线；弱势市场另需≥85"""
    table, env = out["table"], out["env"]
    pool = table[(table["total"] >= cfg["min_total"]) & (table["confirm"] == 1)
                 & (table["grade"].isin(["S", "A"]))
                 & (table["fund"] >= 6.0) & (table["roe_3y"] > 0)]
    if env["state"] == "弱势市场":
        pool = pool[pool["total"] >= 85]
    elif env["state"] == "极端风险市场":
        return pool.iloc[0:0]
    return pool.head(cfg["watch_max"])


def sync_tracking(out: dict, watch: pd.DataFrame, cfg=CFG) -> int:
    """把「最终结论·最值得关注」的观察池写入跟踪池（新策略 OSB）。"""
    from stock_pick_db import record_picks, upsert_strategy

    rows = []
    for i, (code, r) in enumerate(watch.iterrows(), 1):
        plan = trade_plan(r, out["env"])
        reason = (f"深跌{r['dd']:.0f}/量能{r['flow']:.0f}/反转{r['rev']:.0f}/"
                  f"质量{r['fund']:.1f}/市场{r['market']:.0f}；"
                  f"DD20 {r['dd20'] * 100:.1f}% DD60 {r['dd60'] * 100:.1f}%；"
                  f"VR3/20 {r['vr3_20']:.2f} CLV {r['clv']:.2f}；"
                  f"ROE {_num(r['roe_3y'], 1)}% PE {_num(r['pe_ttm'], 1)}")
        rows.append({
            "ts_code": code,
            "stock_name": r["name"],
            "close": float(r["close"]),
            "pct_chg": float(r["pct_today"]) if pd.notna(r["pct_today"]) else None,
            "signal": "REBOUND_CONFIRM",
            "action": "T+1买入观察",
            "score": float(r["total"]),
            "rank_no": i,
            "industry": r["l2"],
            "reason": reason,
            "stop_price": round(plan["stop"], 2),
            "target_price": round(plan["r2"], 2),
            "time_stop_days": 5,          # 写入 indicators → 跟踪时按时间止损
            "stop_mode": "intraday",
            "details": {
                "grade": r["grade"], "confirm": int(r["confirm"]),
                "dd": r["dd"], "flow": r["flow"], "rev": r["rev"],
                "fund": r["fund"], "market": r["market"],
                "entry_low": round(plan["entry_low"], 2),
                "entry_high": round(plan["entry_high"], 2),
                "r1_5": round(plan["r1_5"], 2), "r2": round(plan["r2"], 2),
                "stop_pct": round(plan["stop_pct"], 4),
                "pos": round(plan["pos"], 4),
                "flags": r["flags"],
            },
        })
    n = record_picks(STRATEGY_ID, "", rows, pick_date=out["date"], replace=True)
    # 放在 record_picks 之后：record_picks 内部会用默认值 upsert strategy，覆盖元数据
    upsert_strategy(
        STRATEGY_ID, STRATEGY_NAME, category="超跌反弹", horizon="T+1~T+5",
        description="深跌·放量·反转·质量 五因子；六项反转确认全满足 + 总分≥75"
                    "（弱势市场≥85）；ATR止损、+1.5R减半/+2R清仓、第5日退出",
    )
    return n


def write_report(out: dict, cfg=CFG) -> tuple:
    os.makedirs(REPORT_DIR, exist_ok=True)
    date, env, table = out["date"], out["env"], out["table"]
    top = table.head(cfg["top_n"])
    watch = select_watch(out, cfg)
    env = out["env"]

    L = []
    L.append(f"# A股超跌反弹 V2.0 每日选股报告 · {date}")
    L.append("")
    L.append("## A. 市场环境分析")
    L.append("")
    L.append(f"- 全A股站上MA5比例：{env['above_ma5'] * 100:.1f}%（有效样本 {env['n']} 只）")
    L.append(f"- 全A股站上MA20比例：{env['above_ma20'] * 100:.1f}%")
    L.append(f"- 上涨 / 下跌家数：{env['up']} / {env['down']}")
    L.append(f"- 跌停家数：{env['limit_down']}")
    L.append(f"- 全市场成交额：{env['amt_today_yi']:.0f} 亿元，较前5日均值 {env['amt_chg'] * 100:+.1f}%")
    L.append(f"- 市场环境得分：{env['score']:.1f} / 15（宽度MA5 {env['detail']['ma5']} + "
             f"宽度MA20 {env['detail']['ma20']} + 结构 {env['detail']['structure']}）")
    L.append(f"- **市场状态：{env['state']}**　建议总仓位上限：**{env['cap'] * 100:.0f}%**")
    if pd.notna(env.get("ret_mean")) and env["ret_mean"] > 3 and env["above_ma5"] > 0.8:
        L.append(f"- ⚠ 当日为**极端普涨反弹日**（全市场平均涨幅 {env['ret_mean']:+.2f}%，"
                 f"MA5 上方占比 {env['above_ma5'] * 100:.1f}%）：反转确认条件会被大面积同时满足，"
                 "信号含较高「追高」成分；中期宽度仍弱（MA20 上方 "
                 f"{env['above_ma20'] * 100:.1f}%），次日易出现分歧回吐，执行须严格按开盘规则与止损纪律。")
    L.append("")
    L.append("## B. 股票池筛选统计")
    L.append("")
    L.append("| 项目 | 数量 |")
    L.append("|---|---:|")
    for k, v in out["stats"]:
        L.append(f"| {k} | {v} |")
    L.append("")
    L.append(f"## C. Top{len(top)} 综合排名")
    L.append("")
    L.append("| 排名 | 代码 | 名称 | 行业(申万二级) | 收盘 | 20日回撤 | 60日回撤 | RSI | VR3/20 | CLV "
             "| PE | PB | ROE | 深跌 | 量能 | 反转 | 质量 | 市场 | 总分 | 评级 | Confirm |")
    L.append("|---:|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|")
    for i, (code, r) in enumerate(top.iterrows(), 1):
        L.append(
            f"| {i} | {code} | {r['name']} | {r['l2']} | {_num(r['close'])} | {_pct(r['dd20'])} "
            f"| {_pct(r['dd60'])} | {_num(r['rsi'], 0)} | {_num(r['vr3_20'])} | {_num(r['clv'])} "
            f"| {_num(r['pe_ttm'], 1)} | {_num(r['pb'])} | {_num(r['roe_3y'], 1)} | {r['dd']:.0f} "
            f"| {r['flow']:.0f} | {r['rev']:.0f} | {r['fund']:.1f} | {r['market']:.0f} "
            f"| {r['total']:.1f} | {r['grade']} | {'✅' if r['confirm'] else '❌'} |"
        )
    L.append("")
    L.append("> Confirm=❌ 的标的不得作为买入信号；未满足项见 D 节。")
    L.append("")
    L.append(f"## D. 最终交易观察池（{len(watch)} 只）")
    L.append("")
    L.append("> 仓位约束：单票 ≤5%、同一申万行业合计 ≤25%、"
             f"当前市场状态总仓位 ≤{env['cap'] * 100:.0f}%。"
             "本地仅有日线数据，**无法验证盘中失效条件与 9:45–10:00 VWAP**，"
             "开盘规则与盘中跌破 MA5 的失效判断需人工盯盘执行。")
    L.append("")
    if watch.empty:
        L.append("**今日无满足「总分≥75 + 六项反转确认全部通过 + 通过全部风险过滤」的标的，"
                 "按纪律不降低门槛，观察池为空。**")
        L.append("")
        near = table[(table["total"] >= 70)].head(5)
        if not near.empty:
            L.append("接近达标（供次日跟踪，非买入信号）：")
            for code, r in near.iterrows():
                L.append(f"- {code} {r['name']}（{r['total']:.1f}分 {r['grade']}）"
                         f"　未满足：{r['checks'] or '—'}")
            L.append("")
    for i, (code, r) in enumerate(watch.iterrows(), 1):
        good = np.nan
        plan = trade_plan(r, env, good)
        L.append(f"### {i}. {r['name']}（{code}）· {r['l2']} · {r['total']:.1f}分 {r['grade']}")
        L.append("")
        L.append(f"1. 分项：深跌 {r['dd']:.0f} / 量能 {r['flow']:.0f} / 反转 {r['rev']:.0f} / "
                 f"质量 {r['fund']:.1f} / 市场 {r['market']:.0f}")
        L.append(f"2. 反转结构：收盘 {_num(r['close'])} / MA5 {_num(r['ma5'])} / MA10 {_num(r['ma10'])}；"
                 f"MA5 {'拐头向上' if r['ma5_up'] else '未拐头'}；突破前3日最高价；CLV {_num(r['clv'])}")
        L.append(f"3. 量能：VR3/20 = {_num(r['vr3_20'])}，突破日量比 {_num(r['vr_break'])}，"
                 f"5日涨跌额比 {_num(r['udr'])}，换手3/20 = {_num(r['turn3_to_20'])}")
        L.append(f"4. 基本面：ROE(近3年中位) {_num(r['roe_3y'], 1)}% vs 行业中位 {_num(r['ind_roe'], 1)}%；"
                 f"扣非同比 {_num(r['q_profit_yoy'], 1)}%；OCF/净利 {_num(r['ocf_to_profit'] / 100)}；"
                 f"资产负债率 {_num(r['debt_to_assets'], 1)}%；PE {_num(r['pe_ttm'], 1)}(分位 {_pct(r['pe_pct'])}) "
                 f"PB {_num(r['pb'])}(分位 {_pct(r['pb_pct'])})")
        L.append(f"5. 主要风险：{_risk_text(r)}")
        L.append(f"6. T+1 买入区间：{plan['entry_low']:.2f} ~ {plan['entry_high']:.2f}"
                 "（高开>3% 或 低开>2% 放弃；开盘涨停不追）")
        L.append(f"7. ATR14% = {plan['atr_pct'] * 100:.1f}% → 止损幅度 {plan['stop_pct'] * 100:.1f}%，"
                 f"止损价 {plan['stop']:.2f}")
        L.append(f"8. +1.5R = {plan['r1_5']:.2f}（减半仓）；+2R = {plan['r2']:.2f}（清仓）")
        L.append(f"9. 建议初始仓位：{plan['pos'] * 100:.1f}%（单票≤5%，计划风险≤账户0.3%）；"
                 f"市场状态上限 {env['cap'] * 100:.0f}%")
        L.append("10. 失效条件：开盘跌破信号日突破价 / MA5；盘中放量跌破MA5；"
                 "第3日收益不为正且收盘低于MA5 → 次日退出；第5日全部退出")
        L.append("")
    L.append("## E. 最终交易优先级")
    L.append("")
    if watch.empty:
        L.append("- 第一类（优先交易观察）：无")
    else:
        L.append("- **第一类 优先交易观察**：" + "、".join(f"{r['name']}({c})" for c, r in watch.iterrows()))
    base = table[table["total"] >= cfg["min_total"]]
    third = base[(base["confirm"] == 1) & (~base.index.isin(watch.index))
                 & ((base["fund"] < 6.0) | (base["roe_3y"] <= 0))].head(8)
    second = base[(~base.index.isin(watch.index)) & (~base.index.isin(third.index))].head(8)
    L.append("- 第二类 等待确认 / 未达门槛：" + ("、".join(
        f"{r['name']}({c})" for c, r in second.iterrows()) or "无"))
    L.append("- 第三类 风险观察：" + ("、".join(
        f"{r['name']}({c})" for c, r in third.iterrows()) or "无"))
    L.append("")
    L.append("## F. 最终结论")
    L.append("")
    if watch.empty:
        L.append("- 今日**不存在**同时满足全部确认条件与 75 分门槛的超跌反弹机会。")
    else:
        L.append(f"- 今日存在 {len(watch)} 只可参与的超跌反弹机会，但需按 T+1 开盘规则执行。")
        L.append("- 最值得关注：" + "、".join(f"{r['name']}({c}) {r['total']:.1f}分"
                                          for c, r in watch.head(3).iterrows()))
    L.append(f"- 市场状态：{env['state']}，建议总仓位 ≤ {env['cap'] * 100:.0f}%，"
             f"{'可积极参与' if env['cap'] >= 0.6 else '以控制仓位为主'}")
    if not second.empty:
        L.append("- 需等待次日确认：" + "、".join(f"{r['name']}({c})" for c, r in second.head(3).iterrows()))
    L.append("")
    L.append("## 数据说明与局限")
    L.append("")
    L.append("- 价格口径：日线为不复权，按 adj_factor 还原为前复权序列；技术指标统一使用该序列。")
    L.append("- 财务口径：fina_indicator_cache 按 ann_date ≤ 决策日 as-of；扣非/OCF 取 SLI 快照"
             "（eval_date ≤ 决策日）；估值分位为个股自身近5年分位（非行业历史分位，见局限）。")
    L.append("- 缺失字段：利息保障倍数、商誉（除观察池外）、EV/EBITDA、分钟级VWAP、逐日盈利预期 "
             "→ UNKNOWN，相关分项给中性半分并标记，结论可信度相应降低。")
    L.append("- 涨跌停判定：用 pct_chg 板块阈值代理（主板9.5% / 双创19% / 北交所29%），非交易所官方名单。")
    L.append("- 本报告仅做当日选股、评分、信号确认与交易计划，不含回测与历史胜率。")
    L.append("")
    L.append(f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}　·　非投资建议")
    md = "\n".join(L)

    path_md = os.path.join(REPORT_DIR, f"oversold_rebound_v2_{date}.md")
    with open(path_md, "w", encoding="utf-8") as f:
        f.write(md)

    cols = ["name", "l2", "close", "dd20", "dd60", "rsi", "vr3_20", "clv", "pe_ttm", "pb",
            "roe_3y", "dd", "flow", "rev", "fund", "market", "total", "grade", "confirm",
            "checks", "flags", "atr14", "amt20"]
    out_csv = table[[c for c in cols if c in table.columns]].copy()
    out_csv.insert(0, "ts_code", table.index)
    path_csv = os.path.join(REPORT_DIR, f"oversold_rebound_v2_{date}.csv")
    out_csv.to_csv(path_csv, index=False, encoding="utf-8-sig")
    return path_md, path_csv, watch


def _risk_text(r) -> str:
    t = []
    if pd.notna(r["dd60"]) and r["dd60"] <= -0.50:
        t.append("60日跌幅超50%，属极端超跌，反弹可能只是超跌修复")
    if pd.notna(r["vr3_20"]) and r["vr3_20"] > 3.0:
        t.append("量能异常放大，需防一日游")
    if pd.notna(r["debt_to_assets"]) and r["debt_to_assets"] > 60:
        t.append("负债率偏高")
    if pd.notna(r["q_profit_yoy"]) and r["q_profit_yoy"] < 0:
        t.append("扣非增速为负")
    if pd.notna(r["ocf_to_profit"]) and r["ocf_to_profit"] < 0:
        t.append("经营现金流为负")
    if pd.notna(r["pe_ttm"]) and r["pe_ttm"] > 40:
        t.append("PE绝对值偏高")
    if pd.notna(r["roe_3y"]) and r["roe_3y"] < 0:
        t.append("近3年ROE为负")
    if r["flags"]:
        t.append("数据缺口：" + r["flags"])
    if r["l1"] in ("UNKNOWN",) or r["l2"] == "UNKNOWN":
        t.append("行业分类缺失")
    return "；".join(t) or "未识别出显著额外风险，但仍需按止损纪律执行"


def main():
    ap = argparse.ArgumentParser(description="A股超跌反弹 V2.0")
    ap.add_argument("--date", default="")
    ap.add_argument("--top", type=int, default=CFG["top_n"])
    ap.add_argument("--no-report", action="store_true")
    ap.add_argument("--no-push", action="store_true", help="不写入跟踪池")
    args = ap.parse_args()

    end = args.date or cd.get_trade_dates("19900101", "20991231")[-1]
    CFG["top_n"] = args.top
    out = run(end)
    env, tb = out["env"], out["table"]
    print(f"[{out['date']}] 市场：{env['state']} | MA5上方 {env['above_ma5']*100:.1f}% | "
          f"MA20上方 {env['above_ma20']*100:.1f}% | 跌停 {env['limit_down']} | 环境分 {env['score']}")
    print("股票池：" + " → ".join(f"{k} {v}" for k, v in out["stats"]))
    print()
    print(f"{'代码':<11}{'名称':<8}{'行业':<10}{'总分':>5} {'评级':<3}{'Confirm':<8}{'深跌':>4}{'量能':>4}{'反转':>4}{'质量':>5}")
    for code, r in tb.head(args.top).iterrows():
        print(f"{code:<11}{str(r['name']):<8}{str(r['l2']):<10}{r['total']:>5.1f} {r['grade']:<4}"
              f"{'是' if r['confirm'] else '否':<8}{r['dd']:>4.0f}{r['flow']:>4.0f}{r['rev']:>4.0f}{r['fund']:>5.1f}"
              f"  {('缺:' + r['checks']) if r['checks'] else ''}")
    if not args.no_report:
        md, csv, _ = write_report(out)
        print(f"\n报告：{md}")
        print(f"明细：{csv}")

    watch = select_watch(out)
    print(f"\n可交易观察池：{len(watch)} 只"
          + ("　" + "、".join(f"{r['name']}({c})" for c, r in watch.iterrows()) if len(watch) else ""))
    if args.no_push:
        return
    n = sync_tracking(out, watch)
    print(f"跟踪池写入：{STRATEGY_NAME}（{STRATEGY_ID}）{n} 只")
    try:
        from stock_pick_db import update_tracking
        m = update_tracking()
        print(f"跟踪回填：{m} 条")
    except Exception as e:  # 概念补全依赖外部接口，失败不影响入库
        print(f"跟踪回填跳过：{e}")


if __name__ == "__main__":
    sys.exit(main())
