"""全A股数据同步：日线、复权因子、停牌、ST 名称变更、指数成分与就绪校验。

复用 etf159531.data_provider.TushareProvider 的限流、指数退避重试与交易日历，
只使用真实 TuShare 接口数据；任何缺失都显式记录，绝不用模拟值填补。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

import pandas as pd

from data_provider import (DataError, DataNotReady, DataPermissionError,
                           DataQualityError, TushareProvider, _fmt_date)
from settings import get_logger

from .store import BreadthStore

LOG = get_logger()

DAILY_FIELDS = "ts_code,trade_date,open,high,low,close,pre_close,pct_chg,vol,amount"
BASIC_FIELDS = "ts_code,symbol,name,list_date,delist_date,list_status,exchange"


@dataclass
class Readiness:
    """目标交易日是否可生成新信号。"""
    ready: bool
    message: str
    details: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"ready": self.ready, "message": self.message, **self.details}


class BreadthData(TushareProvider):
    """全A股数据同步器。"""

    def __init__(self, cfg: dict, store: BreadthStore, token: Optional[str] = None):
        super().__init__(cfg, store.db, token=token)
        self.store = store
        self.data_cfg = cfg.get("data", {})

    # ------------------------------------------------------------ 窗口
    def ensure_calendar(self):
        """覆盖父类：额外回补回测所需的历史日历（父类只取上一年）。"""
        today = datetime.now()
        need_end = f"{today.year}1231"
        need_start = str(self.data_cfg.get("calendar_start") or f"{today.year - 1}0101")
        cal = self.store.db.calendar(end_date=need_end)
        need = (cal.empty
                or str(cal["cal_date"].max()) < need_end
                or str(cal["cal_date"].min()) > need_start)
        if need:
            LOG.info("更新交易日历 %s ~ %s", need_start, need_end)
            self.update_calendar(need_start, need_end)
            cal = self.store.db.calendar()
        return cal

    def window_trade_days(self, end_date: str) -> list[str]:
        """返回截至 end_date 的最近 N 个交易日（含 Friday 等）。"""
        end_date = _fmt_date(end_date)
        n = int(self.data_cfg.get("history_trade_days", 320))
        start_natural = (datetime.strptime(end_date, "%Y%m%d")
                         - timedelta(days=int(n * 1.9) + 40)).strftime("%Y%m%d")
        days = self.trade_days(start_natural, end_date)
        if not days:
            raise DataNotReady(f"交易日历在 {start_natural}~{end_date} 无数据")
        return days[-n:]

    # ------------------------------------------------------------ 基础信息
    def sync_basic(self) -> int:
        frames = []
        for status in ("L", "D", "P"):
            df = self._call("stock_basic", exchange="", list_status=status,
                            fields=BASIC_FIELDS)
            if df is not None and not df.empty:
                df = df.copy()
                df["list_status"] = df.get("list_status", status)
                frames.append(df)
        if not frames:
            raise DataError("stock_basic 返回空数据，无法构建股票池")
        allb = pd.concat(frames, ignore_index=True)
        allb["list_status"] = allb["list_status"].fillna("")
        allb["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        n = self.store.upsert_basic(allb)
        LOG.info("stock_basic 写入 %d 条（含退市 %d 条）", n,
                 int((allb["list_status"] == "D").sum()))
        return n

    def sync_namechange(self, start_date: Optional[str] = None) -> int:
        """按年份分片拉取名称变更历史（接口单次最多 10000 行）。"""
        start = _fmt_date(start_date) or self.data_cfg.get("namechange_start", "20180101")
        end = datetime.now().strftime("%Y%m%d")
        frames = []
        y = int(start[:4])
        while y <= int(end[:4]):
            s = max(f"{y}0101", start)
            e = min(f"{y}1231", end)
            df = self._call("namechange", start_date=s, end_date=e,
                            fields="ts_code,name,start_date,end_date,ann_date")
            if df is not None and not df.empty:
                frames.append(df)
            y += 1
        if not frames:
            LOG.warning("namechange 返回空数据，ST 过滤将仅依赖当前名称")
            return 0
        alln = pd.concat(frames, ignore_index=True)
        for c in ("start_date", "end_date", "ann_date"):
            if c in alln.columns:
                alln[c] = alln[c].astype(str).replace({"None": None, "nan": None, "NaT": None})
        alln = alln.dropna(subset=["ts_code"])
        n = self.store.upsert_namechange(alln)
        LOG.info("namechange 写入 %d 条", n)
        return n

    def sync_index_weight(self, start_date: str, end_date: str) -> int:
        code = self.cfg.get("universe", {}).get("index_members_code", "932000.CSI")
        df = self._call("index_weight", index_code=code,
                        start_date=_fmt_date(start_date), end_date=_fmt_date(end_date))
        if df is None or df.empty:
            raise DataError(f"index_weight 未返回 {code} 的成分数据")
        n = self.store.upsert_index_weight(df, code)
        LOG.info("index_weight 写入 %d 条（%s）", n, code)
        return n

    # ------------------------------------------------------------ 行情
    def _fetch_daily(self, trade_date: str) -> pd.DataFrame:
        df = self._call("daily", trade_date=trade_date, fields=DAILY_FIELDS)
        if df is None or df.empty:
            return pd.DataFrame()
        df = df.copy()
        df["trade_date"] = df["trade_date"].astype(str)
        return df

    def _fetch_adj(self, trade_date: str) -> pd.DataFrame:
        df = self._call("adj_factor", trade_date=trade_date)
        if df is None or df.empty:
            return pd.DataFrame()
        df = df[["ts_code", "trade_date", "adj_factor"]].copy()
        df["trade_date"] = df["trade_date"].astype(str)
        return df

    def _fetch_suspend(self, trade_date: str) -> pd.DataFrame:
        df = self._call("suspend_d", trade_date=trade_date, suspend_type="S")
        if df is None or df.empty:
            return pd.DataFrame()
        df = df.copy()
        df["trade_date"] = df["trade_date"].astype(str)
        if "suspend_type" not in df.columns:
            df["suspend_type"] = "S"
        if "suspend_timing" not in df.columns:
            df["suspend_timing"] = None
        return df[["ts_code", "trade_date", "suspend_type", "suspend_timing"]]

    def sync_market(self, end_date: str, full: bool = False) -> dict:
        """同步截至 end_date 的窗口内股票行情。

        每次强制重取最近 incremental_trade_days 个交易日（覆盖数据修正），
        其余日期只补缺。首次运行（full=True）拉取整个窗口。
        """
        end_date = _fmt_date(end_date)
        window = self.window_trade_days(end_date)
        start_date = window[0]
        inc = int(self.data_cfg.get("incremental_trade_days", 10))
        recent = set(window[-inc:])

        have_daily = self.store.dates_with_daily(start_date, end_date)
        have_adj = self.store.dates_with_adj(start_date, end_date)
        fetch_daily = [d for d in window if full or d not in have_daily or d in recent]
        fetch_adj = [d for d in window if full or d not in have_adj or d in recent]

        fetched_susp = self.store.fetched_dates("suspend", start_date, end_date)
        fetch_susp = [d for d in window if full or d not in fetched_susp or d in recent]

        stats = {
            "start": start_date,
            "end": end_date,
            "trade_days": len(window),
            "daily_dates": len(fetch_daily),
            "adj_dates": len(fetch_adj),
            "suspend_dates": len(fetch_susp),
            "daily_rows": 0,
            "adj_rows": 0,
            "suspend_rows": 0,
            "failed_dates": [],
        }

        # ---- 个股日线 ----
        for i, d in enumerate(fetch_daily, 1):
            df = self._fetch_daily(d)
            if df.empty:
                stats["failed_dates"].append(d)
                LOG.warning("daily(%s) 返回空数据（可能尚未发布）", d)
                continue
            stats["daily_rows"] += self.store.upsert_daily(df)
            if i % 20 == 0 or i == len(fetch_daily):
                LOG.info("daily 同步进度 %d/%d（%s）", i, len(fetch_daily), d)

        # ---- 复权因子 ----
        for i, d in enumerate(fetch_adj, 1):
            df = self._fetch_adj(d)
            if df.empty:
                stats["failed_dates"].append(d)
                LOG.warning("adj_factor(%s) 返回空数据", d)
                continue
            stats["adj_rows"] += self.store.upsert_adj(df)
            if i % 20 == 0 or i == len(fetch_adj):
                LOG.info("adj_factor 同步进度 %d/%d", i, len(fetch_adj))

        # ---- 停牌（失败时降级为「缺失即视为无法交易」） ----
        try:
            for i, d in enumerate(fetch_susp, 1):
                df = self._fetch_suspend(d)
                if not df.empty:
                    stats["suspend_rows"] += self.store.upsert_suspend(df)
                self.store.mark_fetched("suspend", [d])
                if i % 40 == 0 or i == len(fetch_susp):
                    LOG.info("suspend_d 同步进度 %d/%d", i, len(fetch_susp))
        except DataPermissionError as exc:
            LOG.warning("suspend_d 无权限，停牌过滤将依赖零成交/缺失判断：%s", exc)
        except DataError as exc:
            LOG.warning("suspend_d 同步失败，保留已缓存数据：%s", exc)

        # ---- 指数与 ETF ----
        self.update_index(start_date, end_date)
        try:
            self.update_etf(end_date=end_date, full=(self.store.latest_etf_date() is None))
        except DataPermissionError:
            raise
        except DataError as exc:
            LOG.warning("ETF 行情同步失败（账户净值模拟将退化为指数收益）：%s", exc)

        LOG.info("市场数据同步完成：%s", stats)
        return stats

    # ------------------------------------------------------------ 就绪校验
    def check_ready(self, target: str) -> Readiness:
        cfg_data = self.data_cfg
        target = _fmt_date(target)
        min_count = int(cfg_data.get("min_stock_count", 3000))
        max_adj_missing = float(cfg_data.get("adj_missing_max_ratio", 0.01))

        n_daily = self.store.count_daily_on(target)
        n_adj = self.store.count_adj_on(target)
        detail = {"daily_count": n_daily, "adj_count": n_adj}

        if n_daily == 0:
            return Readiness(False, f"{target} 全A股日线尚未入库（接口未更新或非交易日）", detail)
        if n_daily < min_count:
            return Readiness(False, f"{target} 仅有 {n_daily} 只股票行情，少于阈值 {min_count}", detail)
        if n_adj == 0:
            return Readiness(False, f"{target} 复权因子缺失", detail)
        adj_missing = max(0.0, 1.0 - n_adj / max(n_daily, 1))
        detail["adj_missing_ratio"] = round(adj_missing, 6)
        if adj_missing > max_adj_missing:
            return Readiness(
                False,
                f"{target} 复权因子缺失比例 {adj_missing:.2%} 超过 {max_adj_missing:.2%}",
                detail,
            )

        idx = self.store.load_index_daily(target, target)
        if idx.empty or float(idx.iloc[0]["close"] or 0) <= 0:
            return Readiness(False, f"{target} 中证2000 指数行情缺失", detail)
        detail["index_close"] = float(idx.iloc[0]["close"])

        etf = self.store.load_etf_daily(target, target)
        if etf.empty or float(etf.iloc[0]["close"] or 0) <= 0:
            return Readiness(False, f"{target} ETF 159531 行情缺失，无法模拟账户净值", detail)
        detail["etf_close"] = float(etf.iloc[0]["close"])

        return Readiness(True, f"{target} 数据已就绪（{n_daily} 只股票）", detail)
