"""改进实验测试：价格确认、Delta 窗口、风险分层/确认与对照框架。"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from breadth import backtest, engine
from settings import load_config

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def bcfg() -> dict:
    return copy.deepcopy(load_config(str(ROOT / "config_breadth.yaml")))


def make_panel(n: int = 10, **overrides) -> pd.DataFrame:
    dates = pd.bdate_range("2024-06-03", periods=n).strftime("%Y%m%d")
    base = {
        "b20": np.full(n, 0.70), "b60": np.full(n, 0.55),
        "b120": np.full(n, 0.50), "delta_b20": np.full(n, 0.08),
        "eligible_count": np.full(n, 4000), "daily_count": np.full(n, 5000),
        "index_close": np.full(n, 2000.0), "index_pct": np.zeros(n),
        "index_ma20": np.full(n, 1990.0), "index_ma60": np.full(n, 1950.0),
        "index_ma120": np.full(n, 1900.0), "index_exit_ma": np.full(n, 1950.0),
        "index_below_ma60": np.zeros(n, dtype=bool),
        "index_consec_below_ma60": np.zeros(n, dtype=int),
        "index_ret5": np.zeros(n), "index_ret20": np.zeros(n),
        "etf_close": np.full(n, 1.0), "etf_ret": np.zeros(n),
        "etf_fallback": np.zeros(n, dtype=bool),
    }
    for k, v in overrides.items():
        base[k] = v
    df = pd.DataFrame(base)
    df.insert(0, "trade_date", dates)
    return df


# --------------------------------------------------------------------------- #
# 入场：价格确认
# --------------------------------------------------------------------------- #
def test_price_confirm_ma20_blocks_and_allows(bcfg):
    block = make_panel(4, index_ma20=np.full(4, 2100.0))   # 收盘 < MA20
    res = engine.replay(block, bcfg, account_mode="simulated",
                        rules={"entry_price_confirm": "ma20"})
    assert res["records"][0]["signal"] == "HOLD_CASH"
    keys = [c["key"] for c in res["records"][0]["entry_checks"]]
    assert "price_confirm" in keys

    ok = make_panel(4, index_ma20=np.full(4, 1900.0))      # 收盘 > MA20
    res2 = engine.replay(ok, bcfg, account_mode="simulated",
                         rules={"entry_price_confirm": "ma20"})
    assert res2["records"][0]["signal"] == "BUY"

    # 默认规则不受影响
    res3 = engine.replay(block, bcfg, account_mode="simulated")
    assert res3["records"][0]["signal"] == "BUY"


def test_price_confirm_ma60_requires_ma_available(bcfg):
    panel = make_panel(4, index_ma60=np.full(4, np.nan))
    res = engine.replay(panel, bcfg, account_mode="simulated",
                        rules={"entry_price_confirm": "ma60"})
    assert res["records"][0]["signal"] == "HOLD_CASH"


# --------------------------------------------------------------------------- #
# 入场：Delta 窗口
# --------------------------------------------------------------------------- #
def test_delta_window_3_uses_only_past_b20(bcfg):
    b20 = [0.40, 0.45, 0.50, 0.62, 0.62, 0.62]
    panel = make_panel(6, b20=np.array(b20), delta_b20=np.zeros(6))
    # 面板 delta_b20=0 不满足 5pp，默认不入场
    assert engine.replay(panel, bcfg, account_mode="simulated")["records"][0]["signal"] == "HOLD_CASH"
    res = engine.replay(panel, bcfg, account_mode="simulated",
                        rules={"delta_window": 3})
    rec = res["records"]
    assert rec[2]["signal"] == "HOLD_CASH"          # 历史不足 3 日
    assert rec[3]["delta_b20"] == pytest.approx(0.62 - 0.40)
    assert rec[3]["signal"] == "BUY"
    assert rec[4]["position"] == pytest.approx(0.80)


# --------------------------------------------------------------------------- #
# 风险：B20 软处理 / 连续确认
# --------------------------------------------------------------------------- #
def test_b20_soft_holds_position_and_still_blocks_entry(bcfg):
    panel = make_panel(8, b20=np.array([0.70] * 3 + [0.10] + [0.70] * 4))
    base = engine.replay(panel, bcfg, account_mode="simulated")
    assert base["records"][3]["signal"] == "SELL_RISK"
    assert base["records"][4]["position"] == 0.0

    soft = engine.replay(panel, bcfg, account_mode="simulated",
                         rules={"risk_b20_soft": True})
    rec = soft["records"]
    assert rec[3]["signal"] == "HOLD_LONG"
    assert rec[3]["risk_triggered"] is False
    assert rec[3]["risk_soft_names"]          # 记录 soft 触发项
    assert rec[4]["position"] == pytest.approx(0.80)

    flat = make_panel(3, b20=np.full(3, 0.10))
    res = engine.replay(flat, bcfg, account_mode="simulated",
                        rules={"risk_b20_soft": True})
    assert res["records"][0]["signal"] == "HOLD_CASH"
    assert res["records"][0]["market_risk"] is True


def test_config_switches_apply_without_rules(bcfg):
    """改进项可通过 config 直接启用，无需在调用处传 rules。"""
    panel = make_panel(10, b20=np.array([0.70] * 3 + [0.10] + [0.70] * 6))
    bcfg["risk"]["confirm_days"] = 2
    rec = engine.replay(panel, bcfg, account_mode="simulated")["records"]
    assert rec[3]["signal"] == "HOLD_LONG"
    assert rec[3]["risk_triggered"] is False

    bcfg["risk"]["confirm_days"] = 1
    bcfg["risk"]["b20_soft"] = True
    rec2 = engine.replay(panel, bcfg, account_mode="simulated")["records"]
    assert rec2[3]["signal"] == "HOLD_LONG"
    assert rec2[4]["position"] == pytest.approx(0.80)

    bcfg["risk"]["b20_soft"] = False
    bcfg["entry"]["price_confirm"] = "ma20"
    panel2 = make_panel(4, index_ma20=np.full(4, 2100.0))
    assert engine.replay(panel2, bcfg, account_mode="simulated")["records"][0]["signal"] == "HOLD_CASH"


def test_risk_confirm_requires_consecutive_days(bcfg):
    panel = make_panel(10, b20=np.array([0.70] * 3 + [0.10] + [0.70] * 6))
    res = engine.replay(panel, bcfg, account_mode="simulated",
                        rules={"risk_confirm_days": 2})
    rec = res["records"]
    assert rec[3]["signal"] == "HOLD_LONG"      # 单日不确认
    assert rec[3]["risk_triggered"] is False
    assert rec[4]["signal"] == "HOLD_LONG"
    assert rec[4]["position"] == pytest.approx(0.80)

    panel2 = make_panel(10, b20=np.array([0.70] * 3 + [0.10, 0.10] + [0.70] * 5))
    res2 = engine.replay(panel2, bcfg, account_mode="simulated",
                         rules={"risk_confirm_days": 2})
    rec2 = res2["records"]
    assert rec2[3]["signal"] == "HOLD_LONG"
    assert rec2[4]["signal"] == "SELL_RISK"
    assert rec2[5]["position"] == 0.0


def test_soft_risk_does_not_start_cooldown(bcfg):
    panel = make_panel(10, b20=np.array([0.70] * 3 + [0.10] + [0.70] * 6))
    res = engine.replay(panel, bcfg, account_mode="simulated",
                        rules={"risk_b20_soft": True})
    assert all(r["signal"] != "COOLDOWN" for r in res["records"])
    assert res["records"][-1]["position"] == pytest.approx(0.80)


# --------------------------------------------------------------------------- #
# 对照实验框架
# --------------------------------------------------------------------------- #
def test_run_experiments_structure_and_deltas(bcfg):
    n = 30
    b20 = np.full(n, 0.62)
    b20[6:8] = 0.10                     # 连续两日 B20 极端
    rets = np.zeros(n)
    rets[6:9] = [-0.03, -0.02, 0.01]
    panel = make_panel(n, b20=b20, etf_ret=rets)
    bt = backtest.run_experiments(panel, bcfg)
    keys = [r["key"] for r in bt["experiments"]]
    assert keys[0] == "baseline"
    for k in ("entry_b20_55", "entry_b20_55_ma20", "entry_delta3",
              "risk_b20_soft", "risk_confirm2", "risk_dd15", "combo"):
        assert k in keys
    base = bt["experiments"][0]
    assert base["delta"]["calmar"] == 0.0
    assert base["delta"]["trades"] == 0
    assert bt["benchmark"]["calmar"] is not None or bt["benchmark"]["days"] > 0
    assert bt["conclusions"] and all(isinstance(c, str) for c in bt["conclusions"])

    # 单日/两日 B20 极端：确认与软处理都应减少风险清仓次数
    soft = next(r for r in bt["experiments"] if r["key"] == "risk_b20_soft")
    assert soft["exit"]["risk_count"] <= base["exit"]["risk_count"]
    assert soft["trades"] <= base["trades"]


def test_compare_report_and_save(bcfg, tmp_path):
    bcfg["project"]["report_dir"] = str(tmp_path)
    panel = make_panel(25, etf_ret=np.array([0.01, -0.015] * 12 + [0.0]))
    bt = backtest.run_experiments(panel, bcfg)
    md = backtest.render_compare(bt, bcfg)
    assert "对照总表" in md
    assert "入场改进" in md
    assert "风险退出改进" in md
    assert "组合与基准" in md
    paths = backtest.save_compare(bt, bcfg)
    assert Path(paths["markdown"]).exists()
    data = json.loads(Path(paths["json"]).read_text(encoding="utf-8"))
    assert data["sample"]["eval_start"]
    assert len(data["experiments"]) == len(backtest.EXPERIMENTS)
