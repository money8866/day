# -*- coding: utf-8 -*-
"""首阳·温量·隔夜（FirstBullishOvernight v1）A股尾盘首阳隔夜选股策略引擎

策略逻辑：
  前期缩量蓄势 → 均线逐渐收敛 → 首根温和放量中阳线 → 突破短期压力位
  → 午后承接稳定 → 尾盘保持强势 → 次日冲高预期

本模块只做「选股 / 评分 / 排名 / 信号输出 / 信号记录」，不含自动交易、不含回测。
全部阈值/权重/时间窗口见 first_bullish_overnight_config.py。

数据源（全部复用项目现有数据源，不新增外部数据源）：
  · 日线/市值/复权：本地 stock_data.db（tushare 盘后缓存，与 w7 CacheReader 同库）
  · 股票基础信息（名称/行业/上市日）：stock_basic.csv
  · 实时行情：新浪批量行情 hq.sinajs.cn（与主程序 fetch_all_quotes 同源；主程序运行时复用其主题池 quotes）
  · 分钟线：东财 push2his kline（与主程序东财备用源同属东财行情通道）：
      - klt=1 当日 1 分钟线 → 分时承接因子（AFTERNOON_VWAP_RATIO / R1400 / R1430 / TAIL_*）
      - klt=5 近约 32 个交易日 5 分钟线 → VR5/VR20 历史同期分钟量 + 历史预览回放 + 次日跟踪
  · 概念板块：theme_stock_map_latest.json（主程序已加载的 stock_themes/theme_stocks 直接复用）

数据缺失原则：关键数据缺失不得默认为 0；缺失因子权重大满分会从有效满分中剔除并按有效权重归一化
（有效权重 < 85 仅观察）；分时承接核心数据缺失禁止正式推荐；所有降级均显式标记。
"""
from __future__ import annotations

import os
import sys
import json
import time
import sqlite3
import math
import argparse
import threading
import unicodedata
from collections import defaultdict, OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import numpy as np
import pandas as pd

import first_bullish_overnight_config as _config_mod

# 配置字典视图（引擎内部统一按 dict 取值；所有阈值来自 first_bullish_overnight_config.py）
DEFAULT = {k: getattr(_config_mod, k) for k in dir(_config_mod) if k.isupper()}
default_cfg = DEFAULT

# ════════════════════════════════════════════════════════════
# 通用工具
# ════════════════════════════════════════════════════════════
MARKET_AMOUNT_PROGRESS = (
    (0, 0.020), (5, 0.108), (10, 0.171), (15, 0.221), (20, 0.263),
    (30, 0.335), (45, 0.417), (60, 0.479), (75, 0.535),
    (90, 0.578), (105, 0.614), (120, 0.648),
    (135, 0.697), (150, 0.738), (165, 0.776), (180, 0.811),
    (195, 0.847), (210, 0.883), (225, 0.930), (240, 1.000),
)

KEY_FACTOR_FIELDS = [
    'RET5', 'RET20', 'RET60', 'POS60', 'AMP10', 'MA_SPREAD', 'MA20_SLOPE', 'VOL_CONTRACT',
    'VR5', 'VR20', 'AFTERNOON_VWAP_RATIO', 'R1400', 'TAIL_MDD', 'TAIL_CONTRIBUTION',
    'TAIL_VOL_RATIO', 'IND_R', 'IND_RANK', 'THEME_LIMIT_COUNT',
]


def _f(v):
    """安全浮点转换：None / NaN / 非数值 → None（不得默认为 0）"""
    try:
        if v is None:
            return None
        fv = float(v)
        if not math.isfinite(fv):
            return None
        return fv
    except (TypeError, ValueError):
        return None


def elapsed_trade_minutes(now):
    """开盘后已交易分钟数（0~240，午休 11:30~13:00 不计入）"""
    m = now.hour * 60 + now.minute + now.second / 60.0
    if m <= 9 * 60 + 30:
        return 0.0
    if m <= 11 * 60 + 30:
        return m - (9 * 60 + 30)
    if m <= 13 * 60:
        return 120.0
    if m <= 15 * 60:
        return 120.0 + (m - 13 * 60)
    return 240.0


def intraday_amount_progress(minutes):
    """按 U 型经验曲线线性插值出该时点累计成交额占比(0~1)（与主程序同口径）"""
    pts = MARKET_AMOUNT_PROGRESS
    if minutes <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if minutes <= x1:
            return y1 if x1 == x0 else y0 + (y1 - y0) * (minutes - x0) / (x1 - x0)
    return pts[-1][1]


def _hm(s):
    h, m = str(s).split(':')
    return int(h) * 60 + int(m)


def switch_of(now, cfg=None):
    """运行阶段：
    preview  非窗口时段（含手动/盘前/盘后）
    pool     14:30-14:44  初步扫描建候选池
    update   14:45-14:49  持续更新筛选结果
    formal   14:50-14:55  正式信号 & 实时更新排名/风险（14:56 之前）
    final    14:56        保存最终候选结果（14:56-14:56:59）
    closed   >=14:57      停止产生新的入场信号
    """
    cfg = cfg or DEFAULT
    tw = cfg['TIME_WINDOW']
    hm = now.hour * 60 + now.minute
    if hm < _hm(tw['pool_start']):
        return 'preview'
    if hm < _hm(tw['update_start']):
        return 'pool'
    if hm < _hm(tw['formal_start']):
        return 'update'
    if hm < _hm(tw['stop_new']):
        return 'final' if hm >= _hm(tw['formal_end']) else 'formal'
    return 'closed'


def phase_of(now, cfg=None, is_trading_day=True):
    """阶段判定（含交易日过滤）：非交易日一律 preview"""
    if not is_trading_day:
        return 'preview'
    return switch_of(now, cfg)


def _is_szsh(code):
    """沪深 A 股（主板/创业板/科创板），剔除北交所/新三板等"""
    code = str(code)
    if not code.endswith(('.SH', '.SZ')):
        return False
    if code.startswith(('8', '43', '83', '87', '92')):
        return False
    return True


def is_gem_or_star(ts_code):
    num = str(ts_code).split('.')[0]
    return num.startswith(('300', '301', '688', '689'))


def is_st_name(name):
    nm = str(name or '').upper()
    return ('ST' in nm) or ('退' in nm)


def limit_rate(ts_code, name, cfg=None):
    """涨跌停幅度（%）：主板 10 / 创业板·科创板 20 / 主板 ST 5 / 创业板·科创板 ST 20"""
    cfg = cfg or DEFAULT
    ft = cfg['FACTOR']
    st = is_st_name(name)
    if is_gem_or_star(ts_code):
        return ft['limit_rate_st_gem'] if st else ft['limit_rate_gem']
    return ft['limit_rate_st_main'] if st else ft['limit_rate_main']


def limit_prices(pre_close, ts_code, name, cfg=None):
    """由昨收反推涨停价/跌停价（按交易所四舍五入到分）"""
    rate = limit_rate(ts_code, name, cfg)
    up = round(float(pre_close) * (1 + rate / 100.0) + 1e-8, 2)
    dn = round(float(pre_close) * (1 - rate / 100.0) + 1e-8, 2)
    return up, dn


# ════════════════════════════════════════════════════════════
# 基础变量
# ════════════════════════════════════════════════════════════
def compute_base_vars(q, ts_code, name, cfg=None):
    """由实时行情计算基础变量：
    P/O/H/L/C1/V/AMT 及 R / OPEN_R / BODY / AMP / CLV / HIGH_DD / BODY_RATIO / VWAP / VWAP_DEV
    百分比均为百分数数值（3 表示 3%）。停牌/无效行情 valid=False。
    """
    cfg = cfg or DEFAULT
    c1 = _f(q.get('last_close')) or 0.0
    P = _f(q.get('price')) or 0.0
    O = _f(q.get('open')) or 0.0
    H = _f(q.get('high')) or 0.0
    L = _f(q.get('low')) or 0.0
    V = _f(q.get('vol')) or 0.0        # 股
    AMT = _f(q.get('amount')) or 0.0   # 元
    valid = (P > 0 and c1 > 0 and O > 0 and H > 0 and V > 0 and AMT > 0)
    b = {
        'ts_code': ts_code, 'name': name or q.get('name') or '',
        'C1': c1, 'P': P, 'O': O, 'H': H, 'L': L,
        'V_shares': V, 'V_hand': V / 100.0, 'AMT': AMT,
        'AMT_YI': (AMT / 1e8) if AMT else None, 'valid': valid,
        'suspended': (P <= 0),
    }
    if not valid:
        for k in ('R', 'OPEN_R', 'BODY', 'AMP', 'CLV', 'HIGH_DD', 'BODY_RATIO', 'VWAP', 'VWAP_DEV'):
            b[k] = None
        b.update({
            'limit_up_price': None, 'limit_down_price': None,
            'at_limit_up': False, 'at_limit_down': False,
            'touched_limit': False, 'limit_touch_fade': None, 'limit_touch_unsealed': False,
        })
        return b
    R = (P / c1 - 1) * 100
    OPEN_R = (O / c1 - 1) * 100
    BODY = (P / O - 1) * 100
    AMP = (H - L) / c1 * 100
    CLV = (P - L) / (H - L) if H > L else (1.0 if P >= H else 0.0)
    HIGH_DD = (H - P) / H * 100 if H > 0 else None
    BODY_RATIO = (P - O) / (H - L) if H > L else 0.0
    VWAP = AMT / V if V > 0 else None
    VWAP_DEV = (P / VWAP - 1) * 100 if VWAP else None
    up, dn = limit_prices(c1, ts_code, b['name'], cfg)
    at_up = P >= up - 0.005
    at_dn = P <= dn + 0.005
    touched = H >= up - 0.005
    fade = ((up - P) / up * 100) if touched else None
    b.update({
        'R': R, 'OPEN_R': OPEN_R, 'BODY': BODY, 'AMP': AMP, 'CLV': CLV, 'HIGH_DD': HIGH_DD,
        'BODY_RATIO': BODY_RATIO, 'VWAP': VWAP, 'VWAP_DEV': VWAP_DEV,
        'limit_up_price': up, 'limit_down_price': dn,
        'at_limit_up': bool(at_up), 'at_limit_down': bool(at_dn),
        'touched_limit': bool(touched), 'limit_touch_fade': fade,
        'limit_touch_unsealed': bool(touched and not at_up),
    })
    return b


# ════════════════════════════════════════════════════════════
# 本地日线上下文
# ════════════════════════════════════════════════════════════
class DailyContext:
    """本地日线/基础信息上下文（严格 as of before_date 之前最近交易日，不含未来数据）"""

    def __init__(self, before_date, cfg=None):
        cfg = cfg or DEFAULT
        self.cfg = cfg
        ds = cfg['DATA_SOURCE']
        self.before_date = str(before_date)
        self.db_path = ds['stock_data_db']
        self.conn = sqlite3.connect(f'file:{self.db_path}?mode=ro', uri=True)
        self.dates = [r[0] for r in self.conn.execute(
            "SELECT DISTINCT trade_date FROM daily_cache WHERE trade_date < ? ORDER BY trade_date",
            (self.before_date,)).fetchall()]
        if not self.dates:
            raise RuntimeError(f"daily_cache 无 {self.before_date} 之前的数据")
        self.ref_date = self.dates[-1]
        # 基础信息（名称 / 行业 / 上市日）
        try:
            basic = pd.read_csv(ds['stock_basic_csv'], dtype={'ts_code': str, 'list_date': str})
            self.basic = basic.drop_duplicates('ts_code').set_index('ts_code')
        except Exception:
            self.basic = pd.DataFrame(columns=['name', 'industry', 'list_date'])
        self.name_of = self.basic['name'].to_dict() if 'name' in self.basic else {}
        self.industry_of = {}
        if 'industry' in self.basic:
            for k, v in self.basic['industry'].to_dict().items():
                self.industry_of[k] = v.strip() if isinstance(v, str) and v.strip() else None
        self.list_date_of = self.basic['list_date'].to_dict() if 'list_date' in self.basic else {}
        # 参考日（T-1）基础指标与日线
        self.basic_ref = pd.read_sql_query(
            "SELECT ts_code, circ_mv, turnover_rate FROM daily_basic_cache WHERE trade_date=?",
            self.conn, params=(self.ref_date,))
        self.prev_daily = pd.read_sql_query(
            "SELECT ts_code, open, high, low, close, pre_close, pct_chg, vol, amount "
            "FROM daily_cache WHERE trade_date=?", self.conn, params=(self.ref_date,))
        self.circ_mv_of = {}
        for c, v in zip(self.basic_ref.ts_code, self.basic_ref.circ_mv):
            fv = _f(v)
            if fv is not None:
                self.circ_mv_of[str(c)] = fv
        self.prev_close_of = {}
        for c, v in zip(self.prev_daily.ts_code, self.prev_daily.close):
            fv = _f(v)
            if fv is not None:
                self.prev_close_of[str(c)] = fv
        self.ref_codes = sorted(set(
            str(c) for c in self.prev_daily.ts_code if _is_szsh(str(c))))
        self._date_arr = np.array(self.dates, dtype=object)
        self.ret3_of = self._compute_ret3_map()
        self.prev_limit_up = self._compute_prev_limit_up()

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass

    def list_days(self, ts_code):
        """截至 T-1 的上市交易日数（以交易日历计）"""
        ld = self.list_date_of.get(ts_code)
        if not ld:
            return None
        try:
            ld = str(ld)[:8]
            idx = int(np.searchsorted(self._date_arr, ld, side='left'))
            return len(self.dates) - idx
        except Exception:
            return None

    def _compute_ret3_map(self):
        """行业近3日涨幅用：所有个股 T-1 相对 T-4 的复权涨幅（%）"""
        if len(self.dates) < 4:
            return {}
        d0, d1 = self.dates[-4], self.dates[-1]
        q = """SELECT d.ts_code, d.trade_date, d.close, a.adj_factor
               FROM daily_cache d
               LEFT JOIN adj_factor_cache a ON a.ts_code=d.ts_code AND a.trade_date=d.trade_date
               WHERE d.trade_date IN (?, ?)"""
        try:
            df = pd.read_sql_query(q, self.conn, params=(d0, d1))
        except Exception:
            return {}
        if df.empty:
            return {}
        df['close'] = pd.to_numeric(df['close'], errors='coerce')
        df['adj_factor'] = pd.to_numeric(df['adj_factor'], errors='coerce')
        out = {}
        for code, g in df.groupby('ts_code'):
            if len(g) < 2:
                continue
            g = g.sort_values('trade_date')
            c0, c1 = _f(g['close'].iloc[0]), _f(g['close'].iloc[-1])
            a0, a1 = _f(g['adj_factor'].iloc[0]), _f(g['adj_factor'].iloc[-1])
            if not c0 or not c1 or c0 <= 0 or c1 <= 0:
                continue
            if not a0 or not a1 or a0 <= 0 or a1 <= 0:
                a0 = a1 = 1.0
            out[str(code)] = (c1 * a1 / (c0 * a0) - 1) * 100
        return out

    def _compute_prev_limit_up(self):
        """T-1 收盘涨停股票集合（供市场环境 M4 使用）"""
        out = set()
        for r in self.prev_daily.itertuples(index=False):
            code = str(r.ts_code)
            if not _is_szsh(code):
                continue
            pre = _f(r.pre_close)
            cl = _f(r.close)
            if not pre or not cl or pre <= 0:
                continue
            up, _ = limit_prices(pre, code, self.name_of.get(code, ''), self.cfg)
            if cl >= up - 0.005:
                out.add(code)
        return out

    def load_bars(self, codes, chunk=400):
        """批量加载指定股票的历史日线（< before_date，最近 history_bars+ 根）"""
        codes = sorted(set(codes or []))
        if not codes:
            return {}
        hb = int(self.cfg['DATA_SOURCE']['history_bars'])
        start = self.dates[max(0, len(self.dates) - hb - 5)]
        out = {}
        for i in range(0, len(codes), chunk):
            batch = codes[i:i + chunk]
            ph = ','.join('?' * len(batch))
            q = f"""SELECT d.ts_code, d.trade_date, d.open, d.high, d.low, d.close, d.pre_close,
                           d.pct_chg, d.vol, b.turnover_rate, b.circ_mv, a.adj_factor
                    FROM daily_cache d
                    LEFT JOIN daily_basic_cache b ON b.ts_code=d.ts_code AND b.trade_date=d.trade_date
                    LEFT JOIN adj_factor_cache a ON a.ts_code=d.ts_code AND a.trade_date=d.trade_date
                    WHERE d.trade_date >= ? AND d.trade_date < ? AND d.ts_code IN ({ph})
                    ORDER BY d.ts_code, d.trade_date"""
            try:
                df = pd.read_sql_query(q, self.conn, params=[start, self.before_date] + batch)
            except Exception:
                continue
            if df.empty:
                continue
            for col in ('open', 'high', 'low', 'close', 'pre_close', 'pct_chg', 'vol', 'adj_factor'):
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col], errors='coerce')
            for code, g in df.groupby('ts_code', sort=False):
                out[str(code)] = g.reset_index(drop=True)
        return out

    def replay_quotes(self, replay_date):
        """历史预览：用 replay_date 当日日线模拟收盘行情（收盘口径，不含未来数据）"""
        df = pd.read_sql_query(
            "SELECT ts_code, open, high, low, close, pre_close, pct_chg, vol, amount "
            "FROM daily_cache WHERE trade_date=?", self.conn, params=(str(replay_date),))
        out = {}
        for r in df.itertuples(index=False):
            code = str(r.ts_code)
            if not _is_szsh(code):
                continue
            pre = _f(r.pre_close)
            px = _f(r.close)
            if pre is None or pre <= 0 or px is None or px <= 0:
                continue
            vol_hand = _f(r.vol) or 0.0
            amt_k = _f(r.amount) or 0.0
            out[code] = {
                'name': self.name_of.get(code, ''), 'price': px, 'last_close': pre,
                'open': _f(r.open) or 0.0, 'high': _f(r.high) or 0.0, 'low': _f(r.low) or 0.0,
                'vol': vol_hand * 100.0, 'amount': amt_k * 1000.0,
                'pct_chg': (px / pre - 1) * 100, 'qdate': str(replay_date),
            }
        return out


# ════════════════════════════════════════════════════════════
# 历史因子（不含今日；复权口径与当前价格可比）
# ════════════════════════════════════════════════════════════
def _sma(arr, w):
    n = len(arr)
    out = np.full(n, np.nan)
    if n < w:
        return out
    cs = np.cumsum(np.insert(np.nan_to_num(arr, nan=0.0), 0, 0.0))
    out[w - 1:] = (cs[w:] - cs[:-w]) / w
    return out


def compute_history_features(ts_code, df, q_c1, name, cfg=None):
    """基于截至 T-1 的日线计算历史因子（严格不含今日数据）。

    df: 升序日线 DataFrame（open/high/low/close/pre_close/pct_chg/vol/adj_factor）
    q_c1: 今日昨收（交易所除权口径）；若与复权昨收不一致 → 判定除权除息并缩放历史，保证与今日价格可比
    返回特征 dict；不足 61 根时 hist_ok=False，长周期因子置 None（不得错算）。
    """
    cfg = cfg or DEFAULT
    ft = cfg['FACTOR']
    out = {'hist_bars': 0, 'hist_ok': False}
    if df is None or len(df) == 0:
        return out
    o = pd.to_numeric(df['open'], errors='coerce').to_numpy(float)
    h = pd.to_numeric(df['high'], errors='coerce').to_numpy(float)
    l = pd.to_numeric(df['low'], errors='coerce').to_numpy(float)
    c = pd.to_numeric(df['close'], errors='coerce').to_numpy(float)
    pc = pd.to_numeric(df['pre_close'], errors='coerce').to_numpy(float)
    pct = pd.to_numeric(df['pct_chg'], errors='coerce').to_numpy(float)
    v = pd.to_numeric(df['vol'], errors='coerce').to_numpy(float)
    n = len(c)
    out['hist_bars'] = n

    if 'adj_factor' in df.columns:
        adjf = pd.to_numeric(df['adj_factor'], errors='coerce').ffill().bfill()
    else:
        adjf = pd.Series(np.nan, index=df.index)
    if adjf.isna().all() or _f(adjf.iloc[-1]) is None or _f(adjf.iloc[-1]) <= 0:
        adj = np.ones(n)
    else:
        adj = adjf.to_numpy(float) / float(adjf.iloc[-1])
    adjc, adjh, adjl = c * adj, h * adj, l * adj
    # 今日除权除息检测：pre_close 与调整后昨收不一致 → 历史整体缩放
    c1 = _f(q_c1)
    if c1 and c1 > 0 and adjc[-1] > 0:
        if abs(c1 / adjc[-1] - 1) > float(ft['is_ex_rights_tol']):
            sc = c1 / adjc[-1]
            adjc, adjh, adjl = adjc * sc, adjh * sc, adjl * sc

    out['hist_ok'] = bool(n >= int(ft['min_history_bars']))
    if n >= ft['ret5_lag'] and adjc[-ft['ret5_lag']] > 0:
        out['RET5'] = float((adjc[-1] / adjc[-ft['ret5_lag']] - 1) * 100)
    if n >= ft['ret20_lag'] and adjc[-ft['ret20_lag']] > 0:
        out['RET20'] = float((adjc[-1] / adjc[-ft['ret20_lag']] - 1) * 100)
    if n >= ft['ret60_lag'] and adjc[-ft['ret60_lag']] > 0:
        out['RET60'] = float((adjc[-1] / adjc[-ft['ret60_lag']] - 1) * 100)
    if n >= ft['ret3_lag'] and adjc[-ft['ret3_lag']] > 0:
        out['RET3_PREV'] = float((adjc[-1] / adjc[-ft['ret3_lag']] - 1) * 100)

    # 首阳因子：过去 N 日「涨幅≥3% 且收盘>开盘」的数量（用交易所 pct_chg 与原始开收盘）
    def _bull_count(k):
        if n < k:
            return None
        seg_pct, seg_c, seg_o = pct[-k:], c[-k:], o[-k:]
        ok = np.isfinite(seg_pct) & np.isfinite(seg_c) & np.isfinite(seg_o)
        return int(np.sum(ok & (seg_pct >= ft['first_bull_pct'] - 1e-9) & (seg_c > seg_o)))

    out['FIRST_BULL_5'] = _bull_count(5)
    out['FIRST_BULL_3'] = _bull_count(3)
    k10 = int(ft['bull10_win'])
    if n >= k10:
        ok = np.isfinite(pct[-k10:]) & np.isfinite(c[-k10:]) & np.isfinite(o[-k10:])
        out['BULL_COUNT_10'] = int(np.sum(ok & (pct[-k10:] >= ft['bull10_pct'] - 1e-9) & (c[-k10:] > o[-k10:])))

    # 收盘涨停检测（按板块涨跌停规则由昨收反推涨停价）
    rate = limit_rate(ts_code, name, cfg)
    lp = np.round(pc * (1 + rate / 100.0) + 1e-8, 2)
    is_lu = np.isfinite(lp) & (lp > 0) & np.isfinite(c) & (c >= lp - 0.005)
    lu_win = int(cfg['HARD_FILTER']['limit_up_lookback'])
    if n >= lu_win:
        out['LIMIT_UP_RECENT'] = int(np.sum(is_lu[-lu_win:]))
    out['LIMIT_UP_PREV'] = bool(is_lu[-1])

    hw = int(ft['high_low_win'])
    if n >= hw:
        out['HIGH60'] = float(np.max(adjh[-hw:]))
        out['LOW60'] = float(np.min(adjl[-hw:]))
    aw = int(ft['amp_win'])
    if n >= aw:
        hi, lo = float(np.max(adjh[-aw:])), float(np.min(adjl[-aw:]))
        if lo > 0:
            out['AMP10'] = (hi / lo - 1) * 100

    ma5, ma10, ma20, ma60 = _sma(adjc, 5), _sma(adjc, 10), _sma(adjc, 20), _sma(adjc, 60)
    out['MA5'], out['MA10'] = _f(ma5[-1]), _f(ma10[-1])
    out['MA20'], out['MA60'] = _f(ma20[-1]), _f(ma60[-1])
    if all(x is not None and x > 0 for x in (out['MA5'], out['MA10'], out['MA20'])):
        arr = np.array([out['MA5'], out['MA10'], out['MA20']])
        out['MA_SPREAD'] = float((arr.max() / arr.min() - 1) * 100)
    if n >= 26 and np.isfinite(ma20[-1]) and np.isfinite(ma20[-6]) and ma20[-6] > 0:
        out['MA20_SLOPE'] = float((ma20[-1] / ma20[-6] - 1) * 100)
    if n >= 20 and np.isfinite(v[-20:]).all():
        out['VOL_MA5'] = float(np.mean(v[-5:]))
        out['VOL_MA20'] = float(np.mean(v[-20:]))
        if out['VOL_MA20'] and out['VOL_MA20'] > 0:
            out['VOL_CONTRACT'] = out['VOL_MA5'] / out['VOL_MA20']
    if n >= 4:
        out['THREE_UP_GAIN'] = bool(
            np.all(c[-3:] > o[-3:]) and np.isfinite(adjc[-4]) and (adjc[-1] / adjc[-4] - 1) * 100 > 5.0)
    if n >= 60 and out.get('MA20') is not None and out.get('MA60') is not None:
        out['MA20_GT_MA60'] = bool(out['MA20'] > out['MA60'])
    ddw = int(ft['pattern_b_dd_win'])
    if n >= ddw + 1 and adjc[-1] > 0:
        hi7 = float(np.max(adjh[-(ddw + 1):-1]))
        out['PB_DD'] = (hi7 / adjc[-1] - 1) * 100
    if n >= 10 and np.isfinite(v[-10:]).all():
        out['VOL_B_SHRINK'] = bool(np.mean(v[-3:]) < np.mean(v[-10:]))
    if n >= 20 and np.isfinite(ma20[-5:]).all():
        out['LOW5_KEEP_MA20'] = bool(np.all(adjc[-5:] >= float(ft['pattern_b_low5_ma20_keep']) * ma20[-5:]))

    # 实时均线/突破所需尾部序列（调整后价格，与今日价格可比）
    out['_adjc20'] = [float(x) for x in adjc[-20:]]
    out['_adjh5'] = [float(x) for x in adjh[-5:]]
    out['_adjc10'] = [float(x) for x in adjc[-10:]]
    return out


def compute_today_factors(h, P):
    """含今日实时价 P 的因子：POS60 / BIAS20 / 实时均线 / 突破 / MA_ABOVE"""
    out = {}
    if not h or P is None or P <= 0:
        return out
    high60, low60 = _f(h.get('HIGH60')), _f(h.get('LOW60'))
    if high60 is not None and low60 is not None and high60 > low60:
        out['POS60'] = (P - low60) / (high60 - low60)
    adjc20 = h.get('_adjc20') or []
    if len(adjc20) >= 19:
        out['MA5_RT'] = (sum(adjc20[-4:]) + P) / 5.0
        out['MA10_RT'] = (sum(adjc20[-9:]) + P) / 10.0
        out['MA20_RT'] = (sum(adjc20) + P) / 20.0
        if out['MA20_RT'] > 0:
            out['BIAS20'] = (P / out['MA20_RT'] - 1) * 100
    adjh5 = h.get('_adjh5') or []
    if adjh5:
        hi5 = max(adjh5)
        out['BREAK5'] = bool(P > hi5)
        if hi5 > 0:
            out['BREAK_DIST'] = (P / hi5 - 1) * 100
    adjc10 = h.get('_adjc10') or []
    if adjc10:
        out['BREAK10'] = bool(P > max(adjc10))
    if all(k in out for k in ('MA5_RT', 'MA10_RT', 'MA20_RT')):
        out['MA_ABOVE'] = bool(P > out['MA5_RT'] and P > out['MA10_RT'] and P > out['MA20_RT'])
        out['ABOVE_MA5'] = bool(P > out['MA5_RT'])
        out['ABOVE_MA5_10'] = bool(P > out['MA5_RT'] and P > out['MA10_RT'])
    return out


# ════════════════════════════════════════════════════════════
# 实时行情（新浪批量，与主程序同源）
# ════════════════════════════════════════════════════════════
def _to_sina(ts_code):
    num, mkt = ts_code.split('.')
    return ('sh' if mkt == 'SH' else 'sz') + num


def _from_sina(sina_code):
    if sina_code.startswith('sh'):
        return sina_code[2:] + '.SH'
    if sina_code.startswith('sz'):
        return sina_code[2:] + '.SZ'
    return sina_code


def fetch_sina_quotes(codes_ts, cfg=None):
    """新浪批量行情（hq.sinajs.cn，与主程序 fetch_all_quotes 同源同字段）
    返回 {ts_code: {name, price, last_close, open, high, low, vol(股), amount(元), pct_chg}}；
    停牌/无效行情保留在结果中（price=0, suspended=True），供漏斗「停牌」剔除统计。
    """
    import requests
    cfg = cfg or DEFAULT
    ds = cfg['DATA_SOURCE']
    codes = [c for c in codes_ts if _is_szsh(c)]
    if not codes:
        return {}
    batch = int(ds['sina_batch'])
    batches = [codes[i:i + batch] for i in range(0, len(codes), batch)]
    headers = {'Referer': 'https://finance.sina.com.cn',
               'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}

    def _worker(chunk):
        res = {}
        url = ds['sina_url'] + ','.join(_to_sina(c) for c in chunk)
        try:
            r = requests.get(url, headers=headers, timeout=ds['sina_timeout'])
            r.encoding = 'gbk'
            txt = r.text
        except Exception:
            return res
        for line in txt.strip().split('\n'):
            if '="' not in line:
                continue
            try:
                var, val = line.split('="', 1)
                val = val.rstrip('";')
                sc = var.replace('var hq_str_', '').strip()
                f = val.split(',')
                if len(f) < 10:
                    continue
                name = f[0]
                open_ = float(f[1] or 0)
                pre = float(f[2] or 0)
                price = float(f[3] or 0)
                high = float(f[4] or 0)
                low = float(f[5] or 0)
                vol = float(f[8] or 0)
                amt = float(f[9] or 0)
            except (ValueError, IndexError):
                continue
            ts = _from_sina(sc)
            if price <= 0 or pre <= 0:
                res[ts] = {'name': name, 'price': 0.0, 'last_close': pre, 'open': 0.0, 'high': 0.0,
                           'low': 0.0, 'vol': 0.0, 'amount': 0.0, 'pct_chg': 0.0, 'suspended': True}
                continue
            res[ts] = {'name': name, 'price': price, 'last_close': pre, 'open': open_, 'high': high,
                       'low': low, 'vol': vol, 'amount': amt, 'pct_chg': (price / pre - 1) * 100}
        return res

    out = {}
    workers = max(1, int(ds.get('sina_workers', 1)))
    if len(batches) == 1 or workers == 1:
        for b in batches:
            out.update(_worker(b))
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for r in ex.map(_worker, batches):
                out.update(r)
    return out


# ════════════════════════════════════════════════════════════
# 分钟数据（东财 kline：klt=1 当日 1 分钟；klt=5 近约 32 交易日 5 分钟）
# ════════════════════════════════════════════════════════════
class MinuteProvider:
    """供给分时因子 + 历史同期成交量 + 历史预览回放的分钟数据缓存

    数据通道（均为东财行情，项目现有东财行情源系列）：
      1) push2his kline：klt=1 当日 1 分钟线（09:31-15:00）；klt=5 近约 32 交易日 5 分钟线
      2) 备用 push2his trends2：ndays=1..5 的 1 分钟分时线（kline 被限流/不可用时的回退）
    任一通道不可用 → 返回 None（不得伪造）；调用方按缺失/降级处理并在输出中标记。
    """

    def __init__(self, cfg=None):
        cfg = cfg or DEFAULT
        ds = cfg['DATA_SOURCE']
        self.cfg = cfg
        self.url = ds['em_kline_url']
        self.trends_url = ds.get('em_trends_url') or (
            ds['em_kline_url'].replace('/stock/kline/get', '/stock/trends2/get'))
        self.klt1_lmt = int(ds['em_klt1_lmt'])
        self.klt5_lmt = int(ds['em_klt5_lmt'])
        self.klt1_ttl = float(ds['em_klt1_ttl'])
        self.klt5_ttl = float(ds['em_klt5_ttl'])
        self.timeout = float(ds['em_timeout'])
        self.sina_url = ds.get('sina_minute_url')
        self.sina_lmt1 = int(ds.get('sina_scale1_lmt', 250))
        self.sina_lmt5 = int(ds.get('sina_scale5_lmt', 1023))
        self.sina_min_gap = float(ds.get('sina_min_req_gap', 0.08))
        self.kline_down_until = 0.0   # kline 连续失败冷却期（避免请求风暴）
        self.down_until = 0.0         # 东财分钟通道整体冷却（连续失败后暂停请求，避免限流加剧）
        self._fail_streak = 0
        self._rate_lock = threading.Lock()
        self._last_req_ts = 0.0
        self._sina_last_req_ts = 0.0
        self._min_req_gap = float(ds.get('em_min_req_gap', 0.18))
        self._c1 = {}                 # code -> (ts, bars)
        self._c5 = {}                 # code -> (ts, bars, granularity)
        self._lock = threading.Lock()
        self._headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Referer': 'https://quote.eastmoney.com/',
        }
        self._sina_headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Referer': 'https://finance.sina.com.cn',
        }

    @staticmethod
    def secid(ts_code):
        num, mkt = str(ts_code).split('.')
        return ('1.' if mkt == 'SH' else '0.') + num

    @staticmethod
    def _parse_klines(klines):
        """kline 格式: 'YYYY-MM-DD HH:MM,open,close,high,low,vol(手),amount(元),...'"""
        bars = []
        for k in (klines or []):
            f = k.split(',')
            if len(f) < 7:
                continue
            dt = f[0]
            try:
                bars.append({
                    'date': dt[:10], 't': dt[11:16],
                    'open': float(f[1]), 'close': float(f[2]),
                    'high': float(f[3]), 'low': float(f[4]),
                    'vol': float(f[5]), 'amount': float(f[6]),
                })
            except ValueError:
                continue
        bars.sort(key=lambda x: (x['date'], x['t']))
        return bars

    @staticmethod
    def _parse_trends(trends):
        """trends2 格式: 'YYYY-MM-DD HH:MM,open,close,high,low,vol(手),amount(元),avg'"""
        bars = []
        for t in (trends or []):
            f = t.split(',')
            if len(f) < 7:
                continue
            dt = f[0]
            try:
                bars.append({
                    'date': dt[:10], 't': dt[11:16],
                    'open': float(f[1]), 'close': float(f[2]),
                    'high': float(f[3]), 'low': float(f[4]),
                    'vol': float(f[5]), 'amount': float(f[6]),
                })
            except ValueError:
                continue
        bars.sort(key=lambda x: (x['date'], x['t']))
        return bars

    @staticmethod
    def _parse_sina(items):
        """新浪分钟K线：[{day:'YYYY-MM-DD HH:MM:00', open, high, low, close, volume(股), amount(元)}]
        → 统一为 bars（vol 换算为 手）"""
        bars = []
        for it in (items or []):
            try:
                dt = str(it.get('day', ''))
                vol_shares = float(it.get('volume') or 0)
                bars.append({
                    'date': dt[:10], 't': dt[11:16],
                    'open': float(it.get('open') or 0), 'close': float(it.get('close') or 0),
                    'high': float(it.get('high') or 0), 'low': float(it.get('low') or 0),
                    'vol': vol_shares / 100.0, 'amount': float(it.get('amount') or 0),
                })
            except (ValueError, TypeError):
                continue
        bars.sort(key=lambda x: (x['date'], x['t']))
        return bars

    @staticmethod
    def _drop_partial_head(bars):
        """多日分钟线首日若缺失早盘（首根时间 > 09:36）→ 丢弃该日，避免历史同期量被低估"""
        if not bars:
            return bars
        first_date = bars[0]['date']
        day_bars = [b for b in bars if b['date'] == first_date]
        if not day_bars:
            return bars
        if min(b['t'] for b in day_bars) > '09:36':
            return [b for b in bars if b['date'] != first_date]
        return bars

    def _fetch_sina(self, ts_code, scale, datalen):
        """新浪分钟 K 线（与主程序实时行情同源）；返回 (bars, ok)"""
        import requests
        if not self.sina_url:
            return None, False
        with self._rate_lock:
            now = time.time()
            wait = self._sina_last_req_ts + self.sina_min_gap - now
            if wait > 0:
                time.sleep(min(wait, 1.0))
            self._sina_last_req_ts = time.time()
        try:
            sym = ('sh' if ts_code.endswith('.SH') else 'sz') + ts_code.split('.')[0]
            r = requests.get(self.sina_url, params={'symbol': sym, 'scale': int(scale), 'ma': 'no',
                                                   'datalen': int(datalen)},
                             headers=self._sina_headers, timeout=self.timeout)
            if r.status_code != 200:
                return None, False
            j = r.json()
            if not isinstance(j, list):
                return None, False
            return self._parse_sina(j), True
        except Exception:
            return None, False

    def _pace(self):
        """全局限速：保证相邻请求间隔 ≥ _min_req_gap 秒，避免触发东财限流"""
        with self._rate_lock:
            now = time.time()
            wait = self._last_req_ts + self._min_req_gap - now
            if wait > 0:
                time.sleep(min(wait, 1.0))
            self._last_req_ts = time.time()

    def _mark_fail(self):
        with self._rate_lock:
            self._fail_streak += 1
            if self._fail_streak >= 4:
                self.down_until = time.time() + 90.0
                self._fail_streak = 0

    def _mark_ok(self):
        with self._rate_lock:
            self._fail_streak = 0

    def _fetch_kline(self, ts_code, klt, lmt):
        """返回 (bars, ok)；ok=False 表示通道失败（区别于空数据）"""
        import requests
        if time.time() < self.kline_down_until or time.time() < self.down_until:
            return None, False
        self._pace()
        try:
            params = {
                'secid': self.secid(ts_code),
                'fields1': 'f1,f2,f3,f4,f5,f6',
                'fields2': 'f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61',
                'klt': klt, 'fqt': 1, 'end': '20500101', 'lmt': lmt,
                'ut': 'fa5fd1943c7b386f172d6893dbfba10b',
            }
            r = requests.get(self.url, params=params, headers=self._headers, timeout=self.timeout)
            if r.status_code != 200:
                self.kline_down_until = time.time() + 120.0
                self._mark_fail()
                return None, False
            j = r.json()
            self._mark_ok()
            return self._parse_klines((j.get('data') or {}).get('klines') or []), True
        except Exception:
            self.kline_down_until = time.time() + 120.0
            self._mark_fail()
            return None, False

    def _fetch_trends(self, ts_code, ndays):
        """返回 (bars, ok)；trends2 分时（1 分钟）"""
        import requests
        if time.time() < self.down_until:
            return None, False
        self._pace()
        try:
            params = {
                'secid': self.secid(ts_code),
                'fields1': 'f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13',
                'fields2': 'f51,f52,f53,f54,f55,f56,f57,f58',
                'ndays': int(ndays), 'iscr': 0,
                'ut': 'fa5fd1943c7b386f172d6893dbfba10b',
            }
            r = requests.get(self.trends_url, params=params, headers=self._headers, timeout=self.timeout)
            if r.status_code != 200:
                self._mark_fail()
                return None, False
            j = r.json()
            self._mark_ok()
            return self._parse_trends((j.get('data') or {}).get('trends') or []), True
        except Exception:
            self._mark_fail()
            return None, False

    def get_bars1(self, ts_code):
        """当日 1 分钟线：东财 kline(klt=1) → trends2(ndays=1) → 新浪 scale=1（同源回退）。失败返回 None"""
        with self._lock:
            ts, bars = self._c1.get(ts_code, (0.0, None))
        if bars is not None and time.time() - ts < self.klt1_ttl:
            return bars
        bars, ok = self._fetch_kline(ts_code, 1, self.klt1_lmt)
        if (not ok or not bars):
            tb, tok = self._fetch_trends(ts_code, 1)
            if tok and tb:
                bars, ok = tb, True
        if (not ok or not bars):
            sb, sok = self._fetch_sina(ts_code, 1, self.sina_lmt1)
            if sok and sb:
                bars, ok = sb, True
        if not ok:
            bars = None
        with self._lock:
            self._c1[ts_code] = (time.time() if bars is not None else time.time() - (self.klt1_ttl - 60), bars)
        return bars

    def get_bars5(self, ts_code):
        """多日分钟线：东财 kline(klt=5, 5分钟, 约32日) → trends2(ndays=5, 1分钟, 近5日)
        → 新浪 scale=5（5分钟, 约22日, 丢弃不完整首日）。
        返回 (bars, granularity)；失败返回 (None, None)。"""
        with self._lock:
            hit = self._c5.get(ts_code)
        if hit and time.time() - hit[0] < self.klt5_ttl:
            return hit[1], hit[2]
        bars, ok = self._fetch_kline(ts_code, 5, self.klt5_lmt)
        gran = '5m'
        if (not ok or not bars):
            tb, tok = self._fetch_trends(ts_code, 5)
            if tok and tb:
                bars, gran, ok = tb, '1m', True
        if (not ok or not bars):
            sb, sok = self._fetch_sina(ts_code, 5, self.sina_lmt5)
            if sok and sb:
                bars, gran, ok = self._drop_partial_head(sb), '5m', True
        if not ok:
            bars, gran = None, None
        with self._lock:
            self._c5[ts_code] = (time.time() if bars is not None else time.time() - (self.klt5_ttl - 60),
                                 bars, gran)
        return bars, gran

    def group_by_date(self, ts_code):
        """返回 ({date: [bars...]}, granularity)"""
        bars, gran = self.get_bars5(ts_code)
        by = {}
        for b in (bars or []):
            by.setdefault(b['date'], []).append(b)
        return by, gran

    def prefetch(self, codes, replay_date=None):
        """并行预取候选股分钟线（带缓存 TTL，不会重复请求）"""
        codes = [c for c in (codes or []) if c]
        if not codes:
            return 0
        now_ts = time.time()
        need1, need5 = set(), set()
        with self._lock:
            for c in codes:
                ts, b = self._c1.get(c, (0.0, None))
                if replay_date is None and (b is None or now_ts - ts >= self.klt1_ttl):
                    need1.add(c)
                hit = self._c5.get(c)
                if hit is None or now_ts - hit[0] >= self.klt5_ttl:
                    need5.add(c)
        if not need1 and not need5:
            return len(codes)

        def _job(c):
            if c in need1:
                self.get_bars1(c)
            if c in need5:
                self.get_bars5(c)

        todo = [c for c in codes if c in need1 or c in need5]
        workers = max(1, int(self.cfg['DATA_SOURCE'].get('em_threads', 4)))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            list(ex.map(_job, todo))
        return len(todo)


# ════════════════════════════════════════════════════════════
# 分时承接因子 / VR5·VR20（历史同期分钟量）
# ════════════════════════════════════════════════════════════
def compute_intraday_factors(bars, asof_hhmm, C1, P, granularity='1m'):
    """由当日分钟(或5分钟)K线计算分时承接因子（仅使用 t<=asof_hhmm 的数据，杜绝未来数据）。

    AFTERNOON_VWAP_RATIO : 13:00 至当前，分钟收盘价高于对应时点累计 VWAP 的分钟占比
    R1400 / R1430        : (P / Price_1400 - 1)*100 等
    TAIL_MDD             : 14:30 至当前价格序列的最大峰谷回撤（%）
    TAIL_CONTRIBUTION    : (P - Price_1430) / (P - C1) * 100
    R1430_BASE           : (Price_1430 / C1 - 1) * 100
    TAIL_VOL_RATIO       : 14:30 后每分钟均量 / 13:00-14:30 每分钟均量
    对应时间尚未到达 → 因子为 None（标记不可用）；禁止用全天 VWAP 替代历史时点 VWAP。
    """
    out = {
        'AFTERNOON_VWAP_RATIO': None, 'R1400': None, 'R1430': None, 'TAIL_MDD': None,
        'TAIL_CONTRIBUTION': None, 'R1430_BASE': None, 'TAIL_VOL_RATIO': None,
        'PRICE_1400': None, 'PRICE_1430': None, 'INTRADAY_GRANULARITY': granularity,
        'INTRADAY_LAST_T': None, 'INTRADAY_BARS': 0,
    }
    if not bars or P is None or P <= 0:
        return out
    bs = [b for b in bars if b['t'] <= asof_hhmm]
    if not bs:
        return out
    out['INTRADAY_LAST_T'] = bs[-1]['t']
    out['INTRADAY_BARS'] = len(bs)
    if asof_hhmm <= '13:00':
        return out
    # 累计成交均价：VWAP_t = 累计成交额(元) / 累计成交股数(股)
    cum_amt = 0.0
    cum_vol = 0.0
    afternoon = []
    for b in bs:
        cum_amt += b['amount']
        cum_vol += b['vol'] * 100.0
        if b['t'] > '13:00' and cum_vol > 0:
            afternoon.append((b, cum_amt / cum_vol))
    if afternoon:
        out['AFTERNOON_VWAP_RATIO'] = sum(1 for b, v in afternoon if b['close'] > v) / len(afternoon)

    def _price_at(hhmm):
        px = None
        for b in bs:
            if b['t'] <= hhmm:
                px = b['close']
            else:
                break
        return px

    if asof_hhmm >= '14:00':
        p1400 = _price_at('14:00')
        out['PRICE_1400'] = p1400
        if p1400 and p1400 > 0:
            out['R1400'] = (P / p1400 - 1) * 100
    if asof_hhmm >= '14:30':
        p1430 = _price_at('14:30')
        out['PRICE_1430'] = p1430
        if p1430 and p1430 > 0:
            out['R1430'] = (P / p1430 - 1) * 100
            if C1 and C1 > 0:
                out['R1430_BASE'] = (p1430 / C1 - 1) * 100
                denom = P - C1
                if abs(denom) > 1e-9:
                    out['TAIL_CONTRIBUTION'] = (P - p1430) / denom * 100
        tail_bars = [b for b in bs if b['t'] > '14:30']
        if tail_bars:
            prices = [b['close'] for b in tail_bars] + [P]
            mx = prices[0]
            mdd = 0.0
            for x in prices:
                if x > mx:
                    mx = x
                if mx > 0:
                    mdd = max(mdd, (mx - x) / mx * 100)
            out['TAIL_MDD'] = mdd
            base_bars = [b for b in bs if '13:00' < b['t'] <= '14:30']
            if base_bars:
                base_avg = float(np.mean([b['vol'] for b in base_bars]))
                tail_avg = float(np.mean([b['vol'] for b in tail_bars]))
                if base_avg > 0:
                    out['TAIL_VOL_RATIO'] = tail_avg / base_avg
    return out


def compute_vr_factors(today_vol_hand, bars5_by_date, today_date_iso, asof_hhmm,
                       vol_ma5, vol_ma20, elapsed_min, cfg=None):
    """VR5 / VR20：
    优先「今日截至当前累计成交量 / 过去 N 日同时刻平均累计成交量」（5 分钟粒度历史同期量）；
    历史同期分钟量不可用时，按规范允许的降级口径：预计全天量 = 当前量 / 历史同期成交进度
    （进度用 U 型日内成交占比曲线；不足则按已交易分钟/240），并标记 VR_DEGRADED=True。
    停牌日（累计量=0）不参与均值；禁止早盘累计量直接与历史全天量混比。
    """
    res = {'VR5': None, 'VR20': None, 'VR_SOURCE': 'missing', 'VR_DEGRADED': False,
           'VR5_DAYS': 0, 'VR20_DAYS': 0, 'VR_TODAY_HAND': _f(today_vol_hand)}
    tv = _f(today_vol_hand)
    if tv is None or tv <= 0:
        return res
    cum = []
    for d in sorted((bars5_by_date or {}).keys(), reverse=True):
        if d >= today_date_iso:
            continue
        c = sum(b['vol'] for b in bars5_by_date[d] if b['t'] <= asof_hhmm)
        if c > 0:
            cum.append(c)
        if len(cum) >= 20:
            break
    if len(cum) >= 5:
        avg5 = float(np.mean(cum[:5]))
        if avg5 > 0:
            res['VR5'] = tv / avg5
            res['VR5_DAYS'] = 5
        if len(cum) >= 20:
            avg20 = float(np.mean(cum[:20]))
            if avg20 > 0:
                res['VR20'] = tv / avg20
                res['VR20_DAYS'] = 20
        res['VR_SOURCE'] = 'same_clock_minute'
    if res['VR5'] is None and elapsed_min is not None and elapsed_min >= 5 and vol_ma5 and vol_ma5 > 0:
        prog = 1.0 if elapsed_min >= 240 else intraday_amount_progress(elapsed_min)
        if prog > 0:
            est_full = tv / prog
            res['VR5'] = est_full / vol_ma5
            res['VR_SOURCE'] = 'progress_extrapolated'
            res['VR_DEGRADED'] = True
            if res['VR20'] is None and vol_ma20 and vol_ma20 > 0:
                res['VR20'] = est_full / vol_ma20
                res['VR20_DAYS'] = 20
    return res


# ════════════════════════════════════════════════════════════
# 硬性过滤条件（逐一可测）
# ════════════════════════════════════════════════════════════
def build_filter(cfg, extended=False):
    """返回过滤参数字典（标准模式 = HARD_FILTER；扩展模式仅放宽 5 项）"""
    filt = dict(cfg['HARD_FILTER'])
    if extended:
        ex = cfg['EXTENSION']
        for k in ('first_bull_lookback', 'vr5_min', 'min_amount', 'pct_max', 'ret20_max'):
            filt[k] = ex[k]
    return filt


def relaxed_labels(cfg, filt_std, filt_ext):
    """扩展模式相对标准模式放宽了哪些条件（展示用）"""
    labels = cfg['EXTENSION'].get('relaxed_labels') or {}
    out = []
    for k, lb in labels.items():
        if filt_ext.get(k) != filt_std.get(k):
            out.append(lb)
    return out


def cond_c01_fail(b, cfg):
    """① 非ST/非*ST/非退市整理/非停牌"""
    nm = str(b.get('name') or '').upper()
    for kw in cfg['HARD_FILTER']['name_exclude_keywords']:
        if kw.upper() in nm:
            return 'C01'
    if not b.get('valid'):
        return 'C01'
    return None


def cond_c02_fail(list_days, filt):
    """② 上市交易日数≥120日"""
    if list_days is None or list_days < int(filt['min_list_days']):
        return 'C02'
    return None


def cond_c03_fail(b, filt):
    """③ 流通市值≥20亿（MV 单位万元）"""
    mv = _f(b.get('MV'))
    if mv is None or mv < float(filt['min_circ_mv']):
        return 'C03'
    return None


def cond_c04_fail(b, filt):
    """④ 今日成交额≥1.5亿（元）"""
    amt = _f(b.get('AMT'))
    if amt is None or amt < float(filt['min_amount']):
        return 'C04'
    return None


def cond_quote_first_bull_fail(b, filt):
    """⑤⑥⑦ 当日涨幅 / 阳线实体 / 开盘涨幅"""
    r = _f(b.get('R'))
    if r is None or not (filt['pct_min'] <= r <= filt['pct_max']):
        return 'C05'
    body = _f(b.get('BODY'))
    if body is None or body < filt['body_min']:
        return 'C06'
    op = _f(b.get('OPEN_R'))
    if op is None or not (filt['open_r_min'] <= op <= filt['open_r_max']):
        return 'C07'
    return None


def cond_hist_first_bull_fail(f, filt):
    """⑧⑨⑩ 首阳(过去N日无涨幅≥3%收阳K线) / 过去10日无收盘涨停 / 前20日累计涨幅"""
    if f is None or not f.get('hist_ok'):
        return 'C08'
    key = 'FIRST_BULL_%d' % int(filt['first_bull_lookback'])
    fb = f.get(key)
    if fb is None or fb > 0:
        return 'C08'
    lu = f.get('LIMIT_UP_RECENT')
    if lu is None or lu > int(filt['max_limit_up_recent']):
        return 'C09'
    r20 = _f(f.get('RET20'))
    if r20 is None or r20 > filt['ret20_max']:
        return 'C10'
    return None


def cond_turnover_fail(b, filt):
    """⑫ 换手率∈[1.5%,15%]"""
    t = _f(b.get('TURN'))
    if t is None or not (filt['turnover_min'] <= t <= filt['turnover_max']):
        return 'C12'
    return None


def cond_vr5_fail(vr5, filt):
    """⑪ VR5∈[1.2,3.0]（扩展模式下限 1.15）"""
    v = _f(vr5)
    if v is None or not (filt['vr5_min'] <= v <= filt['vr5_max']):
        return 'C11'
    return None


def cond_position_fail(b, iv, filt):
    """⑬⑭⑮⑯ 现价>VWAP / CLV / 距日内最高回撤 / 尾盘涨幅贡献率"""
    if filt.get('require_above_vwap'):
        d = _f(b.get('VWAP_DEV'))
        if d is None or d <= 0:
            return 'C13'
    clv = _f(b.get('CLV'))
    if clv is None or clv < filt['clv_min']:
        return 'C14'
    hd = _f(b.get('HIGH_DD'))
    if hd is None or hd > filt['high_dd_max']:
        return 'C15'
    tc = _f((iv or {}).get('TAIL_CONTRIBUTION'))
    if tc is None or tc > filt['tail_contrib_max']:
        return 'C16'
    return None


def cond_kline_fail(b, filt, risk_event_hit=False):
    """⑰⑱ 触及涨停后回落>3% / 已知重大风险事件"""
    fade = _f(b.get('limit_touch_fade'))
    if fade is not None and fade > filt['limit_touch_fade_max']:
        return 'C17'
    if filt.get('exclude_major_risk') and risk_event_hit:
        return 'C18'
    return None


def cond_intraday_core_ok(b, iv, cfg):
    """分时承接核心数据可用性（核心字段全部可用才可进入最终候选 / 正式推荐）"""
    for k in cfg['DATA_QUALITY']['intraday_core_fields']:
        v = _f(b.get('VWAP_DEV')) if k == 'VWAP_DEV' else _f((iv or {}).get(k))
        if v is None:
            return False
    return True


# ════════════════════════════════════════════════════════════
# 评分（100 分，互斥区间）
# ════════════════════════════════════════════════════════════
def _ge_score(v, rules, default):
    for th, pts in (rules or []):
        if v >= th - 1e-12:
            return float(pts)
    return float(default)


def _le_score(v, rules, default):
    for th, pts in (rules or []):
        if v <= th + 1e-12:
            return float(pts)
    return float(default)


def _ranges_score(v, rules, default, pos_default=None):
    """闭区间、从上到下优先匹配；未命中得 default（pos_default: 正值兜底分）"""
    for lo, hi, pts in (rules or []):
        if (lo is None or v >= lo - 1e-12) and (hi is None or v <= hi + 1e-12):
            return float(pts)
    if pos_default is not None and v > 0:
        return float(pos_default)
    return float(default)


def eval_item(iid, spec, f):
    """单个评分子项求值；返回 (earned, available)
    available=False 表示输入因子缺失/不可用（该子项满分从有效满分中剔除，不默认为 0 分参与）
    """
    kind = spec.get('kind', 'ranges')
    if kind == 'custom':
        rule = spec.get('rule')
        if rule == 'breakout':      # D2 突破压力位
            b5, b10, bd = f.get('BREAK5'), f.get('BREAK10'), _f(f.get('BREAK_DIST'))
            if b5 is None or b10 is None or bd is None:
                return 0.0, False
            if b5 and bd <= spec['break_dist_max'] + 1e-12:
                return 4.0, True
            if b5:
                return 3.0, True
            if b10:
                return 2.0, True
            if bd > -float(spec['near_break']):
                return 1.0, True
            return 0.0, True
        if rule == 'ma_struct':     # D3 均线结构
            ma_above, slope, a510 = f.get('MA_ABOVE'), _f(f.get('MA20_SLOPE')), f.get('ABOVE_MA5_10')
            if ma_above is None or slope is None:
                return 0.0, False
            if ma_above and slope >= spec['slope_ge'] - 1e-12:
                return 3.0, True
            if ma_above:
                return 2.0, True
            if a510:
                return 1.0, True
            return 0.0, True
        if rule == 'amp':           # E3 日内振幅
            v = _f(f.get('AMP'))
            if v is None:
                return 0.0, False
            lo, hi = spec['mid']
            if lo - 1e-12 <= v <= hi + 1e-12:
                return float(spec['pts_mid']), True
            if v <= spec['any_max'] + 1e-12:
                return float(spec['pts_other']), True
            return 0.0, True
        if rule == 'amount':        # H2 当日成交额（亿元）
            v = _f(f.get('AMT_YI'))
            if v is None:
                return 0.0, False
            for lo, hi, pts in spec['ranges']:
                if lo - 1e-12 <= v <= hi + 1e-12:
                    return float(pts), True
            mn, pts = spec['min_else']
            if v >= mn - 1e-12:
                return float(pts), True
            return 0.0, True
        return 0.0, False
    v = _f(f.get(spec['field']))
    if v is None:
        return 0.0, False
    if kind == 'ranges':
        return _ranges_score(v, spec.get('ranges'), spec.get('default', 0), spec.get('pos_default')), True
    if kind == 'ge':
        return _ge_score(v, spec.get('ge'), spec.get('default', 0)), True
    if kind == 'le':
        return _le_score(v, spec.get('le'), spec.get('default', 0)), True
    return 0.0, False


def score_stock(f, cfg=None):
    """100 分多因子评分 + 有效权重归一化。
    BASE_SCORE = 有效因子实际得分 / 有效因子理论满分 × 100
    """
    cfg = cfg or DEFAULT
    groups = {g: {'earned': 0.0, 'max': 0.0, 'avail_max': 0.0} for g in cfg['SCORE_GROUPS']}
    items = {}
    earned_total = 0.0
    eff_full = 0.0
    for iid, spec in cfg['SCORE_ITEMS'].items():
        earned, avail = eval_item(iid, spec, f)
        g = spec['group']
        mx = float(spec['max'])
        groups[g]['max'] += mx
        if avail:
            groups[g]['earned'] += earned
            groups[g]['avail_max'] += mx
            earned_total += earned
            eff_full += mx
        items[iid] = {'earned': earned, 'max': mx, 'available': bool(avail), 'group': g}
    base_score = (earned_total / eff_full * 100.0) if eff_full > 0 else 0.0
    return {'items': items, 'groups': groups, 'earned_total': earned_total,
            'eff_full': eff_full, 'base_score': base_score}


def compute_risk(f, cfg=None):
    """风险扣分（11 条；同组高度相关风险只取组内最大扣分；总上限 20 分）"""
    cfg = cfg or DEFAULT
    rp = cfg['RISK_PENALTY']
    triggered = []
    for it in rp['items']:
        kind = it['kind']
        hit = False
        if kind == 'gt':
            v = _f(f.get(it['field']))
            hit = v is not None and v > it['threshold']
        elif kind == 'lt':
            v = _f(f.get(it['field']))
            hit = v is not None and v < it['threshold']
        elif kind == 'ge':
            v = _f(f.get(it['field']))
            hit = v is not None and v >= it['threshold']
        elif kind == 'flag':
            hit = bool(f.get(it['field']))
        elif kind == 'tail_and':
            v = _f(f.get(it['field']))
            v2 = _f(f.get(it['field2']))
            if v is not None and v2 is not None:
                c1 = v > it['threshold']
                c2 = (v2 > it['threshold2']) if it.get('op2') == 'gt' else (v2 < it['threshold2'])
                hit = c1 and c2
        if hit:
            triggered.append(it)
    if rp.get('same_group_dedup', True):
        best = {}
        for it in triggered:
            g = it['group']
            if g not in best or it['pts'] > best[g]['pts']:
                best[g] = it
        kept = list(best.values())
    else:
        kept = list(triggered)
    raw = float(sum(it['pts'] for it in kept))
    penalty = min(float(rp['cap']), raw)
    return {
        'triggered': triggered, 'kept': kept,
        'raw_penalty': raw, 'penalty': penalty, 'capped': raw > float(rp['cap']),
        'labels': [it['desc'] for it in kept], 'ids': [it['id'] for it in kept],
        'all_ids': [it['id'] for it in triggered],
    }


# ════════════════════════════════════════════════════════════
# 形态分类（A 平台突破 / B 趋势回调重启 / C 超跌反转 / D 普通首阳）
# ════════════════════════════════════════════════════════════
def classify_pattern(f, cfg=None):
    cfg = cfg or DEFAULT
    P = cfg['PATTERN']
    ft = cfg['FACTOR']
    tags = []
    # A 平台突破型
    a_spread, a_amp, a_vc = _f(f.get('MA_SPREAD')), _f(f.get('AMP10')), _f(f.get('VOL_CONTRACT'))
    a_slope, b5, b10 = _f(f.get('MA20_SLOPE')), f.get('BREAK5'), f.get('BREAK10')
    if (None not in (a_spread, a_amp, a_vc, a_slope) and b5 is not None and b10 is not None
            and a_spread <= ft['pattern_a_spread_max'] and a_amp <= ft['pattern_a_amp10_max']
            and a_vc <= ft['pattern_a_vol_contract_max'] and (b5 or b10)
            and a_slope >= ft['pattern_a_slope_min']):
        tags.append('A')
    # B 趋势回调重启型
    pb = _f(f.get('PB_DD'))
    if (_f(f.get('MA20_SLOPE')) is not None and _f(f.get('MA20_SLOPE')) > 0
            and f.get('MA20_GT_MA60') is True
            and pb is not None and ft['pattern_b_dd_min'] <= pb <= ft['pattern_b_dd_max']
            and f.get('VOL_B_SHRINK') is True and f.get('LOW5_KEEP_MA20') is True
            and f.get('ABOVE_MA5_10') is True):
        tags.append('B')
    # C 超跌反转型
    r20, r60 = _f(f.get('RET20')), _f(f.get('RET60'))
    pos60, vr5 = _f(f.get('POS60')), _f(f.get('VR5'))
    oversold = ((r20 is not None and r20 <= ft['pattern_c_ret20_max'])
                or (r60 is not None and r60 <= ft['pattern_c_ret60_max']))
    if (oversold and pos60 is not None and pos60 <= ft['pattern_c_pos60_max']
            and f.get('ABOVE_MA5') is True
            and vr5 is not None and vr5 >= ft['pattern_c_vr5_min']):
        tags.append('C')
    if not tags:
        tags = ['D']
    primary = 'D'
    for p in P['priority']:
        if p in tags:
            primary = p
            break
    return {'tags': tags, 'primary': primary, 'name': P['names'][primary]}


# ════════════════════════════════════════════════════════════
# 市场环境评分（M1-M5）与风险熔断
# ════════════════════════════════════════════════════════════
def compute_market_metrics(base_map, prev_limit_up, pct_1400):
    """由全A实时基础变量计算市场环境指标；缺失项为 None（不得默认为 0）"""
    valid = [b for b in base_map.values() if b.get('valid') and b.get('R') is not None]
    n = len(valid)
    if n == 0:
        return {'n': 0, 'up_ratio': None, 'eq_pct': None, 'zt': None, 'dt': None,
                'zt_dt_ratio': None, 'prev_zt_n': 0, 'prev_zt_avg': None,
                'pct_1400': pct_1400, 'eq_pct_after_1400': None}
    rs = [b['R'] for b in valid]
    up = sum(1 for x in rs if x > 0)
    zt = sum(1 for b in valid if b.get('at_limit_up'))
    dt = sum(1 for b in valid if b.get('at_limit_down'))
    prev_vals = []
    for c in (prev_limit_up or set()):
        b = base_map.get(c)
        if b and b.get('valid') and b.get('R') is not None:
            prev_vals.append(b['R'])
    eq = float(np.mean(rs))
    m4 = float(np.mean(prev_vals)) if prev_vals else None
    m5 = (eq - pct_1400) if pct_1400 is not None else None
    return {
        'n': n, 'up_count': up, 'up_ratio': up / n * 100.0, 'eq_pct': eq,
        'zt': zt, 'dt': dt, 'zt_dt_ratio': zt / max(dt, 1),
        'prev_zt_n': len(prev_vals), 'prev_zt_avg': m4,
        'pct_1400': pct_1400, 'eq_pct_after_1400': m5,
    }


def score_market(metrics, cfg=None):
    """MARKET_SCORE = M1+M2+M3+M4+M5（独立计算，不叠加个股分）；
    缺失项从可用满分中剔除并归一化到 100（normalized=True 时显式标记）；
    并输出市场状态 → 个股最低入选分、市场风险熔断判定。
    """
    cfg = cfg or DEFAULT
    ms = cfg['MARKET_SCORE']
    vals = {
        'M1': _f(metrics.get('up_ratio')),
        'M2': _f(metrics.get('eq_pct')),
        'M3': _f(metrics.get('zt_dt_ratio')),
        'M4': _f(metrics.get('prev_zt_avg')),
        'M5': _f(metrics.get('eq_pct_after_1400')),
    }
    items = {}
    raw = 0.0
    full = 0.0
    missing = []
    for k, spec in ms.items():
        v = vals.get(k)
        if v is None:
            items[k] = {'score': 0.0, 'max': float(spec['max']), 'available': False,
                        'value': None, 'desc': spec['desc']}
            missing.append(k)
            continue
        sc = _ge_score(v, spec['ge'], spec['default'])
        items[k] = {'score': sc, 'max': float(spec['max']), 'available': True,
                    'value': v, 'desc': spec['desc']}
        raw += sc
        full += float(spec['max'])
    normalized = False
    if full > 0 and full < 100.0:
        market_score = raw / full * 100.0
        normalized = True
    else:
        market_score = raw
    status, min_stock = '', None
    for row in cfg['MARKET_STATUS']:
        if market_score >= row['min'] - 1e-12:
            status = row['status']
            min_stock = row['min_stock_score']
            break
    # 风险熔断
    cb = cfg['MARKET_CIRCUIT_BREAKER']
    reasons = []
    ur = vals.get('M1')
    if ur is not None and ur < cb['up_ratio_lt']:
        reasons.append(f"全市场上涨家数占比{ur:.1f}%<{cb['up_ratio_lt']}%")
    eq = vals.get('M2')
    if eq is not None and eq < cb['eq_pct_lt']:
        reasons.append(f"全A等权跌幅{-eq:.2f}%>{-cb['eq_pct_lt']}%")
    a5 = vals.get('M5')
    if a5 is not None and a5 < cb['after_1400_lt']:
        reasons.append(f"14:00后全A等权跌幅{-a5:.2f}%>{-cb['after_1400_lt']}%")
    pz = vals.get('M4')
    if pz is not None and pz < cb['prev_zt_avg_lt']:
        reasons.append(f"昨日涨停股今日平均跌幅{-pz:.2f}%>{-cb['prev_zt_avg_lt']}%")
    return {
        'items': items, 'raw_score': raw, 'full_score': full,
        'market_score': round(market_score, 1), 'normalized': normalized, 'missing': missing,
        'status': status, 'min_stock_score': min_stock,
        'circuit_breaker': bool(reasons), 'breaker_reasons': reasons,
    }


def compute_industry_stats(base_map, ctx):
    """行业等权涨幅 / 上涨比例 / 3日涨幅 / 涨幅排名百分位（数值越小排名越靠前）"""
    groups = defaultdict(list)
    for c, b in base_map.items():
        if not b.get('valid'):
            continue
        ind = b.get('industry') or '未分类'
        groups[ind].append(c)
    rows = []
    for ind, cs in groups.items():
        rs = [base_map[c]['R'] for c in cs if base_map[c].get('R') is not None]
        if not rs:
            continue
        r3 = [ctx.ret3_of.get(c) for c in cs if ctx.ret3_of.get(c) is not None]
        rows.append({
            'industry': ind, 'n': len(cs), 'ind_r': float(np.mean(rs)),
            'up_ratio': sum(1 for x in rs if x > 0) / len(rs) * 100.0,
            'ret3': float(np.mean(r3)) if r3 else None,
        })
    rows.sort(key=lambda x: -x['ind_r'])
    n = len(rows)
    out = {}
    for i, row in enumerate(rows):
        row['rank_pct'] = (i / n * 100.0) if n > 0 else None
        out[row['industry']] = row
    return out


def compute_concept_limit_counts(base_map, theme_members):
    counts = {}
    for theme, members in (theme_members or {}).items():
        n = 0
        for code in members:
            b = base_map.get(code)
            if b and b.get('at_limit_up'):
                n += 1
        counts[theme] = n
    return counts


# ════════════════════════════════════════════════════════════
# 过滤漏斗
# ════════════════════════════════════════════════════════════
CONDITION_DESC = OrderedDict([
    ('C01', '① 非ST/非*ST/非退市整理/非停牌'),
    ('C02', '② 上市交易日数≥120日'),
    ('C03', '③ 流通市值≥20亿'),
    ('C04', '④ 今日成交额≥1.5亿'),
    ('C05', '⑤ 今日涨幅∈[3%,7%]'),
    ('C06', '⑥ 阳线实体涨幅≥2%'),
    ('C07', '⑦ 开盘涨幅∈[-3%,2%]'),
    ('C08', '⑧ 过去5日无「涨幅≥3%且收阳」K线'),
    ('C09', '⑨ 过去10日无收盘涨停'),
    ('C10', '⑩ 前20日累计涨幅≤15%'),
    ('C11', '⑪ VR5∈[1.2,3.0]'),
    ('C12', '⑫ 换手率∈[1.5%,15%]'),
    ('C13', '⑬ 现价高于当日VWAP'),
    ('C14', '⑭ CLV≥0.65'),
    ('C15', '⑮ 距日内最高价回撤≤2%'),
    ('C16', '⑯ 尾盘涨幅贡献率≤60%'),
    ('C17', '⑰ 排除触及涨停后回落>3%'),
    ('C18', '⑱ 排除已知重大风险事件(数据源不支持时自动标记)'),
    ('C19', '分时承接核心数据可用性(数据质量门槛)'),
])

STAGE_CONDITIONS = {
    'raw': ['C01', 'C02', 'C03', 'C04'],
    'base_risk': ['C05', 'C06', 'C07', 'C08', 'C09', 'C10'],
    'first_bull': ['C11', 'C12'],
    'vol_volume': ['C13', 'C14', 'C15', 'C16'],
    'price_pos': ['C17', 'C18'],
    'kline_quality': ['C19'],
}


class Funnel:
    def __init__(self, cfg=None):
        cfg = cfg or DEFAULT
        self.stage_order = list(cfg['FUNNEL_STAGES'])
        self.stages = OrderedDict((k, 0) for k, _ in self.stage_order)
        self.conds = OrderedDict(
            (cid, {'id': cid, 'desc': d, 'count': 0, 'stage_in': 0}) for cid, d in CONDITION_DESC.items())

    def set(self, key, n):
        self.stages[key] = int(n)

    def set_stage_input(self, stage, n):
        for cid in STAGE_CONDITIONS.get(stage, []):
            self.conds[cid]['stage_in'] = int(n)

    def reject(self, cid, n=1):
        if cid in self.conds:
            self.conds[cid]['count'] += int(n)

    def to_dict(self, score_dist=None, extra=None):
        stages = [{'key': k, 'label': lbl, 'count': int(self.stages.get(k, 0))}
                  for k, lbl in self.stage_order]
        conds = []
        for cid, c in self.conds.items():
            ratio = (c['count'] / c['stage_in'] * 100.0) if c['stage_in'] else 0.0
            conds.append({'id': cid, 'desc': c['desc'], 'count': int(c['count']),
                          'stage_in': int(c['stage_in']), 'ratio': round(ratio, 1)})
        out = {'stages': stages, 'cond_rejects': conds, 'score_dist': score_dist or {}}
        if extra:
            out.update(extra)
        return out


# ════════════════════════════════════════════════════════════
# 排名 / 等级 / 正式推荐 / 失效检查
# ════════════════════════════════════════════════════════════
def grade_of(score, cfg=None):
    cfg = cfg or DEFAULT
    if score is None:
        return ''
    for th, g in cfg['RANKING']['grade_table']:
        if score >= th - 1e-12:
            return g
    return 'D'


def rank_rows(rows, cfg=None):
    """按 FINAL_SCORE 降序；同分依次比较：分时承接 → 温和放量 → 横盘突破 → CLV → 尾盘最大回撤(小优) → 流动性"""
    cfg = cfg or DEFAULT

    def _key(r):
        gs = r.get('group_scores') or {}
        clv = _f(r.get('CLV'))
        tmd = _f(r.get('TAIL_MDD'))
        return (
            -(r.get('final_score') if r.get('final_score') is not None else -1e9),
            -float((gs.get('F') or {}).get('earned', 0.0)),
            -float((gs.get('B') or {}).get('earned', 0.0)),
            -float((gs.get('D') or {}).get('earned', 0.0)),
            -(clv if clv is not None else -1e9),
            (tmd if tmd is not None else 1e9),
            -float((gs.get('H') or {}).get('earned', 0.0)),
            str(r.get('ts_code') or ''),
        )

    rows.sort(key=_key)
    for i, r in enumerate(rows, 1):
        r['rank'] = i
    return rows


def pick_formal_top(rows, market, cfg=None):
    """正式推荐 Top3：标准模式通过 + 未熔断 + 得分达市场最低要求 + 关键数据完整 + 同行业最多 1 只
    rows 需已按 rank 排序。不足 3 只不强行补足。"""
    cfg = cfg or DEFAULT
    if market.get('circuit_breaker'):
        return []
    min_s = market.get('min_stock_score')
    if min_s is None:
        return []
    min_w = float(cfg['RANKING']['min_effective_weight'])
    max_n = int(cfg['RANKING']['formal_top_n'])
    ind_max = int(cfg['RANKING'].get('formal_same_industry_max', 1))
    ind_cnt = defaultdict(int)
    picked = []
    for r in rows:
        if (r.get('final_score') or 0) < min_s:
            continue
        if (r.get('eff_weight') or 0) < min_w:
            continue
        if not r.get('intraday_core_ok'):
            continue
        ind = r.get('industry') or r.get('ts_code')
        if ind_cnt[ind] >= ind_max:
            continue
        ind_cnt[ind] += 1
        picked.append(r)
        if len(picked) >= max_n:
            break
    return picked


def check_signal_state(row, baseline, market, cfg=None):
    """14:50-14:56 实时信号失效 / 追价检查。
    返回 (status, reasons, chase)：status ∈ 'formal' / 'invalid' / 'chase'
    """
    cfg = cfg or DEFAULT
    inv = cfg['INVALIDATION']
    reasons = []
    if inv.get('price_below_vwap'):
        d = _f(row.get('VWAP_DEV'))
        if d is None or d <= 0:
            reasons.append('当前价格跌破VWAP')
    r = _f(row.get('R'))
    if r is not None and r < inv['pct_below']:
        reasons.append(f"当前涨幅{r:.2f}%跌破{inv['pct_below']:.0f}%")
    clv = _f(row.get('CLV'))
    if clv is not None and clv < inv['clv_below']:
        reasons.append(f"CLV={clv:.2f}跌破{inv['clv_below']}")
    fp = _f((baseline or {}).get('price'))
    lp = _f(row.get('P'))
    chase = False
    eps = 1e-9
    if fp and fp > 0 and lp is not None:
        chg = (lp / fp - 1) * 100
        if chg < inv['drop_from_first_pct'] - eps:
            reasons.append(f"较首次信号价下跌{-chg:.2f}%超过{-inv['drop_from_first_pct']:.0f}%")
        if chg > inv['chase_above_pct'] + eps:
            chase = True
    if market.get('circuit_breaker'):
        reasons.append('市场触发风险熔断')
    base_risks = set((baseline or {}).get('risk_ids') or [])
    cur_risks = set(row.get('risk_labels') or [])
    new_risks = cur_risks - base_risks
    if new_risks:
        names = [d for it in (cfg['RISK_PENALTY']['items']) if it['id'] in new_risks for d in [it['desc']]]
        reasons.append('新增重大风险事件:' + '、'.join(names or sorted(new_risks)))
    min_s = market.get('min_stock_score')
    fs = _f(row.get('final_score'))
    if min_s is None or fs is None or fs < min_s:
        reasons.append('最终评分低于市场准入要求')
    if reasons:
        return 'invalid', reasons, chase
    if chase:
        return 'chase', [], True
    return 'formal', [], False


# ════════════════════════════════════════════════════════════
# 推荐理由 / 风险提示（只用行情可直接证明的因子）
# ════════════════════════════════════════════════════════════
def build_reason(row, cfg=None):
    """根据真实因子自动生成推荐理由（禁止「主力吸筹/庄家控盘/机构抢筹」等不可证明表述）"""
    cfg = cfg or DEFAULT
    parts = []
    ext = row.get('mode') == 'extended'
    look = int(cfg['EXTENSION']['first_bull_lookback'] if ext else cfg['HARD_FILTER']['first_bull_lookback'])
    r = _f(row.get('R'))
    if r is not None:
        parts.append(f"近{look}日首根中阳线，涨幅{r:.2f}%")
    vr5 = _f(row.get('VR5'))
    if vr5 is not None:
        parts.append(f"量比{vr5:.2f}倍")
    vc = _f(row.get('VOL_CONTRACT'))
    if vc is not None and vc < 1.0:
        parts.append(f"前期缩量{(1 - vc) * 100:.0f}%")
    if row.get('BREAK5'):
        bd = _f(row.get('BREAK_DIST'))
        parts.append(f"突破前5日高点{(bd or 0):+.2f}%" if bd is not None else "突破前5日高点")
    if row.get('BREAK10'):
        parts.append("站上10日收盘平台")
    ma_sp = _f(row.get('MA_SPREAD'))
    if ma_sp is not None and ma_sp <= 5.0:
        parts.append(f"均线收敛{ma_sp:.1f}%")
    avr = _f(row.get('AFTERNOON_VWAP_RATIO'))
    if avr is not None:
        parts.append(f"午后{avr * 100:.0f}%的时间位于均价线上方")
    tmd = _f(row.get('TAIL_MDD'))
    if tmd is not None:
        parts.append(f"尾盘最大回撤{tmd:.2f}%")
    ir = _f(row.get('IND_RANK'))
    if ir is not None:
        parts.append(f"所属行业排名前{max(ir, 0.1):.0f}%")
    pos = _f(row.get('POS60'))
    if pos is not None:
        parts.append(f"60日价格位置{pos:.2f}")
    pat = row.get('pattern_primary')
    if pat:
        parts.append(f"形态:{pat}")
    if ext and row.get('relaxed'):
        parts.append('扩展模式(' + '、'.join(row['relaxed']) + ')')
    return ("，".join(parts) + "。") if parts else "—"


def build_risk_note(row):
    items = row.get('risk_items') or []
    if not items:
        return "无显著风险扣分项。"
    txt = "；".join(it['desc'] for it in items) + "。"
    extra = []
    if row.get('status') == DEFAULT['SIGNAL_STATUS']['chase']:
        extra.append("相对首次信号价上涨超过0.5%触发追价风险，暂缓推荐")
    if row.get('degraded'):
        extra.append("数据降级：" + "、".join(row['degraded']))
    if extra:
        txt += "；".join(extra) + "。"
    return txt


# ════════════════════════════════════════════════════════════
# 因子装配
# ════════════════════════════════════════════════════════════
def assemble_factors(b, h, today, iv, vr, env):
    """把基础变量 + 历史因子 + 实时因子 + 分时承接 + VR + 板块因子装配为扁平因子字典"""
    f = {}
    for k in ('ts_code', 'name', 'industry', 'P', 'O', 'H', 'L', 'C1', 'V_shares', 'V_hand', 'AMT',
              'AMT_YI', 'MV', 'MV_YI', 'R', 'OPEN_R', 'BODY', 'AMP', 'CLV', 'HIGH_DD', 'BODY_RATIO',
              'VWAP', 'VWAP_DEV', 'TURN', 'limit_up_price', 'limit_down_price', 'at_limit_up',
              'at_limit_down', 'touched_limit', 'limit_touch_fade', 'limit_touch_unsealed'):
        f[k] = b.get(k)
    for k in ('RET5', 'RET20', 'RET60', 'FIRST_BULL_5', 'FIRST_BULL_3', 'BULL_COUNT_10',
              'LIMIT_UP_RECENT', 'AMP10', 'HIGH60', 'LOW60', 'MA_SPREAD', 'MA20_SLOPE',
              'MA20_GT_MA60', 'PB_DD', 'VOL_CONTRACT', 'VOL_MA5', 'VOL_MA20', 'THREE_UP_GAIN',
              'VOL_B_SHRINK', 'LOW5_KEEP_MA20', 'hist_ok', 'hist_bars'):
        f[k] = (h or {}).get(k)
    for k in ('POS60', 'BIAS20', 'BREAK5', 'BREAK10', 'BREAK_DIST', 'MA_ABOVE', 'ABOVE_MA5',
              'ABOVE_MA5_10', 'MA5_RT', 'MA10_RT', 'MA20_RT'):
        f[k] = (today or {}).get(k)
    for k in ('VR5', 'VR20', 'VR_SOURCE', 'VR_DEGRADED', 'VR5_DAYS', 'VR20_DAYS'):
        f[k] = (vr or {}).get(k)
    for k in ('AFTERNOON_VWAP_RATIO', 'R1400', 'R1430', 'TAIL_MDD', 'TAIL_CONTRIBUTION',
              'R1430_BASE', 'TAIL_VOL_RATIO', 'PRICE_1400', 'PRICE_1430', 'INTRADAY_GRANULARITY'):
        f[k] = (iv or {}).get(k)
    # 板块
    ind = b.get('industry')
    st = (env.get('ind_stats') or {}).get(ind or '未分类')
    f['IND_R'] = st['ind_r'] if st else None
    f['IND_RANK'] = st['rank_pct'] if st else None
    f['IND_UP_RATIO'] = st['up_ratio'] if st else None
    f['IND_RET3'] = st['ret3'] if st else None
    f['EXCESS_R'] = ((f['R'] - f['IND_R'])
                     if (f.get('R') is not None and f.get('IND_R') is not None) else None)
    cfg = DEFAULT
    cmax = int(cfg['FACTOR']['concept_max'])
    concepts = list(((env.get('stock_themes') or {}).get(f['ts_code']) or [])[:cmax])
    f['THEME_CONCEPTS'] = concepts
    if not env.get('theme_available'):
        f['THEME_LIMIT_COUNT'] = None
    elif concepts:
        cl = env.get('concept_limit') or {}
        f['THEME_LIMIT_COUNT'] = int(max(cl.get(t, 0) for t in concepts))
    else:
        f['THEME_LIMIT_COUNT'] = 0
    return f


# ════════════════════════════════════════════════════════════
# 引擎
# ════════════════════════════════════════════════════════════
class FBOEngine:
    """首阳·温量·隔夜 v1 引擎

    · 实时：FBOEngine(monitor=<RealtimeThemeMonitor>) 由主程序在 14:30-14:56 每轮调度 cycle(now)
    · 手动实时：python first_bullish_overnight.py --live
    · 历史预览：python first_bullish_overnight.py --preview [YYYYMMDD]
    """

    def __init__(self, cfg=None, monitor=None, replay_date=None, enable_store=True):
        self.cfg = cfg or DEFAULT
        self.monitor = monitor
        self.replay_date = str(replay_date) if replay_date else None
        self.enable_store = enable_store
        self.minute = MinuteProvider(self.cfg)
        self._daily_ctx = None
        self._daily_ctx_key = None
        self._hist_cache = {}
        self._theme_refs = None
        self._theme_refs_ts = 0.0
        self._risk_event_fn = None   # 可选：code -> bool（重大风险事件；现有数据源不支持时保持 None）
        self.state = {}
        self._samples = {}           # 当日每轮行情采样：code -> [{t, P, vwap}...]（延伸分时因子用）
        self._samples_date = ''
        self._last_run_ts = 0.0
        self.store = None
        if enable_store:
            try:
                from first_bullish_overnight_store import FBOSnapshotStore
                self.store = FBOSnapshotStore(self.cfg['DATA_SOURCE']['fbo_db'])
            except Exception as e:
                print(f"⚠ [首阳隔夜] 快照库初始化失败: {e}")

    # ── 上下文 ──
    def _get_daily_ctx(self, now):
        before = self.replay_date or now.strftime('%Y%m%d')
        if self._daily_ctx is not None and self._daily_ctx.before_date == before:
            return self._daily_ctx
        if self._daily_ctx is not None:
            self._daily_ctx.close()
        self._daily_ctx = DailyContext(before, self.cfg)
        self._daily_ctx_key = before
        self._hist_cache = {}
        return self._daily_ctx

    def _get_theme_refs(self, ctx):
        """复用主程序已加载的主题/概念映射（stock_themes / theme_stocks），否则读 theme_stock_map_latest.json"""
        now_ts = time.time()
        if self._theme_refs is not None and now_ts - self._theme_refs_ts < 120:
            return self._theme_refs
        stock_themes, theme_members = {}, {}
        mon = self.monitor
        if mon is not None and getattr(mon, 'stock_themes', None):
            try:
                for c, ts in mon.stock_themes.items():
                    if ts:
                        stock_themes[str(c)] = [str(t) for t in ts]
                for t, members in (getattr(mon, 'theme_stocks', None) or {}).items():
                    theme_members[str(t)] = [str(m[0]) if isinstance(m, (list, tuple)) else str(m) for m in members]
            except Exception:
                stock_themes, theme_members = {}, {}
        if not stock_themes:
            try:
                p = self.cfg['DATA_SOURCE']['theme_map_json']
                if os.path.exists(p):
                    with open(p, 'r', encoding='utf-8') as fh:
                        j = json.load(fh)
                    for theme, members in (j.get('themes') or {}).items():
                        codes = []
                        for it in members:
                            code = it.get('code') if isinstance(it, dict) else str(it)
                            if not code:
                                continue
                            codes.append(code)
                            stock_themes.setdefault(code, [])
                            if theme not in stock_themes[code]:
                                stock_themes[code].append(theme)
                        theme_members[theme] = codes
            except Exception as e:
                print(f"⚠ [首阳隔夜] 概念映射读取失败: {e}")
        self._theme_refs = (stock_themes, theme_members)
        self._theme_refs_ts = now_ts
        return self._theme_refs

    def _is_trading_day(self, now):
        mon = self.monitor
        if mon is not None:
            try:
                days = mon._load_trade_cal()
                if days:
                    return now.strftime('%Y%m%d') in days
            except Exception:
                pass
        return now.weekday() < 5

    # ── 行情 ──
    def _get_quotes(self, now, ctx):
        if self.replay_date:
            q = ctx.replay_quotes(self.replay_date)
            return q, {'source': 'daily_cache_replay', 'n': len(q), 'valid': len(q)}
        codes = ctx.ref_codes
        quotes = {}
        mon = self.monitor
        if mon is not None and getattr(mon, 'quotes', None):
            mq = mon.quotes
            for c in codes:
                q = mq.get(c)
                if q and _f(q.get('price')) is not None:
                    quotes[c] = q
        missing = [c for c in codes if c not in quotes]
        meta = {'source': 'monitor+新浪批量' if (quotes and missing) else ('monitor' if quotes else '新浪批量'),
                'n': 0, 'valid': 0, 'filled': len(missing)}
        if missing:
            quotes.update(fetch_sina_quotes(missing, self.cfg))
        meta['n'] = len(quotes)
        meta['valid'] = sum(1 for q in quotes.values() if (_f(q.get('price')) or 0) > 0)
        return quotes, meta

    def _prepare_base(self, quotes, ctx):
        base = {}
        cm = ctx.circ_mv_of
        pc = ctx.prev_close_of
        for code, q in quotes.items():
            name = ctx.name_of.get(code) or q.get('name') or ''
            b = compute_base_vars(q, code, name, self.cfg)
            b['industry'] = ctx.industry_of.get(code)
            mv = _f(cm.get(code))
            b['MV'] = mv
            b['MV_YI'] = (mv / 1e4) if mv is not None else None
            ref_close = _f(pc.get(code))
            shares = None
            if mv and ref_close and ref_close > 0:
                shares = mv * 1e4 / ref_close
            b['circ_shares'] = shares
            if shares and shares > 0 and b.get('V_shares'):
                b['TURN'] = b['V_shares'] / shares * 100.0
            else:
                b['TURN'] = None
            base[code] = b
        return base

    def _load_hist(self, ctx, codes, base, now):
        out = {}
        need = []
        now_ts = time.time()
        ttl = 600.0
        for c in codes:
            hit = self._hist_cache.get(c)
            if hit and (self.replay_date or now_ts - hit[0] < ttl):
                out[c] = hit[1]
            else:
                need.append(c)
        if need:
            bars = ctx.load_bars(need)
            for c in need:
                b = base.get(c) or {}
                f = compute_history_features(c, bars.get(c), b.get('C1'), b.get('name', ''), self.cfg)
                self._hist_cache[c] = (now_ts, f)
                out[c] = f
        return out

    def _minute_slice(self, code, asof_hhmm, today_iso):
        """当日分钟切片：优先 1 分钟线（live），否则退回多日分钟线（5 分钟 or 备用 1 分钟）"""
        bars, gran = None, None
        if self.replay_date is None:
            b1 = self.minute.get_bars1(code)
            if b1:
                t1 = [b for b in b1 if b['date'] == today_iso and b['t'] <= asof_hhmm]
                if t1:
                    bars, gran = t1, '1m'
        b5map, g5 = self.minute.group_by_date(code)
        if bars is None:
            d5 = [b for b in b5map.get(today_iso, []) if b['t'] <= asof_hhmm]
            if d5:
                bars, gran = d5, g5
        return bars, gran, b5map

    def _record_samples(self, now, base_map):
        """每轮记录全A实时行情采样（价格/累计VWAP），供分时因子在分钟线缓存 TTL 内实时延伸"""
        if self.replay_date is not None:
            return
        t = now.strftime('%H:%M')
        for code, b in base_map.items():
            if not b.get('valid'):
                continue
            lst = self._samples.setdefault(code, [])
            rec = {'t': t, 'P': b.get('P'), 'vwap': b.get('VWAP')}
            if lst and lst[-1]['t'] == t:
                lst[-1] = rec
            else:
                lst.append(rec)

    def _extend_intraday(self, iv, bars, code, env, b):
        """用本轮实时行情采样延伸分时承接因子（分钟线缓存未过期时保持 14:50-14:56 的实时更新）。
        仅基于真实采样数据（价格/累计VWAP/累计成交量）与已缓存分钟线，不伪造数据。
        """
        if self.replay_date is not None or not bars or int(iv.get('INTRADAY_BARS') or 0) == 0:
            return iv
        last_t = iv.get('INTRADAY_LAST_T') or ''
        asof = env['asof_hhmm']
        bars = [x for x in bars if x['t'] <= last_t]   # 只用缓存分钟线已覆盖的时段（杜绝未来数据）
        samples = [s for s in (self._samples.get(code) or []) if last_t < s['t'] <= asof]
        if not samples:
            return iv
        C1 = _f(b.get('C1'))
        P = _f(b.get('P'))
        if not C1 or not P or P <= 0:
            return iv
        out = dict(iv)
        # 1) 午后均价线上方比例：缓存 bar 计数 + 采样点（P > 当时累计VWAP）
        aft_bars = [x for x in bars if x['t'] > '13:00']
        if iv.get('AFTERNOON_VWAP_RATIO') is not None and aft_bars:
            n0 = len(aft_bars)
            k0 = int(round(iv['AFTERNOON_VWAP_RATIO'] * n0))
            add_samples = [s for s in samples if s['t'] > '13:00' and s.get('vwap') and s.get('P')]
            if add_samples:
                good = sum(1 for s in add_samples if s['P'] > s['vwap'])
                out['AFTERNOON_VWAP_RATIO'] = (k0 + good) / (n0 + len(add_samples))
        # 2) R1400 / R1430 / 尾盘贡献率：用最新价刷新
        p1400 = _f(iv.get('PRICE_1400'))
        p1430 = _f(iv.get('PRICE_1430'))
        if p1400 and p1400 > 0:
            out['R1400'] = (P / p1400 - 1) * 100
        if p1430 and p1430 > 0:
            out['R1430'] = (P / p1430 - 1) * 100
            if abs(P - C1) > 1e-9:
                out['TAIL_CONTRIBUTION'] = (P - p1430) / (P - C1) * 100
        # 3) 尾盘最大回撤：缓存尾盘 bar + 采样价 + 最新价
        tail_prices = [x['close'] for x in bars if x['t'] > '14:30']
        tail_prices += [s['P'] for s in samples if s['t'] > '14:30' and s.get('P')]
        if tail_prices:
            prices = tail_prices + [P]
            mx = prices[0]
            mdd = 0.0
            for x in prices:
                if x > mx:
                    mx = x
                if mx > 0:
                    mdd = max(mdd, (mx - x) / mx * 100)
            out['TAIL_MDD'] = mdd
        # 4) 尾盘量比：用累计成交量差补足尾盘每分钟均量
        base_bars = [x for x in bars if '13:00' < x['t'] <= '14:30']
        v_now = _f(b.get('V_hand'))
        if base_bars and v_now and asof > '14:30':
            base_avg = float(np.mean([x['vol'] for x in base_bars]))
            bar_len = 5.0 if iv.get('INTRADAY_GRANULARITY') == '5m' else 1.0
            v_1430 = sum(x['vol'] for x in bars if x['t'] <= '14:30')
            mins_tail = _hm(asof) - _hm('14:30')
            if base_avg > 0 and mins_tail >= 1 and v_now > v_1430:
                tail_rate = (v_now - v_1430) / mins_tail * bar_len
                out['TAIL_VOL_RATIO'] = tail_rate / base_avg
        out['INTRADAY_EXTENDED'] = True
        return out

    # ── 漏斗筛选 ──
    def _screen(self, ctx, base_map, filt, env, exclude=None):
        """按给定过滤配置做完整漏斗筛选。
        返回 (cand_list, funnel, data_missing_codes)
        """
        cfg = self.cfg
        funnel = Funnel(cfg)
        codes = sorted(c for c in base_map.keys() if c not in (exclude or set()))
        funnel.set('raw', len(codes))
        # 阶段1：基础风险过滤 C01-C04
        funnel.set_stage_input('raw', len(codes))
        s1 = []
        for c in codes:
            b = base_map[c]
            fail = (cond_c01_fail(b, cfg)
                    or cond_c02_fail(ctx.list_days(c), filt)
                    or cond_c03_fail(b, filt)
                    or cond_c04_fail(b, filt))
            if fail:
                funnel.reject(fail)
            else:
                s1.append(c)
        funnel.set('base_risk', len(s1))

        # 阶段2：首阳过滤 C05-C10（先行情类 C05-C07，再历史类 C08-C10）
        funnel.set_stage_input('base_risk', len(s1))
        s2a = []
        for c in s1:
            fail = cond_quote_first_bull_fail(base_map[c], filt)
            if fail:
                funnel.reject(fail)
            else:
                s2a.append(c)
        hist_map = self._load_hist(ctx, s2a, base_map, env['now']) if s2a else {}
        s2 = []
        for c in s2a:
            fail = cond_hist_first_bull_fail(hist_map.get(c), filt)
            if fail:
                funnel.reject(fail)
            else:
                s2.append(c)
        funnel.set('first_bull', len(s2))

        # 阶段3：温和放量 C12 换手 + C11 VR5（先用进度外推做宽松预筛，取到分钟数据后精确判定）
        funnel.set_stage_input('first_bull', len(s2))
        s3a = []
        for c in s2:
            fail = cond_turnover_fail(base_map[c], filt)
            if fail:
                funnel.reject(fail)
            else:
                s3a.append(c)
        ft = cfg['FACTOR']
        elapsed = env['elapsed']
        prog = 1.0 if elapsed >= 240 else intraday_amount_progress(elapsed)
        s3 = []
        for c in s3a:
            b = base_map[c]
            h = hist_map.get(c) or {}
            ma5 = _f(h.get('VOL_MA5'))
            vh = _f(b.get('V_hand'))
            if not ma5 or not vh or prog <= 0:
                funnel.reject('C11')    # 无历史均量无法估算 VR5 → 视同 VR5 不可用淘汰
                continue
            vr_pre = (vh / prog) / ma5
            lo = filt['vr5_min'] * float(ft['vr_pre_min_ratio'])
            hi = filt['vr5_max'] * float(ft['vr_pre_max_ratio'])
            if lo <= vr_pre <= hi:
                s3.append(c)
            else:
                funnel.reject('C11')    # 预筛明显不在区间（宽松误差带外）→ 不进入分钟预取
        # 并行取分钟（1 分钟 + 5 分钟）
        if s3:
            self.minute.prefetch(s3, replay_date=self.replay_date)
        s4 = []
        stage3 = {}
        vr_pre_max = filt['vr5_max']
        for c in s3:
            b = base_map[c]
            h = hist_map.get(c) or {}
            today = compute_today_factors(h, b.get('P'))
            bars, gran, b5map = self._minute_slice(c, env['asof_hhmm'], env['today_iso'])
            iv = compute_intraday_factors(bars, env['asof_hhmm'], b.get('C1'), b.get('P'), gran or '1m')
            iv = self._extend_intraday(iv, bars, c, env, b)
            vr = compute_vr_factors(b.get('V_hand'), b5map, env['today_iso'], env['asof_hhmm'],
                                    h.get('VOL_MA5'), h.get('VOL_MA20'), elapsed, cfg)
            vr['VR_TODAY_HAND'] = b.get('V_hand')
            rec = {'ts_code': c, 'base': b, 'hist': h, 'today': today, 'intraday': iv, 'vr': vr}
            stage3[c] = rec
            fail = cond_vr5_fail(vr.get('VR5'), filt)
            if fail:
                funnel.reject(fail)
            else:
                s4.append(c)
        env.setdefault('debug', {}).update(stage3)
        iv_missing = sum(1 for c in s3 if int(stage3[c]['intraday'].get('INTRADAY_BARS') or 0) == 0)
        env['intraday_missing'] = int(env.get('intraday_missing', 0)) + iv_missing
        env['minute_prefetch'] = int(env.get('minute_prefetch', 0)) + len(s3)
        funnel.set('vol_volume', len(s4))

        # 阶段4：股价位置 C13-C16
        funnel.set_stage_input('vol_volume', len(s4))
        s5 = []
        for c in s4:
            rec = stage3[c]
            fail = cond_position_fail(rec['base'], rec['intraday'], filt)
            if fail:
                funnel.reject(fail)
            else:
                s5.append(c)
        funnel.set('price_pos', len(s5))

        # 阶段5：K线质量 C17-C18
        funnel.set_stage_input('price_pos', len(s5))
        s6 = []
        for c in s5:
            b = stage3[c]['base']
            risk_hit = bool(self._risk_event_fn(c)) if callable(self._risk_event_fn) else False
            fail = cond_kline_fail(b, filt, risk_event_hit=risk_hit)
            if fail:
                funnel.reject(fail)
            else:
                s6.append(c)
        funnel.set('kline_quality', len(s6))

        # 阶段6：分时承接核心数据可用性
        funnel.set_stage_input('kline_quality', len(s6))
        s7 = []
        data_missing = []
        for c in s6:
            rec = stage3[c]
            if cond_intraday_core_ok(rec['base'], rec['intraday'], cfg):
                s7.append(c)
            else:
                funnel.reject('C19')
                data_missing.append(c)
        funnel.set('intraday_core', len(s7))
        funnel.set('final_candidates', len(s7))
        cands = [stage3[c] for c in s7]
        return cands, funnel, data_missing

    # ── 候选打分 ──
    def _score_candidate(self, cand, env, mode='standard', relaxed=None):
        cfg = self.cfg
        b, h, today, iv, vr = cand['base'], cand['hist'], cand['today'], cand['intraday'], cand['vr']
        f = assemble_factors(b, h, today, iv, vr, env)
        stats = score_stock(f, cfg)
        risk = compute_risk(f, cfg)
        pattern = classify_pattern(f, cfg)
        base_score = stats['base_score']
        penalty = risk['penalty']
        final_score = round(max(0.0, min(100.0, base_score - penalty)), 1)
        degraded = []
        if vr.get('VR_DEGRADED'):
            degraded.append('VR5/VR20 进度外推（历史同期分钟量不可用）')
        if iv.get('INTRADAY_GRANULARITY') == '5m':
            degraded.append('分时因子为5分钟K线粒度')
        if not env.get('theme_available'):
            degraded.append('概念板块数据不可用')
        missing = [k for k in KEY_FACTOR_FIELDS if f.get(k) is None]
        eff_full = stats['eff_full']
        comp = f"{eff_full:.0f}/100" + (f"（降级{len(degraded)}项）" if degraded else "")
        core_ok = cond_intraday_core_ok(b, iv, cfg)
        row = {
            'ts_code': f['ts_code'], 'name': f.get('name') or '', 'industry': f.get('industry') or '未分类',
            'mode': mode, 'relaxed': list(relaxed or []),
            'P': f.get('P'), 'R': f.get('R'), 'OPEN_R': f.get('OPEN_R'), 'BODY': f.get('BODY'),
            'AMP': f.get('AMP'), 'CLV': f.get('CLV'), 'HIGH_DD': f.get('HIGH_DD'),
            'BODY_RATIO': f.get('BODY_RATIO'), 'VWAP': f.get('VWAP'), 'VWAP_DEV': f.get('VWAP_DEV'),
            'TURN': f.get('TURN'), 'AMT_YI': f.get('AMT_YI'), 'MV_YI': f.get('MV_YI'),
            'VR5': f.get('VR5'), 'VR20': f.get('VR20'), 'VR_SOURCE': f.get('VR_SOURCE'),
            'RET5': f.get('RET5'), 'RET20': f.get('RET20'), 'RET60': f.get('RET60'),
            'POS60': f.get('POS60'), 'MA_SPREAD': f.get('MA_SPREAD'), 'MA20_SLOPE': f.get('MA20_SLOPE'),
            'AMP10': f.get('AMP10'), 'BREAK5': f.get('BREAK5'), 'BREAK10': f.get('BREAK10'),
            'BREAK_DIST': f.get('BREAK_DIST'),
            'AFTERNOON_VWAP_RATIO': f.get('AFTERNOON_VWAP_RATIO'), 'R1400': f.get('R1400'),
            'R1430': f.get('R1430'), 'TAIL_MDD': f.get('TAIL_MDD'),
            'TAIL_CONTRIBUTION': f.get('TAIL_CONTRIBUTION'), 'R1430_BASE': f.get('R1430_BASE'),
            'TAIL_VOL_RATIO': f.get('TAIL_VOL_RATIO'),
            'IND_R': f.get('IND_R'), 'IND_RANK': f.get('IND_RANK'), 'IND_UP_RATIO': f.get('IND_UP_RATIO'),
            'IND_RET3': f.get('IND_RET3'), 'EXCESS_R': f.get('EXCESS_R'),
            'THEME_LIMIT_COUNT': f.get('THEME_LIMIT_COUNT'), 'THEME_CONCEPTS': f.get('THEME_CONCEPTS'),
            'INTRADAY_GRANULARITY': f.get('INTRADAY_GRANULARITY'),
            'score_items': stats['items'], 'group_scores': stats['groups'],
            'scores': {
                'items': stats['items'], 'groups': stats['groups'],
                'earned_total': stats['earned_total'], 'eff_full': eff_full,
                'base_score': round(base_score, 2),
                'risk_penalty': penalty, 'risk_ids': risk['ids'], 'risk_labels': risk['labels'],
                'final_score': final_score,
            },
            'base_score': round(base_score, 2), 'risk_penalty': penalty,
            'final_score': final_score, 'grade': grade_of(final_score, cfg),
            'eff_weight': eff_full, 'data_completeness': comp,
            'risk_items': [{'id': it['id'], 'desc': it['desc'], 'pts': it['pts']} for it in risk['kept']],
            'risk_labels': risk['ids'], 'risk_names': risk['labels'],
            'pattern_primary': pattern['name'], 'pattern_tags': pattern['tags'],
            'intraday_core_ok': bool(core_ok),
            'degraded': degraded, 'missing': missing,
            'factors': f,
            'status': '', 'rank': None,
            'first_signal': None, 'latest_price': f.get('P'),
            'invalid_time': None, 'invalid_reason': None,
        }
        row['reason'] = build_reason(row, cfg)
        row['risk_note'] = build_risk_note(row)
        return row

    # ── 状态赋值 ──
    def _state_path(self, trade_date):
        return os.path.join(self.cfg['DATA_SOURCE']['cache_dir'], f'fbo_live_state_{trade_date}.json')

    def _ensure_state(self, trade_date):
        if self.state.get('date') == trade_date:
            return
        self.state = {'date': trade_date, 'first': {}, 'first_saved': False, 'final_saved': False,
                      'pushed_first': False, 'pushed_final': False, 'pushed_final_invalid': False,
                      'last_formal': []}
        p = self._state_path(trade_date)
        if os.path.exists(p):
            try:
                with open(p, 'r', encoding='utf-8') as fh:
                    saved = json.load(fh)
                if saved.get('date') == trade_date:
                    self.state.update(saved)
            except Exception:
                pass

    def _save_state(self, trade_date):
        try:
            p = self._state_path(trade_date)
            with open(p, 'w', encoding='utf-8') as fh:
                json.dump(self.state, fh, ensure_ascii=False, indent=1)
        except Exception as e:
            print(f"⚠ [首阳隔夜] 状态保存失败: {e}")

    def _assign_statuses(self, rows, ext_rows, market, phase, preview, now):
        labels = self.cfg['SIGNAL_STATUS']
        if preview or phase in ('preview', 'closed'):
            for r in rows:
                r['status'] = labels['preview']
            for r in ext_rows:
                r['status'] = labels['extended']
            return
        if phase in ('pool', 'update'):
            for r in rows:
                r['status'] = labels['pool']
            for r in ext_rows:
                r['status'] = labels['extended']
            return
        # 正式窗口（14:50-14:56）
        st = self.state
        min_score = market.get('min_stock_score')
        # 1) 已有首次信号基线的：失效 / 追价检查
        for r in rows:
            base = st['first'].get(r['ts_code'])
            if base is None:
                continue
            status, reasons, _chase = check_signal_state(r, base, market, self.cfg)
            r['first_signal'] = {'time': base['time'], 'price': base['price']}
            r['latest_price'] = r.get('P')
            if status == 'invalid':
                r['status'] = labels['invalid']
                r['invalid_time'] = now.strftime('%H:%M:%S')
                r['invalid_reason'] = '；'.join(reasons)
            elif status == 'chase':
                r['status'] = labels['chase']
        # 2) 正式推荐 Top3（按排名，行业去重；不足 3 只不强行补足）
        picked = []
        if not market.get('circuit_breaker') and min_score is not None:
            ind_cnt = defaultdict(int)
            ind_max = int(self.cfg['RANKING'].get('formal_same_industry_max', 1))
            for r in rows:
                if r['status'] in (labels['invalid'], labels['chase']):
                    continue
                if (r.get('final_score') or 0) < min_score:
                    continue
                if (r.get('eff_weight') or 0) < float(self.cfg['RANKING']['min_effective_weight']):
                    continue
                if not r.get('intraday_core_ok'):
                    continue
                ind = r.get('industry') or r['ts_code']
                if ind_cnt[ind] >= ind_max:
                    continue
                ind_cnt[ind] += 1
                picked.append(r)
                if len(picked) >= int(self.cfg['RANKING']['formal_top_n']):
                    break
        picked_ids = {id(r) for r in picked}
        for r in rows:
            if id(r) in picked_ids:
                r['status'] = labels['formal']
                base = st['first'].get(r['ts_code'])
                if base is None:
                    base = {'time': now.strftime('%H:%M:%S'), 'price': r.get('P'),
                            'score': r.get('final_score'), 'risk_ids': list(r.get('risk_labels') or []),
                            'name': r.get('name'), 'industry': r.get('industry')}
                    st['first'][r['ts_code']] = base
                r['first_signal'] = {'time': base['time'], 'price': base['price']}
                r['latest_price'] = r.get('P')
                r['invalid_time'] = None
                r['invalid_reason'] = None
            elif r.get('status') not in (labels['invalid'], labels['chase']):
                r['status'] = labels['observe']
        for r in ext_rows:
            r['status'] = labels['extended']

    # ── 一次完整扫描 ──
    def run(self, now, phase=None, quotes_override=None, preview=None):
        cfg = self.cfg
        replay = self.replay_date is not None
        if phase is None:
            phase = 'preview' if replay else phase_of(now, cfg, self._is_trading_day(now))
        if preview is None:
            preview = replay or phase in ('preview', 'closed')
        asof_hhmm = '15:00' if replay else now.strftime('%H:%M')
        elapsed = 240.0 if replay else elapsed_trade_minutes(now)
        if replay:
            today_iso = datetime.strptime(self.replay_date, '%Y%m%d').strftime('%Y-%m-%d')
        else:
            today_iso = now.strftime('%Y-%m-%d')
        trade_date = self.replay_date or now.strftime('%Y%m%d')

        ctx = self._get_daily_ctx(now)
        if quotes_override is not None:
            quotes, qmeta = quotes_override, {'source': 'override', 'n': len(quotes_override), 'valid': len(quotes_override)}
        else:
            quotes, qmeta = self._get_quotes(now, ctx)
        base_map = self._prepare_base(quotes, ctx)
        if not replay:
            today_str = now.strftime('%Y%m%d')
            if self._samples_date != today_str:
                self._samples_date = today_str
                self._samples = {}
            self._record_samples(now, base_map)
        ind_stats = compute_industry_stats(base_map, ctx)
        stock_themes, theme_members = self._get_theme_refs(ctx)
        concept_limit = compute_concept_limit_counts(base_map, theme_members)
        env = {
            'asof_hhmm': asof_hhmm, 'elapsed': elapsed, 'today_iso': today_iso, 'now': now,
            'ind_stats': ind_stats, 'stock_themes': stock_themes, 'theme_members': theme_members,
            'concept_limit': concept_limit, 'theme_available': bool(stock_themes), 'debug': {},
        }
        # 标准模式
        filt_std = build_filter(cfg, extended=False)
        cands_std, funnel_std, data_missing = self._screen(ctx, base_map, filt_std, env)
        rows_std = [self._score_candidate(c, env, mode='standard') for c in cands_std]
        rank_rows(rows_std, cfg)
        # 扩展模式（标准初筛不足 5 只时自动运行；仅放宽 5 项；不重复加入标准候选）
        ext_rows, ext_funnel, ext_triggered = [], None, False
        if len(rows_std) < int(cfg['EXTENSION']['trigger_below']):
            ext_triggered = True
            filt_ext = build_filter(cfg, extended=True)
            std_codes = {r['ts_code'] for r in rows_std}
            cands_ext, ext_funnel, _ = self._screen(ctx, base_map, filt_ext, env, exclude=std_codes)
            rel = relaxed_labels(cfg, filt_std, filt_ext)
            ext_rows = [self._score_candidate(c, env, mode='extended', relaxed=rel) for c in cands_ext]
            rank_rows(ext_rows, cfg)
        # 市场环境
        pct1400 = self._market_1400_pct(trade_date)
        metrics = compute_market_metrics(base_map, ctx.prev_limit_up, pct1400)
        market = score_market(metrics, cfg)
        # 信号状态
        self._assign_statuses(rows_std, ext_rows, market, phase, preview, now)
        formal_top3 = [r for r in rows_std if r.get('status') == cfg['SIGNAL_STATUS']['formal']]
        # 失效记录（已有基线但本轮不在候选中）
        invalidated = []
        if phase in ('formal', 'final') and not preview:
            inv = cfg['INVALIDATION']
            cur = {r['ts_code'] for r in rows_std}
            for code, base in list((self.state.get('first') or {}).items()):
                if code in cur:
                    continue
                b = base_map.get(code)
                reasons = []
                latest = None
                if b:
                    latest = b.get('P')
                    if inv.get('price_below_vwap') and (b.get('VWAP_DEV') is None or b['VWAP_DEV'] <= 0):
                        reasons.append('当前价格跌破VWAP')
                    if b.get('R') is not None and b['R'] < inv['pct_below']:
                        reasons.append(f"当前涨幅{b['R']:.2f}%跌破{inv['pct_below']:.0f}%")
                    if b.get('CLV') is not None and b['CLV'] < inv['clv_below']:
                        reasons.append(f"CLV={b['CLV']:.2f}跌破{inv['clv_below']}")
                    fp = _f(base.get('price'))
                    if fp and fp > 0 and latest:
                        chg = (latest / fp - 1) * 100
                        if chg < inv['drop_from_first_pct']:
                            reasons.append(f"较首次信号价下跌{-chg:.2f}%超过{-inv['drop_from_first_pct']:.0f}%")
                if market.get('circuit_breaker'):
                    reasons.append('市场触发风险熔断')
                if market.get('min_stock_score') is None:
                    reasons.append('最终评分低于市场准入要求')
                if not reasons:
                    reasons.append('不再满足硬性过滤条件/未进入本轮候选')
                invalidated.append({
                    'ts_code': code, 'name': base.get('name') or ctx.name_of.get(code, ''),
                    'industry': ctx.industry_of.get(code) or '未分类', 'mode': 'standard',
                    'status': cfg['SIGNAL_STATUS']['invalid'], 'rank': None,
                    'final_score': None, 'base_score': None, 'risk_penalty': None,
                    'eff_weight': None, 'data_completeness': '',
                    'first_signal': {'time': base.get('time'), 'price': base.get('price')},
                    'latest_price': latest, 'invalid_time': now.strftime('%H:%M:%S'),
                    'invalid_reason': '；'.join(reasons), 'reason': '信号失效',
                    'risk_note': '；'.join(reasons), 'risk_labels': [], 'risk_items': [],
                    'pattern_primary': '', 'pattern_tags': [], 'relaxed': [], 'degraded': [],
                    'factors': {}, 'scores': {}, 'P': latest,
                })
        # 漏斗分数段分布
        dist = self._score_dist(rows_std)
        funnel_dict = funnel_std.to_dict(score_dist=dist, extra={
            'minute_prefetch': int(env.get('minute_prefetch', 0)),
            'intraday_missing': int(env.get('intraday_missing', 0))})
        ext_funnel_dict = ext_funnel.to_dict(score_dist=self._score_dist(ext_rows)) if ext_funnel else None
        degraded = []
        if env.get('intraday_missing'):
            degraded.append(f"分时分钟数据缺失 {env['intraday_missing']} 只（东财分钟通道不可用/被限流）→ 分时承接核心缺失，不生成正式推荐")
        if replay:
            degraded.append(f"历史预览：以 {self.replay_date} 收盘日线模拟当日行情（收盘口径）")
        if market.get('normalized'):
            degraded.append('市场环境缺失项 ' + ','.join(market.get('missing') or []) + '（按可用项满分归一化）')
        if not env.get('theme_available'):
            degraded.append('概念板块映射不可用（G4 按缺失权重处理）')
        degraded.append('条件⑱重大风险事件：现有数据源无实时公告/新闻接口，未启用（仅名称类风险）')
        res = {
            'trade_date': trade_date, 'now': now, 'now_str': now.strftime('%Y-%m-%d %H:%M'),
            'phase': phase, 'preview': bool(preview), 'replay': replay, 'replay_date': self.replay_date,
            'market': market, 'market_metrics': metrics, 'funnel': funnel_dict,
            'ext_funnel': ext_funnel_dict, 'ext_triggered': ext_triggered,
            'candidates': rows_std, 'extended': ext_rows, 'formal_top3': formal_top3,
            'invalidated': invalidated, 'data_missing': data_missing,
            'quotes_meta': qmeta, 'degraded': degraded,
            'risk_event_supported': False,
        }
        res['summary'] = self._summary(res)
        return res

    @staticmethod
    def _score_dist(rows):
        fs = [r.get('final_score') or 0 for r in rows]
        return {'ge75': sum(1 for x in fs if x >= 75), 'ge80': sum(1 for x in fs if x >= 80),
                'ge85': sum(1 for x in fs if x >= 85), 'ge90': sum(1 for x in fs if x >= 90)}

    def _summary(self, res):
        m = res['market']
        st = {s['key']: s['count'] for s in res['funnel']['stages']}
        rows = res['candidates']
        if rows:
            w = min(r['eff_weight'] for r in rows)
            ndeg = sum(1 for r in rows if r['degraded'])
            comp = f"最低有效权重 {w:.0f}/100" + (f"（含降级提示{ndeg}只）" if ndeg else "（无降级）")
        else:
            comp = '—'
        return {
            'market_score': m.get('market_score'), 'market_raw': m.get('raw_score'),
            'market_full': m.get('full_score'), 'market_status': m.get('status'),
            'min_stock_score': m.get('min_stock_score'), 'circuit_breaker': m.get('circuit_breaker'),
            'breaker_reasons': m.get('breaker_reasons') or [],
            'raw': st.get('raw'), 'base_risk': st.get('base_risk'), 'first_bull': st.get('first_bull'),
            'vol_volume': st.get('vol_volume'), 'price_pos': st.get('price_pos'),
            'kline_quality': st.get('kline_quality'), 'intraday_core': st.get('intraday_core'),
            'final_candidates': st.get('final_candidates'),
            'standard_candidates': len(rows), 'extended_candidates': len(res['extended']),
            'formal_count': len(res['formal_top3']), 'ext_triggered': res.get('ext_triggered'),
            'data_completeness': comp, 'score_dist': res['funnel'].get('score_dist'),
        }

    def _market_1400_pct(self, trade_date):
        try:
            p = self.cfg['DATA_SOURCE']['market_1400_cache']
            if os.path.exists(p):
                with open(p, 'r', encoding='utf-8') as fh:
                    rec = json.load(fh)
                if str(rec.get('date')) == str(trade_date):
                    return _f(rec.get('eq_pct'))
        except Exception:
            pass
        return None

    # ══════════════════════════════════════════
    # 实时周期（主程序每轮调用）
    # ══════════════════════════════════════════
    def cycle(self, now, quotes_override=None, use_store=True):
        cfg = self.cfg
        trade_date = now.strftime('%Y%m%d')
        phase = phase_of(now, cfg, self._is_trading_day(now))
        if phase in ('preview', 'closed'):
            return {'skip': True, 'phase': phase,
                    'reason': '非正式信号时段（14:30-14:56 为正式窗口），不产生新入场信号'}
        gap_key = 'formal' if phase == 'final' else phase
        min_gap = max(10.0, float(cfg['PHASE_REFRESH'].get(gap_key, 60)) - 5.0)
        if self._last_run_ts and (now.timestamp() - self._last_run_ts) < min_gap:
            return {'skip': True, 'phase': phase, 'reason': '刷新间隔未到'}
        self._last_run_ts = now.timestamp()
        self._ensure_state(trade_date)
        st = self.state
        res = self.run(now, phase=phase, quotes_override=quotes_override)
        res['mode_tag'] = {'pool': '盘中候选池', 'update': '盘中更新',
                           'formal': '正式信号', 'final': '最终快照'}.get(phase, phase)
        if phase == 'pool':
            stype = 'pool'
        elif phase == 'update':
            stype = 'update'
        elif phase == 'formal':
            stype = 'first_1450' if not st.get('first_saved') else 'latest'
        else:
            stype = 'final_1456'
        res['snapshot_type'] = stype

        # 推送判定（去重：同一信号内容不重复推送）
        formal_codes = [x['ts_code'] for x in res['formal_top3']]
        inval_codes = [x['ts_code'] for x in (res.get('invalidated') or [])]
        push = False
        if phase == 'formal':
            if not st.get('pushed_first'):
                push = True
                st['pushed_first'] = True
                st['first_saved'] = True
            elif formal_codes != list(st.get('last_formal') or []) and formal_codes:
                push = True
        elif phase == 'final':
            if not st.get('pushed_final'):
                push = True
                st['pushed_final'] = True
                st['final_saved'] = True
            elif inval_codes and not st.get('pushed_final_invalid'):
                push = True
                st['pushed_final_invalid'] = True
        if push:
            res['push'] = True
            res['push_title'] = self._push_title(res, phase)
            res['push_content'] = format_wechat(res)
            st['last_formal'] = formal_codes
        else:
            res['push'] = False

        if use_store and self.store is not None:
            try:
                self.store.save_snapshot(trade_date, stype, res)
                self.store.save_funnel(trade_date, stype, res['funnel'], res['market'])
            except Exception as e:
                print(f"⚠ [首阳隔夜] 快照落库失败: {e}")
        if phase in ('formal', 'final'):
            self._save_state(trade_date)
        res['console'] = format_console(res, cfg)
        return res

    def _push_title(self, res, phase):
        tag = {'formal': '正式信号', 'final': '最终快照'}.get(phase, phase)
        n = len(res.get('formal_top3') or [])
        return f"🌅 {self.cfg['STRATEGY_NAME_CN']}·{tag} {res['now'].strftime('%m-%d %H:%M')} 正式推荐{n}只"


# ════════════════════════════════════════════════════════════
# 14:00 全A等权快照（M5 基准）
# ════════════════════════════════════════════════════════════
def record_market_1400(now=None, cfg=None):
    """14:00 记录全A等权涨幅（M5 基准）→ 写本地缓存 json；返回记录 dict 或 None"""
    cfg = cfg or DEFAULT
    now = now or datetime.now()
    ds = cfg['DATA_SOURCE']
    ctx = None
    try:
        ctx = DailyContext(now.strftime('%Y%m%d'), cfg)
        quotes = fetch_sina_quotes(ctx.ref_codes, cfg)
        vals = []
        for q in quotes.values():
            pre = _f(q.get('last_close'))
            px = _f(q.get('price'))
            if pre and px and pre > 0 and px > 0:
                vals.append((px / pre - 1) * 100)
        if not vals:
            return None
        rec = {'date': now.strftime('%Y%m%d'), 'time': now.strftime('%H:%M:%S'),
               'eq_pct': float(np.mean(vals)), 'n': len(vals)}
        try:
            with open(ds['market_1400_cache'], 'w', encoding='utf-8') as fh:
                json.dump(rec, fh, ensure_ascii=False)
        except Exception:
            pass
        return rec
    except Exception as e:
        print(f"⚠ [首阳隔夜] 14:00 全A等权快照失败: {e}")
        return None
    finally:
        if ctx is not None:
            ctx.close()


# ════════════════════════════════════════════════════════════
# 控制台 / 微信输出
# ════════════════════════════════════════════════════════════
def _dw(s):
    return sum(2 if unicodedata.east_asian_width(ch) in ('W', 'F') else 1 for ch in str(s))


def _pad(s, width, align='left'):
    s = str(s)
    d = _dw(s)
    if d > width:
        out, w = '', 0
        for ch in s:
            cw = 2 if unicodedata.east_asian_width(ch) in ('W', 'F') else 1
            if w + cw > width:
                break
            out += ch
            w += cw
        s, d = out, w
    pad = ' ' * max(0, width - d)
    return (pad + s) if align == 'right' else (s + pad)


def _fv(v, nd=2, suffix='', sign=False):
    x = _f(v)
    if x is None:
        return '—'
    s = f"{x:+.{nd}f}" if sign else f"{x:.{nd}f}"
    return s + suffix


def _fpct(v, nd=1, sign=True):
    x = _f(v)
    if x is None:
        return '—'
    return (f"{x:+.{nd}f}%" if sign else f"{x:.{nd}f}%")


def _table_row_cells(r):
    """主表 28 列取值（顺序 = TABLE_COLUMNS）"""
    rank = r.get('rank') if r.get('rank') is not None else '—'
    pat = r.get('pattern_primary') or ''
    return [
        str(rank), r.get('ts_code', ''), r.get('name', ''), r.get('industry', '') or '—',
        pat, r.get('grade', '') or '—', _fv(r.get('final_score'), 1),
        _fv(r.get('P'), 2), _fpct(r.get('R'), 2), _fpct(r.get('BODY'), 2),
        _fv(r.get('VR5'), 2), _fv(r.get('VR20'), 2), _fpct(r.get('TURN'), 1, sign=False),
        _fv(r.get('AMT_YI'), 2) + ('亿' if _f(r.get('AMT_YI')) is not None else ''),
        _fv(r.get('MV_YI'), 1) + ('亿' if _f(r.get('MV_YI')) is not None else ''),
        _fpct(r.get('RET5'), 2), _fpct(r.get('RET20'), 2),
        _fv(r.get('POS60'), 2), _fv(r.get('MA_SPREAD'), 2) + ('%' if _f(r.get('MA_SPREAD')) is not None else ''),
        _fv(r.get('CLV'), 2),
        _fpct(r.get('VWAP_DEV'), 2),
        _fpct((r.get('AFTERNOON_VWAP_RATIO') or 0) * 100 if r.get('AFTERNOON_VWAP_RATIO') is not None else None, 0, sign=False),
        _fpct(r.get('TAIL_MDD'), 2, sign=False),
        _fpct(r.get('TAIL_CONTRIBUTION'), 1, sign=False),
        (f"前{max(r.get('IND_RANK'), 0.1):.0f}%" if r.get('IND_RANK') is not None else '—'),
        (f"-{r.get('risk_penalty'):.0f}" if r.get('risk_penalty') else '0'),
        r.get('status', '') or '—', r.get('reason', '') or '—',
    ]


TABLE_WIDTHS = [4, 10, 9, 10, 17, 4, 6, 7, 7, 7, 5, 5, 6, 7, 8, 7, 8, 6, 6, 5, 7, 8, 7, 7, 6, 5, 10, 60]


def _format_main_table(rows, cfg=None):
    cfg = cfg or DEFAULT
    cols = cfg['TABLE_COLUMNS']
    all_cells = [_table_row_cells(r) for r in rows]
    widths = []
    for i, c in enumerate(cols):
        cap = 60 if i == len(cols) - 1 else 20
        mx = _dw(c)
        for cells in all_cells:
            mx = max(mx, min(_dw(cells[i]), cap))
        widths.append(mx)
    lines = []
    head = ' | '.join(_pad(c, w) for c, w in zip(cols, widths))
    lines.append(head)
    lines.append('-+-'.join('-' * w for w in widths))
    for cells in all_cells:
        lines.append(' | '.join(_pad(c, w) for c, w in zip(cells, widths)))
    return '\n'.join(lines)


def _format_score_detail(r, cfg=None):
    cfg = cfg or DEFAULT
    gs = r.get('group_scores') or {}
    parts = []
    for g in ('A', 'B', 'C', 'D', 'E', 'F', 'G', 'H'):
        gg = gs.get(g) or {}
        e = gg.get('earned', 0.0)
        m = gg.get('max', 0.0)
        avail = gg.get('avail_max', 0.0)
        tag = ''
        if avail < m:
            tag = f"[可用{avail:.0f}]"
        parts.append(f"{cfg['SCORE_GROUPS'][g]['cn']} {e:g}/{m:g}{tag}")
    parts.append(f"风险扣分 -{r.get('risk_penalty'):g}" if r.get('risk_penalty') else "风险扣分 0")
    parts.append(f"最终得分 {r.get('final_score')}")
    return '  '.join(parts)


def format_console(result, cfg=None):
    cfg = cfg or DEFAULT
    r = result
    m = r['market']
    s = r['summary']
    L = []
    L.append('=' * 120)
    title = f"{cfg['STRATEGY_NAME_CN']}  |  {r['now_str']}"
    if r.get('replay'):
        tag = f"【历史预览】以 {r['replay_date']} 收盘口径日线数据功能验证（非实时正式信号）"
    elif r.get('preview'):
        tag = "【预览结果】非正式信号时段（正式信号窗口 14:50-14:56）"
    elif r.get('phase') == 'pool':
        tag = "【候选池·初步扫描 14:30-14:44】14:50 生成正式信号"
    elif r.get('phase') == 'update':
        tag = "【候选池·持续更新 14:45-14:49】14:50 生成正式信号"
    elif r.get('phase') == 'formal':
        tag = "【正式信号窗口 14:50-14:56】实时更新排名与风险状态"
    elif r.get('phase') == 'final':
        tag = "【14:56 最终候选快照】"
    else:
        tag = ""
    L.append(title + ('   ' + tag if tag else ''))
    L.append('=' * 120)

    # ── 顶部汇总 ──
    ms = m.get('market_score')
    mscore_txt = f"{ms:.1f} / 100"
    if m.get('normalized'):
        mscore_txt += f"（可用项 {m.get('raw_score'):.0f}/{m.get('full_score'):.0f} 归一化；缺失 {','.join(m.get('missing') or [])}）"
    min_s = m.get('min_stock_score')
    status_txt = m.get('status') or '—'
    if min_s is not None:
        status_txt += f"（个股最低入选 {min_s:.0f} 分）"
    else:
        status_txt += "（暂停正式推荐）"
    cb_txt = '触发熔断：' + '；'.join(m.get('breaker_reasons') or []) if m.get('circuit_breaker') else '正常（未触发熔断）'
    L.append(f"市场环境得分: {mscore_txt}    市场状态: {status_txt}")
    L.append(f"市场风险状态: {cb_txt}")
    L.append(f"全市场扫描数量: {s.get('raw')}    硬性过滤通过数量: {s.get('final_candidates')}    "
             f"标准候选数量: {s.get('standard_candidates')}    扩展候选数量: {s.get('extended_candidates')}    "
             f"正式推荐数量: {s.get('formal_count')}")
    L.append(f"数据完整度: {s.get('data_completeness')}    行情来源: {r['quotes_meta'].get('source')} "
             f"({r['quotes_meta'].get('n')}只)")
    # 市场环境细项
    mi = m.get('items') or {}
    mparts = []
    for k in ('M1', 'M2', 'M3', 'M4', 'M5'):
        it = mi.get(k) or {}
        if it.get('available'):
            v = it.get('value')
            mparts.append(f"{k}={v:.2f}({it.get('score'):g}/{it.get('max'):g})")
        else:
            mparts.append(f"{k}=缺失({it.get('max') or 0:g})")
    L.append("市场细项: " + '  '.join(mparts))
    if r.get('degraded'):
        L.append("数据/口径降级: " + '；'.join(r['degraded']))
    L.append('-' * 120)

    # ── 正式推荐 Top3 ──
    formal = r.get('formal_top3') or []
    L.append(f"★ 正式推荐 Top{cfg['RANKING']['formal_top_n']}（标准模式通过 + 未熔断 + 达市场最低分 + 关键数据完整 + 同行业最多1只）")
    if formal:
        for x in formal:
            L.append(f"  #{x.get('rank')} {x['ts_code']} {x['name']}  [{x.get('industry')}]  形态:{x.get('pattern_primary')}  "
                     f"等级:{x.get('grade')}  综合得分:{x.get('final_score')}  现价:{_fv(x.get('P'))}  涨幅:{_fpct(x.get('R'))}  "
                     f"状态:{x.get('status')}")
            L.append(f"     推荐理由: {x.get('reason')}")
            L.append(f"     风险提示: {x.get('risk_note')}")
    else:
        if r.get('preview'):
            top = r.get('candidates') or []
            mx = top[0].get('final_score') if top else None
            reason_txt = (f"预览模式不输出正式推荐（正式信号窗口 14:50-14:56 生成）；"
                          f"预览最高分 {mx if mx is not None else '—'} / 市场准入 {m.get('min_stock_score') if m.get('min_stock_score') is not None else '暂停'}")
        else:
            reason_txt = '无合格正式推荐（允许空仓）'
            if m.get('circuit_breaker'):
                reason_txt += '｜市场熔断，全部标记观察'
            elif m.get('min_stock_score') is None:
                reason_txt += '｜弱势市场暂停正式推荐'
            elif not r.get('candidates'):
                reason_txt += '｜无标准候选'
            else:
                reason_txt += f"｜候选得分未达市场准入 {m.get('min_stock_score')}"
        L.append('  ' + reason_txt)
    if r.get('invalidated'):
        L.append("⚠ 失效信号（14:50 首次信号后跟踪）:")
        for x in r['invalidated']:
            fs = x.get('first_signal') or {}
            L.append(f"  {x['ts_code']} {x.get('name', '')}  首次信号 {fs.get('time')} @ {_fv(fs.get('price'))}  "
                     f"最新 {_fv(x.get('latest_price'))}  失效({x.get('invalid_time')}): {x.get('invalid_reason')}")
    L.append('-' * 120)

    # ── 主表（标准候选 Top15） ──
    rows = r.get('candidates') or []
    top_n = int(cfg['RANKING']['full_top_n'])
    show = rows[:top_n]
    L.append(f"■ 标准候选清单（全量 {len(rows)} 只，按综合得分 Top{min(top_n, len(rows)) if rows else 0} 展示）")
    if show:
        L.append(_format_main_table(show, cfg))
        if len(rows) > len(show):
            rest = rows[len(show):]
            L.append("  其余合格候选（全量输出，主表仅展示 Top%d）: " % top_n + '、'.join(
                f"#{x.get('rank')}{x['ts_code']} {x['name']}({x.get('final_score')}/{x.get('grade')})" for x in rest))
    else:
        L.append("  （无标准候选）")
    L.append('')
    if rows:
        L.append("■ 评分明细（首阳 /15  温量 /15  位置 /10  突破 /15  K线 /10  承接 /20  板块 /10  流动性 /5  - 风险扣分 = 最终得分）")
        for x in show:
            L.append(f"  #{x.get('rank')} {x['ts_code']} {x['name']}: {_format_score_detail(x, cfg)}")
            if x.get('missing'):
                L.append(f"      缺失因子: {','.join(x['missing'])}    数据完整度: {x.get('data_completeness')}")
        L.append('')
        L.append("■ 推荐理由 / 风险提示（主表推荐理由列有截断，此处完整输出）")
        for x in show:
            L.append(f"  #{x.get('rank')} {x['ts_code']} {x['name']}  形态:{x.get('pattern_primary')}  等级:{x.get('grade')}  "
                     f"状态:{x.get('status')}")
            L.append(f"     推荐理由: {x.get('reason')}")
            L.append(f"     风险提示: {x.get('risk_note')}")
        L.append('')

    # ── 扩展候选 ──
    ext = r.get('extended') or []
    if r.get('ext_triggered'):
        L.append(f"■ 扩展候选 Top{cfg['EXTENSION']['top_n']}（标准模式候选 {len(rows)} 只 < {cfg['EXTENSION']['trigger_below']} 只 → 自动放宽；不替代正式推荐、不重复加入标准候选）")
        if ext:
            rel_txt = '；'.join(ext[0].get('relaxed') or [])
            L.append(f"  放宽条件: {rel_txt}；保留: {cfg['EXTENSION']['keep']}")
            L.append(f"  {'排名':<4} {'代码':<10} {'名称':<9} {'行业':<10} {'形态':<17} {'等级':<4} {'得分':<6} {'现价':<7} {'涨幅':<8} {'VR5':<6} {'CLV':<5} {'VWAP偏离':<8} {'风险扣分':<6} {'状态':<8} 放宽条件 / 推荐理由")
            for x in ext[:int(cfg['EXTENSION']['top_n'])]:
                L.append(f"  {x.get('rank'):<4} {_pad(x['ts_code'], 10)} {_pad(x['name'], 9)} {_pad(x.get('industry') or '—', 10)} "
                         f"{_pad(x.get('pattern_primary') or '', 17)} {_pad(x.get('grade') or '', 4)} {_fv(x.get('final_score'), 1):<6} "
                         f"{_fv(x.get('P'), 2):<7} {_fpct(x.get('R'), 2):<8} {_fv(x.get('VR5'), 2):<6} {_fv(x.get('CLV'), 2):<5} "
                         f"{_fpct(x.get('VWAP_DEV'), 2):<8} {('-%.0f' % x['risk_penalty']) if x.get('risk_penalty') else '0':<6} "
                         f"{_pad(x.get('status') or '', 8)} {'/'.join(x.get('relaxed') or [])} | {x.get('reason')}")
        else:
            L.append("  （扩展模式无合格候选）")
        L.append('')

    # ── 过滤漏斗 ──
    L.append("■ 过滤漏斗（标准模式）")
    for st in r['funnel']['stages']:
        L.append(f"  {st['label']}: {st['count']}")
    mp_n = (r['funnel'].get('minute_prefetch') or 0) if isinstance(r['funnel'], dict) else 0
    if mp_n:
        L.append(f"  分时分钟数据预取: {mp_n} 只；其中分钟数据缺失: {r['funnel'].get('intraday_missing', 0)} 只")
    sd = r['funnel'].get('score_dist') or {}
    L.append(f"  分数分布: ≥75分 {sd.get('ge75', 0)} 只 | ≥80分 {sd.get('ge80', 0)} 只 | ≥85分 {sd.get('ge85', 0)} 只 | ≥90分 {sd.get('ge90', 0)} 只")
    L.append("  各过滤条件淘汰数量（比例 = 占该阶段输入数量）:")
    for c in r['funnel']['cond_rejects']:
        L.append(f"    {c['id']} {c['desc']}: 淘汰 {c['count']} / {c['stage_in']}（{c['ratio']:.1f}%）")
    if r.get('ext_funnel') and r.get('ext_triggered'):
        ef = r['ext_funnel']
        stg = ' → '.join(f"{x['label'].replace('数量', '')}={x['count']}" for x in ef['stages'])
        L.append(f"  扩展模式漏斗: {stg}")
    L.append('=' * 120)
    return '\n'.join(L)


def format_wechat(result, cfg=None):
    cfg = cfg or DEFAULT
    r = result
    m = r['market']
    s = r['summary']
    L = []
    head = f"{cfg['STRATEGY_NAME_CN']}  |  {r['now_str']}"
    if r.get('replay'):
        head += f"（历史预览 {r['replay_date']}）"
    elif r.get('preview'):
        head += "（预览）"
    L.append(head)
    L.append((f"市场环境: {m.get('market_score'):.1f}分 {m.get('status') or '—'}" if m.get('market_score') is not None
              else f"市场环境: — {m.get('status') or '—'}")
             + (f"（个股最低{m.get('min_stock_score'):.0f}分）" if m.get('min_stock_score') is not None else "（暂停正式推荐）"))
    if m.get('circuit_breaker'):
        L.append("⚠ 市场风险熔断: " + '；'.join(m.get('breaker_reasons') or []))
    L.append(f"扫描{s.get('raw')} → 硬过滤{s.get('final_candidates')} → 标准候选{s.get('standard_candidates')} → 正式推荐{s.get('formal_count')}"
             f"（扩展候选{s.get('extended_candidates')}）")
    formal = r.get('formal_top3') or []
    if formal:
        L.append("★ 正式推荐:")
        for x in formal:
            L.append(f"#{x.get('rank')} {x['ts_code']} {x['name']}({x.get('industry')}) {x.get('grade')} {x.get('final_score')}分 "
                     f"现价{_fv(x.get('P'))} 涨{_fpct(x.get('R'))} 形态:{x.get('pattern_primary')}")
            L.append(f"理由: {x.get('reason')}")
            L.append(f"风险: {x.get('risk_note')}")
    else:
        L.append("今日无合格正式推荐（允许空仓）")
    if r.get('invalidated'):
        for x in r['invalidated']:
            L.append(f"失效: {x['ts_code']} {x.get('name', '')} - {x.get('invalid_reason')}")
    obs = [x for x in (r.get('candidates') or []) if x.get('status') == cfg['SIGNAL_STATUS']['observe']]
    if obs:
        L.append("观察候选: " + '、'.join(f"{x['ts_code']}{x['name']}({x.get('final_score')})" for x in obs[:8]))
    if r.get('extended'):
        L.append("扩展候选: " + '、'.join(f"{x['ts_code']}{x['name']}({x.get('final_score')})" for x in r['extended'][:5]))
    return '\n'.join(L)


# ════════════════════════════════════════════════════════════
# CLI
# ════════════════════════════════════════════════════════════
def main(argv=None):
    ap = argparse.ArgumentParser(description='首阳·温量·隔夜 FirstBullishOvernight v1')
    ap.add_argument('--preview', nargs='?', const='LATEST', default=None,
                    help='历史预览：使用最近完整交易日(或指定 YYYYMMDD)本地日线数据功能验证，标记为历史预览')
    ap.add_argument('--live', action='store_true', help='手动实时运行（正式信号窗口外自动标记预览结果）')
    ap.add_argument('--backfill', nargs='?', const='ALL', default=None, help='回填次日行情跟踪（ALL 或指定 YYYYMMDD）')
    ap.add_argument('--no-store', action='store_true', help='不写快照库')
    args = ap.parse_args(argv)

    if args.preview is not None:
        d = args.preview
        if d == 'LATEST':
            conn = sqlite3.connect(f"file:{DEFAULT['DATA_SOURCE']['stock_data_db']}?mode=ro", uri=True)
            d = conn.execute("SELECT MAX(trade_date) FROM daily_cache").fetchone()[0]
            conn.close()
        now = datetime.now()
        eng = FBOEngine(replay_date=d, enable_store=not args.no_store)
        res = eng.run(now, phase='preview', preview=True)
        try:
            res['console'] = format_console(res)
        except Exception:
            # 兜底：仍打印核心结果
            res['console'] = ''
        print(res['console'] or f"标准候选 {len(res['candidates'])} 只；扩展候选 {len(res['extended'])} 只")
        if eng.store is not None and not args.no_store:
            n1 = eng.store.save_snapshot(d, 'preview', res)
            eng.store.save_funnel(d, 'preview', res['funnel'], res['market'])
            print(f"\n[首阳隔夜] 历史预览快照已写入 {DEFAULT['DATA_SOURCE']['fbo_db']} (snapshot_type=preview, {n1} 条)")
        return res

    if args.live:
        now = datetime.now()
        eng = FBOEngine(enable_store=not args.no_store)
        phase = phase_of(now, DEFAULT, now.weekday() < 5)
        preview = phase in ('preview', 'closed')
        res = eng.run(now, phase=phase, preview=preview)
        res['console'] = format_console(res)
        print(res['console'])
        if eng.store is not None and not args.no_store:
            stype = {'pool': 'pool', 'update': 'update', 'formal': 'first_1450', 'final': 'final_1456'}.get(phase, 'preview')
            n1 = eng.store.save_snapshot(now.strftime('%Y%m%d'), stype, res)
            eng.store.save_funnel(now.strftime('%Y%m%d'), stype, res['funnel'], res['market'])
            print(f"\n[首阳隔夜] 快照已写入 {DEFAULT['DATA_SOURCE']['fbo_db']} (snapshot_type={stype}, {n1} 条)")
        return res

    if args.backfill is not None:
        from first_bullish_overnight_store import FBOSnapshotStore
        store = FBOSnapshotStore()
        mp = MinuteProvider(DEFAULT)
        dates = store.pending_trade_dates() if args.backfill == 'ALL' else [args.backfill]
        if not dates:
            print("[首阳隔夜] 无待回填的正式信号快照日期")
        for d in dates:
            n = store.backfill_tracking(d, minute_provider=mp)
            print(f"[首阳隔夜] 次日跟踪回填 {d}: {n} 条")
        return None

    ap.print_help()
    return None


if __name__ == '__main__':
    main()
