"""二元仓位状态机：确定性逐日回放。

规则优先级（严格从高到低）：
    1. 独立风险控制   → SELL_RISK
    2. 趋势退出       → SELL_TREND
    3. 风险冷静期     → COOLDOWN
    4. 市场宽度入场   → BUY
    5. 维持当前仓位   → HOLD_LONG / HOLD_CASH

执行假设：t 日收盘后产生信号，t+1 交易日开盘执行（回放中体现在下一行）。
重复运行同一段数据得到完全相同的状态序列，保证幂等与可复现。
"""
from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd

from . import risk as risk_mod

REQUIRED_FIELDS = ["b20", "b60", "delta_b20", "index_exit_ma", "index_ret5"]

SIGNALS = ("BUY", "SELL_RISK", "SELL_TREND", "HOLD_LONG", "HOLD_CASH",
           "COOLDOWN", "DATA_ERROR")


def _f(v) -> Optional[float]:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(f) else f


def _data_ok(row) -> tuple[bool, list[str]]:
    missing = [c for c in REQUIRED_FIELDS if _f(row.get(c)) is None]
    return (len(missing) == 0), missing


def _entry_checks(row, cfg: dict, trend_exit: bool, market_risk: bool,
                  *, delta: Optional[float] = None,
                  price_confirm: Optional[str] = None) -> list[dict]:
    ecfg = cfg.get("entry", {})
    b20 = _f(row.get("b20"))
    b60 = _f(row.get("b60"))
    delta = _f(row.get("delta_b20")) if delta is None else delta
    b20_min = float(ecfg.get("b20_min", 0.60))
    checks = [
        {"key": "b20", "name": f"B20 >= {b20_min:.0%}", "value": b20,
         "threshold": b20_min, "comparator": ">=",
         "ok": b20 is not None and b20 >= b20_min},
        {"key": "b60", "name": "B60 >= 45%", "value": b60,
         "threshold": float(ecfg.get("b60_min", 0.45)), "comparator": ">=",
         "ok": b60 is not None and b60 >= float(ecfg.get("b60_min", 0.45))},
        {"key": "delta_b20", "name": "DeltaB20 >= 5 个百分点", "value": delta,
         "threshold": float(ecfg.get("delta_b20_min", 0.05)), "comparator": ">=",
         "ok": delta is not None and delta >= float(ecfg.get("delta_b20_min", 0.05))},
        {"key": "trend_exit", "name": "不存在趋势退出信号", "value": None,
         "threshold": None, "comparator": "not",
         "ok": not trend_exit},
        {"key": "market_risk", "name": "不存在市场风险信号", "value": None,
         "threshold": None, "comparator": "not",
         "ok": not market_risk},
    ]
    if price_confirm:
        ma_key = "index_ma20" if str(price_confirm).lower() == "ma20" else "index_ma60"
        ma = _f(row.get(ma_key))
        close = _f(row.get("index_close"))
        checks.append({
            "key": "price_confirm", "name": f"指数收盘 > MA{ma_key[-2:]}",
            "value": close, "threshold": ma, "comparator": ">",
            "ok": bool(close is not None and ma is not None and close > ma),
        })
    return checks


def replay(panel: pd.DataFrame, cfg: dict,
           nav_real: Optional[pd.Series] = None,
           account_mode: str = "simulated",
           drawdown_source: str = "模拟账户净值（按 159531 收盘收益估算）",
           rules: Optional[dict] = None) -> dict:
    """逐日回放二元状态机。

    参数
        panel        按 trade_date 升序的面板（universe.compute_panel 输出）
        nav_real     真实账户单位净值（trade_date -> nav），仅 account_mode=real 使用
        rules        规则开关（仅用于对照实验，默认全开）：
                     {"risk": True, "trend": True}
                     可选实验项：entry_price_confirm="ma20"/"ma60"、
                     delta_window=3、risk_b20_soft=True、risk_confirm_days=2
    返回
        records / events / trades / state / nav_series / summary
    """
    if panel is None or panel.empty:
        raise ValueError("面板为空，无法回放")
    p = panel.sort_values("trade_date").reset_index(drop=True)

    heavy = float(cfg.get("position", {}).get("heavy", 0.80))
    cash = float(cfg.get("position", {}).get("cash", 0.00))
    cooldown_days = int(cfg.get("cooldown", {}).get("risk_clear_days", 5))
    init_nav = float(cfg.get("account", {}).get("simulated_initial_nav", 1.0))
    exit_ma = int(cfg.get("index_trend", {}).get("exit_ma", 60))
    exit_confirm = int(cfg.get("index_trend", {}).get("exit_confirm_days", 2))
    require_account = bool(cfg.get("risk", {}).get("require_account_for_entry", False))
    rules = {"risk": True, "trend": True,
             "entry_price_confirm": cfg.get("entry", {}).get("price_confirm") or None,
             "delta_window": int(cfg.get("entry", {}).get("delta_window") or 0) or None,
             "risk_b20_soft": bool(cfg.get("risk", {}).get("b20_soft", False)),
             "risk_confirm_days": int(cfg.get("risk", {}).get("confirm_days", 1) or 1),
             **(rules or {})}
    risk_on = bool(rules.get("risk", True))
    trend_on = bool(rules.get("trend", True))
    price_confirm = rules.get("entry_price_confirm") or None
    delta_window = rules.get("delta_window")
    b20_soft = bool(rules.get("risk_b20_soft", False))
    risk_confirm = max(1, int(rules.get("risk_confirm_days") or 1))

    mode = str(account_mode or "simulated").lower()
    use_real = mode == "real" and nav_real is not None and len(nav_real) > 0
    real_series = nav_real.sort_index() if use_real else None

    pos = cash
    pending: Optional[dict] = None
    cooldown_end_idx: Optional[int] = None
    cooldown_start_date: Optional[str] = None
    nav = init_nav
    hist_peak = nav
    hist_max_dd = 0.0
    cycle_peak: Optional[float] = None
    cycle_start: Optional[str] = None
    b20_hist: list[Optional[float]] = []
    hard_streak = 0

    records: list[dict] = []
    events: list[dict] = []
    trades: list[dict] = []
    nav_rows: list[dict] = []

    for i, row in p.iterrows():
        date = str(row["trade_date"])
        ok, missing = _data_ok(row)
        b20_now = _f(row.get("b20"))
        b20_hist.append(b20_now)
        delta_val = _f(row.get("delta_b20"))
        if delta_window:
            w = int(delta_window)
            prev_b20 = b20_hist[-1 - w] if len(b20_hist) > w else None
            delta_val = ((b20_now - prev_b20)
                         if (b20_now is not None and prev_b20 is not None) else None)
        etf_ret = _f(row.get("etf_ret"))
        position_prev = pos
        executed = None

        # ---------------- 1. 执行上一交易日收盘后生成的订单 ----------------
        if pending is not None and i >= int(pending.get("exec_idx", i + 1)):
            if ok and etf_ret is not None:
                executed = {
                    "signal": pending["signal"],
                    "from": pos,
                    "to": pending["target"],
                    "signal_date": pending["signal_date"],
                    "exec_date": date,
                    "delayed": bool(i > int(pending["exec_idx"])),
                }
                prev_pos = pos
                pos = float(pending["target"])
                trades.append({**executed, "price_ref": _f(row.get("etf_close")),
                               "note": "按回放规则以次日开盘执行，价格用当日收盘作参考"})
                if pos > cash and prev_pos <= cash:
                    cycle_start = date
                    cycle_peak = nav
                if pos <= cash:
                    closed_dd = None if cycle_peak in (None, 0) else max(0.0, 1.0 - nav / cycle_peak)
                    events.append({
                        "event_id": f"EXIT-{date}-{executed['signal']}",
                        "event_type": executed["signal"],
                        "trigger_date": executed["signal_date"],
                        "end_date": date,
                        "reason": f"{executed['signal']} 触发清仓",
                        "payload": {"from": prev_pos, "to": 0.0,
                                    "cycle_start": cycle_start,
                                    "closed_cycle_drawdown": closed_dd,
                                    "nav": nav},
                    })
                    cycle_start = None
                    cycle_peak = None
                if executed["signal"] == "SELL_RISK":
                    cooldown_end_idx = i + cooldown_days
                    cooldown_start_date = date
                pending = None
            else:
                # 关键数据缺失：不执行、不猜测价格，保留待执行订单
                pass

        # ---------------- 2. 账户净值与峰值 ----------------
        nav_available = True
        if mode == "none":
            nav_available = False
            cycle_dd = None
            hist_max_dd_val = None
        elif mode == "real":
            val = _f(real_series.get(date)) if use_real and date in real_series.index else None
            if val is None:
                nav_available = False
                cycle_dd = None
                hist_max_dd_val = None
            else:
                nav = float(val)
                hist_peak = max(hist_peak, nav)
                hist_max_dd = max(hist_max_dd, 1.0 - nav / hist_peak)
                if pos > cash:
                    cycle_peak = nav if cycle_peak is None else max(cycle_peak, nav)
                    cycle_dd = 1.0 - nav / cycle_peak
                else:
                    cycle_dd = 0.0
                hist_max_dd_val = hist_max_dd
        else:
            if etf_ret is None:
                nav_available = False
                cycle_dd = None
            else:
                nav = nav * (1.0 + pos * float(etf_ret))
                hist_peak = max(hist_peak, nav)
                hist_max_dd = max(hist_max_dd, 1.0 - nav / hist_peak)
                if pos > cash:
                    cycle_peak = nav if cycle_peak is None else max(cycle_peak, nav)
                    cycle_dd = 1.0 - nav / cycle_peak
                else:
                    cycle_dd = 0.0
            hist_max_dd_val = hist_max_dd

        nav_rows.append({"trade_date": date, "nav": nav if nav_available else None,
                         "source": "simulated" if mode != "none" else "none"})

        # ---------------- 3. 风险 / 趋势 / 入场条件 ----------------
        if mode == "none":
            cycle_for_risk = None
            dd_source = "未提供账户净值"
        else:
            cycle_for_risk = cycle_dd
            dd_source = drawdown_source if not use_real else "真实账户净值"
        risk = risk_mod.evaluate(row, cfg, cycle_for_risk, dd_source, date)
        if not nav_available and mode != "none":
            risk.checks = [c for c in risk.checks if c.key != "cycle_drawdown"] + [
                risk_mod.RiskCheck(
                    "cycle_drawdown", "持仓周期账户回撤（>=12%）", None,
                    float(cfg.get("risk", {}).get("cycle_drawdown_max", 0.12)),
                    ">=", False, False, date,
                    "账户净值未评估（目标日净值缺失或未接入）",
                )
            ]
            risk.any_triggered = any(c.triggered for c in risk.checks)
            risk.drawdown_available = False

        consec = int(row.get("index_consec_below_ma60") or 0) if ok else 0
        trend_exit = bool(ok and trend_on and consec >= exit_confirm)
        market_risk = bool(risk.market_triggered and risk_on)

        # 风险分层：soft 项（默认 B20<20%）只禁止入场、不触发清仓；
        # hard 项可要求连续 N 日确认后才清仓。
        hard_keys = {c.key for c in risk.checks if c.triggered}
        if b20_soft:
            hard_keys.discard("b20_extreme")
        soft_names = ([c.name for c in risk.checks
                       if c.triggered and c.key == "b20_extreme"] if b20_soft else [])
        hard_names = [c.name for c in risk.checks if c.triggered and c.key in hard_keys]
        hard_now = bool(hard_keys) and risk_on
        hard_streak = hard_streak + 1 if hard_now else 0
        risk_any = bool(hard_now and hard_streak >= risk_confirm)
        cooldown_remaining = max(0, cooldown_end_idx - i) if cooldown_end_idx is not None else 0

        # ---------------- 4. 决策（严格优先级） ----------------
        if not ok:
            signal = "DATA_ERROR"
            target = pos
            detail = f"关键数据缺失：{', '.join(missing)}"
        elif pos > cash:
            if risk_any:
                signal = "SELL_RISK"
                target = cash
                detail = "风险指标触发：" + "、".join(hard_names)
            elif trend_exit:
                signal = "SELL_TREND"
                target = cash
                detail = f"中证2000 连续 {consec} 个交易日收盘低于 MA{exit_ma}"
            else:
                signal = "HOLD_LONG"
                target = heavy
                detail = "趋势未破坏且风险指标未触发，继续重仓"
        else:
            if cooldown_remaining > 0:
                signal = "COOLDOWN"
                target = cash
                detail = f"风险清仓后的冷静期，剩余 {cooldown_remaining} 个交易日"
            elif market_risk:
                signal = "HOLD_CASH"
                target = cash
                detail = "市场风险指标未解除，禁止入场"
            elif trend_exit:
                signal = "HOLD_CASH"
                target = cash
                detail = "存在趋势退出信号，禁止入场"
            elif not risk.drawdown_available and require_account:
                signal = "HOLD_CASH"
                target = cash
                detail = "账户回撤未评估，按配置禁止入场"
            else:
                checks = _entry_checks(row, cfg, trend_exit, market_risk,
                                       delta=delta_val, price_confirm=price_confirm)
                if all(c["ok"] for c in checks):
                    signal = "BUY"
                    target = heavy
                    detail = "宽度条件同时满足且无风险/趋势退出信号"
                else:
                    failed = [c["name"] for c in checks if not c["ok"]]
                    signal = "HOLD_CASH"
                    target = cash
                    detail = "入场条件未满足：" + "、".join(failed)

        # ---------------- 5. 生成下一交易日待执行订单 ----------------
        if (signal in ("BUY", "SELL_RISK", "SELL_TREND") and ok
                and pending is None and i + 1 < len(p)):
            if abs(float(target) - pos) > 1e-9:
                pending = {
                    "signal": signal,
                    "target": float(target),
                    "signal_date": date,
                    "exec_idx": i + 1,
                    "exec_date": str(p.iloc[i + 1]["trade_date"]),
                }

        # ---------------- 6. 记录 ----------------
        entry_checks = _entry_checks(row, cfg, trend_exit, market_risk,
                                     delta=delta_val, price_confirm=price_confirm)
        rec = {
            "trade_date": date,
            "signal": signal,
            "detail": detail,
            "data_ok": bool(ok),
            "missing_fields": missing,
            "position_prev": float(position_prev),
            "position": float(pos),
            "target": float(target),
            "executed": executed,
            "pending": dict(pending) if pending else None,
            "b20": _f(row.get("b20")),
            "b60": _f(row.get("b60")),
            "b120": _f(row.get("b120")),
            "delta_b20": delta_val,
            "eligible_count": int(row.get("eligible_count") or 0),
            "daily_count": int(row.get("daily_count") or 0),
            "index_close": _f(row.get("index_close")),
            "index_pct": _f(row.get("index_pct")),
            "index_ret5": _f(row.get("index_ret5")),
            "index_ret20": _f(row.get("index_ret20")),
            "index_ma20": _f(row.get("index_ma20")),
            "index_ma60": _f(row.get("index_ma60")),
            "index_ma120": _f(row.get("index_ma120")),
            "index_exit_ma": _f(row.get("index_exit_ma")),
            "index_below_ma60": bool(row.get("index_below_ma60")) if ok else None,
            "index_consec_below_ma60": int(consec),
            "trend_exit": bool(trend_exit),
            "etf_close": _f(row.get("etf_close")),
            "etf_ret": etf_ret,
            "entry_checks": entry_checks,
            "risk_checks": risk.as_list(),
            "risk_triggered": bool(risk_any),
            "market_risk": bool(market_risk),
            "risk_names": hard_names if risk_on else [],
            "risk_soft_names": soft_names if risk_on else [],
            "risk_unavailable": risk.unavailable_names(),
            "cooldown_remaining": int(cooldown_remaining),
            "cooldown_end_date": (str(p.iloc[cooldown_end_idx]["trade_date"])
                                  if cooldown_end_idx is not None and cooldown_end_idx < len(p)
                                  else None),
            "cooldown_start_date": cooldown_start_date,
            "cycle_drawdown": cycle_dd,
            "cycle_start": cycle_start,
            "cycle_peak_nav": cycle_peak,
            "nav": nav if nav_available else None,
            "nav_available": bool(nav_available),
            "nav_source": ("simulated" if not use_real else "real") if mode != "none" else "none",
            "hist_max_drawdown": hist_max_dd_val,
            "hist_peak_nav": hist_peak if mode != "none" else None,
        }
        records.append(rec)

    last = records[-1]
    state = {
        "as_of": last["trade_date"],
        "position": last["position"],
        "signal": last["signal"],
        "target": last["target"],
        "pending": last["pending"],
        "cooldown_end_date": last["cooldown_end_date"],
        "cycle_start": last["cycle_start"],
        "cycle_drawdown": last["cycle_drawdown"],
        "cycle_peak_nav": last["cycle_peak_nav"],
        "nav": last["nav"],
        "hist_peak_nav": last["hist_peak_nav"],
        "hist_max_drawdown": last["hist_max_drawdown"],
        "account_mode": mode,
    }
    return {
        "records": records,
        "events": events,
        "trades": trades,
        "state": state,
        "nav_series": nav_rows,
        "summary": {
            "start": records[0]["trade_date"],
            "end": last["trade_date"],
            "days": len(records),
            "trades": len(trades),
            "account_mode": mode,
        },
    }


def position_series(result: dict) -> pd.DataFrame:
    """信号序列（用于后续回测/核对）。"""
    rows = [{
        "trade_date": r["trade_date"],
        "signal": r["signal"],
        "position": r["position"],
        "target": r["target"],
    } for r in result["records"]]
    return pd.DataFrame(rows)
