"""命令行入口：市场宽度—趋势二元择时策略 V1.0。

用法
    python breadth_main.py --mode daily
    python breadth_main.py --mode daily --date 20261120
    python breadth_main.py --mode daily --date 20261120 --no-fetch
    python breadth_main.py --mode report --date 20261120
    python breadth_main.py --mode state
    python breadth_main.py --mode signals
    python breadth_main.py --mode fetch --full
    python breadth_main.py --mode schedule
    python breadth_main.py --mode backtest     # 预留接口（后续接入回测框架）
"""
from __future__ import annotations

import argparse
import copy
import sys
import time
from pathlib import Path
from typing import Optional

from data_provider import DataError, DataNotReady, DataPermissionError, _fmt_date
from settings import (VERSION, get_logger, load_config, now_cn, resolve_path,
                      setup_logging)

from breadth import account as account_mod
from breadth import backtest as backtest_mod
from breadth import engine, report as report_mod, universe
from breadth.data import BreadthData
from breadth.store import BreadthStore

LOG = get_logger()
ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG = ROOT / "config_breadth.yaml"

EXIT_OK = 0
EXIT_DATA_NOT_READY = 2
EXIT_ERROR = 3


# --------------------------------------------------------------------------- #
# 初始化
# --------------------------------------------------------------------------- #
def _store(cfg: dict) -> BreadthStore:
    path = resolve_path(cfg, cfg.get("project", {}).get("db_path", "data/breadth.db"))
    return BreadthStore(path)


def _provider(cfg: dict, store: BreadthStore) -> BreadthData:
    return BreadthData(cfg, store)


def _resolve_target(provider: BreadthData, date: Optional[str]) -> tuple[Optional[str], str]:
    today = now_cn().strftime("%Y%m%d")
    d = _fmt_date(date) if date else today
    if d > today:
        return None, f"{d} 晚于当前日期 {today}，不能使用未来数据"
    if not provider.is_trade_date(d):
        return None, f"{d} 不是 A 股交易日"
    return d, ""


# --------------------------------------------------------------------------- #
# 账户净值与账户信息
# --------------------------------------------------------------------------- #
def _account_inputs(cfg: dict, target: str) -> dict:
    """返回账户模式、真实净值序列与报告展示信息。"""
    mode = str(cfg.get("account", {}).get("mode", "simulated")).lower()
    info: dict = {
        "config_mode": mode,
        "mode": mode,
        "nav": None,
        "nav_info": {},
        "position": None,
        "position_info": {},
        "warnings": [],
    }
    if mode == "real":
        nav, nav_info = account_mod.load_real_nav(cfg)
        info["nav"], info["nav_info"] = nav, nav_info
        pos, pos_info = account_mod.load_real_position(cfg)
        info["position"], info["position_info"] = pos, pos_info
        info["warnings"].extend(nav_info.get("warnings", []))
        info["warnings"].extend(pos_info.get("warnings", []))
        if nav is None:
            info["mode"] = "none"
            info["warnings"].append("真实账户净值不可用，账户回撤按「未评估」处理")
    return info


def _account_text(cfg: dict, acc: dict, record: dict) -> dict:
    mode = acc["mode"]
    position_weight = None
    position_label = "模拟成交仓位，未接入真实持仓"
    if mode == "real" and acc.get("position") is not None:
        w = account_mod.position_weight(acc["position"], record.get("etf_close"),
                                        record["trade_date"])
        if w:
            position_weight = w["weight"]
            position_label = f"真实持仓快照 {w['trade_date']}"
            position_date = w["trade_date"]
        else:
            position_date = None
    else:
        position_date = None

    if mode == "real":
        label = "真实账户净值（单位净值，已剔除出入金）"
        drawdown_label = "真实账户"
    elif mode == "none":
        label = "未提供账户净值（账户回撤未评估）"
        drawdown_label = "未评估"
    else:
        label = "模拟账户净值（按 159531 收盘收益估算，非真实账户）"
        drawdown_label = "模拟账户"

    risk_names = record.get("risk_names") or []
    unavailable = record.get("risk_unavailable") or []
    if risk_names:
        risk_state = "风险触发：" + "、".join(risk_names)
    elif unavailable:
        risk_state = "市场风险未触发；" + "、".join(unavailable) + " 未评估"
    else:
        risk_state = "全部风险指标未触发"

    return {
        "mode": mode,
        "label": label,
        "drawdown_label": drawdown_label,
        "position_label": position_label,
        "position_date": position_date,
        "real_weight": position_weight,
        "risk_state": risk_state,
        "warnings": acc.get("warnings", []),
    }


# --------------------------------------------------------------------------- #
# 决策
# --------------------------------------------------------------------------- #
def _build_ctx(cfg: dict, store: BreadthStore, provider: BreadthData,
               panel, quality: dict, result: dict, target: str,
               next_td: Optional[str], acc: dict, status: str,
               executable: bool, generated_at: str) -> dict:
    records = result["records"]
    record = records[-1]
    prev = records[-2] if len(records) > 1 else None

    etf_close = record.get("etf_close")
    acc_text = _account_text(cfg, acc, record)
    if acc_text.get("real_weight") is not None:
        acc_text["position_label"] = (
            f"模型/模拟成交仓位；真实持仓权重 {acc_text['real_weight']:.1%}"
            f"（快照 {acc_text.get('position_date') or '—'}）"
        )

    meta = {
        "version": VERSION,
        "trade_date": target,
        "data_date": record["trade_date"],
        "next_trade_date": next_td,
        "generated_at": generated_at,
        "status": status,
        "executable": bool(executable),
        "account_mode": acc["mode"],
    }
    ctx = report_mod.build_context(
        cfg=cfg, record=record, prev=prev, quality=quality,
        meta=meta, account_info=acc_text,
    )

    disclaimers = [
        "数据来源：TuShare Pro 全A股日线 + 复权因子 + 名称变更 + 停牌 + 中证2000 指数与 159531 行情。",
        "宽度使用历史时点股票池（按上市日、退市日、ST 历史区间、停牌状态过滤），不使用未来成分或未来行情。",
        "t 日收盘后生成信号，t+1 交易日开盘执行；报告中的仓位为模型/模拟成交结果，不假设按信号日收盘价成交。",
        "程序不连接券商，不会自动下单；所有交易需人工确认。",
        "20% 为账户最大回撤控制目标，不构成任何保证；极端行情下实际回撤可能突破该目标。",
        "账户历史最大回撤按回放起点至当日计算；重新入场不会重置历史峰值与历史最大回撤。",
    ]
    if acc["mode"] == "simulated":
        disclaimers.append("账户回撤为模拟净值口径，不代表真实账户表现。")
    elif acc["mode"] == "none":
        disclaimers.append("未提供账户净值：周期回撤风险项标记为「未评估」，不能据此判定账户风控通过。")
    if acc.get("warnings"):
        disclaimers.append("账户数据提示：" + "；".join(acc["warnings"][:4]))
    if quality.get("warnings"):
        disclaimers.append("数据提示：" + "；".join(quality["warnings"][:5]))
    if not executable:
        disclaimers.append("本次运行不可执行：不产生新的可执行仓位指令。")

    ctx["disclaimers"] = disclaimers
    ctx["quality"] = quality
    ctx["_record"] = record
    return ctx


def _save_outputs(cfg: dict, store: BreadthStore, ctx: dict, result: dict,
                  target: str, save: bool) -> dict:
    payload = {k: v for k, v in ctx.items() if not k.startswith("_")}
    paths = report_mod.save_report(payload, cfg)
    if save:
        # 历史信号（紧凑），随后写入目标日的完整报告
        for rec in result["records"]:
            compact = {
                "trade_date": rec["trade_date"],
                "signal": rec["signal"],
                "position": rec["position"],
                "target": rec["target"],
                "b20": rec["b20"], "b60": rec["b60"], "delta_b20": rec["delta_b20"],
                "cooldown_remaining": rec["cooldown_remaining"],
                "compact": True,
            }
            store.upsert_signal(rec["trade_date"], ctx["meta"]["generated_at"],
                                rec["signal"], rec["position"], rec["target"],
                                bool(ctx["meta"]["executable"]), compact)
        store.upsert_signal(target, ctx["meta"]["generated_at"],
                            ctx["decision"]["signal"], ctx["decision"]["position"],
                            ctx["decision"]["target"], ctx["meta"]["executable"], payload)

        # 状态：只在时间不倒退时保存，避免历史重算覆盖最新状态
        old = store.load_state()
        if old is None or str(old.get("as_of", "")) <= str(ctx["meta"]["data_date"]):
            store.save_state(ctx["meta"]["data_date"], result["state"])

        store.upsert_events(result["events"])
        if result["nav_series"]:
            import pandas as pd
            nav_df = pd.DataFrame(result["nav_series"]).dropna(subset=["nav"])
            if not nav_df.empty:
                store.upsert_nav(nav_df, "simulated" if ctx["meta"]["account_mode"] != "real"
                                 else "real")
    return paths


def run_daily(cfg: dict, date: Optional[str] = None, allow_fetch: bool = True,
              save: bool = True, full: bool = False) -> tuple[int, Optional[dict]]:
    logger = setup_logging(cfg)
    store = _store(cfg)
    provider = _provider(cfg, store)
    run_at = now_cn().strftime("%Y-%m-%d %H:%M:%S")

    try:
        provider.ensure_calendar()
    except Exception as exc:  # noqa: BLE001
        logger.error("交易日历更新失败：%s", exc)
        store.save_run(run_at, "daily", _fmt_date(date), None, "ERROR", VERSION,
                       f"日历失败：{exc}")
        return EXIT_ERROR, None

    target, msg = _resolve_target(provider, date)
    if target is None:
        logger.info("跳过：%s", msg)
        store.save_run(run_at, "daily", _fmt_date(date), None,
                       "SKIPPED_NON_TRADING", VERSION, msg)
        print(f"[SKIPPED] {msg}，未生成新信号")
        return EXIT_OK, None

    next_td = provider.next_trade_date(target)
    cfg["_target_date"] = target
    logger.info("目标交易日 %s，下一交易日 %s", target, next_td)

    # ---- 数据同步（含重试） ----
    readiness = None
    if allow_fetch:
        max_retry = int(cfg.get("data", {}).get("max_retry", 3))
        wait = float(cfg.get("data", {}).get("retry_backoff_sec", 15))
        factor = float(cfg.get("data", {}).get("retry_backoff_factor", 2))
        for attempt in range(1, max_retry + 1):
            try:
                provider.sync_basic()
                today = now_cn().strftime("%Y%m%d")
                if full or not store.fetched_dates("namechange", today, today):
                    provider.sync_namechange()
                    store.mark_fetched("namechange", [today])
                provider.sync_market(end_date=target, full=full)
                if cfg.get("universe", {}).get("mode") == "index_members":
                    start = provider.window_trade_days(target)[0]
                    provider.sync_index_weight(start, target)
                readiness = provider.check_ready(target)
            except DataPermissionError:
                raise
            except DataError as exc:
                logger.warning("第 %d/%d 次数据同步未完成：%s", attempt, max_retry, exc)
                readiness = None
            if readiness is not None and readiness.ready:
                break
            if attempt < max_retry:
                logger.info("等待 %.0f 秒后重试数据同步", wait)
                time.sleep(wait)
                wait *= factor
    if readiness is None:
        readiness = provider.check_ready(target)

    if not readiness.ready:
        logger.error("DATA_NOT_READY：%s", readiness.message)
        ctx = _data_error_ctx(cfg, store, provider, target, next_td,
                              readiness.message, run_at)
        if ctx is not None:
            paths = report_mod.save_report(ctx, cfg)
            store.upsert_signal(target, ctx["meta"]["generated_at"], "DATA_ERROR",
                                ctx["decision"]["position"], ctx["decision"]["target"],
                                False, {k: v for k, v in ctx.items() if not k.startswith("_")})
            logger.info("已生成 DATA_ERROR 报告：%s", paths)
        store.save_run(run_at, "daily", target, store.latest_daily_date(),
                       "DATA_NOT_READY", VERSION, readiness.message)
        print(f"[DATA_NOT_READY] {readiness.message}")
        return EXIT_DATA_NOT_READY, ctx

    # ---- 计算面板与状态机 ----
    try:
        panel, quality = universe.load_panel(store, cfg, target, target)
        reason = None
        if panel.empty:
            reason = "宽度面板为空"
        elif not quality.get("ok"):
            reason = "；".join(quality.get("errors", [])) or "数据质量校验失败"
        elif str(panel.iloc[-1]["trade_date"]) != target:
            reason = (f"目标交易日 {target} 无宽度结果"
                      f"（最新 {panel.iloc[-1]['trade_date']}），停止生成指令")
        if reason:
            logger.error("DATA_ERROR：%s", reason)
            ctx = _data_error_ctx(cfg, store, provider, target, next_td, reason, run_at)
            if ctx is not None:
                paths = report_mod.save_report(ctx, cfg)
                store.upsert_signal(target, ctx["meta"]["generated_at"], "DATA_ERROR",
                                    ctx["decision"]["position"],
                                    ctx["decision"]["target"], False,
                                    {k: v for k, v in ctx.items() if not k.startswith("_")})
                logger.info("已生成 DATA_ERROR 报告：%s", paths)
            store.save_run(run_at, "daily", target, store.latest_daily_date(),
                           "DATA_NOT_READY", VERSION, reason)
            print(f"[DATA_NOT_READY] {reason}")
            return EXIT_DATA_NOT_READY, ctx
        acc = _account_inputs(cfg, target)
        result = engine.replay(
            panel, cfg, nav_real=acc.get("nav"), account_mode=acc["mode"],
            drawdown_source=("真实账户净值" if acc["mode"] == "real"
                             else "模拟账户净值（按 159531 收盘收益估算）"),
        )
        ctx = _build_ctx(cfg, store, provider, panel, quality, result, target,
                         next_td, acc, status="OK", executable=True,
                         generated_at=now_cn().strftime("%Y-%m-%d %H:%M:%S"))
    except DataPermissionError:
        raise
    except DataError as exc:
        logger.error("数据不足或质量不合格：%s", exc)
        store.save_run(run_at, "daily", target, store.latest_daily_date(),
                       "ERROR", VERSION, str(exc))
        print(f"[ERROR] {exc}")
        return EXIT_ERROR, None
    except Exception as exc:  # noqa: BLE001
        logger.exception("每日决策失败")
        store.save_run(run_at, "daily", target, store.latest_daily_date(),
                       "ERROR", VERSION, str(exc))
        print(f"[ERROR] {exc}")
        return EXIT_ERROR, None

    # ---- 落库与报告 ----
    try:
        paths = _save_outputs(cfg, store, ctx, result, target, save)
        store.save_run(run_at, "daily", target, ctx["meta"]["data_date"], "OK", VERSION,
                       f"信号 {ctx['decision']['signal']}，目标 {ctx['decision']['target']:.0%}")
    except Exception as exc:  # noqa: BLE001
        logger.exception("报告或落库失败")
        store.save_run(run_at, "daily", target, ctx["meta"]["data_date"], "ERROR",
                       VERSION, str(exc))
        print(f"[ERROR] 报告或落库失败：{exc}")
        return EXIT_ERROR, ctx

    ctx["_paths"] = paths
    _print_summary(ctx)
    logger.info("报告已生成：%s", paths)
    return EXIT_OK, ctx


def _data_error_ctx(cfg: dict, store: BreadthStore, provider: BreadthData,
                    target: str, next_td: Optional[str], message: str,
                    run_at: str) -> Optional[dict]:
    """数据未就绪时生成告警报告：不产生新的可执行指令。"""
    latest = store.latest_daily_date()
    if not latest:
        return None
    try:
        panel, quality = universe.load_panel(store, cfg, latest, None)
    except Exception:  # noqa: BLE001
        return None
    if panel.empty:
        return None
    quality = dict(quality or {})
    quality.setdefault("errors", [])
    quality["errors"] = list(quality["errors"]) + [message]
    quality["ok"] = False
    try:
        acc = _account_inputs(cfg, latest)
        result = engine.replay(panel, cfg, nav_real=acc.get("nav"),
                               account_mode=acc["mode"])
    except Exception:  # noqa: BLE001
        return None
    ctx = _build_ctx(cfg, store, provider, panel, quality, result, target, next_td,
                     acc, status="DATA_NOT_READY", executable=False, generated_at=run_at)
    rec = result["records"][-1]
    ctx["decision"].update({
        "signal": "DATA_ERROR",
        "signal_cn": report_mod.SIGNAL_CN["DATA_ERROR"],
        "target": rec["position"],
        "target_next": rec["position"],
        "reason": f"目标交易日 {target} 数据未就绪：{message}。按规则停止生成新的交易指令，"
                  f"以上展示的是 {rec['trade_date']} 的最近有效状态，仅供参考。",
    })
    ctx["meta"]["status"] = "DATA_NOT_READY"
    ctx["meta"]["executable"] = False
    return ctx


def _print_summary(ctx: dict) -> None:
    m, d = ctx["market"], ctx["decision"]
    print("=" * 72)
    print(f"市场宽度—趋势二元择时策略  交易日 {m['trade_date']}  数据 {ctx['meta']['data_date']}")
    print("-" * 72)
    print(f"中证2000 {m['index_close']:.2f}  涨跌 {m['index_pct']:+.2%}  "
          f"B20 {m['b20']:.2%}  B60 {m['b60']:.2%}  DeltaB20 {m['delta_b20']:+.2%}")
    print(f"信号 {d['signal']} | 当前仓位 {d['position']:.0%} → "
          f"下一交易日目标 {d['target']:.0%} | 下一交易日 {ctx['meta']['next_trade_date']}")
    print(f"风险状态：{ctx['account']['risk_state']}")
    print("=" * 72)


# --------------------------------------------------------------------------- #
# 其他模式
# --------------------------------------------------------------------------- #
def run_report(cfg: dict, date: str) -> int:
    store = _store(cfg)
    d = _fmt_date(date)
    sig = store.load_signal(d)
    if sig is None:
        print(f"[ERROR] 数据库中没有 {d} 的信号记录，请先运行 --mode daily --date {d}")
        return EXIT_ERROR
    payload = sig["payload"]
    if not payload.get("market"):
        print(f"[ERROR] {d} 只保存了紧凑信号（历史回放），请重新运行 "
              f"--mode daily --date {d} 生成完整报告")
        return EXIT_ERROR
    paths = report_mod.save_report(payload, cfg)
    print(f"已重新生成报告：{paths}")
    return EXIT_OK


def run_state(cfg: dict) -> int:
    store = _store(cfg)
    state = store.load_state()
    if not state:
        print("尚无持久化状态，请先运行 --mode daily")
        return EXIT_OK
    print("当前持久化状态：")
    for k, v in state.items():
        print(f"  {k}: {v}")
    return EXIT_OK


def run_signals(cfg: dict, limit: int = 30) -> int:
    store = _store(cfg)
    df = store.list_signals(limit=limit)
    if df.empty:
        print("尚无历史信号")
        return EXIT_OK
    print(df.to_string(index=False))
    return EXIT_OK


def run_fetch(cfg: dict, date: Optional[str], full: bool) -> int:
    store = _store(cfg)
    provider = _provider(cfg, store)
    provider.ensure_calendar()
    target = _fmt_date(date) or now_cn().strftime("%Y%m%d")
    target = provider.last_trade_date_on_or_before(target) or target
    provider.sync_basic()
    provider.sync_namechange()
    stats = provider.sync_market(end_date=target, full=full)
    ready = provider.check_ready(target)
    print(f"数据同步完成：{stats}")
    print(f"就绪检查：{'是' if ready.ready else '否'} - {ready.message}")
    return EXIT_OK if ready.ready else EXIT_DATA_NOT_READY


def _prepare_panel(cfg: dict, end: Optional[str], allow_fetch: bool):
    """回测/对照共用：准备本地数据并计算宽度面板。"""
    store = _store(cfg)
    provider = _provider(cfg, store)
    provider.ensure_calendar()
    today = now_cn().strftime("%Y%m%d")
    end_d = _fmt_date(end) if end else today
    end_d = provider.last_trade_date_on_or_before(end_d) or end_d
    if allow_fetch:
        try:
            provider.sync_basic()
            provider.sync_market(end_date=end_d)
        except DataPermissionError:
            raise
        except Exception as exc:  # noqa: BLE001
            LOG.warning("回测前数据同步未完成，改用本地缓存：%s", exc)
    panel, quality = universe.load_panel(store, cfg, end_d)
    return store, provider, panel, end_d


def run_backtest(cfg: dict, start: Optional[str], end: Optional[str],
                 allow_fetch: bool = True) -> int:
    """历史回放验证：入场滞后、持仓时间、风险退出与 Calmar。

    只使用本地/已同步数据，严格 t 日信号、t+1 执行；不写入每日状态与信号表。
    """
    logger = setup_logging(cfg)
    try:
        _, _, panel, end_d = _prepare_panel(cfg, end, allow_fetch)
    except Exception as exc:  # noqa: BLE001
        logger.error("回测数据准备失败：%s", exc)
        print(f"[ERROR] 回测数据准备失败：{exc}")
        return EXIT_ERROR
    if panel.empty:
        print("[ERROR] 宽度面板为空，无法回测")
        return EXIT_DATA_NOT_READY

    lookback = int(cfg.get("backtest", {}).get("lag_lookback", 120))
    bt = backtest_mod.run_variants(panel, cfg, start=start, end=end_d,
                                   lookback=lookback)
    if not bt["variants"]["full"]["metrics"]["days"]:
        print("[ERROR] 评估区间内没有可用交易日，请检查 --start/--end 或历史数据")
        return EXIT_DATA_NOT_READY

    paths = backtest_mod.save(bt, cfg)
    s = bt["sample"]
    v = bt["verdict"]

    def _pct(x):
        return "—" if x is None else f"{x * 100:.2f}%"

    def _num(x):
        return "—" if x is None else f"{x:.3f}"

    print("=" * 78)
    print(f"历史回放验证  评估区间 {s['eval_start']} ~ {s['eval_end']}  "
          f"（{s['eval_days']} 个交易日，约 {s['eval_years']:.2f} 年）")
    print("-" * 78)
    print(f"入场 {v['entries']} 次 | 趋势清仓 {v['trend_exits']} 次 | "
          f"风险清仓 {v['risk_exits']} 次")
    print(f"中位入场滞后 {v['median_lag_days']} 个交易日 | "
          f"建仓时自低点反弹中位 {_pct(v['median_rebound'])}")
    print(f"中位持有 {v['median_holding_days']} 个交易日 | "
          f"有持仓交易日占比 {_pct(v['invested_ratio'])}")
    print(f"Calmar：完整 {_num(v['calmar_full'])} | 关闭风险 {_num(v['calmar_no_risk'])}"
          f" | 159531 80% 静态 {_num(v['calmar_etf80'])}")
    print(f"报告：{paths['markdown']}")
    print("=" * 78)
    return EXIT_OK


def run_compare(cfg: dict, start: Optional[str], end: Optional[str],
                allow_fetch: bool = True) -> int:
    """逐项改进对照：入场门槛/价格确认、风险分层与确认、组合。"""
    logger = setup_logging(cfg)
    try:
        _, _, panel, end_d = _prepare_panel(cfg, end, allow_fetch)
    except Exception as exc:  # noqa: BLE001
        logger.error("对照实验数据准备失败：%s", exc)
        print(f"[ERROR] 对照实验数据准备失败：{exc}")
        return EXIT_ERROR
    if panel.empty:
        print("[ERROR] 宽度面板为空，无法做对照实验")
        return EXIT_DATA_NOT_READY

    lookback = int(cfg.get("backtest", {}).get("lag_lookback", 120))
    bt = backtest_mod.run_experiments(panel, cfg, start=start, end=end_d,
                                      lookback=lookback)
    if not bt["experiments"]:
        print("[ERROR] 没有可用实验")
        return EXIT_DATA_NOT_READY
    paths = backtest_mod.save_compare(bt, cfg)

    def _pct(x):
        return "—" if x is None else f"{x * 100:+.2f}%"

    def _num(x):
        return "—" if x is None else f"{x:.3f}"

    s = bt["sample"]
    print("=" * 96)
    print(f"改进对照实验  {s['eval_start']} ~ {s['eval_end']}  "
          f"（{s['eval_days']} 个交易日，约 {s['eval_years']:.2f} 年）")
    print("-" * 96)
    print(f"{'变体':<34}{'年化':>10}{'回撤':>10}{'Calmar':>9}{'ΔCalmar':>9}"
          f"{'中位滞后':>9}{'中位持有':>9}{'交易':>6}")
    for r in bt["experiments"]:
        m, d, e, h = r["metrics"], r["delta"], r["entry"], r["holding"]
        print(f"{r['label']:<34}{_pct(m['cagr']):>10}{_pct(m['max_drawdown']):>10}"
              f"{_num(m['calmar']):>9}{_num(d['calmar']):>9}"
              f"{str(e['median_lag_days']):>9}{str(h['median_days']):>9}"
              f"{r['trades']:>6}")
    b = bt.get("benchmark", {})
    print(f"{b.get('label', '静态基准'):<34}{_pct(b.get('cagr')):>10}"
          f"{_pct(b.get('max_drawdown')):>10}{_num(b.get('calmar')):>9}")
    print(f"报告：{paths['markdown']}")
    print("=" * 96)
    return EXIT_OK


def run_schedule(cfg: dict) -> int:
    from breadth.scheduler import start
    start(cfg)
    return EXIT_OK


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="市场宽度—趋势二元择时策略 V1.0")
    parser.add_argument("--mode", required=True,
                        choices=["daily", "report", "state", "signals",
                                 "fetch", "backtest", "compare", "schedule"])
    parser.add_argument("--date", help="YYYYMMDD，指定历史日期运行/重生成报告")
    parser.add_argument("--start", help="预留：回测开始日期")
    parser.add_argument("--end", help="预留：回测结束日期")
    parser.add_argument("--config", help="配置文件路径（默认 config_breadth.yaml）")
    parser.add_argument("--no-fetch", action="store_true", help="不访问 TuShare，仅用本地缓存")
    parser.add_argument("--full", action="store_true", help="强制全量同步窗口数据")
    parser.add_argument("--history-days", type=int,
                        help="覆盖配置中的历史窗口交易日数（用于扩大回测样本）")
    args = parser.parse_args(argv)

    cfg_path = args.config or str(DEFAULT_CONFIG)
    cfg = load_config(cfg_path)
    if args.history_days:
        cfg.setdefault("data", {})["history_trade_days"] = int(args.history_days)
    setup_logging(cfg)

    try:
        if args.mode == "daily":
            code, _ = run_daily(cfg, date=args.date, allow_fetch=not args.no_fetch,
                                full=args.full)
            return code
        if args.mode == "report":
            if not args.date:
                print("[ERROR] --mode report 需要 --date YYYYMMDD")
                return EXIT_ERROR
            return run_report(cfg, args.date)
        if args.mode == "state":
            return run_state(cfg)
        if args.mode == "signals":
            return run_signals(cfg)
        if args.mode == "fetch":
            return run_fetch(cfg, args.date, args.full)
        if args.mode == "backtest":
            return run_backtest(cfg, args.start, args.end,
                                allow_fetch=not args.no_fetch)
        if args.mode == "compare":
            return run_compare(cfg, args.start, args.end,
                               allow_fetch=not args.no_fetch)
        if args.mode == "schedule":
            return run_schedule(cfg)
        return EXIT_ERROR
    except DataPermissionError as exc:
        print(f"[ERROR] TuShare 权限/Token 问题：{exc}")
        return EXIT_ERROR
    except Exception as exc:  # noqa: BLE001
        LOG.exception("运行失败")
        print(f"[ERROR] {exc}")
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
