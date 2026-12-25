# -*- coding: utf-8 -*-
"""首阳·温量·隔夜（FirstBullishOvernight v1）单元测试

覆盖：评分区间边界 / 理论满分 100 / 风险扣分与上限 / 有效权重归一化 / 18 条硬过滤 /
扩展模式放宽 / 形态分类 / 分时承接因子 / VR5·VR20 / 市场环境评分与熔断 /
时间窗口 / 排名同分规则 / 信号失效与追价 / 历史因子无未来数据 / 确定性 / 快照存储与次日跟踪
"""
import os
import sys
import unittest
import tempfile
import sqlite3
from datetime import datetime

import numpy as np
import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import first_bullish_overnight as fbo
import first_bullish_overnight_config as cfg_mod
from first_bullish_overnight_config import (
    SCORE_GROUPS, SCORE_ITEMS, RISK_PENALTY, MARKET_SCORE, MARKET_STATUS, HARD_FILTER, EXTENSION,
)

D = fbo.DEFAULT


# ════════════════════════════════════════════════════════════
# 测试数据构造
# ════════════════════════════════════════════════════════════
def perfect_f(**kw):
    """理论满分 100 的因子字典（且不触发任何风险扣分）"""
    f = {
        'R': 4.0, 'BODY': 3.8, 'OPEN_R': 0.0, 'RET5': 0.0, 'RET20': 0.0, 'RET60': 10.0,
        'VR5': 1.8, 'VR20': 1.5, 'VOL_CONTRACT': 0.8, 'TURN': 5.0,
        'POS60': 0.5, 'BIAS20': 3.0, 'MA_SPREAD': 2.0, 'MA20_SLOPE': 1.0,
        'BREAK5': True, 'BREAK10': True, 'BREAK_DIST': 1.0, 'MA_ABOVE': True, 'ABOVE_MA5_10': True,
        'AMP10': 10.0, 'CLV': 0.95, 'BODY_RATIO': 0.8, 'AMP': 5.0,
        'AFTERNOON_VWAP_RATIO': 0.95, 'VWAP_DEV': 1.0, 'TAIL_MDD': 0.3, 'TAIL_CONTRIBUTION': 10.0,
        'R1400': 0.5, 'R1430_BASE': 3.5, 'TAIL_VOL_RATIO': 1.0, 'R1430': 0.5,
        'IND_R': 1.0, 'IND_RANK': 5.0, 'IND_UP_RATIO': 75.0, 'IND_RET3': 2.0, 'EXCESS_R': 2.0,
        'THEME_LIMIT_COUNT': 3, 'MV_YI': 80.0, 'AMT_YI': 5.0,
        'BULL_COUNT_10': 0, 'limit_touch_unsealed': False, 'three_up_gain': False,
    }
    f.update(kw)
    return f


def eval_one(iid, f):
    spec = SCORE_ITEMS[iid]
    return fbo.eval_item(iid, spec, f)


def make_base(**kw):
    d = dict(
        ts_code='000001.SZ', name='测试股', industry='银行', valid=True, suspended=False,
        P=10.5, O=10.2, H=10.6, L=10.1, C1=10.0, V_shares=1e7, V_hand=1e5, AMT=1.03e8,
        AMT_YI=1.03, MV=500000.0, MV_YI=50.0, TURN=3.0,
        R=5.0, OPEN_R=2.0, BODY=2.94, AMP=5.0, CLV=0.8, HIGH_DD=1.0, BODY_RATIO=0.6,
        VWAP=10.3, VWAP_DEV=1.94, limit_up_price=11.0, limit_down_price=9.0,
        at_limit_up=False, at_limit_down=False, touched_limit=False, limit_touch_fade=None,
        limit_touch_unsealed=False,
    )
    d.update(kw)
    return d


def make_minute_times():
    ts = []
    for m in range(9 * 60 + 31, 11 * 60 + 31):
        ts.append('%02d:%02d' % (m // 60, m % 60))
    for m in range(13 * 60 + 1, 15 * 60 + 1):
        ts.append('%02d:%02d' % (m // 60, m % 60))
    return ts


def make_min_bars(price_fn, vol=100.0, times=None):
    bars = []
    for t in (times or make_minute_times()):
        px = price_fn(t)
        bars.append({'date': '2026-12-25', 't': t, 'open': px, 'close': px, 'high': px, 'low': px,
                     'vol': vol, 'amount': px * vol * 100.0})
    return bars


def make_5min_times():
    ts = []
    for m in range(9 * 60 + 35, 11 * 60 + 31, 5):
        ts.append('%02d:%02d' % (m // 60, m % 60))
    for m in range(13 * 60 + 5, 15 * 60 + 1, 5):
        ts.append('%02d:%02d' % (m // 60, m % 60))
    return ts


def bars5_days(n_days=20, vol_per_bar=20.0, end_date='2026-12-24'):
    """构造 n_days 天 5 分钟线 {date: bars}（每天 48 根，累计量 = 48*vol_per_bar 手）"""
    out = {}
    base = pd.Timestamp(end_date)
    times = make_5min_times()
    for i in range(n_days):
        d = (base - pd.Timedelta(days=i)).strftime('%Y-%m-%d')
        out[d] = [{'date': d, 't': t, 'open': 10.0, 'close': 10.0, 'high': 10.0, 'low': 10.0,
                   'vol': vol_per_bar, 'amount': 10.0 * vol_per_bar * 100.0} for t in times]
    return out


class FakeCtx:
    """漏斗筛选用的最小上下文桩"""

    def __init__(self, list_days_map=None, ret3=None, industry=None):
        self._ld = list_days_map or {}
        self.ret3_of = ret3 or {}
        self.industry_of = industry or {}

    def list_days(self, code):
        return self._ld.get(code, 300)


# ════════════════════════════════════════════════════════════
# 1. 配置不变量
# ════════════════════════════════════════════════════════════
class TestConfigInvariants(unittest.TestCase):

    def test_total_score_is_100(self):
        total = sum(g['max'] for g in SCORE_GROUPS.values())
        self.assertEqual(total, 100, '总评分理论满分必须严格为 100')
        for g, spec in SCORE_GROUPS.items():
            s = sum(it['max'] for it in SCORE_ITEMS.values() if it['group'] == g)
            self.assertEqual(s, spec['max'], f'{g} 组子项满分之和应等于组满分')

    def test_risk_items_and_cap(self):
        self.assertEqual(len(RISK_PENALTY['items']), 11)
        self.assertEqual(RISK_PENALTY['cap'], 20.0)

    def test_market_items_total_100(self):
        self.assertEqual(sum(m['max'] for m in MARKET_SCORE.values()), 100)

    def test_extension_relaxes_exactly_five(self):
        ex = EXTENSION
        keys = ['first_bull_lookback', 'vr5_min', 'min_amount', 'pct_max', 'ret20_max']
        self.assertEqual(len(ex['relaxed_labels']), 5)
        for k in keys:
            self.assertIn(k, ex)

    def test_strategy_identity(self):
        self.assertEqual(D['STRATEGY_ID'], 'first_bullish_overnight_v1')
        self.assertEqual(D['STRATEGY_NAME_CN'], '首阳·温量·隔夜')
        self.assertEqual(D['STRATEGY_NAME_EN'], 'FirstBullishOvernight')


# ════════════════════════════════════════════════════════════
# 2. 基础变量与涨跌停规则
# ════════════════════════════════════════════════════════════
class TestBaseVars(unittest.TestCase):

    def test_basic_variables(self):
        q = {'last_close': 10.0, 'open': 10.2, 'price': 10.5, 'high': 10.6, 'low': 10.1,
             'vol': 1e7, 'amount': 1.03e8}
        b = fbo.compute_base_vars(q, '000001.SZ', '平安银行', D)
        self.assertTrue(b['valid'])
        self.assertAlmostEqual(b['R'], 5.0, places=6)
        self.assertAlmostEqual(b['OPEN_R'], 2.0, places=6)
        self.assertAlmostEqual(b['BODY'], (10.5 / 10.2 - 1) * 100, places=6)
        self.assertAlmostEqual(b['AMP'], (10.6 - 10.1) / 10.0 * 100, places=6)
        self.assertAlmostEqual(b['CLV'], (10.5 - 10.1) / (10.6 - 10.1), places=6)
        self.assertAlmostEqual(b['HIGH_DD'], (10.6 - 10.5) / 10.6 * 100, places=6)
        self.assertAlmostEqual(b['BODY_RATIO'], (10.5 - 10.2) / (10.6 - 10.1), places=6)
        self.assertAlmostEqual(b['VWAP'], 1.03e8 / 1e7, places=6)
        self.assertAlmostEqual(b['VWAP_DEV'], (10.5 / 10.3 - 1) * 100, places=6)

    def test_zero_division_guards(self):
        # H == L（一字板）不得除零
        q = {'last_close': 10.0, 'open': 10.0, 'price': 11.0, 'high': 11.0, 'low': 11.0,
             'vol': 1e6, 'amount': 1.1e7}
        b = fbo.compute_base_vars(q, '000001.SZ', '测试', D)
        self.assertIsNotNone(b['CLV'])
        self.assertEqual(b['BODY_RATIO'], 0.0)
        # 成交量为 0 → 无效行情（停牌），不得把 VWAP 置 0
        q2 = {'last_close': 10.0, 'open': 0.0, 'price': 10.0, 'high': 0.0, 'low': 0.0, 'vol': 0.0, 'amount': 0.0}
        b2 = fbo.compute_base_vars(q2, '000001.SZ', '测试', D)
        self.assertFalse(b2['valid'])
        self.assertIsNone(b2['VWAP'])
        self.assertIsNone(b2['R'])
        # 价格为 0 → 停牌
        q3 = {'last_close': 10.0, 'open': 0.0, 'price': 0.0, 'high': 0.0, 'low': 0.0, 'vol': 0.0, 'amount': 0.0}
        b3 = fbo.compute_base_vars(q3, '000001.SZ', '测试', D)
        self.assertFalse(b3['valid'])
        self.assertTrue(b3['suspended'])

    def test_limit_rules_by_board(self):
        # 主板 10%
        up, dn = fbo.limit_prices(10.0, '600000.SH', '浦发银行', D)
        self.assertEqual((up, dn), (11.0, 9.0))
        # 创业板 / 科创板 20%
        self.assertEqual(fbo.limit_prices(10.0, '300001.SZ', '特锐德', D)[0], 12.0)
        self.assertEqual(fbo.limit_prices(10.0, '688001.SH', '华兴源创', D)[0], 12.0)
        # 主板 ST 5%
        self.assertEqual(fbo.limit_prices(10.0, '600001.SH', 'ST测试', D)[0], 10.5)
        # 创业板 ST 仍 20%
        self.assertEqual(fbo.limit_prices(10.0, '300001.SZ', 'ST测试', D)[0], 12.0)
        # 四舍五入到分
        self.assertEqual(fbo.limit_prices(9.99, '600000.SH', '测试', D)[0], round(9.99 * 1.1 + 1e-8, 2))

    def test_touch_limit_fade(self):
        q = {'last_close': 10.0, 'open': 10.2, 'price': 10.72, 'high': 11.0, 'low': 10.1,
             'vol': 1e7, 'amount': 1.0e8}
        b = fbo.compute_base_vars(q, '600000.SH', '测试', D)
        self.assertTrue(b['touched_limit'])
        self.assertFalse(b['at_limit_up'])
        self.assertTrue(b['limit_touch_unsealed'])
        self.assertAlmostEqual(b['limit_touch_fade'], (11.0 - 10.72) / 11.0 * 100, places=6)


# ════════════════════════════════════════════════════════════
# 3. 评分区间边界（互斥、从上到下优先）
# ════════════════════════════════════════════════════════════
class TestScoreBoundaries(unittest.TestCase):

    def _chk(self, iid, cases):
        for val, exp in cases:
            spec = SCORE_ITEMS[iid]
            f = perfect_f()
            f[spec['field']] = val
            earned, avail = eval_one(iid, f)
            self.assertTrue(avail, f'{iid} {val} 应可用')
            self.assertEqual(earned, exp, f'{iid} 输入 {val} 期望 {exp} 分，实际 {earned}')

    def test_A(self):
        self._chk('A1', [(2.99, 0), (3.0, 4), (3.49, 4), (3.5, 5), (5.5, 5), (5.51, 3), (6.5, 3),
                         (6.51, 1), (7.0, 1), (7.01, 0)])
        self._chk('A2', [(1.99, 0), (2.0, 1), (2.5, 2), (3.0, 3), (3.5, 4), (4.0, 4)])
        self._chk('A3', [(-1.0, 3), (0.0, 3), (1.0, 3), (1.2, 2), (1.5, 2), (1.6, 1),
                         (-1.5, 2), (-2.0, 2), (-2.5, 1)])
        self._chk('A4', [(-5.0, 3), (0.0, 3), (3.0, 3), (-5.1, 2), (-10.0, 2), (5.0, 1),
                         (8.0, 1), (8.1, 0), (4.0, 0)])

    def test_B(self):
        self._chk('B1', [(1.19, 0), (1.2, 3), (1.29, 3), (1.3, 5), (1.49, 5), (1.5, 6), (2.2, 6),
                         (2.21, 4), (2.5, 4), (2.51, 2), (3.0, 2), (3.01, 0)])
        self._chk('B2', [(0.99, 0), (1.0, 1), (1.09, 1), (1.1, 2), (1.29, 2), (1.3, 3), (2.0, 3),
                         (2.01, 2), (2.5, 2), (2.51, 1), (3.0, 1), (3.01, 0)])
        self._chk('B3', [(0.64, 2), (0.65, 3), (0.95, 3), (0.96, 2), (1.1, 2), (1.11, 1), (1.3, 1),
                         (1.31, 0)])
        self._chk('B4', [(1.4, 1), (2.0, 2), (3.0, 3), (8.0, 3), (8.1, 2), (10.0, 2), (10.1, 1)])

    def test_C(self):
        self._chk('C1', [(0.0, 2), (0.14, 2), (0.15, 3), (0.29, 3), (0.30, 4), (0.65, 4), (0.66, 3),
                         (0.75, 3), (0.76, 2), (0.85, 2), (0.86, 0)])
        self._chk('C2', [(-8.0, 3), (0.0, 3), (5.0, 3), (5.1, 1), (-9.0, 1), (-10.0, 2),
                         (-15.0, 2), (-15.1, 1)])
        self._chk('C3', [(0.99, 2), (1.0, 3), (6.0, 3), (6.01, 2), (8.0, 2), (8.01, 1), (10.0, 1),
                         (10.01, 0), (-3.0, 1), (-3.01, 0)])

    def test_D_table(self):
        self._chk('D1', [(3.0, 5), (3.01, 4), (5.0, 4), (5.01, 2), (8.0, 2), (8.01, 0)])
        self._chk('D4', [(5.9, 2), (6.0, 3), (15.0, 3), (15.01, 2), (20.0, 2), (20.01, 1),
                         (25.0, 1), (25.01, 0)])

    def test_D_custom(self):
        # D2 突破压力位
        cases = [
            ({'BREAK5': True, 'BREAK10': True, 'BREAK_DIST': 3.0}, 4),
            ({'BREAK5': True, 'BREAK10': False, 'BREAK_DIST': 3.01}, 3),
            ({'BREAK5': False, 'BREAK10': True, 'BREAK_DIST': -0.5}, 2),
            ({'BREAK5': False, 'BREAK10': False, 'BREAK_DIST': -0.8}, 1),
            ({'BREAK5': False, 'BREAK10': False, 'BREAK_DIST': -1.5}, 0),
        ]
        for upd, exp in cases:
            f = perfect_f(**upd)
            earned, avail = eval_one('D2', f)
            self.assertTrue(avail)
            self.assertEqual(earned, exp, upd)
        # D3 均线结构
        cases = [
            ({'MA_ABOVE': True, 'MA20_SLOPE': 0.0, 'ABOVE_MA5_10': True}, 3),
            ({'MA_ABOVE': True, 'MA20_SLOPE': -0.5, 'ABOVE_MA5_10': True}, 2),
            ({'MA_ABOVE': False, 'MA20_SLOPE': -1.0, 'ABOVE_MA5_10': True}, 1),
            ({'MA_ABOVE': False, 'MA20_SLOPE': 1.0, 'ABOVE_MA5_10': False}, 0),
        ]
        for upd, exp in cases:
            earned, avail = eval_one('D3', perfect_f(**upd))
            self.assertEqual((earned, avail), (exp, True), upd)

    def test_E(self):
        self._chk('E1', [(0.64, 0), (0.65, 1), (0.75, 2), (0.80, 3), (0.85, 4), (0.90, 5), (0.99, 5)])
        self._chk('E2', [(0.44, 0), (0.45, 1), (0.60, 2), (0.75, 3), (0.9, 3)])
        # E3 振幅自定义
        for amp, exp in [(3.4, 1), (3.5, 2), (7.0, 2), (7.1, 1), (10.0, 1), (10.1, 0)]:
            earned, avail = eval_one('E3', perfect_f(AMP=amp))
            self.assertEqual((earned, avail), (exp, True), amp)

    def test_F(self):
        self._chk('F1', [(0.49, 0), (0.50, 1), (0.60, 2), (0.70, 3), (0.80, 4), (0.90, 5), (1.0, 5)])
        self._chk('F2', [(0.8, 3), (2.5, 3), (2.51, 2), (0.3, 2), (0.29, 1), (3.6, 1), (0.0, 0), (-0.1, 0)])
        self._chk('F3', [(0.5, 4), (0.51, 3), (0.8, 3), (1.2, 2), (1.5, 1), (1.51, 0)])
        self._chk('F4', [(-10.0, 3), (25.0, 3), (25.1, 2), (40.0, 2), (41.0, 1), (60.0, 1), (61.0, 0)])
        self._chk('F5', [(0.0, 3), (1.5, 3), (1.51, 2), (-0.5, 2), (2.0, 2), (2.1, 1), (-1.0, 1),
                         (2.9, 1), (3.0, 1), (3.1, 0)])
        self._chk('F6', [(2.0, 1), (2.99, 1), (3.0, 2), (5.0, 2)])

    def test_G(self):
        self._chk('G1', [(10.0, 3), (10.1, 2), (20.0, 2), (20.1, 1), (30.0, 1), (30.1, 0)])
        self._chk('G2', [(70.0, 2), (69.9, 1), (55.0, 1), (54.9, 0)])
        self._chk('G3', [(1.0, 2), (4.0, 2), (4.1, 1), (0.0, 1), (5.0, 1), (5.1, 0), (-0.1, 0)])
        self._chk('G4', [(3, 3), (2, 2), (1, 1), (0, 0)])

    def test_H(self):
        self._chk('H1', [(19.9, 0), (20.0, 2), (39.9, 2), (40.0, 3), (150.0, 3), (150.1, 2),
                         (300.0, 2), (300.1, 1), (500.0, 1), (500.1, 0)])
        self._chk('H2', [(1.49, 0), (1.5, 1), (2.9, 1), (3.0, 2), (15.0, 2), (15.1, 1), (30.0, 1)])

    def test_missing_input_unavailable(self):
        earned, avail = eval_one('B1', perfect_f(VR5=None))
        self.assertFalse(avail)
        self.assertEqual(earned, 0)
        earned, avail = eval_one('G4', perfect_f(THEME_LIMIT_COUNT=None))
        self.assertFalse(avail)

    def test_perfect_score_is_100(self):
        st = fbo.score_stock(perfect_f(), D)
        self.assertEqual(st['eff_full'], 100.0)
        self.assertAlmostEqual(st['base_score'], 100.0, places=6)
        self.assertEqual(st['earned_total'], 100.0)
        for g, spec in SCORE_GROUPS.items():
            self.assertEqual(st['groups'][g]['earned'], spec['max'], f'{g} 组未达满分')
        rk = fbo.compute_risk(perfect_f(), D)
        self.assertEqual(rk['penalty'], 0.0)
        final = round(max(0.0, min(100.0, st['base_score'] - rk['penalty'])), 1)
        self.assertEqual(final, 100.0)


# ════════════════════════════════════════════════════════════
# 4. 风险扣分
# ════════════════════════════════════════════════════════════
class TestRiskPenalty(unittest.TestCase):

    def _pen(self, **kw):
        return fbo.compute_risk(perfect_f(**kw), D)

    def test_each_item(self):
        r = self._pen(RET60=41.0)
        self.assertEqual((r['penalty'], r['ids']), (5.0, ['ret60_high']))
        r = self._pen(RET5=8.5)
        self.assertEqual((r['penalty'], r['ids']), (5.0, ['ret5_high']))
        r = self._pen(MA20_SLOPE=-3.5)
        self.assertEqual((r['penalty'], r['ids']), (5.0, ['ma20_slope_down']))
        r = self._pen(POS60=0.95)
        self.assertEqual((r['penalty'], r['ids']), (4.0, ['pos60_high']))
        r = self._pen(TAIL_VOL_RATIO=3.5, R1430=1.2)
        self.assertEqual((r['penalty'], r['ids']), (5.0, ['tail_vol_up']))
        r = self._pen(TAIL_VOL_RATIO=2.5, R1430=-0.8)
        self.assertEqual((r['penalty'], r['ids']), (6.0, ['tail_vol_down']))
        r = self._pen(IND_R=-1.5)
        self.assertEqual((r['penalty'], r['ids']), (4.0, ['industry_weak']))
        r = self._pen(IND_RET3=11.0)
        self.assertEqual((r['penalty'], r['ids']), (3.0, ['industry_hot3']))
        r = self._pen(BULL_COUNT_10=2)
        self.assertEqual((r['penalty'], r['ids']), (4.0, ['bull_count10']))
        r = self._pen(limit_touch_unsealed=True)
        self.assertEqual((r['penalty'], r['ids']), (5.0, ['limit_touch_unsealed']))
        r = self._pen(three_up_gain=True)
        self.assertEqual((r['penalty'], r['ids']), (3.0, ['three_up_gain']))

    def test_boundaries_not_triggered(self):
        for kw in ({'RET60': 40.0}, {'RET5': 8.0}, {'MA20_SLOPE': -3.0}, {'POS60': 0.90},
                   {'TAIL_VOL_RATIO': 3.0, 'R1430': 1.5}, {'TAIL_VOL_RATIO': 4.0, 'R1430': 0.5},
                   {'TAIL_VOL_RATIO': 2.0, 'R1430': -1.0}, {'IND_R': -1.0}, {'IND_RET3': 10.0},
                   {'BULL_COUNT_10': 1}):
            r = self._pen(**kw)
            self.assertEqual(r['penalty'], 0.0, f'{kw} 不应触发扣分')

    def test_tail_vol_mutually_exclusive(self):
        # R1430 不可能同时 >1 与 <-0.5
        r = self._pen(TAIL_VOL_RATIO=5.0, R1430=0.0)
        self.assertEqual(r['penalty'], 0.0)

    def test_same_group_dedup(self):
        # ret5_high(5) 与 three_up_gain(3) 同组 prior_gain → 只取 5
        r = self._pen(RET5=9.0, three_up_gain=True)
        self.assertEqual(r['penalty'], 5.0)
        self.assertEqual(len(r['kept']), 1)
        self.assertEqual(r['ids'], ['ret5_high'])
        # ret60_high(5) 与 pos60_high(4) 同组 high_pos → 只取 5
        r = self._pen(RET60=45.0, POS60=0.95)
        self.assertEqual(r['penalty'], 5.0)
        self.assertEqual(r['ids'], ['ret60_high'])

    def test_cap_20(self):
        r = self._pen(RET5=9.0, MA20_SLOPE=-4.0, IND_R=-2.0, IND_RET3=12.0, BULL_COUNT_10=3,
                      limit_touch_unsealed=True, POS60=0.95, TAIL_VOL_RATIO=4.0, R1430=1.5)
        self.assertTrue(r['capped'])
        self.assertEqual(r['penalty'], 20.0)
        self.assertGreater(r['raw_penalty'], 20.0)

    def test_final_score_clamped(self):
        st = fbo.score_stock(perfect_f(), D)
        rk = fbo.compute_risk(perfect_f(RET60=45.0, RET5=9.0, MA20_SLOPE=-4.0), D)
        base, pen = st['base_score'], rk['penalty']
        final = round(max(0.0, min(100.0, base - pen)), 1)
        self.assertEqual(pen, 15.0)   # high_pos 5 + prior_gain 5 + ma_trend 5
        self.assertEqual(final, 85.0)
        # 极低基础分也不得为负
        f_bad = perfect_f(R=3.0, BODY=2.0, OPEN_R=1.8, RET5=6.0, VR5=3.0, VR20=0.5, VOL_CONTRACT=1.5,
                          TURN=1.0, POS60=0.95, BIAS20=12.0, MA_SPREAD=9.0, AMP10=26.0, AMP=12.0,
                          CLV=0.65, BODY_RATIO=0.4, AFTERNOON_VWAP_RATIO=0.4, VWAP_DEV=0.05,
                          TAIL_MDD=2.0, TAIL_CONTRIBUTION=70.0, R1400=4.0, R1430_BASE=0.0,
                          TAIL_VOL_RATIO=5.0, R1430=2.0, IND_R=-2.0, IND_RANK=50.0,
                          IND_UP_RATIO=30.0, EXCESS_R=-1.0, THEME_LIMIT_COUNT=0, MV_YI=600.0,
                          AMT_YI=1.0, RET60=50.0, MA20_SLOPE=-5.0, BULL_COUNT_10=3,
                          limit_touch_unsealed=True, three_up_gain=True)
        st2 = fbo.score_stock(f_bad, D)
        rk2 = fbo.compute_risk(f_bad, D)
        self.assertGreaterEqual(max(0.0, st2['base_score'] - rk2['penalty']), 0.0)
        self.assertEqual(rk2['penalty'], 20.0)


# ════════════════════════════════════════════════════════════
# 5. 有效权重归一化
# ════════════════════════════════════════════════════════════
class TestNormalization(unittest.TestCase):

    def test_missing_group_normalized(self):
        f = perfect_f()
        # 移除 G 组全部输入因子（行业/概念缺失）
        for k in ('IND_R', 'IND_RANK', 'IND_UP_RATIO', 'EXCESS_R', 'THEME_LIMIT_COUNT'):
            f[k] = None
        st = fbo.score_stock(f, D)
        self.assertEqual(st['eff_full'], 90.0)
        self.assertAlmostEqual(st['base_score'], 90.0 / 90.0 * 100.0, places=6)
        self.assertFalse(st['groups']['G']['avail_max'])

    def test_partial_missing(self):
        f = perfect_f(VR5=None, VR20=None)  # B1(6)+B2(3) 缺失 → 有效满分 91
        st = fbo.score_stock(f, D)
        self.assertEqual(st['eff_full'], 91.0)
        self.assertAlmostEqual(st['base_score'], st['earned_total'] / 91.0 * 100.0, places=6)

    def test_effective_weight_below_85_is_observe_only(self):
        f = perfect_f()
        for k in ('AFTERNOON_VWAP_RATIO', 'R1400', 'TAIL_MDD', 'TAIL_CONTRIBUTION', 'R1430_BASE'):
            f[k] = None  # F 组 5 项缺失：5+3+4+3+2 = 17 → 有效满分 83 < 85
        st = fbo.score_stock(f, D)
        self.assertEqual(st['eff_full'], 83.0)
        self.assertLess(st['eff_full'], D['RANKING']['min_effective_weight'])
        row = {'final_score': 95.0, 'eff_weight': st['eff_full'], 'intraday_core_ok': True,
               'industry': '银行'}
        picked = fbo.pick_formal_top([row], {'circuit_breaker': False, 'min_stock_score': 75.0}, D)
        self.assertEqual(picked, [])


# ════════════════════════════════════════════════════════════
# 6. 硬性过滤与扩展模式
# ════════════════════════════════════════════════════════════
class TestHardFilters(unittest.TestCase):

    def test_c01(self):
        self.assertEqual(fbo.cond_c01_fail(make_base(name='*ST测试'), D), 'C01')
        self.assertEqual(fbo.cond_c01_fail(make_base(name='退市测试'), D), 'C01')
        self.assertEqual(fbo.cond_c01_fail(make_base(valid=False), D), 'C01')
        self.assertIsNone(fbo.cond_c01_fail(make_base(name='平安银行'), D))

    def test_c02_c03_c04(self):
        filt = D['HARD_FILTER']
        self.assertEqual(fbo.cond_c02_fail(119, filt), 'C02')
        self.assertIsNone(fbo.cond_c02_fail(120, filt))
        self.assertEqual(fbo.cond_c02_fail(None, filt), 'C02')
        self.assertEqual(fbo.cond_c03_fail(make_base(MV=199999.0), filt), 'C03')
        self.assertIsNone(fbo.cond_c03_fail(make_base(MV=200000.0), filt))
        self.assertEqual(fbo.cond_c04_fail(make_base(AMT=1.49e8), filt), 'C04')
        self.assertIsNone(fbo.cond_c04_fail(make_base(AMT=1.5e8), filt))

    def test_c05_c06_c07(self):
        filt = D['HARD_FILTER']
        self.assertEqual(fbo.cond_quote_first_bull_fail(make_base(R=2.99), filt), 'C05')
        self.assertIsNone(fbo.cond_quote_first_bull_fail(make_base(R=3.0), filt))
        self.assertIsNone(fbo.cond_quote_first_bull_fail(make_base(R=7.0), filt))
        self.assertEqual(fbo.cond_quote_first_bull_fail(make_base(R=7.01), filt), 'C05')
        self.assertEqual(fbo.cond_quote_first_bull_fail(make_base(BODY=1.99), filt), 'C06')
        self.assertEqual(fbo.cond_quote_first_bull_fail(make_base(OPEN_R=-3.01), filt), 'C07')
        self.assertEqual(fbo.cond_quote_first_bull_fail(make_base(OPEN_R=2.01), filt), 'C07')
        self.assertIsNone(fbo.cond_quote_first_bull_fail(make_base(OPEN_R=-3.0, R=4.0, BODY=2.5), filt))

    def test_c08_c09_c10(self):
        filt = D['HARD_FILTER']
        f_ok = {'hist_ok': True, 'FIRST_BULL_5': 0, 'FIRST_BULL_3': 0, 'LIMIT_UP_RECENT': 0, 'RET20': 10.0}
        self.assertIsNone(fbo.cond_hist_first_bull_fail(f_ok, filt))
        # 首阳失败
        f1 = dict(f_ok, FIRST_BULL_5=1)
        self.assertEqual(fbo.cond_hist_first_bull_fail(f1, filt), 'C08')
        # 扩展模式看 3 日窗口 → 通过
        filt_ext = fbo.build_filter(D, extended=True)
        self.assertIsNone(fbo.cond_hist_first_bull_fail(f1, filt_ext))
        # 历史不足
        self.assertEqual(fbo.cond_hist_first_bull_fail({'hist_ok': False, 'FIRST_BULL_5': 0}, filt), 'C08')
        # 涨停
        self.assertEqual(fbo.cond_hist_first_bull_fail(dict(f_ok, LIMIT_UP_RECENT=1), filt), 'C09')
        # 前20日涨幅
        self.assertEqual(fbo.cond_hist_first_bull_fail(dict(f_ok, RET20=15.1), filt), 'C10')
        self.assertIsNone(fbo.cond_hist_first_bull_fail(dict(f_ok, RET20=15.0), filt))
        # 扩展模式：RET20 放宽到 20
        self.assertIsNone(fbo.cond_hist_first_bull_fail(dict(f_ok, RET20=18.0), filt_ext))
        self.assertEqual(fbo.cond_hist_first_bull_fail(dict(f_ok, RET20=20.1), filt_ext), 'C10')

    def test_c11_c12(self):
        filt = D['HARD_FILTER']
        self.assertEqual(fbo.cond_vr5_fail(1.19, filt), 'C11')
        self.assertIsNone(fbo.cond_vr5_fail(1.2, filt))
        self.assertIsNone(fbo.cond_vr5_fail(3.0, filt))
        self.assertEqual(fbo.cond_vr5_fail(3.01, filt), 'C11')
        self.assertEqual(fbo.cond_vr5_fail(None, filt), 'C11')
        filt_ext = fbo.build_filter(D, extended=True)
        self.assertIsNone(fbo.cond_vr5_fail(1.16, filt_ext))
        self.assertEqual(fbo.cond_vr5_fail(1.14, filt_ext), 'C11')
        self.assertEqual(fbo.cond_vr5_fail(3.01, filt_ext), 'C11')  # 上限不放宽
        self.assertEqual(fbo.cond_turnover_fail(make_base(TURN=1.49), filt), 'C12')
        self.assertEqual(fbo.cond_turnover_fail(make_base(TURN=15.01), filt), 'C12')
        self.assertIsNone(fbo.cond_turnover_fail(make_base(TURN=1.5), filt))
        self.assertIsNone(fbo.cond_turnover_fail(make_base(TURN=15.0), filt))

    def test_c13_to_c16(self):
        filt = D['HARD_FILTER']
        iv = {'TAIL_CONTRIBUTION': 30.0}
        self.assertEqual(fbo.cond_position_fail(make_base(VWAP_DEV=0.0), iv, filt), 'C13')
        self.assertIsNone(fbo.cond_position_fail(make_base(), iv, filt))
        self.assertEqual(fbo.cond_position_fail(make_base(CLV=0.64), iv, filt), 'C14')
        self.assertEqual(fbo.cond_position_fail(make_base(HIGH_DD=2.01), iv, filt), 'C15')
        self.assertEqual(fbo.cond_position_fail(make_base(), {'TAIL_CONTRIBUTION': 60.1}, filt), 'C16')
        self.assertEqual(fbo.cond_position_fail(make_base(), {'TAIL_CONTRIBUTION': None}, filt), 'C16')
        self.assertIsNone(fbo.cond_position_fail(make_base(), {'TAIL_CONTRIBUTION': 60.0}, filt))

    def test_c17_c18(self):
        filt = D['HARD_FILTER']
        self.assertIsNone(fbo.cond_kline_fail(make_base(touched_limit=True, limit_touch_fade=2.9), filt))
        self.assertIsNone(fbo.cond_kline_fail(make_base(touched_limit=True, limit_touch_fade=3.0), filt))
        self.assertEqual(fbo.cond_kline_fail(make_base(touched_limit=True, limit_touch_fade=3.01), filt), 'C17')
        self.assertIsNone(fbo.cond_kline_fail(make_base(), filt))
        self.assertEqual(fbo.cond_kline_fail(make_base(), filt, risk_event_hit=True), 'C18')

    def test_c19_intraday_core(self):
        b = make_base()
        iv_ok = {'AFTERNOON_VWAP_RATIO': 0.9, 'TAIL_MDD': 0.3}
        self.assertTrue(fbo.cond_intraday_core_ok(b, iv_ok, D))
        self.assertFalse(fbo.cond_intraday_core_ok(b, {'AFTERNOON_VWAP_RATIO': None, 'TAIL_MDD': 0.3}, D))
        self.assertFalse(fbo.cond_intraday_core_ok(make_base(VWAP_DEV=None), iv_ok, D))

    def test_extension_filter_and_labels(self):
        fs = fbo.build_filter(D, extended=False)
        fe = fbo.build_filter(D, extended=True)
        self.assertEqual(fe['first_bull_lookback'], 3)
        self.assertEqual(fe['vr5_min'], 1.15)
        self.assertEqual(fe['min_amount'], 1.0e8)
        self.assertEqual(fe['pct_max'], 8.0)
        self.assertEqual(fe['ret20_max'], 20.0)
        # 其他条件保持不变
        for k in ('pct_min', 'body_min', 'open_r_min', 'open_r_max', 'vr5_max', 'turnover_min',
                  'turnover_max', 'clv_min', 'high_dd_max', 'tail_contrib_max', 'min_circ_mv',
                  'min_list_days', 'limit_touch_fade_max', 'first_bull_pct'):
            self.assertEqual(fs[k], fe[k], f'{k} 不应被放宽')
        labels = fbo.relaxed_labels(D, fs, fe)
        self.assertEqual(len(labels), 5)
        # 扩展模式：超出原评分区间的子因子不得获得额外优势
        self.assertEqual(eval_one('A1', perfect_f(R=7.5))[0], 0.0)
        self.assertEqual(eval_one('B1', perfect_f(VR5=1.16))[0], 0.0)
        self.assertIsNone(fbo.cond_quote_first_bull_fail(make_base(R=7.5), fe))
        self.assertEqual(fbo.cond_quote_first_bull_fail(make_base(R=7.5), fs), 'C05')
        # 扩展模式仍保留涨幅下限
        self.assertEqual(fbo.cond_quote_first_bull_fail(make_base(R=2.9), fe), 'C05')
        # 扩展模式仍保留 P>VWAP / CLV / 尾盘贡献率
        self.assertEqual(fbo.cond_position_fail(make_base(VWAP_DEV=-0.1), {'TAIL_CONTRIBUTION': 10.0}, fe), 'C13')
        self.assertEqual(fbo.cond_position_fail(make_base(CLV=0.6), {'TAIL_CONTRIBUTION': 10.0}, fe), 'C14')
        self.assertEqual(fbo.cond_position_fail(make_base(), {'TAIL_CONTRIBUTION': 70.0}, fe), 'C16')


# ════════════════════════════════════════════════════════════
# 7. 形态分类与优先级
# ════════════════════════════════════════════════════════════
class TestPatterns(unittest.TestCase):

    def test_A(self):
        f = perfect_f(**{'MA_SPREAD': 3.0, 'AMP10': 12.0, 'VOL_CONTRACT': 1.0, 'BREAK5': True,
                         'MA20_SLOPE': 0.5, 'ABOVE_MA5_10': False, 'MA20_GT_MA60': False,
                         'PB_DD': None, 'RET20': 0.0, 'RET60': 10.0})
        p = fbo.classify_pattern(f, D)
        self.assertIn('A', p['tags'])
        self.assertEqual(p['primary'], 'A')

    def test_B(self):
        f = perfect_f(**{'MA_SPREAD': 2.0, 'AMP10': 18.0, 'VOL_CONTRACT': 0.8, 'BREAK5': False,
                         'BREAK10': False, 'MA20_SLOPE': 1.0, 'MA20_GT_MA60': True, 'PB_DD': 5.0,
                         'VOL_B_SHRINK': True, 'LOW5_KEEP_MA20': True, 'ABOVE_MA5_10': True,
                         'RET20': 0.0, 'RET60': 10.0})
        # A 型条件（平台突破）：MA_SPREAD≤5、AMP10≤18、VOL_CONTRACT≤1.1、MA20_SLOPE≥-1 成立但无突破 → A 不成立
        p = fbo.classify_pattern(f, D)
        self.assertIn('B', p['tags'])
        self.assertEqual(p['primary'], 'B')
        # 同时满足 A（突破成立）与 B → 主标签 B（优先级 B>A）
        f2 = dict(f, BREAK5=True, BREAK10=True)
        p2 = fbo.classify_pattern(f2, D)
        self.assertIn('A', p2['tags'])
        self.assertIn('B', p2['tags'])
        self.assertEqual(p2['primary'], 'B')

    def test_C(self):
        f = perfect_f(**{'RET20': -12.0, 'RET60': -25.0, 'POS60': 0.30, 'ABOVE_MA5': True,
                         'VR5': 1.6, 'MA_SPREAD': 9.0, 'AMP10': 22.0, 'VOL_CONTRACT': 1.4})
        p = fbo.classify_pattern(f, D)
        self.assertEqual(p['tags'], ['C'])
        self.assertEqual(p['primary'], 'C')
        # 不满足超跌条件 → 非 C
        p2 = fbo.classify_pattern(dict(f, RET20=-5.0, RET60=-5.0), D)
        self.assertNotIn('C', p2['tags'])

    def test_D_default(self):
        f = perfect_f(**{'MA_SPREAD': 9.0, 'AMP10': 30.0, 'VOL_CONTRACT': 1.5, 'BREAK5': False,
                         'BREAK10': False, 'MA20_SLOPE': -2.0, 'RET20': -5.0, 'RET60': -5.0})
        p = fbo.classify_pattern(f, D)
        self.assertEqual(p['tags'], ['D'])
        self.assertEqual(p['primary'], 'D')


# ════════════════════════════════════════════════════════════
# 8. 分时承接因子
# ════════════════════════════════════════════════════════════
class TestIntradayFactors(unittest.TestCase):

    def test_basic_values(self):
        bars = make_min_bars(lambda t: 10.0 if t <= '11:30' else 10.1)
        iv = fbo.compute_intraday_factors(bars, '14:50', 10.0, 10.2, '1m')
        self.assertAlmostEqual(iv['AFTERNOON_VWAP_RATIO'], 1.0, places=6)
        self.assertAlmostEqual(iv['R1400'], (10.2 / 10.1 - 1) * 100, places=6)
        self.assertAlmostEqual(iv['R1430'], (10.2 / 10.1 - 1) * 100, places=6)
        self.assertAlmostEqual(iv['R1430_BASE'], 1.0, places=6)
        self.assertAlmostEqual(iv['TAIL_CONTRIBUTION'], 50.0, places=6)
        self.assertAlmostEqual(iv['TAIL_MDD'], 0.0, places=6)
        self.assertAlmostEqual(iv['TAIL_VOL_RATIO'], 1.0, places=6)
        self.assertEqual(iv['INTRADAY_GRANULARITY'], '1m')
        self.assertEqual(iv['INTRADAY_LAST_T'], '14:50')

    def test_afternoon_below_vwap_and_mdd(self):
        def pf(t):
            if t <= '11:30':
                return 10.0
            if t <= '14:30':
                return 10.1
            # 尾盘：先冲高 10.3 再回落，最终 P=10.15
            return 10.3 if t <= '14:40' else 10.2
        bars = make_min_bars(pf)
        iv = fbo.compute_intraday_factors(bars, '14:50', 10.0, 10.15, '1m')
        # 尾盘序列 [10.3 ... 10.2] + P 10.15 → 最大回撤 (10.3-10.15)/10.3*100
        self.assertAlmostEqual(iv['TAIL_MDD'], (10.3 - 10.15) / 10.3 * 100, places=6)
        self.assertAlmostEqual(iv['R1400'], (10.15 / 10.1 - 1) * 100, places=6)

    def test_time_not_reached_is_none(self):
        bars = make_min_bars(lambda t: 10.0 if t <= '11:30' else 10.1)
        iv = fbo.compute_intraday_factors(bars, '13:30', 10.0, 10.1, '1m')
        self.assertIsNotNone(iv['AFTERNOON_VWAP_RATIO'])
        self.assertIsNone(iv['R1400'])
        self.assertIsNone(iv['R1430'])
        self.assertIsNone(iv['TAIL_MDD'])
        self.assertIsNone(iv['TAIL_CONTRIBUTION'])
        self.assertIsNone(iv['R1430_BASE'])
        self.assertIsNone(iv['TAIL_VOL_RATIO'])
        # 早于午后 → 午后占比不可用
        iv_am = fbo.compute_intraday_factors(bars, '11:30', 10.0, 10.1, '1m')
        self.assertIsNone(iv_am['AFTERNOON_VWAP_RATIO'])

    def test_no_future_data(self):
        times = make_minute_times()
        bars = make_min_bars(lambda t: 10.1 if t <= '14:40' else 10.9, times=times)
        iv_a = fbo.compute_intraday_factors(bars, '14:40', 10.0, 10.2, '1m')
        trunc = [b for b in bars if b['t'] <= '14:40']
        iv_b = fbo.compute_intraday_factors(trunc, '14:40', 10.0, 10.2, '1m')
        for k in ('AFTERNOON_VWAP_RATIO', 'R1400', 'R1430', 'TAIL_MDD', 'TAIL_CONTRIBUTION',
                  'R1430_BASE', 'TAIL_VOL_RATIO', 'PRICE_1430'):
            self.assertEqual(iv_a[k], iv_b[k], f'{k} 不应受 asof 之后的数据影响')
        self.assertEqual(iv_a['INTRADAY_LAST_T'], '14:40')
        # 必须不同于使用 14:50 之后数据的情形
        iv_c = fbo.compute_intraday_factors(bars, '14:50', 10.0, 10.2, '1m')
        self.assertNotEqual(iv_a['TAIL_MDD'], iv_c['TAIL_MDD'])

    def test_5min_granularity(self):
        times = make_5min_times()
        bars = [{'date': '2026-12-24', 't': t, 'open': (10.0 if t <= '11:30' else 10.1),
                 'close': (10.0 if t <= '11:30' else 10.1), 'high': 10.1, 'low': 10.0,
                 'vol': 500.0, 'amount': (10.0 if t <= '11:30' else 10.1) * 500.0 * 100.0} for t in times]
        iv = fbo.compute_intraday_factors(bars, '15:00', 10.0, 10.2, '5m')
        self.assertEqual(iv['INTRADAY_GRANULARITY'], '5m')
        self.assertAlmostEqual(iv['AFTERNOON_VWAP_RATIO'], 1.0, places=6)
        self.assertAlmostEqual(iv['R1430_BASE'], 1.0, places=6)
        self.assertAlmostEqual(iv['TAIL_CONTRIBUTION'], 50.0, places=6)
        self.assertEqual(iv['INTRADAY_BARS'], 48)

    def test_extend_with_live_samples(self):
        eng = fbo.FBOEngine(enable_store=False)
        bars = make_min_bars(lambda t: 10.0 if t <= '11:30' else 10.1)   # 09:31..14:50, 每根 vol=100 手
        iv = fbo.compute_intraday_factors(bars, '14:50', 10.0, 10.2, '1m')
        # 14:51~14:53 三轮采样：价格 10.30 → 10.20 → 最新 10.25；累计VWAP 递增
        eng._samples['000001.SZ'] = [
            {'t': '14:51', 'P': 10.30, 'vwap': 10.05},
            {'t': '14:52', 'P': 10.20, 'vwap': 10.06},
            {'t': '14:53', 'P': 10.05, 'vwap': 10.08},   # 低于 VWAP → 午后占比略降
        ]
        eng._samples['000002.SZ'] = [{'t': '14:52', 'P': 10.05, 'vwap': 10.06}]  # 低于VWAP
        b = {'C1': 10.0, 'P': 10.25, 'V_hand': 21300.0}   # 14:30 前累计 21000 手，尾盘 3 分钟 +300 手
        env = {'asof_hhmm': '14:53'}
        iv2 = eng._extend_intraday(iv, bars, '000001.SZ', env, b)
        self.assertTrue(iv2.get('INTRADAY_EXTENDED'))
        # R1400 / R1430 / 尾盘贡献率 用最新价刷新
        self.assertAlmostEqual(iv2['R1400'], (10.25 / 10.1 - 1) * 100, places=6)
        self.assertAlmostEqual(iv2['TAIL_CONTRIBUTION'], (10.25 - 10.1) / (10.25 - 10.0) * 100, places=6)
        # 尾盘最大回撤：10.30 → 10.05
        self.assertAlmostEqual(iv2['TAIL_MDD'], (10.30 - 10.05) / 10.30 * 100, places=6)
        # 午后占比：110 根 bar 全在均价上方 + 3 个采样中 2 个在上方
        self.assertAlmostEqual(iv2['AFTERNOON_VWAP_RATIO'], 112.0 / 113.0, places=6)
        # 尾盘量比：尾盘 300 手 / 23 分钟 = 13.04 手/分 vs 基准 100 手/分
        self.assertAlmostEqual(iv2['TAIL_VOL_RATIO'], (300.0 / 23.0) / 100.0, places=6)
        # 用另一只的采样：低于VWAP 的采样使占比下降
        iv3 = eng._extend_intraday(iv, bars, '000002.SZ', env, b)
        self.assertAlmostEqual(iv3['AFTERNOON_VWAP_RATIO'], 110.0 / 111.0, places=6)
        # 无采样 → 原样返回
        iv4 = eng._extend_intraday(iv, bars, '000003.SZ', env, b)
        self.assertIs(iv4, iv)
        # 历史预览（replay）不做采样延伸
        eng2 = fbo.FBOEngine(enable_store=False, replay_date='20261224')
        eng2._samples['000001.SZ'] = eng._samples['000001.SZ']
        self.assertIs(eng2._extend_intraday(iv, bars, '000001.SZ', env, b), iv)


# ════════════════════════════════════════════════════════════
# 9. VR5 / VR20（同期分钟量 + 降级外推）
# ════════════════════════════════════════════════════════════
class TestVRFactors(unittest.TestCase):

    def test_same_clock(self):
        b5 = bars5_days(22, vol_per_bar=20.0, end_date='2026-12-23')  # 20 个历史日
        vr = fbo.compute_vr_factors(1500.0, b5, '2026-12-24', '15:00', None, None, 240.0, D)
        # 历史每日累计 48*20 = 960 手 → 1500/960
        self.assertAlmostEqual(vr['VR5'], 1500.0 / 960.0, places=6)
        self.assertAlmostEqual(vr['VR20'], 1500.0 / 960.0, places=6)
        self.assertEqual(vr['VR_SOURCE'], 'same_clock_minute')
        self.assertFalse(vr['VR_DEGRADED'])
        self.assertEqual(vr['VR5_DAYS'], 5)
        self.assertEqual(vr['VR20_DAYS'], 20)

    def test_same_clock_cut_at_asof(self):
        b5 = bars5_days(22, vol_per_bar=20.0, end_date='2026-12-23')
        vr = fbo.compute_vr_factors(400.0, b5, '2026-12-24', '14:30', None, None, 180.0, D)
        # 14:30 前累计：上午 24 根 + 下午 13:05..14:30 共 18 根 = 42 根 × 20 = 840 手
        self.assertAlmostEqual(vr['VR5'], 400.0 / 840.0, places=6)
        self.assertEqual(vr['VR_SOURCE'], 'same_clock_minute')

    def test_suspended_days_excluded(self):
        b5 = bars5_days(24, vol_per_bar=20.0, end_date='2026-12-23')
        # 把最近 2 个历史日改成停牌（成交量为 0）
        for d in sorted(b5.keys(), reverse=True)[:2]:
            for b in b5[d]:
                b['vol'] = 0.0
                b['amount'] = 0.0
        vr = fbo.compute_vr_factors(1500.0, b5, '2026-12-24', '15:00', None, None, 240.0, D)
        self.assertAlmostEqual(vr['VR5'], 1500.0 / 960.0, places=6)
        self.assertAlmostEqual(vr['VR20'], 1500.0 / 960.0, places=6)

    def test_insufficient_history_vr20_none(self):
        b5 = bars5_days(7, vol_per_bar=20.0, end_date='2026-12-23')
        vr = fbo.compute_vr_factors(1500.0, b5, '2026-12-24', '15:00', None, None, 240.0, D)
        self.assertAlmostEqual(vr['VR5'], 1500.0 / 960.0, places=6)
        self.assertIsNone(vr['VR20'])

    def test_progress_fallback_degraded(self):
        # 无历史同期分钟数据 → 预计全天量 = 当前量 / 进度(180 分钟 = 0.811)
        vr = fbo.compute_vr_factors(811.0, None, '2026-12-24', '14:30', 500.0, 1000.0, 180.0, D)
        prog = fbo.intraday_amount_progress(180.0)
        self.assertAlmostEqual(prog, 0.811, places=6)
        self.assertAlmostEqual(vr['VR5'], (811.0 / prog) / 500.0, places=6)
        self.assertAlmostEqual(vr['VR20'], (811.0 / prog) / 1000.0, places=6)
        self.assertTrue(vr['VR_DEGRADED'])
        self.assertEqual(vr['VR_SOURCE'], 'progress_extrapolated')

    def test_missing_today_volume(self):
        vr = fbo.compute_vr_factors(0.0, bars5_days(6), '2026-12-24', '15:00', 500.0, 1000.0, 240.0, D)
        self.assertIsNone(vr['VR5'])
        self.assertIsNone(vr['VR20'])
        self.assertEqual(vr['VR_SOURCE'], 'missing')

    def test_elapsed_minutes_skip_lunch(self):
        self.assertEqual(fbo.elapsed_trade_minutes(datetime(2026, 12, 25, 9, 30)), 0.0)
        self.assertEqual(fbo.elapsed_trade_minutes(datetime(2026, 12, 25, 10, 30)), 60.0)
        self.assertEqual(fbo.elapsed_trade_minutes(datetime(2026, 12, 25, 11, 30)), 120.0)
        self.assertEqual(fbo.elapsed_trade_minutes(datetime(2026, 12, 25, 12, 15)), 120.0)
        self.assertEqual(fbo.elapsed_trade_minutes(datetime(2026, 12, 25, 13, 30)), 150.0)
        self.assertEqual(fbo.elapsed_trade_minutes(datetime(2026, 12, 25, 14, 0)), 180.0)
        self.assertEqual(fbo.elapsed_trade_minutes(datetime(2026, 12, 25, 14, 30)), 210.0)
        self.assertEqual(fbo.elapsed_trade_minutes(datetime(2026, 12, 25, 15, 0)), 240.0)


# ════════════════════════════════════════════════════════════
# 10. 市场环境评分 / 状态 / 熔断
# ════════════════════════════════════════════════════════════
def metrics_of(m1=None, m2=None, m3=None, m4=None, m5=None):
    return {'n': 100, 'up_ratio': m1, 'eq_pct': m2, 'zt_dt_ratio': m3,
            'prev_zt_avg': m4, 'eq_pct_after_1400': m5}


class TestMarketScore(unittest.TestCase):

    def test_full_strong_market(self):
        mk = fbo.score_market(metrics_of(65, 1.0, 5, 3.0, 0.5), D)
        self.assertEqual(mk['market_score'], 100.0)
        self.assertEqual(mk['status'], '强势市场')
        self.assertEqual(mk['min_stock_score'], 75.0)
        self.assertFalse(mk['circuit_breaker'])

    def test_status_boundaries(self):
        # 80 分 → 强势市场
        mk = fbo.score_market(metrics_of(55, 0.5, 3, 2.0, 0.3), D)
        self.assertEqual(mk['raw_score'], 80.0)
        self.assertEqual((mk['status'], mk['min_stock_score']), ('强势市场', 75.0))
        # 76 分 → 偏强市场 80
        mk = fbo.score_market(metrics_of(55, 0.5, 2, 2.0, 0.3), D)
        self.assertEqual(mk['raw_score'], 76.0)
        self.assertEqual((mk['status'], mk['min_stock_score']), ('偏强市场', 80.0))
        # 51 分 → 震荡市场 85
        mk = fbo.score_market(metrics_of(45, 0.0, 1, 0.0, 0.0), D)
        self.assertEqual(mk['raw_score'], 51.0)
        self.assertEqual((mk['status'], mk['min_stock_score']), ('震荡市场', 85.0))
        # 40 分边界 → 震荡市场
        mk = fbo.score_market(metrics_of(35, 0.0, 0.2, 0.0, 0.0), D)
        self.assertEqual(mk['raw_score'], 40.0)
        self.assertEqual((mk['status'], mk['min_stock_score']), ('震荡市场', 85.0))
        # 28 分 → 偏弱市场 90
        mk = fbo.score_market(metrics_of(35, -0.5, 1, -1.0, -0.3), D)
        self.assertEqual(mk['raw_score'], 28.0)
        self.assertEqual((mk['status'], mk['min_stock_score']), ('偏弱市场', 90.0))
        # 20 分边界 → 偏弱市场
        mk = fbo.score_market(metrics_of(35, 0.0, 0.1, -2.0, -0.5), D)
        self.assertEqual(mk['raw_score'], 20.0)
        self.assertEqual((mk['status'], mk['min_stock_score']), ('偏弱市场', 90.0))
        # 12 分 → 弱势市场（暂停正式推荐）
        mk = fbo.score_market(metrics_of(30, 0.0, 0.1, -2.0, -0.5), D)
        self.assertEqual(mk['raw_score'], 12.0)
        self.assertEqual(mk['status'], '弱势市场')
        self.assertIsNone(mk['min_stock_score'])

    def test_missing_m5_normalized(self):
        mk = fbo.score_market(metrics_of(52.12, 0.49, 1.68, 0.84, None), D)
        self.assertTrue(mk['normalized'])
        self.assertEqual(mk['missing'], ['M5'])
        self.assertEqual(mk['full_score'], 80.0)
        self.assertEqual(mk['raw_score'], 39.0)
        self.assertAlmostEqual(mk['market_score'], round(39.0 / 80.0 * 100.0, 1), places=6)

    def test_circuit_breakers(self):
        base = dict(m1=60, m2=0.5, m3=3, m4=1.0, m5=0.2)
        mk = fbo.score_market(metrics_of(**base), D)
        self.assertFalse(mk['circuit_breaker'])
        for upd, key in (({'m1': 19.9}, '上涨'), ({'m2': -2.1}, '全A'), ({'m5': -1.1}, '14:00'),
                         ({'m4': -3.1}, '昨日涨停')):
            kw = dict(base, **upd)
            mk = fbo.score_market(metrics_of(**kw), D)
            self.assertTrue(mk['circuit_breaker'], upd)
            self.assertTrue(any(key in r for r in mk['breaker_reasons']), mk['breaker_reasons'])
        # 边界不触发
        mk = fbo.score_market(metrics_of(m1=20, m2=-2.0, m3=1, m4=-3.0, m5=-1.0), D)
        self.assertFalse(mk['circuit_breaker'])

    def test_market_metrics(self):
        base_map = {}
        for i in range(10):
            up = i < 7
            base_map[f'0000{i:02d}.SZ'] = make_base(
                R=1.0 if up else -1.0, at_limit_up=(i in (0, 1)), at_limit_down=(i == 9))
        m = fbo.compute_market_metrics(base_map, {'000000.SZ'}, 0.2)
        self.assertEqual(m['n'], 10)
        self.assertEqual(m['up_count'], 7)
        self.assertAlmostEqual(m['up_ratio'], 70.0, places=6)
        self.assertAlmostEqual(m['eq_pct'], 0.4, places=6)
        self.assertEqual((m['zt'], m['dt']), (2, 1))
        self.assertAlmostEqual(m['zt_dt_ratio'], 2.0, places=6)
        self.assertEqual(m['prev_zt_n'], 1)
        self.assertAlmostEqual(m['prev_zt_avg'], 1.0, places=6)
        self.assertAlmostEqual(m['eq_pct_after_1400'], 0.2, places=6)
        mk = fbo.score_market(m, D)
        # M1 70→25, M2 0.4→12, M3 2.0→8, M4 1.0→12, M5 0.2→12
        self.assertEqual(mk['raw_score'], 69.0)
        self.assertEqual(mk['status'], '偏强市场')


# ════════════════════════════════════════════════════════════
# 11. 时间窗口
# ════════════════════════════════════════════════════════════
class TestTimeWindows(unittest.TestCase):

    def _ph(self, h, m, trading=True):
        return fbo.phase_of(datetime(2026, 12, 25, h, m, 5), D, trading)

    def test_phases(self):
        self.assertEqual(self._ph(14, 29), 'preview')
        self.assertEqual(self._ph(14, 30), 'pool')
        self.assertEqual(self._ph(14, 44), 'pool')
        self.assertEqual(self._ph(14, 45), 'update')
        self.assertEqual(self._ph(14, 49), 'update')
        self.assertEqual(self._ph(14, 50), 'formal')
        self.assertEqual(self._ph(14, 55), 'formal')
        self.assertEqual(self._ph(14, 56), 'final')
        self.assertEqual(self._ph(14, 57), 'closed')
        self.assertEqual(self._ph(15, 30), 'closed')
        self.assertEqual(self._ph(9, 45), 'preview')

    def test_non_trading_day_preview(self):
        self.assertEqual(self._ph(14, 50, trading=False), 'preview')

    def test_cycle_skips_outside_window(self):
        eng = fbo.FBOEngine(enable_store=False)
        for h, m in ((14, 10), (14, 57), (15, 5)):
            r = eng.cycle(datetime(2026, 12, 25, h, m, 0))
            self.assertTrue(r.get('skip'), f'{h}:{m} 应跳过')


# ════════════════════════════════════════════════════════════
# 12. 排名 / 等级 / 正式推荐
# ════════════════════════════════════════════════════════════
def mkrow(code='000001.SZ', score=80.0, F=15.0, B=10.0, D=10.0, CLV=0.8, MDD=0.3, H=3.0,
          industry='银行', eff=100.0, core=True, tmd_real=None):
    return {
        'ts_code': code, 'industry': industry, 'final_score': score,
        'group_scores': {'F': {'earned': F}, 'B': {'earned': B}, 'D': {'earned': D}, 'H': {'earned': H}},
        'CLV': CLV, 'TAIL_MDD': MDD if tmd_real is None else tmd_real,
        'eff_weight': eff, 'intraday_core_ok': core, 'status': '',
    }


class TestRanking(unittest.TestCase):

    def test_grade_boundaries(self):
        self.assertEqual(fbo.grade_of(90.0), 'S+')
        self.assertEqual(fbo.grade_of(89.9), 'S')
        self.assertEqual(fbo.grade_of(85.0), 'S')
        self.assertEqual(fbo.grade_of(84.9), 'A')
        self.assertEqual(fbo.grade_of(80.0), 'A')
        self.assertEqual(fbo.grade_of(79.9), 'B')
        self.assertEqual(fbo.grade_of(75.0), 'B')
        self.assertEqual(fbo.grade_of(74.9), 'C')
        self.assertEqual(fbo.grade_of(70.0), 'C')
        self.assertEqual(fbo.grade_of(69.9), 'D')
        self.assertEqual(fbo.grade_of(0.0), 'D')

    def test_tie_breakers(self):
        rows = [
            mkrow('A.SZ', score=80.0, F=12.0),          # F 低
            mkrow('B.SZ', score=80.0, F=16.0, B=8.0),  # F 高但 B 低
            mkrow('C.SZ', score=80.0, F=16.0, B=12.0, D=8.0),
            mkrow('D.SZ', score=80.0, F=16.0, B=12.0, D=12.0, CLV=0.80),
            mkrow('E.SZ', score=80.0, F=16.0, B=12.0, D=12.0, CLV=0.85, MDD=0.5),
            mkrow('F.SZ', score=80.0, F=16.0, B=12.0, D=12.0, CLV=0.85, MDD=0.4),
            mkrow('G.SZ', score=85.0),
        ]
        fbo.rank_rows(rows, D)
        order = [r['ts_code'] for r in rows]
        self.assertEqual(order, ['G.SZ', 'F.SZ', 'E.SZ', 'D.SZ', 'C.SZ', 'B.SZ', 'A.SZ'])
        self.assertEqual([r['rank'] for r in rows], list(range(1, 8)))

    def test_tie_liquidity_last(self):
        r1 = mkrow('A.SZ', score=80.0, H=1.0)
        r2 = mkrow('B.SZ', score=80.0, H=3.0)
        rows = [r1, r2]
        fbo.rank_rows(rows, D)
        self.assertEqual([r['ts_code'] for r in rows], ['B.SZ', 'A.SZ'])

    def test_formal_top3_rules(self):
        market = {'circuit_breaker': False, 'min_stock_score': 80.0}
        rows = [
            mkrow('A.SZ', score=92.0, industry='银行'),
            mkrow('B.SZ', score=90.0, industry='银行'),   # 同行业 → 跳过
            mkrow('C.SZ', score=88.0, industry='半导体'),
            mkrow('D.SZ', score=85.0, industry='汽车配件'),
            mkrow('E.SZ', score=82.0, industry='化工'),
        ]
        fbo.rank_rows(rows, D)
        picked = fbo.pick_formal_top(rows, market, D)
        self.assertEqual([r['ts_code'] for r in picked], ['A.SZ', 'C.SZ', 'D.SZ'])
        # 不足 3 只不强行补足
        rows2 = [mkrow('A.SZ', score=92.0, industry='银行'),
                 mkrow('B.SZ', score=90.0, industry='银行'),
                 mkrow('C.SZ', score=70.0, industry='化工')]
        self.assertEqual([r['ts_code'] for r in fbo.pick_formal_top(rows2, market, D)], ['A.SZ'])
        # 低于市场最低分
        self.assertEqual(fbo.pick_formal_top([mkrow('X.SZ', score=79.9)], market, D), [])
        # 熔断 → 空
        self.assertEqual(fbo.pick_formal_top(rows, {'circuit_breaker': True, 'min_stock_score': 75.0}, D), [])
        # 弱势市场暂停
        self.assertEqual(fbo.pick_formal_top(rows, {'circuit_breaker': False, 'min_stock_score': None}, D), [])
        # 关键数据不完整 → 跳过
        rows3 = [mkrow('A.SZ', score=92.0, core=False), mkrow('C.SZ', score=88.0, industry='半导体')]
        self.assertEqual([r['ts_code'] for r in fbo.pick_formal_top(rows3, market, D)], ['C.SZ'])


# ════════════════════════════════════════════════════════════
# 13. 信号失效 / 追价
# ════════════════════════════════════════════════════════════
class TestInvalidation(unittest.TestCase):
    MARKET = {'circuit_breaker': False, 'min_stock_score': 80.0}

    def _row(self, **kw):
        r = {'ts_code': 'A.SZ', 'VWAP_DEV': 1.0, 'R': 4.0, 'CLV': 0.8, 'P': 10.55,
             'final_score': 85.0, 'risk_labels': [], 'status': ''}
        r.update(kw)
        return r

    def _base(self, **kw):
        b = {'time': '14:50:03', 'price': 10.50, 'risk_ids': []}
        b.update(kw)
        return b

    def test_valid_formal(self):
        st, reasons, chase = fbo.check_signal_state(self._row(), self._base(), self.MARKET, D)
        self.assertEqual((st, reasons, chase), ('formal', [], False))

    def test_invalid_cases(self):
        cases = [
            ({'VWAP_DEV': 0.0}, 'VWAP'),
            ({'VWAP_DEV': None}, 'VWAP'),
            ({'R': 2.9}, '涨幅'),
            ({'CLV': 0.64}, 'CLV'),
            ({'P': 10.39}, '下跌'),       # (10.39/10.50-1)*100 = -1.05% < -1%
            ({'final_score': 79.9}, '评分'),
            ({'risk_labels': ['limit_touch_unsealed']}, '新增重大风险'),
        ]
        for upd, key in cases:
            st, reasons, _ = fbo.check_signal_state(self._row(**upd), self._base(), self.MARKET, D)
            self.assertEqual(st, 'invalid', upd)
            self.assertTrue(any(key in x for x in reasons), (upd, reasons))
        # 市场熔断
        st, reasons, _ = fbo.check_signal_state(
            self._row(), self._base(), {'circuit_breaker': True, 'min_stock_score': 75.0}, D)
        self.assertEqual(st, 'invalid')
        self.assertTrue(any('熔断' in x for x in reasons))

    def test_chase(self):
        # +0.57% > 0.5% → 追价风险（未失效）
        st, reasons, chase = fbo.check_signal_state(self._row(P=10.56), self._base(), self.MARKET, D)
        self.assertEqual((st, chase), ('chase', True))
        # 恰好 +0.5% 不触发
        st, _, chase = fbo.check_signal_state(self._row(P=10.50 * 1.005), self._base(), self.MARKET, D)
        self.assertEqual((st, chase), ('formal', False))
        # 恰好 -1% 不失效
        st, _, _ = fbo.check_signal_state(self._row(P=10.50 * 0.99), self._base(), self.MARKET, D)
        self.assertEqual(st, 'formal')

    def test_cycle_status_assignment_in_formal_window(self):
        eng = fbo.FBOEngine(enable_store=False)
        eng.state = {'date': '20261225', 'first': {}, 'last_formal': []}
        rows = [
            mkrow('A.SZ', score=92.0, industry='银行'),
            mkrow('B.SZ', score=90.0, industry='银行'),
            mkrow('C.SZ', score=88.0, industry='半导体'),
            mkrow('D.SZ', score=70.0, industry='化工'),
        ]
        for r in rows:
            r.update({'VWAP_DEV': 1.0, 'R': 4.0, 'P': 10.5, 'risk_labels': [], 'status': '',
                      'invalid_time': None, 'invalid_reason': None})
        fbo.rank_rows(rows, D)
        market = {'circuit_breaker': False, 'min_stock_score': 80.0}
        eng._assign_statuses(rows, [], market, 'formal', False, datetime(2026, 12, 25, 14, 50, 5))
        st = {r['ts_code']: r['status'] for r in rows}
        self.assertEqual(st['A.SZ'], '正式推荐')
        self.assertEqual(st['C.SZ'], '正式推荐')
        self.assertEqual(st['B.SZ'], '观察候选')   # 同行业限 1 只
        self.assertEqual(st['D.SZ'], '观察候选')
        self.assertEqual(set(eng.state['first'].keys()), {'A.SZ', 'C.SZ'})
        # 下一轮：A 跌破 VWAP → 失效；C 跌出直接失败（P 跌 >1%）
        rows[0].update({'VWAP_DEV': -0.2})
        rows[2].update({'P': 10.3})
        rows[0]['status'] = ''
        rows[2]['status'] = ''
        eng._assign_statuses(rows, [], market, 'formal', False, datetime(2026, 12, 25, 14, 51, 5))
        by = {r['ts_code']: r for r in rows}
        self.assertEqual(by['A.SZ']['status'], '已失效')
        self.assertIn('VWAP', by['A.SZ']['invalid_reason'])
        self.assertEqual(by['C.SZ']['status'], '已失效')
        self.assertIn('下跌', by['C.SZ']['invalid_reason'])
        self.assertEqual(by['B.SZ']['status'], '正式推荐')   # 递补
        self.assertIn('B.SZ', eng.state['first'])

    def test_preview_and_pool_statuses(self):
        eng = fbo.FBOEngine(enable_store=False)
        rows = [mkrow('A.SZ', score=90.0), mkrow('B.SZ', score=80.0)]
        ext = [mkrow('X.SZ', score=70.0)]
        eng._assign_statuses(rows, ext, {'circuit_breaker': False, 'min_stock_score': 80.0},
                             'preview', True, datetime(2026, 12, 25, 15, 5))
        self.assertEqual({r['status'] for r in rows}, {'预览观察'})
        self.assertEqual({r['status'] for r in ext}, {'扩展候选'})
        eng._assign_statuses(rows, ext, {'circuit_breaker': False, 'min_stock_score': 80.0},
                             'pool', False, datetime(2026, 12, 25, 14, 32))
        self.assertEqual({r['status'] for r in rows}, {'候选池'})
        # 熔断 → 正式窗口内全部观察
        rows2 = [mkrow('A.SZ', score=95.0)]
        rows2[0].update({'VWAP_DEV': 1.0, 'R': 4.0, 'P': 10.5, 'risk_labels': [], 'status': ''})
        eng.state = {'date': '20261225', 'first': {}, 'last_formal': []}
        eng._assign_statuses(rows2, [], {'circuit_breaker': True, 'min_stock_score': 75.0},
                             'formal', False, datetime(2026, 12, 25, 14, 50, 5))
        self.assertEqual(rows2[0]['status'], '观察候选')


# ════════════════════════════════════════════════════════════
# 14. 历史因子（无未来数据 / 复权 / 首阳 / 涨停）
# ════════════════════════════════════════════════════════════
def make_hist_df(n=70, base=10.0, step=0.01, start_date='2026-01-01'):
    rows = []
    d0 = pd.Timestamp(start_date)
    prev_close = base
    for i in range(n):
        o = base + step * i - step * 0.3
        c = base + step * i
        h = max(o, c) + 0.05
        l = min(o, c) - 0.05
        pre = prev_close
        pct = (c / pre - 1) * 100 if pre > 0 else 0.0
        rows.append({
            'ts_code': '000001.SZ', 'trade_date': (d0 + pd.Timedelta(days=i)).strftime('%Y%m%d'),
            'open': o, 'high': h, 'low': l, 'close': c, 'pre_close': pre, 'pct_chg': pct,
            'vol': 1000.0, 'turnover_rate': 1.0, 'circ_mv': 500000.0, 'adj_factor': 1.0,
        })
        prev_close = c
    return pd.DataFrame(rows)


class TestHistoryFeatures(unittest.TestCase):

    def test_returns_and_bull_counts(self):
        df = make_hist_df(70)
        h = fbo.compute_history_features('000001.SZ', df, q_c1=float(df['close'].iloc[-1]), name='测试', cfg=D)
        self.assertTrue(h['hist_ok'])
        c = df['close'].to_numpy(float)
        self.assertAlmostEqual(h['RET5'], (c[-1] / c[-6] - 1) * 100, places=6)
        self.assertAlmostEqual(h['RET20'], (c[-1] / c[-21] - 1) * 100, places=6)
        self.assertAlmostEqual(h['RET60'], (c[-1] / c[-61] - 1) * 100, places=6)
        self.assertEqual(h['FIRST_BULL_5'], 0)
        self.assertEqual(h['BULL_COUNT_10'], 0)
        self.assertEqual(h['LIMIT_UP_RECENT'], 0)
        self.assertAlmostEqual(h['AMP10'], (df['high'].iloc[-10:].max() / df['low'].iloc[-10:].min() - 1) * 100, places=6)
        self.assertAlmostEqual(h['HIGH60'], df['high'].iloc[-60:].max(), places=6)
        self.assertAlmostEqual(h['LOW60'], df['low'].iloc[-60:].min(), places=6)

    def test_first_bull_detection(self):
        df = make_hist_df(70)
        # 第 n-3 根：涨幅≥3% 且收阳 → FIRST_BULL_5 = 1
        i = len(df) - 3
        df.loc[i, 'pre_close'] = 10.0
        df.loc[i, 'open'] = 10.0
        df.loc[i, 'close'] = 10.4
        df.loc[i, 'pct_chg'] = 4.0
        # 第 n-7 根：涨幅≥5% 且收阳 → BULL_COUNT_10 = 1
        j = len(df) - 7
        df.loc[j, 'pre_close'] = 10.0
        df.loc[j, 'open'] = 10.0
        df.loc[j, 'close'] = 10.6
        df.loc[j, 'pct_chg'] = 6.0
        h = fbo.compute_history_features('000001.SZ', df, q_c1=float(df['close'].iloc[-1]), name='测试', cfg=D)
        self.assertEqual(h['FIRST_BULL_5'], 1)
        self.assertEqual(h['FIRST_BULL_3'], 1)
        self.assertEqual(h['BULL_COUNT_10'], 1)

    def test_limit_up_detection(self):
        df = make_hist_df(70)
        # 最后一天：10% 涨停封板（收盘=涨停价）
        i = len(df) - 1
        pre = 10.0
        df.loc[i, 'pre_close'] = pre
        df.loc[i, 'open'] = 10.2
        df.loc[i, 'close'] = 11.0
        df.loc[i, 'high'] = 11.0
        df.loc[i, 'low'] = 10.1
        df.loc[i, 'pct_chg'] = 10.0
        h = fbo.compute_history_features('000001.SZ', df, q_c1=11.0, name='测试', cfg=D)
        self.assertEqual(h['LIMIT_UP_RECENT'], 1)
        self.assertTrue(h['LIMIT_UP_PREV'])
        # 创业板 20cm：涨 10% 不算涨停
        h2 = fbo.compute_history_features('300001.SZ', df, q_c1=11.0, name='测试', cfg=D)
        self.assertEqual(h2['LIMIT_UP_RECENT'], 0)
        # 主板 ST 5cm：涨 5% 即涨停
        df2 = df.copy()
        df2.loc[i, 'close'] = round(10.0 * 1.05, 2)
        df2.loc[i, 'high'] = 10.5
        df2.loc[i, 'pct_chg'] = 5.0
        h3 = fbo.compute_history_features('600001.SH', df2, q_c1=10.5, name='ST测试', cfg=D)
        self.assertEqual(h3['LIMIT_UP_RECENT'], 1)

    def test_insufficient_history_not_fabricated(self):
        df = make_hist_df(30)
        h = fbo.compute_history_features('000001.SZ', df, q_c1=float(df['close'].iloc[-1]), name='测试', cfg=D)
        self.assertFalse(h['hist_ok'])
        self.assertIsNone(h.get('RET60'))
        self.assertIsNone(h.get('HIGH60'))
        self.assertIsNone(h.get('MA60'))
        self.assertIsNotNone(h.get('AMP10'))   # 10 日振幅在 30 根数据下仍可正常计算
        self.assertIsNotNone(h.get('RET20'))
        self.assertEqual(h['hist_bars'], 30)
        # 空 df
        h_empty = fbo.compute_history_features('000001.SZ', None, q_c1=10.0, name='测试', cfg=D)
        self.assertFalse(h_empty['hist_ok'])
        self.assertEqual(h_empty['hist_bars'], 0)

    def test_today_factors(self):
        df = make_hist_df(70)
        c_last = float(df['close'].iloc[-1])
        h = fbo.compute_history_features('000001.SZ', df, q_c1=c_last, name='测试', cfg=D)
        P = float(df['high'].iloc[-5:].max()) + 0.5   # 高于前5日最高价
        tf = fbo.compute_today_factors(h, P)
        self.assertTrue(tf['BREAK5'])
        self.assertGreater(tf['BREAK_DIST'], 0)
        self.assertTrue(tf['BREAK10'])
        self.assertTrue(tf['MA_ABOVE'])
        self.assertTrue(tf['ABOVE_MA5_10'])
        self.assertAlmostEqual(tf['BIAS20'], (P / tf['MA20_RT'] - 1) * 100, places=6)
        lows = float(df['low'].iloc[-60:].min())
        highs = float(df['high'].iloc[-60:].max())
        self.assertAlmostEqual(tf['POS60'], (P - lows) / (highs - lows), places=6)
        # 实时均线含今日价
        self.assertAlmostEqual(tf['MA5_RT'], (df['close'].iloc[-4:].sum() + P) / 5.0, places=6)

    def test_ex_rights_scaling(self):
        # 今日除权：pre_close 与昨收不一致 → 历史整体缩放；比值类因子不变
        df = make_hist_df(70)
        c_last = float(df['close'].iloc[-1])
        h1 = fbo.compute_history_features('000001.SZ', df, q_c1=c_last, name='测试', cfg=D)
        h2 = fbo.compute_history_features('000001.SZ', df, q_c1=c_last * 0.95, name='测试', cfg=D)
        for k in ('RET5', 'RET20', 'RET60', 'MA_SPREAD', 'MA20_SLOPE', 'AMP10', 'POS60'):
            if h1.get(k) is not None:
                self.assertAlmostEqual(h1[k], h2.get(k, h1[k]), places=6, msg=k)
        self.assertAlmostEqual(h1.get('MA20', 0) * 0.95, h2.get('MA20', 0), places=6)

    def test_no_future_rows(self):
        # DailyContext.load_bars 必须只取 < before_date 的行（sqlite 查询级验证）
        df = make_hist_df(10, start_date='2026-12-15')  # 20261215..20261224
        with tempfile.TemporaryDirectory() as td:
            db = os.path.join(td, 'd.db')
            conn = sqlite3.connect(db)
            conn.execute('CREATE TABLE daily_cache (ts_code TEXT, trade_date TEXT, open REAL, high REAL, low REAL, close REAL, pre_close REAL, pct_chg REAL, vol REAL, amount REAL)')
            conn.execute('CREATE TABLE daily_basic_cache (ts_code TEXT, trade_date TEXT, turnover_rate REAL, circ_mv REAL)')
            conn.execute('CREATE TABLE adj_factor_cache (ts_code TEXT, trade_date TEXT, adj_factor REAL)')
            for r in df.itertuples(index=False):
                conn.execute('INSERT INTO daily_cache VALUES (?,?,?,?,?,?,?,?,?,?)',
                             (r.ts_code, r.trade_date, r.open, r.high, r.low, r.close, r.pre_close, r.pct_chg, r.vol, r.vol * 1000.0))
                conn.execute('INSERT INTO daily_basic_cache VALUES (?,?,?,?)', (r.ts_code, r.trade_date, 1.0, 500000.0))
                conn.execute('INSERT INTO adj_factor_cache VALUES (?,?,?)', (r.ts_code, r.trade_date, 1.0))
            conn.commit()
            conn.close()
            cfg2 = dict(D, DATA_SOURCE=dict(D['DATA_SOURCE'], stock_data_db=db,
                                           stock_basic_csv=os.path.join(td, 'none.csv')))
            ctx = fbo.DailyContext('20261221', cfg2)   # 只允许 < 20261221
            try:
                self.assertEqual(ctx.ref_date, '20261220')
                bars = ctx.load_bars(['000001.SZ'])
                got = bars['000001.SZ']['trade_date'].astype(str).tolist()
                self.assertTrue(all(d < '20261221' for d in got), got)
                self.assertEqual(got[-1], '20261220')
                self.assertEqual(len(got), 6)
            finally:
                ctx.close()


# ════════════════════════════════════════════════════════════
# 15. 推荐理由 / 风险提示
# ════════════════════════════════════════════════════════════
class TestReasonText(unittest.TestCase):

    def test_reason_from_real_factors(self):
        row = {
            'mode': 'standard', 'R': 4.25, 'VR5': 1.73, 'VOL_CONTRACT': 0.77, 'BREAK5': False,
            'BREAK10': True, 'BREAK_DIST': -0.5, 'MA_SPREAD': 2.4, 'AFTERNOON_VWAP_RATIO': 0.92,
            'TAIL_MDD': 0.43, 'IND_RANK': 12.0, 'POS60': 0.52, 'pattern_primary': 'A型·平台突破型',
            'relaxed': [], 'status': '正式推荐', 'degraded': [],
        }
        txt = fbo.build_reason(row, D)
        for frag in ('近5日首根中阳线', '涨幅4.25%', '量比1.73倍', '前期缩量23%', '站上10日收盘平台',
                     '午后92%的时间位于均价线上方', '尾盘最大回撤0.43%', '所属行业排名前12%'):
            self.assertIn(frag, txt, txt)
        # 禁止不可证明表述
        for bad in ('主力', '庄家', '机构', '抢筹', '吸筹', '控盘', '洗盘'):
            self.assertNotIn(bad, txt)

    def test_extended_reason_mentions_relaxed(self):
        row = {'mode': 'extended', 'R': 7.5, 'relaxed': ['首阳回看 5日→3日', '涨幅上限 7%→8%']}
        txt = fbo.build_reason(row, D)
        self.assertIn('近3日首根中阳线', txt)
        self.assertIn('扩展模式', txt)

    def test_risk_note(self):
        row = {'risk_items': [{'desc': '股价接近60日高位'}, {'desc': '尾盘成交量异常放大'}], 'status': '', 'degraded': []}
        self.assertEqual(fbo.build_risk_note(row), '股价接近60日高位；尾盘成交量异常放大。')
        self.assertEqual(fbo.build_risk_note({'risk_items': [], 'status': '', 'degraded': []}), '无显著风险扣分项。')
        row2 = {'risk_items': [{'desc': '股价接近60日高位'}], 'status': '追价风险·暂缓', 'degraded': []}
        self.assertIn('追价风险', fbo.build_risk_note(row2))


# ════════════════════════════════════════════════════════════
# 16. 确定性（相同输入 → 相同结果）
# ════════════════════════════════════════════════════════════
class TestDeterminism(unittest.TestCase):

    def test_same_input_same_output(self):
        f = perfect_f()
        r1 = fbo.score_stock(f, D)
        r2 = fbo.score_stock(dict(f), D)
        self.assertEqual(r1, r2)
        k1 = fbo.compute_risk(f, D)
        k2 = fbo.compute_risk(dict(f), D)
        self.assertEqual(k1['penalty'], k2['penalty'])
        p1 = fbo.classify_pattern(f, D)
        p2 = fbo.classify_pattern(dict(f), D)
        self.assertEqual(p1, p2)

    def test_rank_order_independent_of_input_order(self):
        rows_a = [mkrow('B.SZ', score=80.0), mkrow('A.SZ', score=80.0), mkrow('C.SZ', score=80.0)]
        rows_b = list(reversed(rows_a))
        fbo.rank_rows(rows_a, D)
        fbo.rank_rows(rows_b, D)
        self.assertEqual([r['ts_code'] for r in rows_a], [r['ts_code'] for r in rows_b])


# ════════════════════════════════════════════════════════════
# 17. 快照存储 / 漏斗 / 次日跟踪
# ════════════════════════════════════════════════════════════
class FakeMinuteProvider:
    def __init__(self, bars_by_code):
        self.bars = bars_by_code

    def prefetch(self, codes, now=None, replay_date=None):
        return len(codes)

    def group_by_date(self, code):
        by = {}
        for b in self.bars.get(code, []):
            by.setdefault(b['date'], []).append(b)
        return by, '5m'


class TestStore(unittest.TestCase):

    def _result(self):
        mkt = {'market_score': 69.0, 'status': '偏强市场', 'min_stock_score': 80.0}
        rows = []
        for code, sc in (('000001.SZ', 88.0), ('000002.SZ', 82.0)):
            rows.append({
                'ts_code': code, 'name': '测试' + code[:1], 'industry': '银行', 'mode': 'standard',
                'pattern_primary': 'A型·平台突破型', 'pattern_tags': ['A'], 'grade': 'S' if sc >= 85 else 'A',
                'status': '正式推荐', 'rank': 1 if sc > 85 else 2, 'final_score': sc, 'base_score': sc,
                'risk_penalty': 0.0, 'eff_weight': 100.0, 'data_completeness': '100/100',
                'P': 10.5, 'first_signal': {'time': '14:50:05', 'price': 10.5},
                'risk_labels': [], 'reason': '测试理由', 'risk_note': '无显著风险扣分项。',
                'factors': {'R': 4.2}, 'scores': {'final_score': sc}, 'degraded': [], 'relaxed': [],
            })
        return {'candidates': rows, 'extended': [], 'market': mkt,
                'funnel': {'stages': [{'key': 'raw', 'label': '原始股票数量', 'count': 100}], 'cond_rejects': []}}

    def test_save_and_load(self):
        from first_bullish_overnight_store import FBOSnapshotStore
        with tempfile.TemporaryDirectory() as td:
            store = FBOSnapshotStore(os.path.join(td, 'fbo.db'))
            res = self._result()
            n = store.save_snapshot('20261224', 'final_1456', res, signal_time='14:56:03')
            self.assertEqual(n, 2)
            rows = store.load_signals('20261224', 'final_1456')
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]['ts_code'], '000001.SZ')
            self.assertEqual(rows[0]['final_score'], 88.0)
            self.assertEqual(rows[0]['signal_status'], '正式推荐')
            self.assertAlmostEqual(rows[0]['first_price'], 10.5)
            self.assertEqual(store.save_funnel('20261224', 'final_1456', res['funnel'], res['market']), True)
            self.assertEqual(store.snapshot_dates(), ['20261224'])
            self.assertEqual(store.pending_trade_dates(), ['20261224'])

    def test_backfill_tracking(self):
        from first_bullish_overnight_store import FBOSnapshotStore
        with tempfile.TemporaryDirectory() as td:
            # 临时日线库：次日 20261225 开盘 10.3 高 10.8 低 10.1 收 10.6
            db = os.path.join(td, 'daily.db')
            conn = sqlite3.connect(db)
            conn.execute('CREATE TABLE daily_cache (ts_code TEXT, trade_date TEXT, open REAL, high REAL, low REAL, close REAL)')
            conn.execute("INSERT INTO daily_cache VALUES ('000001.SZ','20261225',10.3,10.8,10.1,10.6)")
            conn.execute("INSERT INTO daily_cache VALUES ('000002.SZ','20261225',10.4,10.4,10.0,10.2)")
            conn.commit()
            conn.close()
            # 次日 5 分钟线（上午）
            times = make_5min_times()
            bars = []
            for t in times:
                if t > '11:30':
                    continue
                px = {'09:45': 10.4, '10:00': 10.5, '10:30': 10.7}.get(t, 10.3)
                bars.append({'date': '2026-12-25', 't': t, 'open': px, 'close': px, 'high': 10.5,
                             'low': 10.2, 'vol': 100.0, 'amount': px * 10000.0})
            # 上午最高 10.75、最低 10.15 更贴近真实
            bars[0]['high'] = 10.75
            bars[1]['low'] = 10.15
            mp = FakeMinuteProvider({'000001.SZ': bars})
            store = FBOSnapshotStore(os.path.join(td, 'fbo.db'))
            store.save_snapshot('20261224', 'final_1456', self._result())
            n = store.backfill_tracking('20261224', next_date='20261225', minute_provider=mp, db_path=db)
            self.assertEqual(n, 2)
            tr = {r['ts_code']: r for r in store.load_track('20261224')}
            a = tr['000001.SZ']
            self.assertAlmostEqual(a['entry_price'], 10.5, places=6)
            self.assertAlmostEqual(a['next_open_ret'], (10.3 / 10.5 - 1) * 100, places=5)
            self.assertAlmostEqual(a['next_close_ret'], (10.6 / 10.5 - 1) * 100, places=5)
            self.assertAlmostEqual(a['next_0945_ret'], (10.4 / 10.5 - 1) * 100, places=5)
            self.assertAlmostEqual(a['next_1000_ret'], (10.5 / 10.5 - 1) * 100, places=5)
            self.assertAlmostEqual(a['next_1030_ret'], (10.7 / 10.5 - 1) * 100, places=5)
            self.assertAlmostEqual(a['next_am_max_gain'], (10.75 / 10.5 - 1) * 100, places=5)
            self.assertAlmostEqual(a['next_am_max_dd'], (10.15 / 10.5 - 1) * 100, places=5)
            self.assertEqual(a['hit_1'], 1)
            self.assertEqual(a['hit_2'], 1)     # 10.75/10.5-1 = +2.38% ≥ 2%
            self.assertEqual(a['hit_3'], 0)
            self.assertEqual(a['source'], 'minute5')
            # 第二只：无分钟线 → 降级用日线高低
            b = tr['000002.SZ']
            self.assertIsNone(b['next_0945_ret'])
            self.assertEqual(b['source'], 'daily_degraded')
            self.assertAlmostEqual(b['next_am_max_gain'], (10.4 / 10.5 - 1) * 100, places=5)
            self.assertEqual(b['hit_1'], 0)
            # 回填后不再 pending
            self.assertEqual(store.pending_trade_dates(), [])


# ════════════════════════════════════════════════════════════
# 18. 漏斗 & 筛选管线（合成数据端到端）
# ════════════════════════════════════════════════════════════
class TestFunnel(unittest.TestCase):

    def test_funnel_counts_and_ratios(self):
        fu = fbo.Funnel(D)
        fu.set('raw', 100)
        fu.set_stage_input('raw', 100)
        fu.reject('C01', 10)
        fu.reject('C04', 20)
        fu.set('base_risk', 70)
        d = fu.to_dict(score_dist={'ge75': 1})
        self.assertEqual(d['stages'][0]['count'], 100)
        cmap = {c['id']: c for c in d['cond_rejects']}
        self.assertEqual(cmap['C01']['count'], 10)
        self.assertEqual(cmap['C01']['ratio'], 10.0)
        self.assertEqual(cmap['C04']['ratio'], 20.0)
        self.assertEqual(d['score_dist'], {'ge75': 1})

    def test_score_dist(self):
        rows = [{'final_score': 91}, {'final_score': 86}, {'final_score': 81}, {'final_score': 76},
                {'final_score': 70}]
        sd = fbo.FBOEngine._score_dist(rows)
        self.assertEqual(sd, {'ge75': 4, 'ge80': 3, 'ge85': 2, 'ge90': 1})


class TestSinaMinuteParse(unittest.TestCase):
    """新浪分钟K线解析（回退通道）：单位换算（volume 股 → 手）、不完整首日剔除"""

    def test_parse_sina_units(self):
        items = [
            {'day': '2026-12-25 09:30:00', 'open': '10.25', 'high': '10.25', 'low': '10.25',
             'close': '10.25', 'volume': '288300', 'amount': '2955075.0'},
            {'day': '2026-12-25 09:31:00', 'open': '10.25', 'high': '10.26', 'low': '10.24',
             'close': '10.26', 'volume': '10000', 'amount': '102600.0'},
        ]
        bars = fbo.MinuteProvider._parse_sina(items)
        self.assertEqual(len(bars), 2)
        b = bars[0]
        self.assertEqual((b['date'], b['t']), ('2026-12-25', '09:30'))
        self.assertAlmostEqual(b['vol'], 2883.0, places=6)      # 股 → 手
        self.assertAlmostEqual(b['amount'], 2955075.0, places=6)
        self.assertAlmostEqual(b['close'], 10.25, places=6)

    def test_drop_partial_head(self):
        bars = [
            {'date': '2026-11-26', 't': '13:50'}, {'date': '2026-11-26', 't': '13:55'},
            {'date': '2026-11-27', 't': '09:35'}, {'date': '2026-11-27', 't': '09:40'},
        ]
        out = fbo.MinuteProvider._drop_partial_head(bars)
        self.assertEqual(len(out), 2)
        self.assertTrue(all(b['date'] == '2026-11-27' for b in out))
        bars2 = [{'date': '2026-11-27', 't': '09:35'}, {'date': '2026-11-27', 't': '09:40'}]
        self.assertEqual(len(fbo.MinuteProvider._drop_partial_head(bars2)), 2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
