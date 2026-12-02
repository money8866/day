# -*- coding: utf-8 -*-
"""
E08 无信号归因：逐日漏斗计数 + 新旧口径对照（临时脚本）。

背景：2026-11-10 08:36 给 _stage1 新增了 R7 门槛
      （PREV_PCT_MIN=3%、PREV_LONG_VOL_MIN=1.5、GAP_MAX=4%），
      此后 20261110~20261201 连续 16 个交易日 0 信号。

本脚本对每个买点日 i1（T0 = i1-2）统计：
  ① 缺口/T0   —— 旧口径阶段一（缺口>=1%、T0 放量阳线涨幅>=3%、距60日低点<50%）
  ② +R7       —— 再叠加前日中阳/长阳放量、缺口<=4%
  ③ 不补缺 ④ 不新高 ⑤ 缩量 ⑥ 无大阴 ⑦ 未再突破 ⑧ 止损距离
  并分别给出「新口径」与「旧口径（无 R7）」走完全部条件后的只数，再叠加 80 亿+非ST 池过滤。
"""
import os
import sqlite3
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e08_scanner as E

LOOKBACK = 150
NDATES = 90
MIN_MV = 800000.0        # 万元，=80 亿

conn = sqlite3.connect(E.DB_PATH, timeout=30.0)
latest = str(conn.execute('SELECT MAX(trade_date) FROM daily_cache').fetchone()[0])
dates = E._trade_dates(conn, latest, LOOKBACK)
print("载入 %s ~ %s（%d 交易日）" % (dates[0], dates[-1], len(dates)))
df = E._load_window(conn, dates[0], dates[-1])
basic = E._load_basic()
conn.close()
print("日线 %d 行 / %d 只" % (len(df), df['ts_code'].nunique()))

targets = dates[-NDATES:]
stats = {d: dict(g1=0, g2=0, g3=0, g4=0, g5=0, g6=0, g7=0, g8=0, old8=0) for d in targets}

conn2 = sqlite3.connect(E.DB_PATH, timeout=60.0)
q = ("SELECT ts_code, trade_date, total_mv FROM daily_basic_cache WHERE trade_date IN (%s)"
     % ",".join("?" * len(targets)))
mvdf = pd.read_sql_query(q, conn2, params=tuple(targets))
conn2.close()
MV = {(r.ts_code, str(r.trade_date)): r.total_mv for r in mvdf.itertuples()}


def _basic_stage1(a, i0):
    """旧口径阶段一（不含 R7 前日门槛与缺口上限）"""
    if i0 - 1 - E.T0_VOL_MA < 0 or i0 < E.LOW_WINDOW:
        return None
    hp = a.qh[i0 - 1]
    if not np.isfinite(hp) or hp <= 0:
        return None
    gap = (a.ql[i0] - hp) / hp
    if gap < E.GAP_MIN:
        return None
    if E.T0_MUST_BULLISH and a.c[i0] <= a.o[i0]:
        return None
    if not np.isfinite(a.pct[i0]) or a.pct[i0] < E.T0_MIN_PCT:
        return None
    base_v = np.nanmean(a.vol[i0 - E.T0_VOL_MA:i0])
    if not (base_v > 0) or not np.isfinite(a.vol[i0]) or a.vol[i0] < E.T0_VOL_MULT * base_v:
        return None
    low60 = np.nanmin(a.ql[i0 - E.LOW_WINDOW + 1:i0 + 1])
    if low60 <= 0 or (a.qc[i0] / low60 - 1.0) >= E.RISE_FROM_LOW_MAX:
        return None
    return gap, hp


def _r7_ok(a, i0, gap):
    p = i0 - 1
    if not np.isfinite(a.pct[p]) or a.pct[p] < E.PREV_PCT_MIN:
        return False
    if a.pct[p] >= E.PREV_LONG_PCT:
        pv5 = np.nanmean(a.vol[p - 4:p + 1])
        if not (pv5 > 0) or not np.isfinite(a.vol[p]) or a.vol[p] < E.PREV_LONG_VOL_MIN * pv5:
            return False
    return gap <= E.GAP_MAX


def _tail(a, i0, i1, hp, cnt):
    """回踩 2 日的 ③~⑧ 条件；cnt 为逐层计数 dict"""
    seg = slice(i0 + 1, i1 + 1)
    closes, highs, vols, pcts = a.qc[seg], a.qh[seg], a.vol[seg], a.pct[seg]
    if len(closes) != E.ENTRY_PULLBACK_DAYS or not np.isfinite(closes).all():
        return False
    if float(np.nanmin(closes)) < hp:
        return False
    cnt['g3'] += 1
    if float(np.nanmax(highs)) > a.qh[i0] * (1.0 + E.PULLBACK_MAX_NEWHIGH):
        return False
    cnt['g4'] += 1
    v0 = float(a.vol[i0])
    v_avg = float(np.nanmean(vols))
    if not (v0 > 0) or v_avg > E.ENTRY_VOL_AVG_MAX * v0:
        return False
    cnt['g5'] += 1
    if float(np.nanmin(pcts)) < E.PULLBACK_MAX_PCT_DOWN:
        return False
    cnt['g6'] += 1
    if (np.isfinite(a.pct[i1]) and a.pct[i1] >= E.REBRK_MIN_PCT
            and a.qc[i1] > np.nanmax(a.qh[i0:i1])
            and a.vol[i1] >= E.REBRK_VOL_MULT * v_avg):
        return False
    cnt['g7'] += 1
    if a.qc[i1] < hp * (1.0 + E.ENTRY_STOP_DIST_MIN):
        return False
    return True


hits = []
for code, g in df.groupby('ts_code', sort=False):
    if E._is_bse(code) or len(g) < E.WIN_MIN_BARS:
        continue
    name = ''
    if code in basic.index:
        name = str(basic.loc[code].get('name') or '')
    if 'ST' in name.upper() or '退' in name:
        continue
    a = E.Bars(code, g.reset_index(drop=True))
    pos = {d: i for i, d in enumerate(a.dates)}
    for d in targets:
        i1 = pos.get(d)
        if i1 is None or i1 < E.ENTRY_PULLBACK_DAYS:
            continue
        i0 = i1 - E.ENTRY_PULLBACK_DAYS
        s = stats[d]
        r = _basic_stage1(a, i0)
        if r is None:
            continue
        gap, hp = r
        s['g1'] += 1
        # 旧口径：直接进回踩条件（独立计数，不污染新口径漏斗）
        subo = dict(g3=0, g4=0, g5=0, g6=0, g7=0)
        if _tail(a, i0, i1, hp, subo):
            s['old8'] += 1
            mv = MV.get((code, d))
            hits.append((d, 'old', code, name, round(gap * 100, 2),
                         round(float(mv) / 1e4, 1) if mv is not None else None))
        # 新口径：先过 R7
        if not _r7_ok(a, i0, gap):
            continue
        s['g2'] += 1
        sub = dict(g3=0, g4=0, g5=0, g6=0, g7=0)
        ok = _tail(a, i0, i1, hp, sub)
        for k in ('g3', 'g4', 'g5', 'g6', 'g7'):
            s[k] += sub[k]
        if ok:
            s['g8'] += 1
            mv = MV.get((code, d))
            hits.append((d, 'new', code, name, round(gap * 100, 2),
                         round(float(mv) / 1e4, 1) if mv is not None else None))

out = pd.DataFrame(stats).T
out.index.name = '买点日'
out = out[['g1', 'g2', 'g3', 'g4', 'g5', 'g6', 'g7', 'g8', 'old8']]
out.columns = ['①缺口/T0', '②+R7', '③不补缺', '④不新高', '⑤缩量', '⑥无大阴', '⑦未再突破', '⑧新买点', '⑧旧买点']
out = out.astype(int)

h = pd.DataFrame(hits, columns=['买点日', '口径', '代码', '名称', '缺口%', '市值(亿)'])
h = h[(h['市值(亿)'].fillna(0) > MIN_MV / 1e4)]

for mode, col in (('new', '⑧新买点'), ('old', '⑧旧买点')):
    real = h[h['口径'] == mode].groupby('买点日').size()
    out['真实' + ('新' if mode == 'new' else '旧')] = [int(real.get(d, 0)) for d in out.index]

print("\n== 逐日漏斗（只数） ==")
print(out.to_string())

win = out.loc['20261110':]
print("\n== 20261110~20261201（%d 个买点日）合计 ==" % len(win))
print("  ①跳空候选 %d → ②R7 后 %d（砍掉 %.0f%%） → ③不补缺 %d → ④不新高 %d → ⑤缩量 %d → ⑧新买点 %d"
      % (win['①缺口/T0'].sum(), win['②+R7'].sum(),
         100.0 * (1 - win['②+R7'].sum() / max(win['①缺口/T0'].sum(), 1)),
         win['③不补缺'].sum(), win['④不新高'].sum(), win['⑤缩量'].sum(), win['⑧新买点'].sum()))
print("  同区间旧口径走完全部形态条件：%d 只" % win['⑧旧买点'].sum())


def _runs(v):
    runs, cur = [], 0
    for x in v:
        if x == 0:
            cur += 1
        else:
            if cur:
                runs.append(cur)
            cur = 0
    if cur:
        runs.append(cur)
    return runs


for mode in ('新', '旧'):
    v = out['真实' + mode].tolist()
    rr = _runs(v)
    print("\n== %s口径（叠加 80 亿+非ST）== 合计 %d 只；0 信号日 %d/%d；最长连续 0 信号 %d 天；当前连续 %d 天"
          % (mode, sum(v), sum(1 for x in v if x == 0), len(v), max(rr) if rr else 0, rr[-1] if rr else 0))

print("\n== 本次空窗期唯一走完全部形态条件的标的 ==")
sel = h[h['买点日'] >= '20261110']
print(sel.to_string(index=False) if len(sel) else "（无）")
