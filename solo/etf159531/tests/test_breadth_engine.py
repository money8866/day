"""二元状态机测试：入场、持有、趋势退出、风险优先级、冷静期与幂等。"""
from __future__ import annotations

import copy
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from breadth import engine
from settings import load_config

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def bcfg() -> dict:
    return copy.deepcopy(load_config(str(ROOT / "config_breadth.yaml")))


def make_panel(n: int = 12, **overrides) -> pd.DataFrame:
    dates = pd.bdate_range("2024-01-02", periods=n).strftime("%Y%m%d")
    base = {
        "b20": np.full(n, 0.70),
        "b60": np.full(n, 0.55),
        "b120": np.full(n, 0.50),
        "delta_b20": np.full(n, 0.08),
        "eligible_count": np.full(n, 4000),
        "daily_count": np.full(n, 5000),
        "index_close": np.full(n, 2000.0),
        "index_pct": np.zeros(n),
        "index_ma20": np.full(n, 1990.0),
        "index_ma60": np.full(n, 1950.0),
        "index_ma120": np.full(n, 1900.0),
        "index_exit_ma": np.full(n, 1950.0),
        "index_below_ma60": np.zeros(n, dtype=bool),
        "index_consec_below_ma60": np.zeros(n, dtype=int),
        "index_ret5": np.zeros(n),
        "index_ret20": np.zeros(n),
        "etf_close": np.full(n, 1.0),
        "etf_ret": np.zeros(n),
        "etf_fallback": np.zeros(n, dtype=bool),
    }
    for k, v in overrides.items():
        base[k] = v
    df = pd.DataFrame(base)
    df.insert(0, "trade_date", dates)
    return df


def test_buy_then_hold_long(bcfg):
    panel = make_panel(6)
    panel.loc[2, ["b20", "b60", "delta_b20"]] = [0.40, 0.30, -0.10]
    res = engine.replay(panel, bcfg, account_mode="simulated")
    rec = res["records"]
    assert rec[0]["signal"] == "BUY"
    assert rec[0]["target"] == pytest.approx(0.80)
    assert rec[0]["pending"]["exec_date"] == rec[1]["trade_date"]
    assert rec[1]["position"] == pytest.approx(0.80)
    assert rec[1]["signal"] == "HOLD_LONG"
    # 宽度跌破入场条件但趋势未破坏 -> 继续持有
    assert rec[2]["signal"] == "HOLD_LONG"
    assert rec[2]["target"] == pytest.approx(0.80)
    assert len(res["trades"]) == 1


def test_trend_exit(bcfg):
    panel = make_panel(6)
    panel.loc[2, "index_consec_below_ma60"] = 2
    panel.loc[2, "index_below_ma60"] = True
    res = engine.replay(panel, bcfg, account_mode="simulated")
    rec = res["records"]
    assert rec[2]["signal"] == "SELL_TREND"
    assert rec[2]["target"] == 0.0
    assert rec[3]["position"] == 0.0
    assert any(e["event_type"] == "SELL_TREND" for e in res["events"])


def test_risk_priority_over_trend(bcfg):
    panel = make_panel(6)
    panel.loc[2, "b20"] = 0.10            # 极端弱势
    panel.loc[2, "index_consec_below_ma60"] = 2  # 同时趋势破坏
    res = engine.replay(panel, bcfg, account_mode="simulated")
    rec = res["records"]
    assert rec[2]["signal"] == "SELL_RISK"
    assert rec[3]["position"] == 0.0


def test_risk_blocks_entry(bcfg):
    panel = make_panel(4)
    panel.loc[0, "b20"] = 0.10
    res = engine.replay(panel, bcfg, account_mode="simulated")
    assert res["records"][0]["signal"] == "HOLD_CASH"
    assert res["records"][0]["target"] == 0.0
    assert res["records"][0]["market_risk"] is True


def test_entry_requires_all_three(bcfg):
    panel = make_panel(4)
    panel.loc[0, "b60"] = 0.40
    res = engine.replay(panel, bcfg, account_mode="simulated")
    assert res["records"][0]["signal"] == "HOLD_CASH"


def test_entry_blocked_by_trend_when_flat(bcfg):
    panel = make_panel(4)
    panel.loc[0, "index_consec_below_ma60"] = 2
    res = engine.replay(panel, bcfg, account_mode="simulated")
    assert res["records"][0]["signal"] == "HOLD_CASH"


def test_cooldown_after_risk_exit(bcfg):
    panel = make_panel(14)
    panel.loc[2, "b20"] = 0.10   # 风险清仓
    res = engine.replay(panel, bcfg, account_mode="simulated")
    rec = res["records"]
    assert rec[2]["signal"] == "SELL_RISK"
    assert rec[3]["position"] == 0.0
    # 清仓执行日为第 3 行，冷静期到第 8 行结束
    for i in range(3, 8):
        assert rec[i]["signal"] == "COOLDOWN", (i, rec[i]["signal"])
        assert rec[i]["cooldown_remaining"] == 8 - i
    assert rec[8]["signal"] == "BUY"
    assert rec[9]["position"] == pytest.approx(0.80)


def test_cycle_drawdown_triggers_risk(bcfg):
    panel = make_panel(8)
    panel.loc[2, "etf_ret"] = -0.16   # 80% 仓位 -> 净值回撤 12.8%
    res = engine.replay(panel, bcfg, account_mode="simulated")
    rec = res["records"]
    assert rec[2]["cycle_drawdown"] == pytest.approx(0.8 * 0.16, rel=1e-9)
    assert rec[2]["signal"] == "SELL_RISK"
    assert "持仓周期账户回撤（>=12%）" in rec[2]["risk_names"]


def test_hist_drawdown_not_reset(bcfg):
    panel = make_panel(10)
    panel.loc[2, "etf_ret"] = -0.16
    res = engine.replay(panel, bcfg, account_mode="simulated")
    assert res["records"][2]["hist_max_drawdown"] >= 0.12
    # 重新入场后历史最大回撤不被重置
    assert res["records"][-1]["hist_max_drawdown"] >= 0.12


def test_data_error_keeps_position(bcfg):
    panel = make_panel(5)
    panel.loc[2, "b20"] = np.nan
    res = engine.replay(panel, bcfg, account_mode="simulated")
    rec = res["records"]
    assert rec[2]["signal"] == "DATA_ERROR"
    assert rec[2]["target"] == pytest.approx(rec[2]["position"])
    assert rec[2]["pending"] is None


def test_account_not_evaluated(bcfg):
    panel = make_panel(5)
    res = engine.replay(panel, bcfg, account_mode="none")
    rec = res["records"]
    assert rec[0]["cycle_drawdown"] is None
    assert rec[0]["nav"] is None
    assert any("未评估" in n or "未评估" in str(n)
               for n in rec[0]["risk_unavailable"]) or rec[0]["risk_unavailable"]


def test_replay_is_deterministic(bcfg):
    panel = make_panel(12)
    panel.loc[3, "b20"] = 0.10
    r1 = engine.replay(panel, bcfg, account_mode="simulated")
    r2 = engine.replay(panel, bcfg, account_mode="simulated")
    assert r1["records"] == r2["records"]
    assert r1["state"] == r2["state"]
