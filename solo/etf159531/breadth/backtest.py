"""历史回放验证：入场滞后、持仓时间、风险退出对 Calmar 的贡献。

本模块只做统计与对照实验，不修改任何交易规则：
- 全部回放复用 engine.replay（t 日收盘信号、t+1 执行），面板内只含 t 日及以前数据。
- 对照实验通过 rules={"risk": False} / {"trend": False} 关闭对应退出规则，
  用于回答「风险退出是否真的改善 Calmar」，而不是另写一套策略。
- 所有指标基于 159531 的模拟净值（80% 仓位），并给出静态基准作对照。
- 样本长度有限时，Calmar 等年化指标本身不稳定，结论必须带样本区间说明。
"""
from __future__ import annotations

import copy
from typing import Optional

import numpy as np

from . import engine

TRADING_DAYS = 252

VARIANTS = [
    ("full", "完整规则（风险 + 趋势）", {}),
    ("no_risk", "关闭风险清仓（仅趋势退出）", {"risk": False}),
    ("no_trend", "关闭趋势退出（仅风险清仓）", {"trend": False}),
    ("entry_only", "仅入场、无退出（对照，非可交易策略）", {"risk": False, "trend": False}),
]

# 改进实验：每项只改一个规则维度，便于归因；combo 为事先声明的组合假设，
# 不是从样本中挑出的最优参数。
EXPERIMENTS = [
    ("baseline", "基线 V1.0", "baseline", {}, {}),
    ("entry_b20_55", "B20 门槛 60%→55%", "entry",
     {"entry": {"b20_min": 0.55}}, {}),
    ("entry_b20_55_ma20", "B20≥55% + 收盘>MA20", "entry",
     {"entry": {"b20_min": 0.55}}, {"entry_price_confirm": "ma20"}),
    ("entry_b20_55_ma60", "B20≥55% + 收盘>MA60", "entry",
     {"entry": {"b20_min": 0.55}}, {"entry_price_confirm": "ma60"}),
    ("entry_delta3", "DeltaB20 改 3 日（阈值不变）", "entry",
     {}, {"delta_window": 3}),
    ("risk_b20_soft", "B20<20% 只禁入场、不清仓", "risk",
     {}, {"risk_b20_soft": True}),
    ("risk_confirm2", "风险清仓需连续 2 日确认", "risk",
     {}, {"risk_confirm_days": 2}),
    ("risk_dd15", "周期回撤阈值 12%→15%", "risk",
     {"risk": {"cycle_drawdown_max": 0.15}}, {}),
    ("risk_soft_confirm2", "B20 软处理 + 2 日确认", "risk",
     {}, {"risk_b20_soft": True, "risk_confirm_days": 2}),
    ("combo", "组合：B20≥55%+MA20 & 软风险 & 2 日确认", "combo",
     {"entry": {"b20_min": 0.55}},
     {"entry_price_confirm": "ma20", "risk_b20_soft": True, "risk_confirm_days": 2}),
    ("combo_risk2", "事后组合：2 日确认 + 回撤阈值 15%", "combo",
     {"risk": {"cycle_drawdown_max": 0.15}}, {"risk_confirm_days": 2}),
]


def _merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = {**out[k], **copy.deepcopy(v)}
        else:
            out[k] = copy.deepcopy(v)
    return out


def _eval_bounds(recs: list[dict], start: Optional[str] = None,
                 end: Optional[str] = None) -> tuple[int, int]:
    """评估区间：跳过预热期，再按 start/end 裁剪。"""
    eval0 = next((i for i, r in enumerate(recs)
                  if r.get("data_ok") and _f(r.get("nav")) is not None), 0)
    eval1 = len(recs) - 1
    if start:
        eval0 = max(eval0, next((i for i, r in enumerate(recs)
                                 if r["trade_date"] >= str(start)), eval0))
    if end:
        eval1 = min(eval1, max((i for i, r in enumerate(recs)
                                if r["trade_date"] <= str(end)), default=eval0))
    return eval0, eval1


def run_experiments(panel, cfg: dict, start: Optional[str] = None,
                    end: Optional[str] = None, lookback: int = 120) -> dict:
    """逐项改进对照实验：每次只改一个规则维度，输出与基线的差值。"""
    p = panel.sort_values("trade_date").reset_index(drop=True)
    eval0: Optional[int] = None
    eval1: Optional[int] = None
    rows: list[dict] = []
    base_slice: list[dict] = []

    for key, label, group, cfg_over, rules in EXPERIMENTS:
        c = _merge(cfg, cfg_over)
        res = engine.replay(p, c, account_mode="simulated", rules=rules)
        recs = res["records"]
        if eval0 is None:
            eval0, eval1 = _eval_bounds(recs, start, end)
        sl = recs[eval0:eval1 + 1]
        if key == "baseline":
            base_slice = sl
        eps = extract_episodes(sl)
        m = nav_metrics(sl)
        e = entry_stats(sl, eps, c, lookback=lookback)
        h = holding_stats(eps, sl)
        x = exit_stats(sl, res["trades"], eps)
        trades = [t for t in res["trades"]
                  if sl and sl[0]["trade_date"] <= str(t.get("exec_date")) <= sl[-1]["trade_date"]]
        rows.append({
            "key": key, "label": label, "group": group,
            "rules": rules, "cfg_overrides": cfg_over,
            "metrics": m, "entry": e, "holding": h, "exit": x,
            "episodes": len(eps), "episode_list": eps,
            "trades": len(trades),
            "signals": _signal_counts(sl),
        })

    base = rows[0]
    the_bench = {**_benchmark(base_slice, 0.8), "label": "159531 80% 静态"}
    for r in rows:
        m, bm = r["metrics"], base["metrics"]
        e, be = r["entry"], base["entry"]
        h, bh = r["holding"], base["holding"]
        r["delta"] = {
            "calmar": _diff(m["calmar"], bm["calmar"]),
            "cagr": _diff(m["cagr"], bm["cagr"]),
            "max_drawdown": _diff(m["max_drawdown"], bm["max_drawdown"]),
            "median_lag_days": _diff(e["median_lag_days"], be["median_lag_days"]),
            "median_rebound": _diff(e["median_rebound"], be["median_rebound"]),
            "median_holding_days": _diff(h["median_days"], bh["median_days"]),
            "invested_ratio": _diff(h["invested_ratio"], bh["invested_ratio"]),
            "trades": r["trades"] - base["trades"],
            "risk_exits": r["exit"]["risk_count"] - base["exit"]["risk_count"],
            "avoid_ratio": _diff(r["exit"]["avoid_ratio"], base["exit"]["avoid_ratio"]),
        }

    return {
        "sample": {
            "panel_start": str(p.iloc[0]["trade_date"]),
            "panel_end": str(p.iloc[-1]["trade_date"]),
            "eval_start": base["metrics"]["start"],
            "eval_end": base["metrics"]["end"],
            "eval_days": base["metrics"]["days"],
            "eval_years": base["metrics"]["years"],
        },
        "baseline_key": "baseline",
        "experiments": rows,
        "benchmark": the_bench,
        "conclusions": _experiment_conclusions(rows, the_bench),
    }


def _diff(a, b):
    return None if (a is None or b is None) else float(a - b)


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def _f(v) -> Optional[float]:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(f) else f


def _median(vals) -> Optional[float]:
    x = [v for v in (_f(v) for v in vals) if v is not None]
    return float(np.median(x)) if x else None


def _mean(vals) -> Optional[float]:
    x = [v for v in (_f(v) for v in vals) if v is not None]
    return float(np.mean(x)) if x else None


def _share(vals, pred) -> Optional[float]:
    x = [v for v in (_f(v) for v in vals) if v is not None]
    if not x:
        return None
    return float(sum(1 for v in x if pred(v)) / len(x))


def _max_dd(navs: list[float]) -> Optional[float]:
    x = [v for v in (_f(v) for v in navs) if v is not None and v > 0]
    if len(x) < 2:
        return None
    arr = np.asarray(x, dtype=float)
    peak = np.maximum.accumulate(arr)
    return float((1.0 - arr / peak).max())


def nav_metrics(recs: list[dict], initial_nav: Optional[float] = None) -> dict:
    """由回放记录（含 nav / position）计算收益与风险指标。"""
    rows = [(r["trade_date"], _f(r.get("nav")), _f(r.get("position")) or 0.0)
            for r in recs if _f(r.get("nav")) is not None]
    if len(rows) < 2:
        return {"start": None, "end": None, "days": 0, "total_return": None,
                "cagr": None, "max_drawdown": None, "calmar": None,
                "volatility": None, "exposure": None, "invested_ratio": None}
    navs = np.asarray([r[1] for r in rows], dtype=float)
    pos = np.asarray([r[2] for r in rows], dtype=float)
    days = len(navs) - 1
    base = float(initial_nav) if initial_nav else float(navs[0])
    total = float(navs[-1] / base - 1.0)
    years = days / TRADING_DAYS
    cagr = float((navs[-1] / base) ** (1.0 / years) - 1.0) if years > 0 else None
    rets = navs[1:] / navs[:-1] - 1.0
    max_dd = _max_dd(list(navs))
    calmar = (cagr / max_dd) if (cagr is not None and max_dd and max_dd > 1e-12) else None
    vol = float(np.std(rets, ddof=1) * np.sqrt(TRADING_DAYS)) if len(rets) > 1 else None
    return {
        "start": rows[0][0],
        "end": rows[-1][0],
        "days": int(days),
        "years": round(float(years), 4),
        "total_return": total,
        "cagr": cagr,
        "max_drawdown": max_dd,
        "calmar": calmar,
        "volatility": vol,
        "exposure": float(pos.mean()),
        "invested_ratio": float((pos > 0).mean()),
    }


# --------------------------------------------------------------------------- #
# 持仓周期
# --------------------------------------------------------------------------- #
def extract_episodes(recs: list[dict]) -> list[dict]:
    """识别持仓周期：仓位由 0 → 重仓为建仓，由重仓 → 0 为清仓。"""
    eps: list[dict] = []
    cur: Optional[dict] = None
    for i, r in enumerate(recs):
        pos = _f(r.get("position")) or 0.0
        prev = _f(r.get("position_prev")) or 0.0
        ex = r.get("executed") or {}
        if cur is None and pos > 0 and i == 0:
            # 评估区间从持仓中途开始：标记为截断周期，建仓日未知
            cur = {"entry_idx": 0, "entry_date": r["trade_date"],
                   "entry_nav": _f(r.get("nav")), "entry_signal": None,
                   "truncated": True}
        if prev <= 0 and pos > 0:
            cur = {"entry_idx": i, "entry_date": r["trade_date"],
                   "entry_nav": _f(r.get("nav")),
                   "entry_signal": ex.get("signal") if ex else None,
                   "truncated": i == 0}
        if cur is not None and pos <= 0:
            cur.update({"exit_idx": i, "exit_date": r["trade_date"],
                        "exit_nav": _f(r.get("nav")),
                        "exit_signal": ex.get("signal") if ex else None,
                        "open": False})
            eps.append(cur)
            cur = None
    if cur is not None:
        cur.update({"exit_idx": None, "exit_date": None, "exit_nav": None,
                    "exit_signal": None, "open": True})
        eps.append(cur)

    for e in eps:
        j = e["exit_idx"] if e["exit_idx"] is not None else len(recs) - 1
        e["days"] = int(j - e["entry_idx"])
        navs = [recs[k].get("nav") for k in range(e["entry_idx"], j + 1)]
        e["max_drawdown"] = _max_dd(navs)
        if e.get("entry_nav") and e.get("exit_nav"):
            e["nav_ret"] = float(e["exit_nav"] / e["entry_nav"] - 1.0)
        else:
            e["nav_ret"] = None
        c0 = _f(recs[e["entry_idx"]].get("index_close"))
        c1 = _f(recs[j].get("index_close"))
        e["index_ret"] = float(c1 / c0 - 1.0) if (c0 and c1) else None
    return eps


def holding_stats(eps: list[dict], recs: list[dict]) -> dict:
    closed = [e for e in eps if not e.get("open")]
    all_days = [e["days"] for e in eps]
    pos = [(_f(r.get("position")) or 0.0) for r in recs]
    buckets = {"<5": 0, "5-10": 0, "10-20": 0, "20-40": 0, "40-60": 0, ">=60": 0}
    for d in all_days:
        if d < 5:
            buckets["<5"] += 1
        elif d < 10:
            buckets["5-10"] += 1
        elif d < 20:
            buckets["10-20"] += 1
        elif d < 40:
            buckets["20-40"] += 1
        elif d < 60:
            buckets["40-60"] += 1
        else:
            buckets[">=60"] += 1
    wins = [e for e in closed if (e.get("nav_ret") or 0) > 0]
    return {
        "episodes": len(eps),
        "closed": len(closed),
        "avg_days": _mean(all_days),
        "median_days": _median(all_days),
        "max_days": int(max(all_days)) if all_days else None,
        "min_days": int(min(all_days)) if all_days else None,
        "short_ratio": _share(all_days, lambda d: d < 10),
        "buckets": buckets,
        "exposure": float(np.mean(pos)) if pos else None,
        "invested_ratio": float(np.mean([p > 0 for p in pos])) if pos else None,
        "win_ratio": (len(wins) / len(closed)) if closed else None,
        "avg_episode_ret": _mean([e.get("nav_ret") for e in closed]),
        "avg_episode_index_ret": _mean([e.get("index_ret") for e in closed]),
    }


# --------------------------------------------------------------------------- #
# 入场滞后
# --------------------------------------------------------------------------- #
def _streak(recs: list[dict], i: int, key: str, threshold: float) -> Optional[int]:
    n = 0
    for k in range(i, -1, -1):
        v = _f(recs[k].get(key))
        if v is not None and v >= threshold:
            n += 1
        else:
            break
    return n


def entry_stats(recs: list[dict], eps: list[dict], cfg: dict,
                lookback: int = 120) -> dict:
    """每个建仓时点相对指数低点的滞后，以及入场后表现。"""
    ecfg = cfg.get("entry", {})
    thrs = {"b20": float(ecfg.get("b20_min", 0.60)),
            "b60": float(ecfg.get("b60_min", 0.45)),
            "delta_b20": float(ecfg.get("delta_b20_min", 0.05))}
    rows: list[dict] = []
    n = len(recs)
    for e in eps:
        i = e["entry_idx"]
        w0 = max(0, i - lookback)
        win = recs[w0:i + 1]
        closes = [(w0 + k, _f(r.get("index_close")))
                  for k, r in enumerate(win) if _f(r.get("index_close"))]
        b20s = [(w0 + k, _f(r.get("b20")))
                for k, r in enumerate(win) if _f(r.get("b20")) is not None]

        lag = rebound = trough_date = None
        if closes:
            ti, tc = min(closes, key=lambda x: x[1])
            trough_date = recs[ti]["trade_date"]
            lag = int(i - ti)
            c_now = _f(recs[i].get("index_close"))
            rebound = float(c_now / tc - 1.0) if (c_now and tc) else None

        b20_lag = None
        if b20s:
            bi, _bv = min(b20s, key=lambda x: x[1])
            b20_lag = int(i - bi)

        streaks = {k: _streak(recs, i, k, t) for k, t in thrs.items()}
        binding = min(streaks, key=lambda k: (streaks[k] if streaks[k] is not None else 0))

        fwd = {}
        for h in (5, 20, 60):
            j = i + h
            if j < n:
                c0, c1 = _f(recs[i].get("index_close")), _f(recs[j].get("index_close"))
                fwd[str(h)] = float(c1 / c0 - 1.0) if (c0 and c1) else None
            else:
                fwd[str(h)] = None

        adverse = None
        seg = [(_f(recs[k].get("index_close"))) for k in range(i, min(i + 21, n))]
        seg = [v for v in seg if v]
        c0 = _f(recs[i].get("index_close"))
        if seg and c0:
            adverse = float(min(seg) / c0 - 1.0)

        prev20 = None
        if i >= 20:
            c0, cp = _f(recs[i].get("index_close")), _f(recs[i - 20].get("index_close"))
            prev20 = float(c0 / cp - 1.0) if (c0 and cp) else None

        rows.append({
            "entry_date": e["entry_date"],
            "signal_date": (recs[i].get("executed") or {}).get("signal_date"),
            "lag_days": lag,
            "trough_date": trough_date,
            "rebound_pct": rebound,
            "b20_lag_days": b20_lag,
            "binding_condition": binding,
            "condition_streak": streaks,
            "fwd_5": fwd["5"], "fwd_20": fwd["20"], "fwd_60": fwd["60"],
            "max_adverse_20": adverse,
            "prior_20": prev20,
            "truncated": bool(e.get("truncated")),
        })

    clean = [r for r in rows if not r["truncated"]]
    binding_counts: dict[str, int] = {}
    for r in clean:
        binding_counts[r["binding_condition"]] = binding_counts.get(
            r["binding_condition"], 0) + 1
    return {
        "lookback": int(lookback),
        "entries": rows,
        "count": len(rows),
        "truncated_count": len(rows) - len(clean),
        "median_lag_days": _median([r["lag_days"] for r in clean]),
        "avg_lag_days": _mean([r["lag_days"] for r in clean]),
        "median_rebound": _median([r["rebound_pct"] for r in clean]),
        "chase_ratio": _share([r["rebound_pct"] for r in clean], lambda v: v >= 0.05),
        "median_b20_lag_days": _median([r["b20_lag_days"] for r in clean]),
        "binding_counts": binding_counts,
        "median_fwd_5": _median([r["fwd_5"] for r in clean]),
        "median_fwd_20": _median([r["fwd_20"] for r in clean]),
        "median_fwd_60": _median([r["fwd_60"] for r in clean]),
        "median_adverse_20": _median([r["max_adverse_20"] for r in clean]),
        "median_prior_20": _median([r["prior_20"] for r in clean]),
    }


# --------------------------------------------------------------------------- #
# 退出效果
# --------------------------------------------------------------------------- #
def exit_stats(recs: list[dict], trades: list[dict], eps: list[dict]) -> dict:
    """每次清仓后指数走势，用于判断退出是避开下跌还是过早离场。"""
    date_pos = {r["trade_date"]: k for k, r in enumerate(recs)}
    entries = sorted([e["entry_date"] for e in eps])
    rows: list[dict] = []
    for t in trades:
        sig = t.get("signal")
        if sig not in ("SELL_RISK", "SELL_TREND"):
            continue
        j = date_pos.get(str(t.get("exec_date")))
        if j is None:
            continue
        j_sig = date_pos.get(str(t.get("signal_date")), j)
        c0 = _f(recs[j].get("index_close"))
        if not c0:
            continue
        fwd = {}
        for h in (5, 20, 60):
            if j + h < len(recs):
                c1 = _f(recs[j + h].get("index_close"))
                fwd[str(h)] = float(c1 / c0 - 1.0) if c1 else None
            else:
                fwd[str(h)] = None
        seg = [(_f(recs[k].get("index_close"))) for k in range(j, min(j + 21, len(recs)))]
        seg = [v for v in seg if v]
        rows.append({
            "exec_date": str(t.get("exec_date")),
            "signal": sig,
            "reason": "风险清仓" if sig == "SELL_RISK" else "趋势破坏清仓",
            "risk_names": list(recs[j_sig].get("risk_names") or []),
            "fwd_5": fwd["5"], "fwd_20": fwd["20"], "fwd_60": fwd["60"],
            "min_20": float(min(seg) / c0 - 1.0) if seg else None,
            "reentry_date": next((d for d in entries if d > str(t.get("exec_date"))), None),
        })
    risk = [r for r in rows if r["signal"] == "SELL_RISK"]
    trend = [r for r in rows if r["signal"] == "SELL_TREND"]
    reason_counts: dict[str, int] = {}
    for r in risk:
        for n in (r.get("risk_names") or ["风险指标"]):
            reason_counts[n] = reason_counts.get(n, 0) + 1
    return {
        "events": rows,
        "count": len(rows),
        "risk_count": len(risk),
        "trend_count": len(trend),
        "risk_reason_counts": reason_counts,
        "risk_median_fwd_20": _median([r["fwd_20"] for r in risk]),
        "trend_median_fwd_20": _median([r["fwd_20"] for r in trend]),
        "median_fwd_20": _median([r["fwd_20"] for r in rows]),
        "median_fwd_60": _median([r["fwd_60"] for r in rows]),
        "avoid_ratio": _share([r["fwd_20"] for r in rows], lambda v: v <= -0.05),
        "early_ratio": _share([r["fwd_20"] for r in rows], lambda v: v >= 0.05),
        "median_min_20": _median([r["min_20"] for r in rows]),
    }


# --------------------------------------------------------------------------- #
# 对照实验
# --------------------------------------------------------------------------- #
def _benchmark(recs: list[dict], weight: float, key: str = "etf_ret") -> dict:
    """静态基准：从评估起点收盘一次性建仓，之后不再调整。"""
    nav = 1.0
    out = []
    for k, r in enumerate(recs):
        ret = 0.0 if k == 0 else (_f(r.get(key)) or 0.0)
        nav *= (1.0 + weight * ret)
        out.append({"trade_date": r["trade_date"], "nav": nav, "position": weight})
    return nav_metrics(out)


def run_variants(panel, cfg: dict, start: Optional[str] = None,
                 end: Optional[str] = None, lookback: int = 120) -> dict:
    p = panel.sort_values("trade_date").reset_index(drop=True)
    results: dict[str, dict] = {}
    full_recs: Optional[list[dict]] = None
    eval0: Optional[int] = None
    eval1: Optional[int] = None

    for key, label, rules in VARIANTS:
        res = engine.replay(p, cfg, account_mode="simulated", rules=rules)
        recs = res["records"]
        if eval0 is None:
            # 评估起点：首个关键指标完整的交易日（跳过 120 日预热）
            eval0 = next((i for i, r in enumerate(recs)
                          if r.get("data_ok") and _f(r.get("nav")) is not None), 0)
            eval1 = len(recs) - 1
            if start:
                eval0 = max(eval0, next((i for i, r in enumerate(recs)
                                         if r["trade_date"] >= str(start)), eval0))
            if end:
                eval1 = min(eval1, max((i for i, r in enumerate(recs)
                                        if r["trade_date"] <= str(end)), default=eval0))
            full_recs = recs
        sl = recs[eval0:eval1 + 1]
        eps = extract_episodes(sl)
        metrics = nav_metrics(sl)
        results[key] = {
            "label": label,
            "rules": rules,
            "metrics": metrics,
            "episodes": eps,
            "holding": holding_stats(eps, sl),
            "entry": entry_stats(sl, eps, cfg, lookback=lookback),
            "exit": exit_stats(sl, res["trades"], eps),
            "signals": _signal_counts(sl),
            "nav": [{"trade_date": r["trade_date"], "nav": r.get("nav"),
                     "position": r.get("position")} for r in sl],
        }

    base = results["full"]
    bench = {
        "etf_100": {**_benchmark(full_recs[eval0:eval1 + 1], 1.0), "label": "159531 满仓静态"},
        "etf_80": {**_benchmark(full_recs[eval0:eval1 + 1], 0.8), "label": "159531 80% 静态"},
        "index": {**_benchmark(full_recs[eval0:eval1 + 1], 1.0, key="index_pct"),
                  "label": "中证2000 静态"},
    }

    verdict = _verdict(base, results, bench)
    return {
        "sample": {
            "panel_start": str(p.iloc[0]["trade_date"]),
            "panel_end": str(p.iloc[-1]["trade_date"]),
            "eval_start": base["metrics"]["start"],
            "eval_end": base["metrics"]["end"],
            "eval_days": base["metrics"]["days"],
            "eval_years": base["metrics"]["years"],
        },
        "variants": results,
        "benchmarks": bench,
        "verdict": verdict,
    }


def _signal_counts(recs: list[dict]) -> dict:
    out: dict[str, int] = {}
    for r in recs:
        out[r["signal"]] = out.get(r["signal"], 0) + 1
    return out


def _verdict(base: dict, results: dict, bench: dict) -> dict:
    b = base["metrics"]
    nr = results["no_risk"]["metrics"]
    nt = results["no_trend"]["metrics"]
    eo = results["entry_only"]["metrics"]
    etf80 = bench["etf_80"]

    def delta(a, c):
        return None if (a is None or c is None) else float(a - c)

    return {
        "calmar_full": b["calmar"],
        "calmar_no_risk": nr["calmar"],
        "calmar_no_trend": nt["calmar"],
        "calmar_entry_only": eo["calmar"],
        "calmar_etf80": etf80["calmar"],
        "calmar_delta_risk": delta(b["calmar"], nr["calmar"]),
        "calmar_delta_trend": delta(b["calmar"], nt["calmar"]),
        "return_delta_risk": delta(b["cagr"], nr["cagr"]),
        "dd_delta_risk": delta(b["max_drawdown"], nr["max_drawdown"]),
        "return_delta_etf80": delta(b["cagr"], etf80["cagr"]),
        "dd_delta_etf80": delta(b["max_drawdown"], etf80["max_drawdown"]),
        "risk_exits": base["exit"]["risk_count"],
        "trend_exits": base["exit"]["trend_count"],
        "entries": base["entry"]["count"],
        "median_lag_days": base["entry"]["median_lag_days"],
        "median_rebound": base["entry"]["median_rebound"],
        "chase_ratio": base["entry"]["chase_ratio"],
        "median_holding_days": base["holding"]["median_days"],
        "short_ratio": base["holding"]["short_ratio"],
        "invested_ratio": base["holding"]["invested_ratio"],
        "exposure": b["exposure"],
        "avoid_ratio": base["exit"]["avoid_ratio"],
        "early_ratio": base["exit"]["early_ratio"],
        "exit_median_fwd_20": base["exit"]["median_fwd_20"],
        "entry_median_fwd_20": base["entry"]["median_fwd_20"],
    }


# --------------------------------------------------------------------------- #
# 报告
# --------------------------------------------------------------------------- #
def _pct(v, digits: int = 2, sign: bool = False) -> str:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "—"
    fmt = f"{{:+.{digits}f}}%" if sign else f"{{:.{digits}f}}%"
    return fmt.format(float(v) * 100)


def _num(v, digits: int = 2) -> str:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "—"
    return f"{float(v):.{digits}f}"


def _int(v) -> str:
    return "—" if v is None else str(int(v))


def conclusion_lines(bt: dict, cfg: dict) -> list[str]:
    """把统计结果转成带数字的中文判断，不做无根据的结论。"""
    v = bt["verdict"]
    base = bt["variants"]["full"]
    h = base["holding"]
    e = base["entry"]
    out: list[str] = []

    # ---- 入场滞后
    lag, reb, chase = v["median_lag_days"], v["median_rebound"], v["chase_ratio"]
    if lag is None:
        out.append("**入场滞后：**样本内没有完整的建仓事件，无法评估。")
    elif lag >= 15 or (reb is not None and reb >= 0.08):
        out.append(
            f"**入场滞后：明显。**中位滞后 {_int(lag)} 个交易日才从指数低点建仓，"
            f"建仓时指数已自低点反弹 {_pct(reb)}（{_pct(chase, 0)} 的入场反弹超过 5%），"
            f"说明宽度确认付出较多价格代价。")
    elif lag >= 8 or (reb is not None and reb >= 0.04):
        out.append(
            f"**入场滞后：存在但不极端。**中位滞后 {_int(lag)} 个交易日，"
            f"建仓时指数已自低点反弹 {_pct(reb)}。")
    else:
        out.append(
            f"**入场滞后：不严重。**中位滞后 {_int(lag)} 个交易日，"
            f"建仓时指数自低点反弹 {_pct(reb)}。")
    if e.get("binding_counts"):
        top = max(e["binding_counts"], key=e["binding_counts"].get)
        detail = ", ".join(f"{k}={n}" for k, n in e["binding_counts"].items())
        out.append(
            f"　主要滞后来源是 `{top}`：它是三项宽度条件中最后才满足的一项"
            f"（各条件作为「最近满足项」的入场计数：{detail}）。")

    # ---- 持仓时间
    if h["episodes"] == 0:
        out.append("**持仓时间：**样本内没有建仓，无法评估。")
    else:
        out.append(
            f"**持仓时间：**共 {h['episodes']} 个持仓周期（已了结 {h['closed']} 个），"
            f"中位持有 {_int(h['median_days'])} 个交易日、平均 {_num(h['avg_days'], 1)} 个交易日，"
            f"短于 10 个交易日的占 {_pct(h['short_ratio'], 0)}；"
            f"仓位暴露（按 80% 上限计）{_pct(h['exposure'], 1)}，"
            f"有持仓的交易日占比 {_pct(h['invested_ratio'], 1)}。")
        if (h["short_ratio"] or 0) >= 0.30:
            out.append("　短周期（<10 个交易日）占比偏高，说明入场后趋势未延续就被退出规则打断，"
                       "存在明显洗出。")
        elif (h["median_days"] or 0) < 15:
            out.append("　中位持仓不足 15 个交易日，持仓时间偏短。")
        elif (h["invested_ratio"] or 0) < 0.4:
            out.append("　单次持仓不短，但空仓时间占比高，收益高度依赖少数区间。")
        else:
            out.append("　持仓时长与资金利用率处于合理区间。")

    # ---- 风险退出与 Calmar
    d_cal = v["calmar_delta_risk"]
    d_dd = v["dd_delta_risk"]
    d_cagr = v["return_delta_risk"]
    if v["risk_exits"] == 0:
        out.append("**风险退出：**样本内没有触发风险清仓，无法判断其对 Calmar 的作用。")
    elif d_cal is None:
        out.append("**风险退出：**对照变体缺少有效回撤/年化数据，无法比较 Calmar。")
    elif d_cal > 0:
        out.append(
            f"**风险退出：在本样本内改善了 Calmar。**完整规则 Calmar "
            f"{_num(v['calmar_full'])}，关闭风险清仓后 {_num(v['calmar_no_risk'])}"
            f"（Δ {_num(d_cal)}）；最大回撤 {_pct(base['metrics']['max_drawdown'])} vs "
            f"{_pct(bt['variants']['no_risk']['metrics']['max_drawdown'])}"
            f"（Δ {_pct(d_dd, sign=True)}），年化收益 {_pct(base['metrics']['cagr'])} vs "
            f"{_pct(bt['variants']['no_risk']['metrics']['cagr'])}"
            f"（Δ {_pct(d_cagr, sign=True)}）。")
    else:
        out.append(
            f"**风险退出：在本样本内没有改善 Calmar。**完整规则 Calmar "
            f"{_num(v['calmar_full'])}，关闭风险清仓后 {_num(v['calmar_no_risk'])}"
            f"（Δ {_num(d_cal)}）；最大回撤 {_pct(base['metrics']['max_drawdown'])} vs "
            f"{_pct(bt['variants']['no_risk']['metrics']['max_drawdown'])}。"
            f"说明风险清仓节省的回撤不足以补偿被截断的上涨。")
    if v["risk_exits"]:
        out.append(
            f"　{int(v['risk_exits'])} 次风险清仓中，清仓后 20 日指数继续下跌 ≥5% 的仅 "
            f"{_pct(v['avoid_ratio'], 0)}，上涨 ≥5% 的 {_pct(v['early_ratio'], 0)}；"
            f"清仓后 20 日指数收益中位 {_pct(v['exit_median_fwd_20'], sign=True)}。")
    if v["risk_exits"] < 5:
        out.append(
            f"　注意：样本内仅 {v['risk_exits']} 次风险清仓，"
            f"Calmar 差异的统计意义有限，不能据此下最终结论。")

    # ---- 与静态基准
    b80 = bt["benchmarks"]["etf_80"]
    if bt["variants"]["full"]["metrics"]["calmar"] is None or b80["calmar"] is None:
        pass
    else:
        better = bt["variants"]["full"]["metrics"]["calmar"] > b80["calmar"]
        out.append(
            f"**与静态基准对比：**完整规则 Calmar {_num(v['calmar_full'])}，"
            f"159531 80% 静态 {_num(b80['calmar'])}，"
            f"{'择时在样本内优于静态持有' if better else '择时在样本内未跑赢静态持有'}；"
            f"年化收益差 {_pct(v['return_delta_etf80'], sign=True)}、"
            f"最大回撤差 {_pct(v['dd_delta_etf80'], sign=True)}。")
    return out


def render_markdown(bt: dict, cfg: dict) -> str:
    s, v = bt["sample"], bt["verdict"]
    lines: list[str] = []
    lines.append("# 策略验证报告：入场滞后 / 持仓时间 / 风险退出与 Calmar")
    lines.append("")
    lines.append("- 数据面板区间：{} ~ {}".format(s["panel_start"], s["panel_end"]))
    lines.append("- 评估区间：{} ~ {}（{} 个交易日，约 {:.2f} 年）".format(
        s["eval_start"], s["eval_end"], s["eval_days"], s["eval_years"] or 0))
    lines.append("- 口径：159531 日收益、80% 仓位模拟净值；t 日收盘信号，t+1 执行；"
                 "年化按 252 个交易日。")
    lines.append("- 说明：本报告只做历史回放统计与规则开关对照，不构成任何收益承诺。")
    lines.append("")

    lines.append("## 一、样本概览")
    lines.append("")
    lines.append("| 项目 | 数值 |")
    lines.append("| --- | --- |")
    lines.append(f"| 建仓次数 | {v['entries']} |")
    lines.append(f"| 趋势清仓次数 | {v['trend_exits']} |")
    lines.append(f"| 风险清仓次数 | {v['risk_exits']} |")
    lines.append(f"| 完整规则 Calmar | {_num(v['calmar_full'])} |")
    lines.append(f"| 完整规则最大回撤 | {_pct(bt['variants']['full']['metrics']['max_drawdown'])} |")
    lines.append(f"| 完整规则年化收益 | {_pct(bt['variants']['full']['metrics']['cagr'])} |")
    lines.append("")

    # ---- 入场
    e = bt["variants"]["full"]["entry"]
    lines.append("## 二、入场是否滞后")
    lines.append("")
    lines.append("滞后定义：建仓执行日距「之前 120 个交易日内指数收盘最低点」的交易日数；"
                 "低点以来反弹为建仓时指数相对该低点的涨幅。")
    lines.append("")
    lines.append("| 指标 | 数值 |")
    lines.append("| --- | --- |")
    lines.append(f"| 建仓次数 | {e['count']} |")
    lines.append(f"| 中位滞后（交易日） | {_int(e['median_lag_days'])} |")
    lines.append(f"| 平均滞后（交易日） | {_num(e['avg_lag_days'], 1)} |")
    lines.append(f"| 建仓时自低点反弹（中位） | {_pct(e['median_rebound'])} |")
    lines.append(f"| 反弹 ≥5% 的入场占比 | {_pct(e['chase_ratio'], 0)} |")
    lines.append(f"| 距 B20 低点中位天数 | {_int(e['median_b20_lag_days'])} |")
    lines.append(f"| 建仓前 20 日指数涨幅（中位） | {_pct(e['median_prior_20'], sign=True)} |")
    lines.append(f"| 建仓后 20 日指数收益（中位） | {_pct(e['median_fwd_20'], sign=True)} |")
    lines.append(f"| 建仓后 20 日最大不利（中位） | {_pct(e['median_adverse_20'], sign=True)} |")
    lines.append("")
    if e["entries"]:
        lines.append("| 执行日 | 信号日 | 滞后(日) | 低点以来反弹 | 主要滞后条件 | 后20日 | 20日最大不利 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for r in e["entries"]:
            lines.append("| {} | {} | {} | {} | {} | {} | {} |".format(
                r["entry_date"], r["signal_date"] or "—", _int(r["lag_days"]),
                _pct(r["rebound_pct"], sign=True), r["binding_condition"],
                _pct(r["fwd_20"], sign=True), _pct(r["max_adverse_20"], sign=True)))
        lines.append("")
    lines.append(f"注：滞后上限为 {e['lookback']} 个交易日的回看窗口，取到上限时真实低点可能更早，"
                 f"滞后被低估；评估区间内截断的持仓周期 {e['truncated_count']} 个，未计入滞后统计。")
    lines.append("")

    # ---- 持仓
    h = bt["variants"]["full"]["holding"]
    lines.append("## 三、持仓时间是否充分")
    lines.append("")
    lines.append("| 指标 | 数值 |")
    lines.append("| --- | --- |")
    lines.append(f"| 持仓周期数 | {h['episodes']}（已了结 {h['closed']}） |")
    lines.append(f"| 中位持有（交易日） | {_int(h['median_days'])} |")
    lines.append(f"| 平均持有（交易日） | {_num(h['avg_days'], 1)} |")
    lines.append(f"| 最长 / 最短持有 | {_int(h['max_days'])} / {_int(h['min_days'])} |")
    lines.append(f"| 短于 10 个交易日的占比 | {_pct(h['short_ratio'], 0)} |")
    lines.append(f"| 有持仓交易日占比 | {_pct(h['invested_ratio'], 1)} |")
    lines.append(f"| 平均仓位暴露 | {_pct(h['exposure'], 1)} |")
    lines.append(f"| 已了结周期胜率 | {_pct(h['win_ratio'], 0)} |")
    lines.append(f"| 周期净值收益（平均） | {_pct(h['avg_episode_ret'])} |")
    lines.append(f"| 同期指数收益（平均） | {_pct(h['avg_episode_index_ret'], sign=True)} |")
    lines.append("")
    lines.append("持有期分布：" + "、".join(f"{k} 日 {n} 次" for k, n in h["buckets"].items()))
    lines.append("")
    eps = bt["variants"]["full"]["episodes"]
    if eps:
        lines.append("| 建仓 | 清仓 | 持有(日) | 净值收益 | 同期指数 | 周期回撤 | 退出信号 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for x in eps:
            lines.append("| {} | {} | {} | {} | {} | {} | {} |".format(
                x["entry_date"], x["exit_date"] or "持有中", _int(x["days"]),
                _pct(x.get("nav_ret"), sign=True), _pct(x.get("index_ret"), sign=True),
                _pct(x.get("max_drawdown")), x.get("exit_signal") or "—"))
        lines.append("")

    # ---- Calmar
    lines.append("## 四、风险退出能否改善 Calmar")
    lines.append("")
    lines.append("| 组合 | 总收益 | 年化收益 | 最大回撤 | Calmar | 年化波动 | 仓位暴露 | 交易次数 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for key, _label, _rules in VARIANTS:
        m = bt["variants"][key]["metrics"]
        lines.append("| {} | {} | {} | {} | {} | {} | {} | {} |".format(
            bt["variants"][key]["label"], _pct(m["total_return"], sign=True),
            _pct(m["cagr"], sign=True), _pct(m["max_drawdown"]), _num(m["calmar"]),
            _pct(m["volatility"], 1), _pct(m["exposure"], 1),
            len(bt["variants"][key]["episodes"]) * 2))
    for k, bm in bt["benchmarks"].items():
        lines.append("| {} | {} | {} | {} | {} | {} | {} | 0 |".format(
            bm["label"], _pct(bm["total_return"], sign=True), _pct(bm["cagr"], sign=True),
            _pct(bm["max_drawdown"]), _num(bm["calmar"]), _pct(bm["volatility"], 1),
            _pct(bm["exposure"], 1)))
    lines.append("")
    lines.append("注：交易次数按「建仓 + 清仓」估算；静态基准无交易。"
                 "「仅入场、无退出」只用于观察纯粹的趋势暴露，不可交易。")
    lines.append("")

    ex = bt["variants"]["full"]["exit"]
    if ex["events"]:
        lines.append("### 4.1 退出事件后指数走势")
        lines.append("")
        lines.append("| 清仓日 | 类型 | 后5日 | 后20日 | 后60日 | 20日内最低 | 再入场日 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for r in ex["events"]:
            label = r["reason"]
            if r["signal"] == "SELL_RISK" and r.get("risk_names"):
                label += "：" + "、".join(r["risk_names"])
            lines.append("| {} | {} | {} | {} | {} | {} | {} |".format(
                r["exec_date"], label, _pct(r["fwd_5"], sign=True),
                _pct(r["fwd_20"], sign=True), _pct(r["fwd_60"], sign=True),
                _pct(r["min_20"], sign=True), r.get("reentry_date") or "—"))
        lines.append("")
        if ex.get("risk_reason_counts"):
            lines.append("- 风险清仓触发项：" + "；".join(
                f"{k} ×{n}" for k, n in sorted(ex["risk_reason_counts"].items(),
                                               key=lambda x: -x[1])))
        lines.append(f"- 清仓后 20 日指数继续下跌 ≥5% 的比例：{_pct(ex['avoid_ratio'], 0)}"
                     f"（退出「避开下跌」）")
        lines.append(f"- 清仓后 20 日指数上涨 ≥5% 的比例：{_pct(ex['early_ratio'], 0)}"
                     f"（退出「过早」）")
        lines.append(f"- 清仓后 20 日指数收益中位：{_pct(ex['median_fwd_20'], sign=True)}")
        lines.append("")

    # ---- 结论
    lines.append("## 五、结论")
    lines.append("")
    for line in conclusion_lines(bt, cfg):
        lines.append(f"- {line}")
    lines.append("")

    lines.append("## 六、样本与口径限制")
    lines.append("")
    lines.append("- 回放严格使用 t 日及以前的数据计算信号、t+1 执行，不含未来数据；"
                 "股票池按历史上市/退市/ST/停牌状态过滤。")
    lines.append("- 评估起点受 120 日宽度预热与 159531 上市日（2023-09-18）限制；"
                 "中证2000 指数自 2023-08 起有行情。")
    lines.append("- 净值为 80% 仓位模拟口径，未计交易成本、冲击成本、ETF 折溢价与分红再投资差异。")
    lines.append("- 信号在 t 日收盘生成、t+1 执行，但净值用 t+1 全天 ETF 收益近似开盘成交，"
                 "存在日内与隔夜偏差；结论仅用于规则层面的相对比较。")
    lines.append("- 年化指标（CAGR、Calmar、波动）由短样本外推，稳定性有限；"
                 "风险清仓次数很少时，Calmar 差异不足以证明规则有效。")
    lines.append("- 20% 为账户最大回撤控制目标，不是保证。")
    lines.append("")
    return "\n".join(lines)


def save(bt: dict, cfg: dict) -> dict:
    import json
    from settings import resolve_path

    report_dir = resolve_path(cfg, cfg.get("project", {}).get("report_dir", "reports/breadth"))
    report_dir.mkdir(parents=True, exist_ok=True)
    s = bt["sample"]
    tag = f"{s['eval_start']}_{s['eval_end']}"
    md_path = report_dir / f"backtest_{tag}.md"
    json_path = report_dir / f"backtest_{tag}.json"
    md_path.write_text(render_markdown(bt, cfg), encoding="utf-8")

    payload = {k: v for k, v in bt.items()}
    for key in payload["variants"]:
        payload["variants"][key].pop("nav", None)
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2, default=str),
        encoding="utf-8")
    return {"markdown": str(md_path), "json": str(json_path)}


# --------------------------------------------------------------------------- #
# 改进实验报告
# --------------------------------------------------------------------------- #
def _sgn_int(v) -> str:
    return "—" if v is None else f"{int(v):+d}"


def _experiment_conclusions(rows: list[dict], bench: dict) -> list[str]:
    """基于实验差值生成中文判断；只描述样本内结果，不做参数推荐。"""
    base = rows[0]
    out: list[str] = []

    out.append(
        f"**基线：**中位入场滞后 {_int(base['entry']['median_lag_days'])} 个交易日、"
        f"建仓时自低点反弹 {_pct(base['entry']['median_rebound'])}，"
        f"Calmar {_num(base['metrics']['calmar'], 3)}、最大回撤 "
        f"{_pct(base['metrics']['max_drawdown'])}、交易 {base['trades']} 次。")

    # ---- 入场组
    entries = [r for r in rows if r["group"] == "entry"]
    if entries:
        parts = []
        for r in entries:
            parts.append(
                f"{r['label']}：滞后 {_int(r['entry']['median_lag_days'])} 日"
                f"（Δ{_sgn_int(r['delta']['median_lag_days'])}）、反弹 "
                f"{_pct(r['entry']['median_rebound'])}、Calmar {_num(r['metrics']['calmar'], 3)}"
                f"（Δ{_num(r['delta']['calmar'], 3)}）、交易 {r['trades']} 次"
                f"（Δ{_sgn_int(r['delta']['trades'])}）")
        out.append("**入场改进（样本内）：**" + "；".join(parts) + "。")
        faster = [r for r in entries
                  if (r["delta"]["median_lag_days"] or 0) < 0]
        both = [r for r in faster
                if (r["delta"]["calmar"] or 0) > 0]
        if both:
            out.append("　同时缩短滞后并提高 Calmar 的变体：" +
                       "、".join(r["label"] for r in both) +
                       "；可以进入下一轮参数敏感性测试。")
        elif faster:
            out.append("　有变体缩短了滞后，但 Calmar 未同步提高："
                       "提前入场买到的是下跌中继而非趋势起点，单改门槛不够。")
        else:
            out.append("　没有变体缩短滞后，说明约束不在被修改的那一项上。")

    # ---- 风险组
    risks = [r for r in rows if r["group"] == "risk"]
    if risks:
        parts = []
        for r in risks:
            parts.append(
                f"{r['label']}：Calmar {_num(r['metrics']['calmar'], 3)}"
                f"（Δ{_num(r['delta']['calmar'], 3)}）、回撤 "
                f"{_pct(r['metrics']['max_drawdown'])}、风险清仓 {r['exit']['risk_count']} 次、"
                f"中位持有 {_int(r['holding']['median_days'])} 日"
                f"（Δ{_sgn_int(r['delta']['median_holding_days'])}）")
        out.append("**风险退出改进（样本内）：**" + "；".join(parts) + "。")
        good = [r for r in risks if (r["delta"]["calmar"] or 0) > 0]
        if good:
            dd_better = [r for r in good if (r["delta"]["max_drawdown"] or 0) <= -0.005]
            ret_only = [r for r in good if r not in dd_better]
            msg = "　Calmar 高于基线的风险变体：" + "、".join(r["label"] for r in good) + "。"
            pieces = []
            if dd_better:
                pieces.append("、".join(r["label"] for r in dd_better) +
                              " 的最大回撤下降超过 0.5 个百分点，属于真正的风险改善")
            if ret_only:
                pieces.append("、".join(r["label"] for r in ret_only) +
                              " 的回撤基本不变，收益提升来自减少无效清仓")
            if pieces:
                msg += "其中" + "；".join(pieces) + "。"
            out.append(msg)
        else:
            out.append("　所有风险变体的 Calmar 都未超过基线，"
                       "说明问题不在“清仓太早/太晚”这一层，而在触发条件本身。")

    # ---- 组合
    combos = [r for r in rows if r["group"] == "combo"]
    if combos:
        for combo in combos:
            out.append(
                f"**{combo['label']}：**年化 "
                f"{_pct(combo['metrics']['cagr'], sign=True)}、最大回撤 "
                f"{_pct(combo['metrics']['max_drawdown'])}、Calmar "
                f"{_num(combo['metrics']['calmar'], 3)}"
                f"（相对基线 Δ{_num(combo['delta']['calmar'], 3)}）、"
                f"中位滞后 {_int(combo['entry']['median_lag_days'])} 日、"
                f"中位持有 {_int(combo['holding']['median_days'])} 日。")
            if (combo["delta"]["calmar"] or 0) > 0 and (
                    combo["metrics"]["calmar"] or 0) >= (bench.get("calmar") or 0):
                out.append("　样本内同时超过基线与静态持有，值得做参数敏感性检验。")
            elif (combo["delta"]["calmar"] or 0) > 0:
                out.append("　优于基线但仍未跑赢 159531 80% 静态：择时收益不足以覆盖空仓成本。")
            else:
                out.append("　未优于基线：单项改进叠加后互相抵消，需要重新审视规则结构。")
        best = max(combos, key=lambda r: r["metrics"]["calmar"] if r["metrics"]["calmar"] is not None else -9)
        out.append(f"　样本内 Calmar 最高的组合为「{best['label']}」，"
                   f"Calmar {_num(best['metrics']['calmar'], 3)}；"
                   f"该组合属于事后拼接，必须用独立样本或滚动窗口再验证。")
    return out


def render_compare(bt: dict, cfg: dict) -> str:
    s = bt["sample"]
    bench = bt.get("benchmark", {})
    rows = bt["experiments"]
    lines: list[str] = []
    lines.append("# 改进实验报告：入场 / 风险退出 / 组合")
    lines.append("")
    lines.append(f"- 数据面板：{s['panel_start']} ~ {s['panel_end']}")
    lines.append(f"- 评估区间：{s['eval_start']} ~ {s['eval_end']}"
                 f"（{s['eval_days']} 个交易日，约 {s['eval_years'] or 0:.2f} 年）")
    lines.append("- 方法：每个变体只改一个规则维度，其余条件、执行时点、净值口径与基线完全一致；"
                 "t 日收盘信号、t+1 执行。")
    lines.append("- 组合为事先声明的规则假设，不是从样本中挑选的最优参数。")
    lines.append("")

    lines.append("## 一、对照总表")
    lines.append("")
    lines.append("| 变体 | 分组 | 年化 | 最大回撤 | Calmar | ΔCalmar | 中位滞后 | Δ滞后 | "
                 "中位持有 | Δ持有 | 交易 | Δ交易 | 有仓位占比 | 风险清仓 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for r in rows:
        m, d, e, h, x = r["metrics"], r["delta"], r["entry"], r["holding"], r["exit"]
        lines.append("| {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
            r["label"], r["group"], _pct(m["cagr"], sign=True), _pct(m["max_drawdown"]),
            _num(m["calmar"], 3), _num(d["calmar"], 3), _int(e["median_lag_days"]),
            _sgn_int(d["median_lag_days"]), _int(h["median_days"]),
            _sgn_int(d["median_holding_days"]), r["trades"], _sgn_int(d["trades"]),
            _pct(h["invested_ratio"], 1), x["risk_count"]))
    if bench:
        lines.append("| {}（基准） | benchmark | {} | {} | {} | — | — | — | — | — | 0 | — | {} | — |".format(
            bench.get("label"), _pct(bench.get("cagr"), sign=True),
            _pct(bench.get("max_drawdown")), _num(bench.get("calmar"), 3),
            _pct(bench.get("exposure"), 1)))
    lines.append("")
    lines.append("注：Δ 为相对基线的差值（Calmar/收益/回撤为绝对差，滞后/持有为交易日差）。")
    lines.append("")

    # ---- 入场
    lines.append("## 二、入场改进")
    lines.append("")
    lines.append("| 变体 | 建仓次数 | 中位滞后 | 反弹中位 | 反弹≥5%占比 | 后20日指数(中位) | Calmar | 年化 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for r in [x for x in rows if x["group"] in ("entry", "baseline")]:
        e = r["entry"]
        lines.append("| {} | {} | {} | {} | {} | {} | {} | {} |".format(
            r["label"], e["count"], _int(e["median_lag_days"]),
            _pct(e["median_rebound"]), _pct(e["chase_ratio"], 0),
            _pct(e["median_fwd_20"], sign=True), _num(r["metrics"]["calmar"], 3),
            _pct(r["metrics"]["cagr"], sign=True)))
    lines.append("")
    lines.append("滞后口径：建仓日距之前 120 个交易日内指数收盘最低点的交易日数；"
                 "取到 120 日上限时真实低点可能更早，滞后被低估。")
    by_key = {r["key"]: r for r in rows}
    if "entry_b20_55" in by_key:
        same = [k for k in ("entry_b20_55_ma20", "entry_b20_55_ma60")
                if k in by_key
                and by_key[k]["trades"] == by_key["entry_b20_55"]["trades"]
                and by_key[k]["metrics"]["cagr"] == by_key["entry_b20_55"]["metrics"]["cagr"]]
        if same:
            lines.append(f"注：{'、'.join(by_key[k]['label'] for k in same)} 与"
                         f"「{by_key['entry_b20_55']['label']}」结果完全一致，"
                         "说明在这些入场日指数已站上对应均线，价格确认不构成额外约束。")
    lines.append("")

    # ---- 风险
    lines.append("## 三、风险退出改进")
    lines.append("")
    lines.append("| 变体 | Calmar | ΔCalmar | 最大回撤 | 年化 | 风险清仓次数 | 有仓位占比 | "
                 "清仓后20日继续跌≥5% | 清仓后20日涨≥5% |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for r in [x for x in rows if x["group"] in ("risk", "baseline")]:
        m, d, h, x = r["metrics"], r["delta"], r["holding"], r["exit"]
        lines.append("| {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
            r["label"], _num(m["calmar"], 3), _num(d["calmar"], 3),
            _pct(m["max_drawdown"]), _pct(m["cagr"], sign=True),
            x["risk_count"], _pct(h["invested_ratio"], 1),
            _pct(x["avoid_ratio"], 0), _pct(x["early_ratio"], 0)))
    lines.append("")

    # ---- 组合
    lines.append("## 四、组合与基准")
    lines.append("")
    lines.append("| 组合 | 年化 | 最大回撤 | Calmar | 中位滞后 | 中位持有 | 交易 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for r in [x for x in rows if x["group"] in ("combo", "baseline")]:
        m = r["metrics"]
        lines.append("| {} | {} | {} | {} | {} | {} | {} |".format(
            r["label"], _pct(m["cagr"], sign=True), _pct(m["max_drawdown"]),
            _num(m["calmar"], 3), _int(r["entry"]["median_lag_days"]),
            _int(r["holding"]["median_days"]), r["trades"]))
    if bench:
        lines.append("| {} | {} | {} | {} | — | — | 0 |".format(
            bench.get("label"), _pct(bench.get("cagr"), sign=True),
            _pct(bench.get("max_drawdown")), _num(bench.get("calmar"), 3)))
    lines.append("")

    lines.append("## 五、结论")
    lines.append("")
    for c in bt.get("conclusions", []):
        lines.append(f"- {c}")
    lines.append("")
    lines.append("## 六、限制")
    lines.append("")
    lines.append("- 单一样本、单一标的（中证2000 / 159531）；未做跨指数、跨市场验证。")
    lines.append("- 未计交易成本、滑点、ETF 折溢价；开盘成交用当日收益近似。")
    lines.append("- 变体较多，存在数据窥探（data snooping）风险；"
                 "本报告只说明“在这个样本里发生了什么”，不构成参数推荐。")
    lines.append("- 所有阈值仍是待验证假设；20% 为回撤控制目标，不是保证。")
    lines.append("")
    return "\n".join(lines)


def save_compare(bt: dict, cfg: dict) -> dict:
    import json
    from settings import resolve_path

    report_dir = resolve_path(cfg, cfg.get("project", {}).get("report_dir", "reports/breadth"))
    report_dir.mkdir(parents=True, exist_ok=True)
    s = bt["sample"]
    tag = f"{s['eval_start']}_{s['eval_end']}"
    md_path = report_dir / f"compare_{tag}.md"
    json_path = report_dir / f"compare_{tag}.json"
    md_path.write_text(render_compare(bt, cfg), encoding="utf-8")
    json_path.write_text(
        json.dumps(bt, ensure_ascii=False, allow_nan=False, indent=2, default=str),
        encoding="utf-8")
    return {"markdown": str(md_path), "json": str(json_path)}
