# -*- coding: utf-8 -*-
"""T0 形态特征（上影/量能/实体/收盘位置）对未来收益的区分度检验

目的：验证「上影线过长、放量过多 = 诱多」是否在全样本成立，而不是个股个案。
样本：与 E08 同窗口（250 个买点日），事件 = 通过 ①缺口/T0 放量 + ②R7 的全部候选
     （即所有「跳空 + 放量阳线 + 前日中阳」的 T0），以及其中通过全套条件的「正式信号」。
"""
import os
import sqlite3
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e08_scanner as E

LOOKBACK, NDATES, FWD = 265, 250, 10
conn = sqlite3.connect(E.DB_PATH, timeout=30.0)
latest = str(conn.execute('SELECT MAX(trade_date) FROM daily_cache').fetchone()[0])
dates = E._trade_dates(conn, latest, LOOKBACK)
df = E._load_window(conn, dates[0], dates[-1])
basic = E._load_basic()
conn.close()
dpos = {d: i for i, d in enumerate(dates)}
targets = dates[-(NDATES + FWD + 1):-(FWD + 1)]
df['v'] = pd.to_numeric(df['close'], errors='coerce') * pd.to_numeric(df['adj_factor'], errors='coerce')
VA = df.pivot(index='trade_date', columns='ts_code', values='v').reindex(dates).to_numpy(dtype=np.float32)
BM = {}
for k in (5, FWD):
    with np.errstate(invalid='ignore'):
        BM[k] = dict(zip(dates[:len(dates) - k],
                         np.nanmean(VA[k:] / VA[:-k] - 1.0, axis=1) * 100.0))
print("窗口 %s~%s ｜买点日 %d 个" % (dates[0], dates[-1], len(targets)))


def _b1(a, i0):
    if i0 - 1 - E.T0_VOL_MA < 0 or i0 < E.LOW_WINDOW:
        return None
    hp = a.qh[i0 - 1]
    if not np.isfinite(hp) or hp <= 0:
        return None
    gap = (a.ql[i0] - hp) / hp
    if gap < E.GAP_MIN:
        return None
    if a.c[i0] <= a.o[i0] or not np.isfinite(a.pct[i0]) or a.pct[i0] < E.T0_MIN_PCT:
        return None
    bv = np.nanmean(a.vol[i0 - E.T0_VOL_MA:i0])
    if not (bv > 0) or a.vol[i0] < E.T0_VOL_MULT * bv:
        return None
    lo = np.nanmin(a.ql[i0 - E.LOW_WINDOW + 1:i0 + 1])
    if lo <= 0 or a.qc[i0] / lo - 1.0 >= E.RISE_FROM_LOW_MAX:
        return None
    return gap, hp, a.vol[i0] / bv, a.qc[i0] / lo - 1.0


def _r7(a, i0, gap):
    p = i0 - 1
    if not np.isfinite(a.pct[p]) or a.pct[p] < E.PREV_PCT_MIN:
        return False
    if a.pct[p] >= E.PREV_LONG_PCT:
        pv5 = np.nanmean(a.vol[p - 4:p + 1])
        if not (pv5 > 0) or a.vol[p] < E.PREV_LONG_VOL_MIN * pv5:
            return False
    return gap <= E.GAP_MAX


def _tail(a, i0, i1, hp):
    seg = slice(i0 + 1, i1 + 1)
    cl, hi, vo, pc = a.qc[seg], a.qh[seg], a.vol[seg], a.pct[seg]
    if len(cl) != 2 or not np.isfinite(cl).all():
        return False
    if np.nanmin(cl) < hp:
        return False
    if np.nanmax(hi) > a.qh[i0] * (1 + E.PULLBACK_MAX_NEWHIGH):
        return False
    v0 = a.vol[i0]
    va = np.nanmean(vo)
    if not (v0 > 0) or va > E.ENTRY_VOL_AVG_MAX * v0:
        return False
    if np.nanmin(pc) < E.PULLBACK_MAX_PCT_DOWN:
        return False
    if (np.isfinite(a.pct[i1]) and a.pct[i1] >= E.REBRK_MIN_PCT
            and a.qc[i1] > np.nanmax(a.qh[i0:i1]) and a.vol[i1] >= E.REBRK_VOL_MULT * va):
        return False
    if a.qc[i1] < hp * (1 + E.ENTRY_STOP_DIST_MIN):
        return False
    return True


rows = []
for code, g in df.groupby('ts_code', sort=False):
    if E._is_bse(code) or len(g) < E.WIN_MIN_BARS:
        continue
    g = g.reset_index(drop=True)
    name = str(basic.loc[code].get('name') or '') if code in basic.index else ''
    if 'ST' in name.upper() or '退' in name:
        continue
    a = E.Bars(code, g)
    pos = {d: i for i, d in enumerate(a.dates)}
    for d in targets:
        i1 = pos.get(d)
        if i1 is None or i1 < 2:
            continue
        i0 = i1 - 2
        r = _b1(a, i0)
        if r is None:
            continue
        gap, hp, vmul, fromlow = r
        if not _r7(a, i0, gap):
            continue
        rng = a.h[i0] - a.l[i0]
        if not (rng > 0):
            continue
        up = (a.h[i0] - max(a.o[i0], a.c[i0])) / rng * 100.0
        cls = (a.c[i0] - a.l[i0]) / rng * 100.0
        body = (a.c[i0] / a.o[i0] - 1.0) * 100.0
        gi = dpos.get(d)
        if gi is None or gi + FWD >= len(dates):
            continue
        ex = {}
        r5 = r10 = np.nan
        for k in (5, FWD):
            j = pos.get(dates[gi + k])
            if j is None or not np.isfinite(a.qc[j]):
                ex[k] = np.nan
            else:
                v = (a.qc[j] / a.qc[i1] - 1.0) * 100.0
                ex[k] = v - BM[k].get(d, np.nan)
                if k == 5:
                    r5 = v
                else:
                    r10 = v
        rows.append(dict(date=d, code=code, gap=gap * 100, up=up, cls=cls, body=body,
                         vmul=vmul, fromlow=fromlow * 100, r5=r5, r10=r10,
                         ex5=ex[5], ex10=ex[FWD], formal=_tail(a, i0, i1, hp)))

R = pd.DataFrame(rows)
R.to_csv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '_e08_t0feat.csv'),
         index=False, encoding='utf-8-sig')
print("事件 %d 条（①+R7 全过），其中正式信号 %d 条" % (len(R), int(R['formal'].sum())))


def stat(x):
    x = pd.Series(x).dropna()
    if len(x) == 0:
        return "n=0"
    return "n=%-4d 均%+6.2f 中%+6.2f 胜%3.0f%%" % (len(x), x.mean(), x.median(), 100 * (x > 0).mean())


def bucket(title, col, cuts, labels):
    R['_b'] = pd.cut(R[col], cuts, labels=labels)
    print("\n-- %s --" % title)
    for b in labels:
        s = R[R['_b'] == b]
        if len(s) == 0:
            continue
        print("  %-12s ex5 %s ｜ ex10 %s" % (b, stat(s['ex5']), stat(s['ex10'])))


bucket('全部候选：T0 上影占振幅', 'up', [-1, 30, 50, 70, 101], ['<30%', '30~50%', '50~70%', '>70%'])
bucket('全部候选：T0 量能倍数', 'vmul', [1.5, 2.5, 4, 100], ['1.5~2.5x', '2.5~4x', '>4x'])
bucket('全部候选：T0 实体涨幅', 'body', [-1, 2, 5, 100], ['<2%', '2~5%', '>5%'])
bucket('全部候选：T0 收盘位置', 'cls', [-1, 40, 70, 101], ['<40%', '40~70%', '>70%'])
bucket('全部候选：缺口幅度', 'gap', [1, 1.5, 2.5, 4.01], ['1~1.5%', '1.5~2.5%', '2.5~4%'])

print("\n== 双条件组合（全部候选）==")
for up_cut in (50, 60):
    for v_cut in (2.5, 3.0, 4.0):
        m = (R['up'] >= up_cut) & (R['vmul'] >= v_cut)
        print("  上影>=%d%% 且 量>=%.1fx: %s" % (up_cut, v_cut, stat(R.loc[m, 'ex5'])))
print("  上影>=50%% 且 实体<2%%: %s" % stat(R.loc[(R['up'] >= 50) & (R['body'] < 2), 'ex5']))
print("  上影<50%% 且 量1.5~2.5x: %s" % stat(R.loc[(R['up'] < 50) & (R['vmul'] < 2.5), 'ex5']))

F = R[R['formal']]
print("\n== 正式信号内部分组（n=%d）==" % len(F))
print("  上影<50%%: %s" % stat(F.loc[F['up'] < 50, 'ex5']))
print("  上影>=50%%: %s" % stat(F.loc[F['up'] >= 50, 'ex5']))
print("  量<2.5x: %s" % stat(F.loc[F['vmul'] < 2.5, 'ex5']))
print("  量>=2.5x: %s" % stat(F.loc[F['vmul'] >= 2.5, 'ex5']))
print("  实体<2%%: %s" % stat(F.loc[F['body'] < 2, 'ex5']))
print("  收盘位置<50%%: %s" % stat(F.loc[F['cls'] < 50, 'ex5']))
print("\n688208 20261026 特征：上影 58.3%% 量 3.29x 实体 +1.26%% 收盘位置 41.7%% 缺口 1.50%%")

print("\n== 按月分布（验证时间集中度）==")
R['m'] = R['date'].str[:6]
print(R.groupby('m').agg(n=('date', 'size'), 上影中位=('up', 'median'), ex5均=('ex5', 'mean')).round(1).to_string())
