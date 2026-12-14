"""市场宽度—趋势二元择时策略 V1.0。

子模块
    store      SQLite 存储（全A行情、复权、停牌、ST、状态、信号、事件）
    data       TuShare 数据同步与就绪校验（复用 etf159531.data_provider）
    universe   股票池过滤与 B20/B60/B120/DeltaB20 计算
    indicators 指数均线、区间收益、连续跌破天数
    risk       独立风险指标（宽度极弱、结构恶化、指数快跌、周期回撤）
    engine     二元仓位状态机（确定性逐日回放）
    account    真实账户单位净值读取（可选）
    report     Markdown / JSON 每日决策报告
"""
from __future__ import annotations

__all__ = ["store", "data", "universe", "indicators", "risk", "engine", "account", "report"]

VERSION = "1.0.0"
