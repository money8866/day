"""股票池过滤与市场宽度计算测试（合成数据，仅用于测试）。"""
from __future__ import annotations

import copy
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from breadth import universe
from settings import load_config

ROOT = Path(__file__).resolve().parents[1]

A, B, C, D, E, F = ("600001.SH", "600002.SH", "600003.SH",
                    "600004.SH", "600005.SH", "600006.SH")


@pytest.fixture()
def bcfg() -> dict:
    return copy.deepcopy(load_config(str(ROOT / "config_breadth.yaml")))


def synth():
    dates = pd.bdate_range("2023-01-02", periods=260).strftime("%Y%m%d").tolist()
    rows = []

    def add(code, days, price_fn, vol=1000.0):
        for i in days:
            rows.append({
                "ts_code": code, "trade_date": dates[i],
                "close": price_fn(i), "vol": vol, "amount": vol * price_fn(i),
            })

    add(A, range(260), lambda i: 10 + 0.1 * i)
    add(B, range(260), lambda i: 30 - 0.05 * i)
    add(C, range(260), lambda i: 20.0)
    add(D, range(260), lambda i: 15.0)
    add(E, range(200, 260), lambda i: 12.0)
    add(F, range(0, 200), lambda i: 18.0)
    # D 在第 40 个交易日停牌（零成交）
    for r in rows:
        if r["ts_code"] == D and r["trade_date"] == dates[40]:
            r["vol"] = 0.0
            r["amount"] = 0.0
    daily = pd.DataFrame(rows)
    adj = daily[["ts_code", "trade_date"]].copy()
    adj["adj_factor"] = 1.0
    basic = pd.DataFrame([
        {"ts_code": A, "name": "甲", "list_date": "20100104", "delist_date": None, "list_status": "L"},
        {"ts_code": B, "name": "乙", "list_date": "20100104", "delist_date": None, "list_status": "L"},
        {"ts_code": C, "name": "丙", "list_date": "20100104", "delist_date": None, "list_status": "L"},
        {"ts_code": D, "name": "丁", "list_date": "20100104", "delist_date": None, "list_status": "L"},
        {"ts_code": E, "name": "戊", "list_date": dates[200], "delist_date": None, "list_status": "L"},
        {"ts_code": F, "name": "己", "list_date": "20100104", "delist_date": dates[200], "list_status": "D"},
    ])
    namechange = pd.DataFrame([{
        "ts_code": C, "name": "ST合成", "start_date": dates[25],
        "end_date": dates[55], "ann_date": dates[24],
    }])
    suspend = pd.DataFrame([{
        "ts_code": D, "trade_date": dates[40], "suspend_type": "S",
    }])
    idx = pd.DataFrame({"trade_date": dates, "close": 1000.0, "pct_chg": 0.0})
    etf = pd.DataFrame({"trade_date": dates, "close": 1.0, "pct_chg": 0.0})
    return dates, daily, adj, basic, namechange, suspend, idx, etf


def run_panel(bcfg, dates, daily, adj, basic, namechange, suspend, idx, etf,
              target=None):
    return universe.compute_panel(
        daily=daily, adj=adj, basic=basic, namechange=namechange,
        suspend=suspend, index_df=idx, etf_df=etf,
        calendar_days=dates, cfg=bcfg, target_date=target,
    )


def test_breadth_and_filters(bcfg):
    dates, *rest = synth()
    panel, q = run_panel(bcfg, dates, *rest)
    assert q["ok"], q["errors"]
    p = panel.set_index("trade_date")

    # 指数恒定 -> A 在均线上方，B/C/D/F 不在
    assert p.loc[dates[150], "eligible_count"] == 5
    assert p.loc[dates[150], "above20"] == 1
    assert abs(p.loc[dates[150], "b20"] - 1 / 5) < 1e-12

    # ST 区间内 C 被剔除
    assert p.loc[dates[30], "eligible_count"] == 4
    # ST 结束后重新纳入
    assert p.loc[dates[60], "eligible_count"] == 5
    # 停牌日 D 被剔除（此时 C 仍在 ST 区间内）
    assert p.loc[dates[40], "eligible_count"] == 3
    # 退市后 F 被剔除
    assert p.loc[dates[220], "eligible_count"] == 4

    # 新股 E 上市不足 120 个交易日，始终不进入股票池
    assert p.loc[dates[259], "eligible_count"] == 4

    # 复权因子全部存在
    assert p["b20"].notna().sum() > 0


def test_no_lookahead(bcfg):
    dates, daily, adj, basic, namechange, suspend, idx, etf = synth()
    cut = 150
    full, _ = run_panel(bcfg, dates, daily, adj, basic, namechange, suspend, idx, etf)
    part_daily = daily[daily["trade_date"] <= dates[cut]]
    part_adj = adj[adj["trade_date"] <= dates[cut]]
    part_sus = suspend[suspend["trade_date"] <= dates[cut]]
    part_idx = idx[idx["trade_date"] <= dates[cut]]
    part_etf = etf[etf["trade_date"] <= dates[cut]]
    part, q = run_panel(bcfg, dates, part_daily, part_adj, basic,
                        namechange, part_sus, part_idx, part_etf)
    assert q["ok"], q["errors"]
    cols = ["b20", "b60", "delta_b20", "eligible_count", "index_ma60"]
    a = full[full["trade_date"] <= dates[cut]].reset_index(drop=True)[cols]
    b = part.reset_index(drop=True)[cols]
    pd.testing.assert_frame_equal(a, b)


def test_st_matrix_interval(bcfg):
    dates, daily, adj, basic, namechange, suspend, idx, etf = synth()
    panel, _ = run_panel(bcfg, dates, *[daily, adj, basic, namechange, suspend, idx, etf])
    p = panel.set_index("trade_date")
    # ST 首日与末日边界：区间 [start, end)
    assert p.loc[dates[25], "eligible_count"] == 4
    assert p.loc[dates[54], "eligible_count"] == 4
    assert p.loc[dates[55], "eligible_count"] == 5


def test_target_quality_error_when_insufficient_history(bcfg):
    dates, daily, adj, basic, namechange, suspend, idx, etf = synth()
    short_daily = daily[daily["trade_date"] <= dates[10]]
    short_adj = adj[adj["trade_date"] <= dates[10]]
    short_idx = idx[idx["trade_date"] <= dates[10]]
    short_etf = etf[etf["trade_date"] <= dates[10]]
    _, q = run_panel(bcfg, dates, short_daily, short_adj, basic, namechange,
                     suspend, short_idx, short_etf, target=dates[10])
    assert not q["ok"]
    assert any("指标不完整" in e for e in q["errors"])
