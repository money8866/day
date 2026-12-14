"""指数侧指标：均线、区间收益、连续跌破天数（纯函数，便于测试）。"""
from __future__ import annotations

import pandas as pd


def sma(series: pd.Series, window: int) -> pd.Series:
    """简单移动平均；窗口不足时返回 NaN（不使用不完整窗口）。"""
    return series.astype(float).rolling(int(window), min_periods=int(window)).mean()


def consecutive_true(flags: pd.Series) -> pd.Series:
    """返回截至当日连续为 True 的天数（False 处为 0）。"""
    f = flags.fillna(False).astype(bool).astype(int)
    groups = (f == 0).cumsum()
    return f.groupby(groups).cumsum().astype(int)


def compute_index_features(index_df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """由中证2000日线计算趋势指标。

    返回列：trade_date, index_close, index_pct, index_ma20/60/120,
    index_below_ma60, index_consec_below_ma60, index_ret5, index_ret20
    """
    if index_df is None or index_df.empty:
        return pd.DataFrame()
    d = index_df.sort_values("trade_date").reset_index(drop=True).copy()
    d["trade_date"] = d["trade_date"].astype(str)
    close = d["close"].astype(float)
    d["index_close"] = close
    if "pct_chg" in d.columns and d["pct_chg"].notna().any():
        d["index_pct"] = d["pct_chg"].astype(float) / 100.0
    else:
        d["index_pct"] = close.pct_change()

    windows = cfg.get("index_trend", {}).get("ma_windows", [20, 60, 120])
    for w in windows:
        d[f"index_ma{int(w)}"] = sma(close, int(w))

    exit_ma = int(cfg.get("index_trend", {}).get("exit_ma", 60))
    ma_col = f"index_ma{exit_ma}"
    if ma_col not in d.columns:
        d[ma_col] = sma(close, exit_ma)
    d["index_exit_ma"] = d[ma_col]
    d["index_below_ma60"] = (close < d["index_exit_ma"]).fillna(False)
    d["index_consec_below_ma60"] = consecutive_true(d["index_below_ma60"])
    d["index_ret5"] = close / close.shift(5) - 1.0
    d["index_ret20"] = close / close.shift(20) - 1.0
    return d[[
        "trade_date", "index_close", "index_pct",
        *[f"index_ma{int(w)}" for w in windows],
        "index_exit_ma", "index_below_ma60", "index_consec_below_ma60",
        "index_ret5", "index_ret20",
    ]]
