"""回测验证模块测试：指标口径、持仓周期、入场滞后与规则开关。"""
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


def make_recs(dates, close, nav, pos, signal="HOLD_LONG", etf_ret=0.0,
              b20=0.70, b60=0.55, delta=0.08):
    recs = []
    prev = 0.0
    for i, d in enumerate(dates):
        p = float(pos[i])
        recs.append({
            "trade_date": d,
            "signal": signal,
            "position_prev": prev,
            "position": p,
            "target": p,
            "executed": ({"signal": "BUY" if p > prev else "SELL_TREND",
                          "signal_date": d} if p != prev else None),
            "pending": None,
            "b20": b20[i] if isinstance(b20, (list, tuple, np.ndarray)) else b20,
            "b60": b60[i] if isinstance(b60, (list, tuple, np.ndarray)) else b60,
            "delta_b20": delta[i] if isinstance(delta, (list, tuple, np.ndarray)) else delta,
            "index_close": float(close[i]),
            "index_pct": 0.0,
            "index_ma60": float(close[i]) * 0.98,
            "index_exit_ma": float(close[i]) * 0.98,
            "index_consec_below_ma60": 0,
            "index_below_ma60": False,
            "etf_ret": etf_ret[i] if isinstance(etf_ret, (list, tuple, np.ndarray)) else etf_ret,
            "etf_close": float(close[i]),
            "nav": float(nav[i]),
            "data_ok": True,
        })
        prev = p
    return recs


def test_nav_metrics_drawdown_and_calmar():
    dates = [f"2024-01-0{i + 1}" for i in range(4)]
    recs = make_recs(dates, close=[100, 100, 100, 100],
                     nav=[1.0, 1.2, 1.0, 1.44], pos=[0.8] * 4)
    m = backtest.nav_metrics(recs)
    assert m["total_return"] == pytest.approx(0.44)
    assert m["max_drawdown"] == pytest.approx(1 - 1.0 / 1.2)
    assert m["calmar"] == pytest.approx(m["cagr"] / m["max_drawdown"])
    assert m["days"] == 3
    assert m["invested_ratio"] == pytest.approx(1.0)


def test_nav_metrics_empty():
    m = backtest.nav_metrics([{"trade_date": "20240101", "nav": None, "position": 0}])
    assert m["days"] == 0
    assert m["cagr"] is None


def test_extract_episodes_and_holding():
    dates = [f"2024-02-{i:02d}" for i in range(1, 9)]
    pos = [0, 0.8, 0.8, 0.8, 0, 0.8, 0.8, 0.8]
    nav = [1.0, 1.0, 1.05, 1.1, 1.1, 1.1, 1.12, 1.15]
    recs = make_recs(dates, close=[100] * 8, nav=nav, pos=pos)
    eps = backtest.extract_episodes(recs)
    assert len(eps) == 2
    assert eps[0]["entry_date"] == dates[1]
    assert eps[0]["exit_date"] == dates[4]
    assert eps[0]["days"] == 3
    assert eps[0]["nav_ret"] == pytest.approx(1.1 / 1.0 - 1)
    assert eps[1]["open"] is True
    h = backtest.holding_stats(eps, recs)
    assert h["episodes"] == 2 and h["closed"] == 1
    assert h["exposure"] == pytest.approx(0.8 * 6 / 8)


def test_entry_lag_from_index_trough(bcfg):
    # 指数先跌到第 12 天低点，第 15 天建仓 -> 滞后 3 个交易日
    close = list(100 - np.arange(13)) + [90, 92, 94, 96, 98, 100, 102, 104]
    n = len(close)
    dates = [f"2024-03-{i + 1:02d}" for i in range(n)]
    pos = [0.0] * 15 + [0.8] * (n - 15)
    nav = [1.0] * n
    recs = make_recs(dates, close=close, nav=nav, pos=pos)
    eps = backtest.extract_episodes(recs)
    e = backtest.entry_stats(recs, eps, bcfg, lookback=120)
    assert e["count"] == 1
    row = e["entries"][0]
    assert row["lag_days"] == 3
    assert row["trough_date"] == dates[12]
    assert row["rebound_pct"] == pytest.approx(94 / 88 - 1)
    assert e["median_lag_days"] == 3


def test_entry_binding_condition_is_latest(bcfg):
    n = 21
    dates = [f"2024-04-{i + 1:02d}" for i in range(n)]
    b20 = [0.70] * n                       # 早已满足
    b60 = [0.30] * 3 + [0.50] * (n - 3)    # 第 3 天才满足（更晚）
    delta = [0.10] * n
    recs = make_recs(dates, close=[100] * n, nav=[1.0] * n,
                     pos=[0.0] * 20 + [0.8], b20=b20, b60=b60, delta=delta)
    eps = backtest.extract_episodes(recs)
    e = backtest.entry_stats(recs, eps, bcfg)
    row = e["entries"][0]
    assert row["binding_condition"] == "b60"
    assert row["condition_streak"]["b20"] > row["condition_streak"]["b60"]


def _panel(n: int = 12, etf_ret=None, risk_at=None) -> pd.DataFrame:
    dates = pd.bdate_range("2024-05-06", periods=n).strftime("%Y%m%d")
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
        "etf_close": np.full(n, 1.0),
        "etf_ret": np.zeros(n) if etf_ret is None else np.asarray(etf_ret, dtype=float),
        "etf_fallback": np.zeros(n, dtype=bool),
    }
    df = pd.DataFrame(base)
    df.insert(0, "trade_date", dates)
    if risk_at is not None:
        df.loc[risk_at, "b20"] = 0.10
    return df


def test_rules_can_disable_risk_exit(bcfg):
    panel = _panel(10, risk_at=3)
    full = engine.replay(panel, bcfg, account_mode="simulated")
    assert full["records"][3]["signal"] == "SELL_RISK"
    assert full["records"][4]["position"] == 0.0

    off = engine.replay(panel, bcfg, account_mode="simulated", rules={"risk": False})
    assert off["records"][3]["signal"] == "HOLD_LONG"
    assert off["records"][4]["position"] == pytest.approx(0.80)
    assert off["records"][3]["risk_triggered"] is False


def test_run_variants_structure_and_compare(bcfg):
    rets = [0.01, -0.02, 0.03, -0.15, 0.02, 0.01, -0.10, 0.04, 0.02, 0.01,
            0.03, -0.01, 0.02, 0.01, 0.0]
    panel = _panel(len(rets), etf_ret=rets, risk_at=3)
    bt = backtest.run_variants(panel, bcfg)
    assert set(bt["variants"]) == {"full", "no_risk", "no_trend", "entry_only"}
    for key in bt["variants"]:
        v = bt["variants"][key]
        assert v["metrics"]["days"] > 0
        assert "entry" in v and "holding" in v and "exit" in v
    assert bt["sample"]["eval_start"] == panel.iloc[0]["trade_date"]
    assert bt["sample"]["eval_end"] == panel.iloc[-1]["trade_date"]
    v = bt["verdict"]
    assert v["risk_exits"] >= 1
    # 关闭风险清仓后最大回撤不应更小（相同入场规则下）
    assert (bt["variants"]["no_risk"]["metrics"]["max_drawdown"]
            >= bt["variants"]["full"]["metrics"]["max_drawdown"] - 1e-12)
    assert v["calmar_delta_risk"] is not None


def test_start_end_filter(bcfg):
    panel = _panel(15, etf_ret=[0.01] * 15)
    bt = backtest.run_variants(panel, bcfg, start=panel.iloc[5]["trade_date"],
                               end=panel.iloc[10]["trade_date"])
    assert bt["sample"]["eval_start"] == panel.iloc[5]["trade_date"]
    assert bt["sample"]["eval_end"] == panel.iloc[10]["trade_date"]
    assert bt["sample"]["eval_days"] == 5


def test_render_and_save(bcfg, tmp_path):
    bcfg["project"]["report_dir"] = str(tmp_path)
    panel = _panel(20, etf_ret=[0.01, -0.02] * 10)
    bt = backtest.run_variants(panel, bcfg)
    md = backtest.render_markdown(bt, bcfg)
    assert "入场是否滞后" in md
    assert "持仓时间是否充分" in md
    assert "风险退出能否改善 Calmar" in md
    paths = backtest.save(bt, bcfg)
    assert Path(paths["markdown"]).exists()
    data = json.loads(Path(paths["json"]).read_text(encoding="utf-8"))
    assert "verdict" in data and "variants" in data
    assert "nav" not in data["variants"]["full"]
