"""真实账户数据（可选）：单位净值与持仓快照。

目录默认为 account_breadth/
    nav.csv       trade_date,nav[,cashflow]   账户总资产与外部出入金
    position.csv  trade_date,cash,etf_shares[,other_assets]

净值回撤使用「剔除出入金后的单位净值」，避免出入金造成虚假回撤。
未提供文件时，报告必须明确标记账户风控项未评估或使用模拟净值。
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from settings import resolve_path


def _read(path: Path) -> Optional[pd.DataFrame]:
    if not path.exists():
        return None
    df = pd.read_csv(path, dtype={"trade_date": str}, encoding="utf-8-sig")
    df.columns = [c.strip() for c in df.columns]
    return df


def load_real_nav(cfg: dict) -> tuple[Optional[pd.Series], dict]:
    """读取真实账户净值并换算为单位净值（剔除出入金）。"""
    acfg = cfg.get("account", {})
    base = resolve_path(cfg, acfg.get("dir", "account_breadth"))
    path = base / acfg.get("nav_file", "nav.csv")
    info: dict = {"path": str(path), "available": False, "warnings": []}
    df = _read(path)
    if df is None:
        info["warnings"].append(f"未找到真实账户净值文件：{path}")
        return None, info
    if not {"trade_date", "nav"}.issubset(df.columns):
        info["warnings"].append("nav.csv 缺少 trade_date/nav 字段，已忽略")
        return None, info

    d = df.copy()
    d["trade_date"] = d["trade_date"].astype(str).str.replace("-", "", regex=False).str[:8]
    d["nav"] = pd.to_numeric(d["nav"], errors="coerce")
    d = d.dropna(subset=["nav"]).sort_values("trade_date")
    d = d.drop_duplicates("trade_date", keep="last")
    if d.empty:
        info["warnings"].append("nav.csv 没有有效净值记录")
        return None, info
    if (d["nav"] <= 0).any():
        info["warnings"].append("nav.csv 存在非正净值，相关日期已剔除")
        d = d[d["nav"] > 0]
    if "cashflow" in d.columns:
        d["cashflow"] = pd.to_numeric(d["cashflow"], errors="coerce").fillna(0.0)
    else:
        d["cashflow"] = 0.0

    unit = np.zeros(len(d), dtype=float)
    unit[0] = 1.0
    navs = d["nav"].to_numpy(dtype=float)
    flows = d["cashflow"].to_numpy(dtype=float)
    for i in range(1, len(d)):
        prev = navs[i - 1]
        if prev <= 0:
            unit[i] = unit[i - 1]
            continue
        unit[i] = unit[i - 1] * (navs[i] - flows[i]) / prev
    d["unit_nav"] = unit

    info.update({
        "available": True,
        "start": str(d["trade_date"].min()),
        "end": str(d["trade_date"].max()),
        "rows": len(d),
    })
    if info["start"] > cfg.get("_target_date", "99999999"):
        info["warnings"].append(
            f"真实净值起始日 {info['start']} 晚于目标交易日，账户回撤可能无法评估"
        )
    return d.set_index("trade_date")["unit_nav"], info


def load_real_position(cfg: dict) -> tuple[Optional[pd.DataFrame], dict]:
    """读取账户持仓快照（现金 + ETF 份额）。"""
    acfg = cfg.get("account", {})
    base = resolve_path(cfg, acfg.get("dir", "account_breadth"))
    path = base / "position.csv"
    info: dict = {"path": str(path), "available": False, "warnings": []}
    df = _read(path)
    if df is None:
        return None, info
    need = {"trade_date", "cash", "etf_shares"}
    if not need.issubset(df.columns):
        info["warnings"].append(f"position.csv 缺少 {sorted(need - set(df.columns))}")
        return None, info
    d = df.copy()
    d["trade_date"] = d["trade_date"].astype(str).str.replace("-", "", regex=False).str[:8]
    for c in ("cash", "etf_shares", "other_assets"):
        if c in d.columns:
            d[c] = pd.to_numeric(d[c], errors="coerce").fillna(0.0)
    if "other_assets" not in d.columns:
        d["other_assets"] = 0.0
    d = d.sort_values("trade_date").drop_duplicates("trade_date", keep="last")
    info.update({"available": True, "start": str(d["trade_date"].min()),
                 "end": str(d["trade_date"].max()), "rows": len(d)})
    return d, info


def position_weight(positions: pd.DataFrame, etf_close: float,
                    trade_date: str) -> Optional[dict]:
    """按最近一条不晚于目标日的持仓计算仓位权重。"""
    if positions is None or positions.empty or etf_close is None or etf_close <= 0:
        return None
    sub = positions[positions["trade_date"] <= str(trade_date)]
    if sub.empty:
        return None
    row = sub.iloc[-1]
    etf_value = float(row["etf_shares"]) * float(etf_close)
    other = float(row.get("other_assets", 0.0) or 0.0)
    nav = float(row["cash"]) + etf_value + other
    if nav <= 0:
        return None
    return {
        "trade_date": str(row["trade_date"]),
        "nav": nav,
        "etf_value": etf_value,
        "etf_shares": float(row["etf_shares"]),
        "cash": float(row["cash"]),
        "weight": etf_value / nav,
        "stale_days": None,
    }
