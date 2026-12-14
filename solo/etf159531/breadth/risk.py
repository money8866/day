"""独立风险控制：市场宽度极端弱势、结构恶化、指数快速下跌、持仓周期账户回撤。

风控拥有最高优先级。账户净值不可用时，周期回撤项必须标记「未评估」，
不得默认判定为安全。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np


@dataclass
class RiskCheck:
    key: str
    name: str
    value: Optional[float]
    threshold: float
    comparator: str          # "<" / "<=" / ">="
    triggered: bool
    available: bool
    data_date: Optional[str]
    note: str = ""

    def as_dict(self) -> dict:
        return {
            "key": self.key,
            "name": self.name,
            "value": None if self.value is None or (
                isinstance(self.value, float) and np.isnan(self.value)) else float(self.value),
            "threshold": float(self.threshold),
            "comparator": self.comparator,
            "triggered": bool(self.triggered),
            "available": bool(self.available),
            "data_date": self.data_date,
            "note": self.note,
        }


@dataclass
class RiskResult:
    checks: list[RiskCheck] = field(default_factory=list)
    market_triggered: bool = False     # 市场类风险（不含账户回撤）
    any_triggered: bool = False        # 含账户回撤
    drawdown_available: bool = False

    def triggered_names(self) -> list[str]:
        return [c.name for c in self.checks if c.triggered]

    def unavailable_names(self) -> list[str]:
        return [c.name for c in self.checks if not c.available]

    def as_list(self) -> list[dict]:
        return [c.as_dict() for c in self.checks]


def _val(v) -> Optional[float]:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(f) else f


def evaluate(row, cfg: dict, cycle_drawdown: Optional[float],
             drawdown_source: str, data_date: Optional[str]) -> RiskResult:
    """按当日指标评估四项独立风险。"""
    rcfg = cfg.get("risk", {})
    res = RiskResult()

    def add(key, name, value, threshold, comparator, triggered, available, note=""):
        res.checks.append(RiskCheck(key, name, value, threshold, comparator,
                                    triggered, available, data_date, note))

    # 6.1 市场极端弱势
    b20 = _val(row.get("b20"))
    thr = float(rcfg.get("b20_extreme", 0.20))
    add("b20_extreme", "市场极端弱势（B20<20%）", b20, thr, "<",
        available=b20 is not None, triggered=(b20 is not None and b20 < thr))

    # 6.2 市场结构恶化
    b60 = _val(row.get("b60"))
    thr = float(rcfg.get("b60_deteriorate", 0.25))
    add("b60_deteriorate", "市场结构恶化（B60<25%）", b60, thr, "<",
        available=b60 is not None, triggered=(b60 is not None and b60 < thr))

    # 6.3 指数快速下跌
    ret5 = _val(row.get("index_ret5"))
    thr = float(rcfg.get("index_return5_min", -0.08))
    add("index_return5", "指数快速下跌（5日收益<=-8%）", ret5, thr, "<=",
        available=ret5 is not None, triggered=(ret5 is not None and ret5 <= thr))

    # 6.4 持仓周期账户回撤
    thr = float(rcfg.get("cycle_drawdown_max", 0.12))
    dd = _val(cycle_drawdown)
    if dd is None:
        add("cycle_drawdown", "持仓周期账户回撤（>=12%）", None, thr, ">=",
            triggered=False, available=False,
            note=f"账户净值未评估（{drawdown_source}）")
    else:
        note = f"净值口径：{drawdown_source}"
        add("cycle_drawdown", "持仓周期账户回撤（>=12%）", dd, thr, ">=",
            triggered=(dd >= thr), available=True, note=note)
        res.drawdown_available = True

    res.market_triggered = any(
        c.triggered for c in res.checks if c.key != "cycle_drawdown"
    )
    res.any_triggered = any(c.triggered for c in res.checks)
    return res
