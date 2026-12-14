"""SQLite 存储层：全A股行情 / 复权 / 停牌 / ST 名称变更 / 指数成分 / 状态与信号。

复用 etf159531.database.Database 的连接与 upsert 能力：
- 行情类表以 (ts_code, trade_date) 为主键，重复写入天然去重。
- 状态、信号、事件按日期/键覆盖写入，保证同一交易日重复执行结果一致。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Optional

import pandas as pd

from database import Database, _to_python

SCHEMA = """
CREATE TABLE IF NOT EXISTS stock_daily (
    ts_code     TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    open        REAL,
    high        REAL,
    low         REAL,
    close       REAL,
    pre_close   REAL,
    pct_chg     REAL,
    vol         REAL,
    amount      REAL,
    PRIMARY KEY (ts_code, trade_date)
);

CREATE TABLE IF NOT EXISTS stock_adj (
    ts_code     TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    adj_factor  REAL,
    PRIMARY KEY (ts_code, trade_date)
);

CREATE TABLE IF NOT EXISTS stock_suspend (
    ts_code     TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    suspend_type TEXT,
    suspend_timing TEXT,
    PRIMARY KEY (ts_code, trade_date)
);

CREATE TABLE IF NOT EXISTS stock_basic (
    ts_code      TEXT PRIMARY KEY,
    symbol       TEXT,
    name         TEXT,
    list_date    TEXT,
    delist_date  TEXT,
    list_status  TEXT,
    exchange     TEXT,
    updated_at   TEXT
);

CREATE TABLE IF NOT EXISTS stock_namechange (
    ts_code     TEXT NOT NULL,
    name        TEXT NOT NULL,
    start_date  TEXT,
    end_date    TEXT,
    ann_date    TEXT,
    PRIMARY KEY (ts_code, name, start_date)
);

CREATE TABLE IF NOT EXISTS index_weight (
    index_code  TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    con_code    TEXT NOT NULL,
    weight      REAL,
    PRIMARY KEY (index_code, trade_date, con_code)
);

CREATE TABLE IF NOT EXISTS breadth_signals (
    trade_date    TEXT PRIMARY KEY,
    generated_at  TEXT NOT NULL,
    signal        TEXT NOT NULL,
    position      REAL,
    target        REAL,
    executable    INTEGER NOT NULL,
    payload       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS breadth_events (
    event_id     TEXT PRIMARY KEY,
    event_type   TEXT NOT NULL,
    trigger_date TEXT,
    end_date     TEXT,
    reason       TEXT,
    payload      TEXT
);

CREATE TABLE IF NOT EXISTS breadth_state (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS breadth_nav (
    trade_date  TEXT NOT NULL,
    source      TEXT NOT NULL,
    nav         REAL,
    PRIMARY KEY (trade_date, source)
);

CREATE TABLE IF NOT EXISTS breadth_fetch_log (
    dataset     TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    fetched_at  TEXT,
    PRIMARY KEY (dataset, trade_date)
);

CREATE INDEX IF NOT EXISTS idx_sd_date ON stock_daily(trade_date);
CREATE INDEX IF NOT EXISTS idx_sa_date ON stock_adj(trade_date);
CREATE INDEX IF NOT EXISTS idx_ss_date ON stock_suspend(trade_date);
CREATE INDEX IF NOT EXISTS idx_sn_code ON stock_namechange(ts_code);
"""

DAILY_COLS = ["ts_code", "trade_date", "open", "high", "low", "close",
              "pre_close", "pct_chg", "vol", "amount"]
ADJ_COLS = ["ts_code", "trade_date", "adj_factor"]
SUSPEND_COLS = ["ts_code", "trade_date", "suspend_type", "suspend_timing"]
BASIC_COLS = ["ts_code", "symbol", "name", "list_date", "delist_date",
              "list_status", "exchange", "updated_at"]


class BreadthStore:
    """在 Database 之上增加全A股与策略状态表。"""

    def __init__(self, path: str | Path):
        self.db = Database(path)
        self.conn = self.db.conn
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # ------------------------------------------------------------ 生命周期
    def close(self) -> None:
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def _upsert(self, table: str, df: pd.DataFrame, cols: list[str], key: list[str]) -> int:
        if df is None or df.empty:
            return 0
        d = df.copy()
        for c in cols:
            if c not in d.columns:
                d[c] = None
        rows = [tuple(_to_python(r[c]) for c in cols) for _, r in d.iterrows()]
        placeholders = ",".join(["?"] * len(cols))
        updates = ",".join(f"{c}=excluded.{c}" for c in cols if c not in key)
        sql = (
            f"INSERT INTO {table} ({','.join(cols)}) VALUES ({placeholders}) "
            f"ON CONFLICT({','.join(key)}) DO UPDATE SET {updates}"
        )
        self.conn.executemany(sql, rows)
        self.conn.commit()
        return len(rows)

    # ------------------------------------------------------------ 写入
    def upsert_daily(self, df: pd.DataFrame) -> int:
        return self._upsert("stock_daily", df, DAILY_COLS, ["ts_code", "trade_date"])

    def upsert_adj(self, df: pd.DataFrame) -> int:
        return self._upsert("stock_adj", df, ADJ_COLS, ["ts_code", "trade_date"])

    def upsert_suspend(self, df: pd.DataFrame) -> int:
        return self._upsert("stock_suspend", df, SUSPEND_COLS, ["ts_code", "trade_date"])

    def upsert_basic(self, df: pd.DataFrame) -> int:
        return self._upsert("stock_basic", df, BASIC_COLS, ["ts_code"])

    def upsert_namechange(self, df: pd.DataFrame) -> int:
        cols = ["ts_code", "name", "start_date", "end_date", "ann_date"]
        return self._upsert("stock_namechange", df, cols,
                            ["ts_code", "name", "start_date"])

    def upsert_index_weight(self, df: pd.DataFrame, index_code: str) -> int:
        d = df.copy()
        d["index_code"] = index_code
        cols = ["index_code", "trade_date", "con_code", "weight"]
        return self._upsert("index_weight", d, cols,
                            ["index_code", "trade_date", "con_code"])

    def upsert_nav(self, df: pd.DataFrame, source: str) -> int:
        if df is None or df.empty:
            return 0
        d = df[["trade_date", "nav"]].copy()
        d["source"] = source
        d["trade_date"] = d["trade_date"].astype(str)
        return self._upsert("breadth_nav", d, ["trade_date", "source", "nav"],
                            ["trade_date", "source"])

    # ------------------------------------------------------------ 读取
    def _load(self, sql: str, params: list | tuple = ()) -> pd.DataFrame:
        df = pd.read_sql_query(sql, self.conn, params=params)
        for c in ("trade_date", "start_date", "end_date", "ann_date",
                  "list_date", "delist_date"):
            if c in df.columns:
                df[c] = df[c].astype(str).replace({"None": None, "nan": None, "NaT": None})
        return df

    def load_daily_window(self, start: str, end: str,
                          columns: str = "ts_code,trade_date,close,vol,amount") -> pd.DataFrame:
        sql = f"SELECT {columns} FROM stock_daily WHERE trade_date>=? AND trade_date<=? " \
              "ORDER BY trade_date ASC"
        return self._load(sql, [str(start), str(end)])

    def load_adj_window(self, start: str, end: str) -> pd.DataFrame:
        return self._load(
            "SELECT ts_code,trade_date,adj_factor FROM stock_adj "
            "WHERE trade_date>=? AND trade_date<=? ORDER BY trade_date ASC",
            [str(start), str(end)],
        )

    def load_suspend_window(self, start: str, end: str) -> pd.DataFrame:
        return self._load(
            "SELECT ts_code,trade_date,suspend_type FROM stock_suspend "
            "WHERE trade_date>=? AND trade_date<=? ORDER BY trade_date ASC",
            [str(start), str(end)],
        )

    def load_basic(self) -> pd.DataFrame:
        return self._load("SELECT * FROM stock_basic")

    def load_namechange(self, start: str | None = None) -> pd.DataFrame:
        if start:
            return self._load(
                "SELECT ts_code,name,start_date,end_date,ann_date FROM stock_namechange "
                "WHERE (end_date IS NULL OR end_date>=?) ORDER BY start_date ASC", [str(start)]
            )
        return self._load(
            "SELECT ts_code,name,start_date,end_date,ann_date FROM stock_namechange "
            "ORDER BY start_date ASC"
        )

    def load_index_weight(self, index_code: str, start: str, end: str) -> pd.DataFrame:
        return self._load(
            "SELECT index_code,trade_date,con_code,weight FROM index_weight "
            "WHERE index_code=? AND trade_date>=? AND trade_date<=? ORDER BY trade_date ASC",
            [index_code, str(start), str(end)],
        )

    # ------------------------------------------------------------ 覆盖度
    def dates_with_daily(self, start: str, end: str) -> set[str]:
        rows = self.conn.execute(
            "SELECT DISTINCT trade_date FROM stock_daily WHERE trade_date>=? AND trade_date<=?",
            (str(start), str(end)),
        ).fetchall()
        return {str(r[0]) for r in rows}

    def dates_with_adj(self, start: str, end: str) -> set[str]:
        rows = self.conn.execute(
            "SELECT DISTINCT trade_date FROM stock_adj WHERE trade_date>=? AND trade_date<=?",
            (str(start), str(end)),
        ).fetchall()
        return {str(r[0]) for r in rows}

    def count_daily_on(self, trade_date: str) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) FROM stock_daily WHERE trade_date=?", (str(trade_date),)
        ).fetchone()
        return int(row[0]) if row else 0

    def count_adj_on(self, trade_date: str) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) FROM stock_adj WHERE trade_date=?", (str(trade_date),)
        ).fetchone()
        return int(row[0]) if row else 0

    def latest_daily_date(self) -> Optional[str]:
        row = self.conn.execute("SELECT MAX(trade_date) FROM stock_daily").fetchone()
        return str(row[0]) if row and row[0] else None

    # ------------------------------------------------------------ 抓取记录
    def mark_fetched(self, dataset: str, trade_dates: Iterable[str]) -> None:
        rows = [(str(dataset), str(d)) for d in trade_dates]
        if not rows:
            return
        self.conn.executemany(
            "INSERT INTO breadth_fetch_log (dataset,trade_date,fetched_at) "
            "VALUES (?,?,datetime('now')) ON CONFLICT(dataset,trade_date) "
            "DO UPDATE SET fetched_at=excluded.fetched_at",
            rows,
        )
        self.conn.commit()

    def fetched_dates(self, dataset: str, start: str, end: str) -> set[str]:
        rows = self.conn.execute(
            "SELECT trade_date FROM breadth_fetch_log "
            "WHERE dataset=? AND trade_date>=? AND trade_date<=?",
            (str(dataset), str(start), str(end)),
        ).fetchall()
        return {str(r[0]) for r in rows}

    # ------------------------------------------------------------ 信号 / 状态 / 事件
    def upsert_signal(self, trade_date: str, generated_at: str, signal: str,
                      position: float, target: float, executable: bool,
                      payload: dict) -> None:
        self.conn.execute(
            "INSERT INTO breadth_signals "
            "(trade_date,generated_at,signal,position,target,executable,payload) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(trade_date) DO UPDATE SET "
            "generated_at=excluded.generated_at, signal=excluded.signal, "
            "position=excluded.position, target=excluded.target, "
            "executable=excluded.executable, payload=excluded.payload",
            (str(trade_date), generated_at, signal, _to_python(position),
             _to_python(target), int(bool(executable)),
             json.dumps(payload, ensure_ascii=False, allow_nan=False, default=str)),
        )
        self.conn.commit()

    def load_signal(self, trade_date: str) -> Optional[dict]:
        row = self.conn.execute(
            "SELECT * FROM breadth_signals WHERE trade_date=?", (str(trade_date),)
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["payload"] = json.loads(d["payload"])
        return d

    def list_signals(self, start: str | None = None, end: str | None = None,
                     limit: int = 500) -> pd.DataFrame:
        sql = "SELECT trade_date,generated_at,signal,position,target,executable " \
              "FROM breadth_signals WHERE 1=1"
        params: list = []
        if start:
            sql += " AND trade_date>=?"
            params.append(str(start))
        if end:
            sql += " AND trade_date<=?"
            params.append(str(end))
        sql += " ORDER BY trade_date ASC LIMIT ?"
        params.append(int(limit))
        return pd.read_sql_query(sql, self.conn, params=params)

    def upsert_events(self, events: Iterable[dict]) -> int:
        rows = list(events)
        if rows:
            self.conn.executemany(
                "INSERT INTO breadth_events "
                "(event_id,event_type,trigger_date,end_date,reason,payload) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT(event_id) DO UPDATE SET "
                "event_type=excluded.event_type, trigger_date=excluded.trigger_date, "
                "end_date=excluded.end_date, reason=excluded.reason, payload=excluded.payload",
                [(e["event_id"], e["event_type"], _to_python(e.get("trigger_date")),
                  _to_python(e.get("end_date")), e.get("reason"),
                  json.dumps(e.get("payload", {}), ensure_ascii=False, default=str))
                 for e in rows],
            )
        self.conn.commit()
        return len(rows)

    def load_events(self) -> pd.DataFrame:
        return pd.read_sql_query(
            "SELECT event_id,event_type,trigger_date,end_date,reason FROM breadth_events "
            "ORDER BY trigger_date ASC", self.conn
        )

    def save_state(self, as_of: str, state: dict) -> None:
        payload = dict(state)
        payload["as_of"] = str(as_of)
        self.conn.execute(
            "INSERT INTO breadth_state (key,value,updated_at) VALUES ('latest',?,datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (json.dumps(payload, ensure_ascii=False, allow_nan=False, default=str),),
        )
        self.conn.commit()

    def load_state(self) -> Optional[dict]:
        row = self.conn.execute(
            "SELECT value FROM breadth_state WHERE key='latest'"
        ).fetchone()
        return json.loads(row["value"]) if row else None

    def save_run(self, run_at: str, mode: str, target_date: str | None,
                 data_date: str | None, status: str, version: str,
                 message: str = "") -> int:
        return self.db.save_run(run_at, mode, target_date, data_date, status, version, message)

    def latest_index_date(self) -> Optional[str]:
        return self.db.latest_index_date()

    def latest_etf_date(self) -> Optional[str]:
        return self.db.latest_etf_date()

    def load_index_daily(self, start: str | None = None,
                         end: str | None = None) -> pd.DataFrame:
        return self.db.load_index_daily(start, end)

    def load_etf_daily(self, start: str | None = None,
                       end: str | None = None) -> pd.DataFrame:
        return self.db.load_etf_daily(start, end)

    def calendar(self, start: str | None = None, end: str | None = None) -> pd.DataFrame:
        return self.db.calendar(start, end)
