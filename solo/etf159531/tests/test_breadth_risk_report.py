"""独立风险控制与报告输出测试。"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from breadth import engine, report as report_mod, risk as risk_mod
from settings import load_config

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def bcfg() -> dict:
    return copy.deepcopy(load_config(str(ROOT / "config_breadth.yaml")))


def test_risk_thresholds():
    cfg = {"risk": {"b20_extreme": 0.20, "b60_deteriorate": 0.25,
                    "index_return5_min": -0.08, "cycle_drawdown_max": 0.12}}
    row = pd.Series({"b20": 0.19, "b60": 0.24, "index_ret5": -0.09,
                     "index_close": 100.0})
    res = risk_mod.evaluate(row, cfg, cycle_drawdown=0.13,
                            drawdown_source="模拟", data_date="20240102")
    assert all(c.triggered for c in res.checks)
    assert res.market_triggered and res.any_triggered
    assert res.drawdown_available


def test_risk_not_triggered():
    cfg = {"risk": {"b20_extreme": 0.20, "b60_deteriorate": 0.25,
                    "index_return5_min": -0.08, "cycle_drawdown_max": 0.12}}
    row = pd.Series({"b20": 0.45, "b60": 0.40, "index_ret5": -0.02})
    res = risk_mod.evaluate(row, cfg, cycle_drawdown=0.05,
                            drawdown_source="模拟", data_date="20240102")
    assert not res.any_triggered
    assert not res.market_triggered


def test_drawdown_unavailable_is_flagged():
    cfg = {"risk": {"b20_extreme": 0.20, "b60_deteriorate": 0.25,
                    "index_return5_min": -0.08, "cycle_drawdown_max": 0.12}}
    row = pd.Series({"b20": 0.45, "b60": 0.40, "index_ret5": -0.02})
    res = risk_mod.evaluate(row, cfg, cycle_drawdown=None,
                            drawdown_source="未提供账户净值", data_date="20240102")
    dd = [c for c in res.checks if c.key == "cycle_drawdown"][0]
    assert dd.available is False
    assert dd.triggered is False
    assert not res.drawdown_available


def _panel(n=6):
    dates = pd.bdate_range("2024-01-02", periods=n).strftime("%Y%m%d")
    df = pd.DataFrame({
        "trade_date": dates,
        "b20": np.full(n, 0.70), "b60": np.full(n, 0.55), "b120": np.full(n, 0.50),
        "delta_b20": np.full(n, 0.08),
        "eligible_count": np.full(n, 4000), "daily_count": np.full(n, 5000),
        "index_close": np.full(n, 2000.0), "index_pct": np.zeros(n),
        "index_ma20": np.full(n, 1990.0), "index_ma60": np.full(n, 1950.0),
        "index_ma120": np.full(n, 1900.0), "index_exit_ma": np.full(n, 1950.0),
        "index_below_ma60": np.zeros(n, dtype=bool),
        "index_consec_below_ma60": np.zeros(n, dtype=int),
        "index_ret5": np.zeros(n), "index_ret20": np.zeros(n),
        "etf_close": np.full(n, 1.0), "etf_ret": np.zeros(n),
        "etf_fallback": np.zeros(n, dtype=bool),
    })
    return df


def test_report_markdown_and_json(bcfg, tmp_path):
    panel = _panel()
    res = engine.replay(panel, bcfg, account_mode="simulated")
    record = res["records"][-1]
    meta = {
        "version": "1.0.0", "trade_date": record["trade_date"],
        "data_date": record["trade_date"], "next_trade_date": "20240110",
        "generated_at": "2024-01-09 18:30:00", "status": "OK",
        "executable": True, "account_mode": "simulated",
    }
    acc = {"label": "模拟账户净值", "position_label": "模拟成交仓位",
           "drawdown_label": "模拟账户", "risk_state": "全部风险指标未触发"}
    ctx = report_mod.build_context(cfg=bcfg, record=record, prev=res["records"][-2],
                                   quality={"ok": True, "warnings": [], "errors": []},
                                   meta=meta, account_info=acc)
    ctx["disclaimers"] = ["测试提示"]
    md = report_mod.render_markdown(ctx)
    for title in ("市场概况", "条件检查", "最终仓位决策", "B20", "MA60"):
        assert title in md
    assert "HOLD_LONG" in md or "BUY" in md
    assert ctx["decision"]["reason"]

    cfg = copy.deepcopy(bcfg)
    cfg["project"]["report_dir"] = str(tmp_path)
    paths = report_mod.save_report(ctx, cfg)
    data = json.loads(Path(paths["json"]).read_text(encoding="utf-8"))
    assert data["market"]["trade_date"] == record["trade_date"]
    assert Path(paths["markdown"]).exists()
