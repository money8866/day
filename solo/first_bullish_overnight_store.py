# -*- coding: utf-8 -*-
"""「首阳·温量·隔夜」（FirstBullishOvernight v1）信号快照 / 漏斗诊断 / 次日跟踪 存储

表结构（单库 D:\\mystock\\cache_daily\\first_bullish_overnight.db）：
  fbo_signal : 每日 14:50 首次信号 / 14:56 最终信号 / 盘中快照 / 预览（完整因子值+各项得分+市场环境+排名+形态+风险+状态+完整度）
  fbo_funnel : 每日过滤漏斗统计（各阶段数量 + 各条件淘汰数量及比例 + 分数段分布）
  fbo_track  : 次日行情跟踪回填（仅用于实盘信号跟踪，不参与当日选股决策）

设计对齐 nd2_store.py（快照 + 次日标签回填）的模式，独立成库，不与现有策略混表。
"""
import os
import json
import sqlite3
from datetime import datetime

from first_bullish_overnight_config import DATA_SOURCE, STRATEGY_VERSION


class FBOSnapshotStore:

    def __init__(self, db_path=None):
        self.db_path = db_path or DATA_SOURCE['fbo_db']
        d = os.path.dirname(self.db_path)
        if d and not os.path.isdir(d):
            try:
                os.makedirs(d, exist_ok=True)
            except Exception:
                pass
        self._init_tables()

    def _conn(self):
        return sqlite3.connect(self.db_path, timeout=15.0)

    def _init_tables(self):
        try:
            conn = self._conn()
            conn.execute('''
                CREATE TABLE IF NOT EXISTS fbo_signal (
                    trade_date          TEXT NOT NULL,
                    snapshot_type       TEXT NOT NULL,   -- first_1450 / final_1456 / latest / pool / update / preview
                    signal_time         TEXT,
                    ts_code             TEXT NOT NULL,
                    name                TEXT,
                    industry            TEXT,
                    mode                TEXT,            -- standard / extended
                    pattern             TEXT,            -- 主形态标签
                    pattern_tags        TEXT,
                    grade               TEXT,
                    signal_status       TEXT,
                    rank                INTEGER,
                    final_score         REAL,
                    base_score          REAL,
                    risk_penalty        REAL,
                    effective_weight    REAL,
                    data_completeness   TEXT,
                    market_score        REAL,
                    market_status       TEXT,
                    signal_price        REAL,
                    first_signal_time   TEXT,
                    first_price         REAL,
                    latest_price        REAL,
                    invalid_time        TEXT,
                    invalid_reason      TEXT,
                    risk_labels         TEXT,
                    reason              TEXT,
                    risk_note           TEXT,
                    factors_json        TEXT,
                    scores_json         TEXT,
                    degraded_json       TEXT,
                    relaxed_json        TEXT,
                    strategy_version    TEXT,
                    created_at          TEXT,
                    PRIMARY KEY (trade_date, snapshot_type, ts_code)
                )
            ''')
            conn.execute('''
                CREATE TABLE IF NOT EXISTS fbo_funnel (
                    trade_date          TEXT NOT NULL,
                    snapshot_type       TEXT NOT NULL,
                    created_at          TEXT,
                    funnel_json         TEXT,
                    market_json         TEXT,
                    PRIMARY KEY (trade_date, snapshot_type)
                )
            ''')
            conn.execute('''
                CREATE TABLE IF NOT EXISTS fbo_track (
                    trade_date          TEXT NOT NULL,
                    ts_code             TEXT NOT NULL,
                    entry_price         REAL,
                    next_trade_date     TEXT,
                    next_open           REAL,
                    next_open_ret       REAL,
                    next_0945_ret       REAL,
                    next_1000_ret       REAL,
                    next_1030_ret       REAL,
                    next_am_max_gain    REAL,
                    next_am_max_dd      REAL,
                    next_close          REAL,
                    next_close_ret      REAL,
                    hit_1               INTEGER,
                    hit_1_5             INTEGER,
                    hit_2               INTEGER,
                    hit_3               INTEGER,
                    source              TEXT,            -- minute5 / daily_degraded
                    updated_at          TEXT,
                    PRIMARY KEY (trade_date, ts_code)
                )
            ''')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_fbo_signal_date ON fbo_signal(trade_date)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_fbo_funnel_date ON fbo_funnel(trade_date)')
            conn.commit()
            conn.close()
        except Exception as e:
            print(f"⚠ [首阳隔夜] 快照表初始化失败: {e}")

    # ══════════════════════════════════════════
    # 快照保存
    # ══════════════════════════════════════════
    def save_snapshot(self, trade_date, snapshot_type, result, signal_time=None):
        """保存一份快照（标准候选 + 扩展候选）+ 漏斗 + 市场环境。
        返回写入的信号行数。"""
        now_str = signal_time or datetime.now().strftime('%H:%M:%S')
        created = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        rows = []
        for r in (result.get('candidates') or []):
            rows.append(r)
        for r in (result.get('extended') or []):
            rows.append(r)
        for r in (result.get('invalidated') or []):
            rows.append(r)
        market = result.get('market') or {}
        try:
            conn = self._conn()
            n = 0
            for r in rows:
                code = r.get('ts_code')
                if not code:
                    continue
                first = r.get('first_signal') or {}
                conn.execute('''
                    INSERT OR REPLACE INTO fbo_signal (
                        trade_date, snapshot_type, signal_time, ts_code, name, industry,
                        mode, pattern, pattern_tags, grade, signal_status, rank,
                        final_score, base_score, risk_penalty, effective_weight,
                        data_completeness, market_score, market_status, signal_price,
                        first_signal_time, first_price, latest_price, invalid_time,
                        invalid_reason, risk_labels, reason, risk_note,
                        factors_json, scores_json, degraded_json, relaxed_json,
                        strategy_version, created_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ''', (
                    trade_date, snapshot_type, now_str, code, r.get('name', ''), r.get('industry', ''),
                    r.get('mode', 'standard'), r.get('pattern_primary', ''), ','.join(r.get('pattern_tags') or []),
                    r.get('grade', ''), r.get('status', ''), r.get('rank'),
                    r.get('final_score'), r.get('base_score'), r.get('risk_penalty'),
                    r.get('eff_weight'), r.get('data_completeness', ''),
                    market.get('market_score'), market.get('status', ''),
                    r.get('P'),
                    first.get('time') or r.get('first_signal_time'),
                    first.get('price') if first.get('price') is not None else r.get('first_price'),
                    r.get('latest_price', r.get('P')),
                    r.get('invalid_time'), r.get('invalid_reason'),
                    ','.join(r.get('risk_labels') or []),
                    r.get('reason', ''), r.get('risk_note', ''),
                    json.dumps(r.get('factors') or {}, ensure_ascii=False, default=str),
                    json.dumps(r.get('scores') or {}, ensure_ascii=False, default=str),
                    json.dumps(r.get('degraded') or [], ensure_ascii=False, default=str),
                    json.dumps(r.get('relaxed') or [], ensure_ascii=False, default=str),
                    STRATEGY_VERSION, created,
                ))
                n += 1
            conn.commit()
            conn.close()
            return n
        except Exception as e:
            print(f"⚠ [首阳隔夜] 快照保存失败: {e}")
            return 0

    def save_funnel(self, trade_date, snapshot_type, funnel, market):
        try:
            conn = self._conn()
            conn.execute('''
                INSERT OR REPLACE INTO fbo_funnel (trade_date, snapshot_type, created_at, funnel_json, market_json)
                VALUES (?,?,?,?,?)
            ''', (
                trade_date, snapshot_type, datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                json.dumps(funnel, ensure_ascii=False, default=str),
                json.dumps(market, ensure_ascii=False, default=str),
            ))
            conn.commit()
            conn.close()
            return True
        except Exception as e:
            print(f"⚠ [首阳隔夜] 漏斗保存失败: {e}")
            return False

    # ══════════════════════════════════════════
    # 读取
    # ══════════════════════════════════════════
    def load_signals(self, trade_date, snapshot_type):
        try:
            conn = self._conn()
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                'SELECT * FROM fbo_signal WHERE trade_date=? AND snapshot_type=? ORDER BY rank',
                (trade_date, snapshot_type)).fetchall()
            conn.close()
            return [dict(r) for r in rows]
        except Exception as e:
            print(f"⚠ [首阳隔夜] 读取快照失败: {e}")
            return []

    def snapshot_dates(self, snapshot_types=('first_1450', 'final_1456')):
        try:
            conn = self._conn()
            ph = ','.join('?' * len(snapshot_types))
            rows = conn.execute(
                f'SELECT DISTINCT trade_date FROM fbo_signal WHERE snapshot_type IN ({ph}) ORDER BY trade_date',
                list(snapshot_types)).fetchall()
            conn.close()
            return [r[0] for r in rows]
        except Exception:
            return []

    # ══════════════════════════════════════════
    # 次日行情跟踪回填（实盘信号跟踪，不参与选股）
    # ══════════════════════════════════════════
    def pending_trade_dates(self):
        """有正式信号快照、但尚未回填次日跟踪的交易日"""
        out = []
        for d in self.snapshot_dates():
            try:
                conn = self._conn()
                done = conn.execute('SELECT COUNT(*) FROM fbo_track WHERE trade_date=?', (d,)).fetchone()[0]
                conn.close()
            except Exception:
                done = 0
            if not done:
                out.append(d)
        return out

    def backfill_tracking(self, trade_date, next_date=None, minute_provider=None, db_path=None):
        """回填 trade_date 的次日行情跟踪字段。

        数据源：
          · 次日日线（open/close 收益、兜底最高/最低）← 本地 daily_cache（现有缓存）
          · 次日 9:45 / 10:00 / 10:30 与上午最大涨跌 ← 东财 5 分钟线（现有行情通道）；缺失则降级为 daily_degraded
        返回回填条数。
        """
        try:
            conn = self._conn()
            conn.row_factory = sqlite3.Row
            # 取最终快照中的正式推荐（无最终快照则用首次信号），没有则取全部候选的首条
            rows = conn.execute(
                '''SELECT ts_code, signal_price, first_price, signal_status FROM fbo_signal
                   WHERE trade_date=? AND snapshot_type='final_1456' ''',
                (trade_date,)).fetchall()
            if not rows:
                rows = conn.execute(
                    '''SELECT ts_code, signal_price, first_price, signal_status FROM fbo_signal
                       WHERE trade_date=? AND snapshot_type='first_1450' ''',
                    (trade_date,)).fetchall()
            if not rows:
                conn.close()
                return 0
            formal = [r for r in rows if (r['signal_status'] or '') == '正式推荐']
            targets = formal or list(rows)
            conn.close()

            import pandas as pd
            db = db_path or DATA_SOURCE['stock_data_db']
            sconn = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
            if next_date is None:
                r = sconn.execute('SELECT MIN(trade_date) FROM daily_cache WHERE trade_date > ?', (trade_date,)).fetchone()
                next_date = r[0] if r else None
            if not next_date:
                sconn.close()
                return 0

            # 次日分钟（上午时点/上午高低）——分钟线 bar 日期为 'YYYY-MM-DD'
            next_date_iso = str(next_date)
            if len(next_date_iso) == 8 and next_date_iso.isdigit():
                next_date_iso = f"{next_date_iso[:4]}-{next_date_iso[4:6]}-{next_date_iso[6:]}"
            minute_map = {}
            if minute_provider is not None:
                try:
                    codes = [t['ts_code'] for t in targets]
                    minute_provider.prefetch(codes, None, replay_date=None)
                    for c in codes:
                        if hasattr(minute_provider, 'group_by_date'):
                            b5, _g = minute_provider.group_by_date(c)
                        else:
                            b5, _g = minute_provider.get_bars5(c)
                        day_bars = (b5 or {}).get(next_date_iso, [])
                        if day_bars:
                            minute_map[c] = day_bars
                except Exception:
                    pass

            now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            conn = self._conn()
            n = 0
            for t in targets:
                code = t['ts_code']
                entry = t['first_price'] or t['signal_price']
                if not entry or entry <= 0:
                    continue
                drow = sconn.execute(
                    'SELECT open, high, low, close FROM daily_cache WHERE ts_code=? AND trade_date=?',
                    (code, next_date)).fetchone()
                if not drow:
                    continue
                n_open, n_high, n_low, n_close = [float(x) for x in drow]
                if n_close <= 0:
                    continue
                open_ret = (n_open / entry - 1) * 100 if n_open > 0 else None
                close_ret = (n_close / entry - 1) * 100
                r0945 = r1000 = r1030 = None
                am_gain = am_dd = None
                source = 'daily_degraded'
                bars = minute_map.get(code)
                if bars:
                    def _at(hhmm):
                        px = None
                        for b in bars:
                            if b['t'] <= hhmm:
                                px = b['close']
                            else:
                                break
                        return px
                    p0945, p1000, p1030 = _at('09:45'), _at('10:00'), _at('10:30')
                    r0945 = (p0945 / entry - 1) * 100 if p0945 else None
                    r1000 = (p1000 / entry - 1) * 100 if p1000 else None
                    r1030 = (p1030 / entry - 1) * 100 if p1030 else None
                    am = [b for b in bars if b['t'] <= '11:30']
                    if am:
                        hi = max(b['high'] for b in am)
                        lo = min(b['low'] for b in am)
                        am_gain = (hi / entry - 1) * 100
                        am_dd = (lo / entry - 1) * 100
                        source = 'minute5'
                if am_gain is None:
                    # 降级：用全天最高/最低近似上午最大涨跌（标记 daily_degraded）
                    am_gain = (n_high / entry - 1) * 100 if n_high > 0 else None
                    am_dd = (n_low / entry - 1) * 100 if n_low > 0 else None
                hit = lambda x: (1 if (am_gain is not None and am_gain >= x) else 0)
                conn.execute('''
                    INSERT OR REPLACE INTO fbo_track (
                        trade_date, ts_code, entry_price, next_trade_date, next_open, next_open_ret,
                        next_0945_ret, next_1000_ret, next_1030_ret, next_am_max_gain, next_am_max_dd,
                        next_close, next_close_ret, hit_1, hit_1_5, hit_2, hit_3, source, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ''', (
                    trade_date, code, entry, next_date, n_open, open_ret,
                    r0945, r1000, r1030, am_gain, am_dd,
                    n_close, close_ret, hit(1.0), hit(1.5), hit(2.0), hit(3.0),
                    source, now_str,
                ))
                n += 1
            conn.commit()
            conn.close()
            sconn.close()
            return n
        except Exception as e:
            print(f"⚠ [首阳隔夜] 次日跟踪回填失败: {e}")
            return 0

    def load_track(self, trade_date=None):
        try:
            conn = self._conn()
            conn.row_factory = sqlite3.Row
            if trade_date:
                rows = conn.execute('SELECT * FROM fbo_track WHERE trade_date=? ORDER BY ts_code', (trade_date,)).fetchall()
            else:
                rows = conn.execute('SELECT * FROM fbo_track ORDER BY trade_date, ts_code').fetchall()
            conn.close()
            return [dict(r) for r in rows]
        except Exception:
            return []
