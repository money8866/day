"""每日盘后决策报告：Markdown + 结构化 JSON。

所有数值来自真实数据与确定性回放；数据缺失/未评估项在报告中明确标注。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import numpy as np

from settings import resolve_path

SIGNAL_CN = {
    "BUY": "BUY（空仓 → 重仓80%）",
    "SELL_RISK": "SELL_RISK（风险清仓 → 空仓）",
    "SELL_TREND": "SELL_TREND（趋势破坏清仓 → 空仓）",
    "HOLD_LONG": "HOLD_LONG（继续重仓80%）",
    "HOLD_CASH": "HOLD_CASH（继续空仓）",
    "COOLDOWN": "COOLDOWN（风险冷静期，禁止买入）",
    "DATA_ERROR": "DATA_ERROR（数据异常，停止生成指令）",
}


def _pct(v, digits: int = 2, sign: bool = False) -> str:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "—"
    fmt = f"{{:+.{digits}f}}%" if sign else f"{{:.{digits}f}}%"
    return fmt.format(float(v) * 100)


def _pp(v, digits: int = 2) -> str:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "—"
    return f"{float(v) * 100:+.{digits}f} 个百分点"


def _num(v, digits: int = 3) -> str:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "—"
    return f"{float(v):.{digits}f}"


def _threshold_text(item: dict) -> str:
    t = item.get("threshold")
    if t is None:
        return "—"
    key = item.get("key", "")
    comp = item.get("comparator", "")
    if key in ("b20", "b60", "b120", "b20_extreme", "b60_deteriorate"):
        return f"{comp} {_pct(t)}"
    if key == "delta_b20":
        return f"{comp} {float(t) * 100:.1f} 个百分点"
    if key == "index_return5":
        return f"{comp} {_pct(t)}"
    if key == "cycle_drawdown":
        return f"{comp} {_pct(t)}"
    if key == "index_consec":
        return f"{comp} {int(t)} 个交易日"
    return f"{comp} {t}"


def _value_text(item: dict) -> str:
    v = item.get("value")
    key = item.get("key", "")
    if v is None:
        return "—"
    if key in ("b20", "b60", "b120", "b20_extreme", "b60_deteriorate",
               "index_return5", "cycle_drawdown"):
        return _pct(v)
    if key == "delta_b20":
        return _pp(v)
    return _num(v)


def explain(record: dict, prev: Optional[dict], cfg: dict) -> str:
    """生成明确的中文决策解释。"""
    sig = record["signal"]
    b20, b60, d20 = record.get("b20"), record.get("b60"), record.get("delta_b20")
    heavy = float(cfg.get("position", {}).get("heavy", 0.80))
    ma60 = record.get("index_ma60")
    close = record.get("index_close")
    consec = int(record.get("index_consec_below_ma60") or 0)
    pos = record.get("position", 0.0)
    target = record.get("target", 0.0)

    b20_prev = prev.get("b20") if prev else None
    breadth_move = ""
    if b20_prev is not None and b20 is not None:
        breadth_move = f"B20 由 {_pct(b20_prev)} 变为 {_pct(b20)}"

    if sig == "BUY":
        return (f"当前空仓。{breadth_move}，B20={_pct(b20)}、B60={_pct(b60)}、"
                f"DeltaB20={_pp(d20)}，三项入场条件全部满足；中证2000 未出现连续 "
                f"{int(cfg.get('index_trend', {}).get('exit_confirm_days', 2))} 个交易日"
                f"收盘低于 MA60，且风险指标未触发，因此下一交易日开盘将仓位由 0% "
                f"提高至 {_pct(heavy, 0)}。")
    if sig == "SELL_RISK":
        names = "、".join(record.get("risk_names", [])) or "风险指标"
        return (f"当前重仓 {_pct(pos, 0)}。独立风险控制拥有最高优先级：{names} 已触发，"
                f"因此下一交易日开盘清仓至 0%，并从实际清仓完成日起进入至少 "
                f"{int(cfg.get('cooldown', {}).get('risk_clear_days', 5))} 个完整交易日的冷静期。")
    if sig == "SELL_TREND":
        return (f"当前重仓 {_pct(pos, 0)}。中证2000 已连续 {consec} 个交易日收盘低于 MA60"
                f"（收盘 {_num(close)} < MA60 {_num(ma60)}），趋势退出条件成立，"
                f"因此下一交易日开盘清仓至 0%。正常趋势清仓没有固定冷静期，"
                f"重新满足入场条件即可再次建仓。")
    if sig == "HOLD_LONG":
        return (f"当前重仓 {_pct(pos, 0)}。{breadth_move}，虽然宽度可能已不满足初始入场条件"
                f"（B20={_pct(b20)}、B60={_pct(b60)}、DeltaB20={_pp(d20)}），但中证2000 未连续 "
                f"{int(cfg.get('index_trend', {}).get('exit_confirm_days', 2))} 个交易日跌破 MA60"
                f"（当前连续跌破 {consec} 日），且所有风险指标均未触发，"
                f"因此下一交易日继续保持 {_pct(target, 0)} 仓位。")
    if sig == "COOLDOWN":
        return (f"当前空仓。风险清仓后的冷静期尚未结束，剩余 "
                f"{int(record.get('cooldown_remaining') or 0)} 个交易日；"
                f"冷静期内禁止产生买入指令，下一交易日继续空仓。")
    if sig == "HOLD_CASH":
        parts: list[str] = []
        if record.get("market_risk"):
            parts.append("独立风险指标未解除（" +
                         ("、".join(record.get("risk_names", [])) or "风险触发") + "）")
        if record.get("trend_exit"):
            parts.append(f"中证2000 已连续 {consec} 个交易日收盘低于 MA60")
        for c in record.get("entry_checks", []):
            if not c.get("ok") and c.get("key") in ("b20", "b60", "delta_b20"):
                parts.append(f"{c['name']} 当前为 {_value_text(c)}")
        if not parts:
            parts.append("入场条件未全部满足")
        return (f"当前空仓。{breadth_move}；" + "；".join(parts) +
                "。因此下一交易日继续空仓，等待宽度、趋势与风险条件同时满足。")
    if sig == "DATA_ERROR":
        missing = "、".join(record.get("missing_fields", [])) or "关键数据异常"
        return (f"关键数据缺失或日期不一致（{missing}），按规则停止生成新的交易指令，"
                f"当前仓位保持不变，请检查数据后重新运行。")
    return record.get("detail", "")


def build_conditions(record: dict) -> dict:
    trend_items = [
        {"key": "index_vs_ma60", "name": "收盘价 < MA60",
         "value": record.get("index_close"), "threshold": record.get("index_ma60"),
         "comparator": "<", "ok": bool(record.get("index_below_ma60"))},
        {"key": "index_consec", "name": "连续收盘低于 MA60 天数",
         "value": record.get("index_consec_below_ma60"),
         "threshold": 2, "comparator": ">=",
         "ok": bool(record.get("trend_exit"))},
    ]
    return {
        "entry": record.get("entry_checks", []),
        "trend": trend_items,
        "risk": record.get("risk_checks", []),
    }


def build_context(*, cfg: dict, record: dict, prev: Optional[dict], quality: dict,
                  meta: dict, account_info: dict) -> dict:
    conditions = build_conditions(record)
    reason = explain(record, prev, cfg)
    pending = record.get("pending")
    decision = {
        "signal": record["signal"],
        "signal_cn": SIGNAL_CN.get(record["signal"], record["signal"]),
        "position_prev": record.get("position_prev"),
        "position": record.get("position"),
        "target": record.get("target"),
        "target_next": record.get("target"),
        "reason": reason,
        "detail": record.get("detail"),
        "risk_triggered": record.get("risk_triggered"),
        "risk_names": record.get("risk_names", []),
        "risk_unavailable": record.get("risk_unavailable", []),
        "cooldown_remaining": record.get("cooldown_remaining"),
        "cooldown_end_date": record.get("cooldown_end_date"),
        "cycle_drawdown": record.get("cycle_drawdown"),
        "cycle_start": record.get("cycle_start"),
        "hist_max_drawdown": record.get("hist_max_drawdown"),
        "nav": record.get("nav"),
        "nav_source": record.get("nav_source"),
        "pending": pending,
        "executed": record.get("executed"),
        "trend_exit": record.get("trend_exit"),
    }
    market = {
        "trade_date": record["trade_date"],
        "index_close": record.get("index_close"),
        "index_pct": record.get("index_pct"),
        "index_ret5": record.get("index_ret5"),
        "index_ret20": record.get("index_ret20"),
        "eligible_count": record.get("eligible_count"),
        "daily_count": record.get("daily_count"),
        "b20": record.get("b20"),
        "b60": record.get("b60"),
        "b120": record.get("b120"),
        "delta_b20": record.get("delta_b20"),
        "ma20": record.get("index_ma20"),
        "ma60": record.get("index_ma60"),
        "ma120": record.get("index_ma120"),
        "below_ma60": record.get("index_below_ma60"),
        "consec_below_ma60": record.get("index_consec_below_ma60"),
        "etf_close": record.get("etf_close"),
    }
    return {
        "meta": meta,
        "market": market,
        "conditions": conditions,
        "decision": decision,
        "account": account_info,
        "quality": quality,
    }


def render_markdown(ctx: dict) -> str:
    m, d, a = ctx["market"], ctx["decision"], ctx["account"]
    meta = ctx["meta"]
    q = ctx.get("quality", {})
    lines: list[str] = []
    lines.append("# 市场宽度—趋势二元择时策略 每日决策报告")
    lines.append("")
    lines.append(f"- 交易日期：{m['trade_date']}")
    lines.append(f"- 数据日期：{meta.get('data_date')}")
    lines.append(f"- 下一交易日：{meta.get('next_trade_date') or '—'}")
    lines.append(f"- 生成时间：{meta.get('generated_at')}")
    lines.append(f"- 运行状态：{meta.get('status')}　可执行：{'是' if meta.get('executable') else '否'}")
    lines.append(f"- 账户模式：{a.get('label')}")
    lines.append("")

    lines.append("## 一、市场概况")
    lines.append("")
    lines.append("| 指标 | 数值 |")
    lines.append("| --- | --- |")
    lines.append(f"| 中证2000 收盘 | {_num(m['index_close'])} |")
    lines.append(f"| 当日涨跌幅 | {_pct(m['index_pct'], sign=True)} |")
    lines.append(f"| 近5日累计涨跌 | {_pct(m['index_ret5'], sign=True)} |")
    lines.append(f"| 近20日累计涨跌 | {_pct(m['index_ret20'], sign=True)} |")
    lines.append(f"| 有效股票池数量 | {m['eligible_count']}（当日行情 {m['daily_count']} 只） |")
    lines.append(f"| B20 | {_pct(m['b20'])} |")
    lines.append(f"| B60 | {_pct(m['b60'])} |")
    lines.append(f"| B120（仅观察） | {_pct(m['b120'])} |")
    lines.append(f"| DeltaB20（5日变化） | {_pp(m['delta_b20'])} |")
    lines.append(f"| MA20 | {_num(m['ma20'])} |")
    lines.append(f"| MA60 | {_num(m['ma60'])} |")
    lines.append(f"| MA120 | {_num(m['ma120'])} |")
    if m.get("ma60") is None:
        rel = "MA60 不可用（历史数据不足）"
    else:
        rel = ("收盘低于" if m.get("below_ma60") else "收盘不低于") + \
              f" MA60，已连续 {m['consec_below_ma60']} 个交易日跌破"
    lines.append(f"| 相对 MA60 | {rel} |")
    lines.append("")

    lines.append("## 二、条件检查")
    lines.append("")
    lines.append("### 2.1 入场条件（空仓时生效）")
    lines.append("")
    lines.append("| 条件 | 当前值 | 阈值 | 是否满足 | 数据日期 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for c in ctx["conditions"]["entry"]:
        lines.append(f"| {c['name']} | {_value_text(c)} | {_threshold_text(c)} | "
                     f"{'是' if c.get('ok') else '否'} | {m['trade_date']} |")
    lines.append("")
    lines.append("### 2.2 趋势退出条件")
    lines.append("")
    lines.append("| 条件 | 当前值 | 阈值 | 是否触发 | 数据日期 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for c in ctx["conditions"]["trend"]:
        if c["key"] == "index_vs_ma60":
            val = f"{_num(c.get('value'))} vs MA60 {_num(c.get('threshold'))}"
            thr = "<"
        elif c["key"] == "index_consec":
            val = c.get("value")
            thr = f">= {int(c.get('threshold') or 0)} 个交易日"
        else:
            val = c.get("value")
            thr = _threshold_text(c)
        lines.append(f"| {c['name']} | {val} | {thr} | "
                     f"{'是' if c.get('ok') else '否'} | {m['trade_date']} |")
    lines.append("")
    lines.append("### 2.3 独立风险控制条件")
    lines.append("")
    lines.append("| 风险项 | 当前值 | 阈值 | 是否触发 | 是否已评估 | 数据日期 |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for c in ctx["conditions"]["risk"]:
        lines.append(f"| {c['name']} | {_value_text(c)} | {_threshold_text(c)} | "
                     f"{'是' if c.get('triggered') else '否'} | "
                     f"{'是' if c.get('available') else '否（未评估）'} | {c.get('data_date') or '—'} |")
    lines.append("")

    lines.append("## 三、最终仓位决策")
    lines.append("")
    lines.append("| 项目 | 内容 |")
    lines.append("| --- | --- |")
    lines.append(f"| 昨日收盘仓位 | {_pct(d['position_prev'], 0)} |")
    lines.append(f"| 当前实际仓位（今日开盘执行后） | {_pct(d['position'], 0)}（{a.get('position_label')}） |")
    lines.append(f"| 下一交易日目标仓位 | {_pct(d['target'])} |")
    lines.append(f"| 最终信号 | {d['signal_cn']} |")
    lines.append(f"| 风险状态 | {a.get('risk_state')} |")
    lines.append(f"| 冷静期剩余 | {int(d['cooldown_remaining'] or 0)} 个交易日 |")
    lines.append(f"| 当前持仓周期回撤 | {_pct(d['cycle_drawdown'])}（{a.get('drawdown_label')}） |")
    lines.append(f"| 账户历史最大回撤 | {_pct(d['hist_max_drawdown'])} |")
    lines.append(f"| 待执行订单 | {_pending_text(d.get('pending'))} |")
    lines.append("")
    lines.append("**决策解释：**")
    lines.append("")
    lines.append(d["reason"])
    lines.append("")

    lines.append("## 四、数据质量与风险提示")
    lines.append("")
    for note in ctx.get("disclaimers", []):
        lines.append(f"- {note}")
    if q.get("warnings"):
        lines.append("- 数据提示：" + "；".join(q["warnings"][:6]))
    if q.get("errors"):
        lines.append("- 数据错误：" + "；".join(q["errors"][:6]))
    lines.append("")
    return "\n".join(lines)


def _pending_text(pending: Optional[dict]) -> str:
    if not pending:
        return "无"
    return (f"{pending.get('signal')} → 目标 {_pct(pending.get('target'))}，"
            f"计划 {pending.get('exec_date')} 执行（信号日 {pending.get('signal_date')}）")


def save_report(ctx: dict, cfg: dict) -> dict:
    """写出 Markdown 与 JSON，返回路径。"""
    report_dir = resolve_path(cfg, cfg.get("project", {}).get("report_dir", "reports/breadth"))
    report_dir.mkdir(parents=True, exist_ok=True)
    d = ctx["market"]["trade_date"]
    md_path = report_dir / f"breadth_{d}.md"
    json_path = report_dir / f"breadth_{d}.json"
    md_path.write_text(render_markdown(ctx), encoding="utf-8")
    payload = json.loads(json.dumps(ctx, ensure_ascii=False, allow_nan=False, default=str))
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"markdown": str(md_path), "json": str(json_path)}
