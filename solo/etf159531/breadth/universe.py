"""股票池过滤与市场宽度计算。

过滤条件（全部按「历史时点」判断，禁止使用未来信息）：
- 上市不足 min_list_days 个交易日
- 已退市（delist_date <= 当日）
- 当日 ST / *ST（来自 namechange 历史名称区间）
- 当日停牌 / 零成交 / 行情不完整 / 复权因子缺失

宽度定义：收盘价（复权）高于各自 N 日均线的有效股票数 / 有效股票总数。
"""
from __future__ import annotations

import bisect
from typing import Optional

import numpy as np
import pandas as pd

from . import indicators

PANEL_COLS = [
    "trade_date", "b20", "b60", "b120", "delta_b20",
    "above20", "above60", "above120", "eligible_count", "daily_count",
    "index_close", "index_pct", "index_ma20", "index_ma60", "index_ma120",
    "index_exit_ma", "index_below_ma60", "index_consec_below_ma60",
    "index_ret5", "index_ret20", "etf_close", "etf_ret", "etf_fallback",
]


def _pivot(df: pd.DataFrame, value: str, dates: list[str],
           codes: list[str]) -> pd.DataFrame:
    if df is None or df.empty or value not in df.columns:
        return pd.DataFrame(np.nan, index=dates, columns=codes, dtype=float)
    p = df.pivot(index="trade_date", columns="ts_code", values=value)
    return p.reindex(index=dates, columns=codes)


def _as_bool_frame(matrix: np.ndarray, dates: list[str],
                   codes: list[str]) -> pd.DataFrame:
    return pd.DataFrame(matrix, index=dates, columns=codes, dtype=bool)


def _st_matrix(namechange: pd.DataFrame, dates: list[str], codes: list[str],
               calendar_days: list[str]) -> tuple[pd.DataFrame, int]:
    """由名称变更历史构造 ST 布尔矩阵（区间内为 True）。"""
    mat = np.zeros((len(dates), len(codes)), dtype=bool)
    if namechange is None or namechange.empty:
        return _as_bool_frame(mat, dates, codes), 0
    col = {c: i for i, c in enumerate(codes)}
    n_st_codes = 0
    seen = set()
    for row in namechange.itertuples(index=False):
        code = getattr(row, "ts_code")
        name = getattr(row, "name") or ""
        if "ST" not in str(name).upper() or code not in col:
            continue
        start = getattr(row, "start_date", None) or getattr(row, "ann_date", None)
        end = getattr(row, "end_date", None)
        if not start or str(start) in ("None", "nan", "NaT"):
            continue
        a = max(0, bisect.bisect_left(calendar_days, str(start)))
        b = len(calendar_days) if not end or str(end) in ("None", "nan", "NaT") \
            else bisect.bisect_left(calendar_days, str(end))
        if b <= a:
            continue
        # 映射到 panel 日期
        i0 = bisect.bisect_left(dates, calendar_days[a]) if a < len(calendar_days) else len(dates)
        i1 = len(dates) if b >= len(calendar_days) else bisect.bisect_left(dates, calendar_days[b])
        if i1 > i0:
            mat[i0:i1, col[code]] = True
            seen.add(code)
    n_st_codes = len(seen)
    return _as_bool_frame(mat, dates, codes), n_st_codes


def _calendar_index(calendar_days: list[str]) -> dict[str, int]:
    return {d: i for i, d in enumerate(calendar_days)}


def _listing_matrix(basic: pd.DataFrame, dates: list[str], codes: list[str],
                    calendar_days: list[str], min_list_days: int) -> tuple[np.ndarray, int]:
    """上市满 min_list_days 个交易日且尚未退市的布尔矩阵。"""
    cal = _calendar_index(calendar_days)
    date_pos = np.array([cal.get(d, -1) for d in dates], dtype=int)
    n = np.zeros((len(dates), len(codes)), dtype=bool)
    missing_list = 0
    meta = basic.set_index("ts_code") if not basic.empty else pd.DataFrame()
    for j, code in enumerate(codes):
        if meta.empty or code not in meta.index:
            missing_list += 1
            continue
        row = meta.loc[code]
        if isinstance(row, pd.DataFrame):
            row = row.iloc[0]
        list_date = str(row.get("list_date") or "")
        delist_date = row.get("delist_date")
        if not list_date or list_date in ("None", "nan", "NaT"):
            missing_list += 1
            continue
        if calendar_days and list_date < calendar_days[0]:
            # 日历起点之前已上市：视为已满足上市天数要求
            list_pos = -int(min_list_days) - 1
        else:
            list_pos = bisect.bisect_left(calendar_days, list_date)
        if list_pos >= len(calendar_days):
            continue
        delist_pos = None
        if delist_date and str(delist_date) not in ("None", "nan", "NaT"):
            delist_pos = cal.get(str(delist_date))
        ok = (date_pos >= list_pos + int(min_list_days))
        if delist_pos is not None:
            ok &= (date_pos < delist_pos)
        n[:, j] = ok
    return n, missing_list


def _suspend_matrix(suspend: pd.DataFrame, daily: pd.DataFrame,
                    dates: list[str], codes: list[str]) -> pd.DataFrame:
    """停牌矩阵：suspend_d 明确停牌 + 当日零成交。"""
    mat = np.zeros((len(dates), len(codes)), dtype=bool)
    col = {c: i for i, c in enumerate(codes)}
    dpos = {d: i for i, d in enumerate(dates)}
    if suspend is not None and not suspend.empty:
        s = suspend
        if "suspend_type" in s.columns:
            s = s[s["suspend_type"].fillna("S").astype(str).str.upper() == "S"]
        for row in s.itertuples(index=False):
            i = dpos.get(str(getattr(row, "trade_date")))
            j = col.get(getattr(row, "ts_code"))
            if i is not None and j is not None:
                mat[i, j] = True
    if daily is not None and not daily.empty:
        bad = daily[
            (daily["vol"].fillna(0) <= 0) | (daily["amount"].fillna(0) <= 0)
        ]
        for row in bad.itertuples(index=False):
            i = dpos.get(str(getattr(row, "trade_date")))
            j = col.get(getattr(row, "ts_code"))
            if i is not None and j is not None:
                mat[i, j] = True
    return _as_bool_frame(mat, dates, codes)


def _member_matrix(weights: pd.DataFrame, dates: list[str],
                   codes: list[str]) -> tuple[Optional[pd.DataFrame], int]:
    """按「最近一次已公布成分」构造历史成分矩阵（不使用未来成分）。"""
    if weights is None or weights.empty:
        return None, 0
    col = {c: i for i, c in enumerate(codes)}
    mat = np.zeros((len(dates), len(codes)), dtype=bool)
    w = weights.copy()
    w["trade_date"] = w["trade_date"].astype(str)
    w = w.sort_values("trade_date")
    weight_dates = sorted(w["trade_date"].unique().tolist())
    groups = {d: w.loc[w["trade_date"] == d, "con_code"].tolist() for d in weight_dates}
    for i, d in enumerate(dates):
        pos = bisect.bisect_right(weight_dates, d) - 1
        if pos < 0:
            continue
        js = [col[c] for c in groups[weight_dates[pos]] if c in col]
        if js:
            mat[i, js] = True
    return _as_bool_frame(mat, dates, codes), len(weight_dates)


def compute_panel(*, daily: pd.DataFrame, adj: pd.DataFrame, basic: pd.DataFrame,
                  namechange: pd.DataFrame, suspend: pd.DataFrame,
                  index_df: pd.DataFrame, etf_df: pd.DataFrame,
                  calendar_days: list[str], cfg: dict,
                  index_weight: Optional[pd.DataFrame] = None,
                  target_date: Optional[str] = None) -> tuple[pd.DataFrame, dict]:
    """由原始数据计算每日宽度面板。返回 (panel, quality)。"""
    quality: dict = {
        "ok": True, "errors": [], "warnings": [], "notes": [],
        "universe_mode": cfg.get("universe", {}).get("mode", "all_a"),
    }

    def err(msg: str) -> None:
        quality["ok"] = False
        quality["errors"].append(msg)

    def warn(msg: str) -> None:
        quality["warnings"].append(msg)

    if daily is None or daily.empty:
        err("全A股日线为空，无法计算市场宽度")
        return pd.DataFrame(columns=PANEL_COLS), quality

    d = daily.copy()
    d["trade_date"] = d["trade_date"].astype(str)
    cal_set = set(calendar_days)
    d = d[d["trade_date"].isin(cal_set)]
    dates = sorted(d["trade_date"].unique().tolist())
    if not dates:
        err("日线日期与交易日历无交集")
        return pd.DataFrame(columns=PANEL_COLS), quality

    if basic is None or basic.empty:
        err("stock_basic 为空，无法判断上市/退市")
        return pd.DataFrame(columns=PANEL_COLS), quality
    b = basic.copy()
    b["ts_code"] = b["ts_code"].astype(str)
    b = b.drop_duplicates("ts_code", keep="last")

    daily_codes = set(d["ts_code"].astype(str).unique())
    basic_codes = set(b["ts_code"].unique())
    codes = sorted(basic_codes & daily_codes)
    dropped_no_meta = daily_codes - basic_codes
    if dropped_no_meta:
        warn(f"{len(dropped_no_meta)} 只股票缺少基础信息，已从股票池剔除")
    if not codes:
        err("没有任何股票同时具备行情与基础信息")
        return pd.DataFrame(columns=PANEL_COLS), quality

    quality.update({
        "codes_basic": len(basic_codes),
        "codes_daily": len(daily_codes),
        "dates": len(dates),
    })

    # ---- 基础矩阵 ----
    d = d[d["ts_code"].isin(codes)]
    close = _pivot(d, "close", dates, codes).astype(float)
    vol = _pivot(d, "vol", dates, codes).astype(float)
    amount = _pivot(d, "amount", dates, codes).astype(float)
    adjf = _pivot(adj, "adj_factor", dates, codes).astype(float)
    daily_count = d.groupby("trade_date")["ts_code"].count().reindex(dates).fillna(0).astype(int)

    # ---- 过滤矩阵 ----
    min_list_days = int(cfg.get("universe", {}).get("min_list_days", 120))
    listed, missing_list = _listing_matrix(b, dates, codes, calendar_days, min_list_days)
    if missing_list:
        warn(f"{missing_list} 只股票缺少上市日期，已剔除")
    listed_df = _as_bool_frame(listed, dates, codes)

    excl = cfg.get("universe", {})
    if excl.get("exclude_st", True):
        st_df, n_st = _st_matrix(namechange, dates, codes, calendar_days)
        quality["st_codes"] = n_st
        if n_st == 0:
            warn("名称变更历史为空，ST 过滤可能不完整")
    else:
        st_df = _as_bool_frame(np.zeros_like(listed), dates, codes)

    if excl.get("exclude_suspended", True):
        susp_df = _suspend_matrix(suspend, d, dates, codes)
    else:
        susp_df = _as_bool_frame(np.zeros_like(listed), dates, codes)
    suspend_ratio = susp_df.to_numpy().sum() / max(susp_df.size, 1)
    quality["suspend_ratio"] = round(float(suspend_ratio), 6)
    if suspend_ratio > float(cfg.get("data", {}).get("suspend_ratio_warn", 0.2)):
        warn(f"停牌/零成交比例 {suspend_ratio:.1%} 偏高，请检查数据")

    complete = close.notna() & (close > 0) & vol.notna() & (vol > 0)
    complete &= amount.notna() & (amount > 0)
    if excl.get("require_adj", True):
        complete &= adjf.notna() & (adjf > 0)
    min_amount = float(excl.get("min_amount", 0) or 0)
    if min_amount > 0:
        complete &= amount.fillna(0) >= min_amount

    eligible = listed_df & ~st_df & ~susp_df & complete

    # 指数成分模式
    if quality["universe_mode"] == "index_members":
        members, n_weight_dates = _member_matrix(index_weight, dates, codes)
        if members is None:
            err("index_members 模式下缺少指数成分数据（index_weight），无法计算宽度")
        else:
            eligible &= members
            quality["index_weight_dates"] = n_weight_dates

    # ---- 复权收盘与宽度 ----
    close_adj = close * adjf
    windows = [int(w) for w in cfg.get("breadth", {}).get("windows", [20, 60, 120])]
    panel = pd.DataFrame({"trade_date": dates})
    for w in windows:
        ma = close_adj.rolling(w, min_periods=w).mean()
        valid = eligible & close_adj.notna() & ma.notna()
        above = valid & (close_adj > ma)
        v_count = valid.sum(axis=1).astype(int)
        a_count = above.sum(axis=1).astype(int)
        if w == 20:
            panel["above20"] = a_count.to_numpy()
        if w == 60:
            panel["above60"] = a_count.to_numpy()
        if w == 120:
            panel["above120"] = a_count.to_numpy()
        panel[f"b{w}"] = (a_count / v_count.replace(0, np.nan)).to_numpy()
        if w == 20:
            panel["eligible_count"] = v_count.to_numpy()
    panel["daily_count"] = daily_count.to_numpy()

    delta_window = int(cfg.get("breadth", {}).get("delta_window", 5))
    panel["delta_b20"] = panel["b20"] - panel["b20"].shift(delta_window)

    # ---- 指数特征 ----
    idx = indicators.compute_index_features(index_df, cfg)
    if idx.empty:
        err("中证2000 指数行情为空")
        for c in PANEL_COLS:
            if c not in panel.columns:
                panel[c] = np.nan
        return panel[PANEL_COLS], quality
    idx["trade_date"] = idx["trade_date"].astype(str)
    idx = idx.drop_duplicates("trade_date", keep="last")
    panel = panel.merge(idx, on="trade_date", how="left", validate="one_to_one")
    missing_idx = panel.loc[panel["index_close"].isna(), "trade_date"].tolist()
    if missing_idx:
        err(f"{len(missing_idx)} 个交易日缺少指数行情：{missing_idx[:5]}")

    # ---- ETF（模拟账户净值 / 执行参考） ----
    etf = etf_df.copy() if etf_df is not None and not etf_df.empty else pd.DataFrame()
    if etf.empty:
        warn("ETF 159531 行情为空，账户净值模拟将退化为指数收益")
        panel["etf_close"] = np.nan
        panel["etf_ret"] = panel["index_pct"]
        panel["etf_fallback"] = True
    else:
        etf["trade_date"] = etf["trade_date"].astype(str)
        etf = etf.sort_values("trade_date").drop_duplicates("trade_date", keep="last")
        etf["etf_close"] = etf["close"].astype(float)
        if "pct_chg" in etf.columns and etf["pct_chg"].notna().any():
            etf["etf_ret"] = etf["pct_chg"].astype(float) / 100.0
        else:
            etf["etf_ret"] = etf["etf_close"].pct_change()
        panel = panel.merge(etf[["trade_date", "etf_close", "etf_ret"]],
                            on="trade_date", how="left", validate="one_to_one")
        panel["etf_fallback"] = panel["etf_ret"].isna()
        n_fb = int(panel["etf_fallback"].sum())
        if n_fb:
            warn(f"{n_fb} 个交易日缺少 ETF 行情，净值模拟回退为指数收益")
            panel.loc[panel["etf_fallback"], "etf_ret"] = panel.loc[
                panel["etf_fallback"], "index_pct"
            ]
        panel["etf_ret"] = panel["etf_ret"].fillna(0.0)

    # ---- 质量指标 ----
    adj_missing = (close.notna() & (adjf.isna() | (adjf <= 0))).to_numpy()
    max_ratio = float(adj_missing.sum(axis=1).max() / max(len(codes), 1)) if len(codes) else 0.0
    quality["adj_missing_max_ratio"] = round(max_ratio, 6)
    if max_ratio > float(cfg.get("data", {}).get("adj_missing_max_ratio", 0.01)):
        err(f"复权因子缺失比例最高达 {max_ratio:.2%}，超过阈值")

    dc = panel["daily_count"].astype(float)
    quality["min_daily_count"] = int(dc.min()) if len(dc) else 0
    quality["median_daily_count"] = int(dc.median()) if len(dc) else 0

    # 日历缺口（仅提示）
    if dates:
        first, last = dates[0], dates[-1]
        expected = [x for x in calendar_days if first <= x <= last]
        missing = [x for x in expected if x not in set(dates)]
        quality["missing_calendar_days"] = missing
        if missing:
            warn(f"行情相对交易日历缺少 {len(missing)} 个交易日：{missing[:5]}")

    # 目标日检查
    if target_date:
        t = str(target_date)
        row = panel.loc[panel["trade_date"] == t]
        if row.empty:
            err(f"目标交易日 {t} 无宽度计算结果")
        else:
            r = row.iloc[0]
            need = ["b20", "b60", "delta_b20", "index_exit_ma", "index_ret5"]
            missing_fields = [c for c in need if pd.isna(r.get(c))]
            if missing_fields:
                has_hist = len(panel[panel["trade_date"] <= t])
                err(f"目标交易日 {t} 指标不完整（{', '.join(missing_fields)}），"
                    f"可用历史仅 {has_hist} 个交易日")
            min_count = int(cfg.get("data", {}).get("min_stock_count", 3000))
            if int(r.get("eligible_count") or 0) < min_count:
                err(f"目标交易日 {t} 有效股票数 {int(r.get('eligible_count') or 0)} "
                    f"少于阈值 {min_count}")

    panel = panel[[c for c in PANEL_COLS if c in panel.columns]]
    return panel.sort_values("trade_date").reset_index(drop=True), quality


def load_panel(store, cfg: dict, end_date: str,
               target_date: Optional[str] = None) -> tuple[pd.DataFrame, dict]:
    """从本地库读取窗口数据并计算宽度面板。"""
    end_date = str(end_date)
    cal = store.calendar(None, end_date)
    if cal is None or cal.empty:
        return pd.DataFrame(columns=PANEL_COLS), {
            "ok": False, "errors": ["交易日历为空"], "warnings": [], "notes": [],
        }
    cal = cal.copy()
    cal["cal_date"] = cal["cal_date"].astype(str)
    calendar_days = cal.loc[cal["is_open"].astype(int) == 1, "cal_date"].tolist()
    n = int(cfg.get("data", {}).get("history_trade_days", 320))
    window = [d for d in calendar_days if d <= end_date][-n:]
    if not window:
        return pd.DataFrame(columns=PANEL_COLS), {
            "ok": False, "errors": [f"{end_date} 之前没有交易日"], "warnings": [], "notes": [],
        }
    start = window[0]
    daily = store.load_daily_window(start, end_date)
    adj = store.load_adj_window(start, end_date)
    suspend = store.load_suspend_window(start, end_date)
    basic = store.load_basic()
    namechange = store.load_namechange()
    index_df = store.load_index_daily(start, end_date)
    etf_df = store.load_etf_daily(start, end_date)
    index_weight = None
    if cfg.get("universe", {}).get("mode", "all_a") == "index_members":
        code = cfg.get("universe", {}).get("index_members_code", "932000.CSI")
        index_weight = store.load_index_weight(code, start, end_date)
    return compute_panel(
        daily=daily, adj=adj, basic=basic, namechange=namechange,
        suspend=suspend, index_df=index_df, etf_df=etf_df,
        calendar_days=calendar_days, cfg=cfg,
        index_weight=index_weight, target_date=target_date,
    )
