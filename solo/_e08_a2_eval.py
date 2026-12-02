# -*- coding: utf-8 -*-
"""A2「回踩期创新高 8~18%」独立形态回测（临时脚本）

背景：E08 观察池评估发现，A2 这档在 80 亿池内 n=33、模拟收益优于正式信号，
      但它本质是「T0 跳空后两天内再度放量拉升 8~18%」的加速票，
      与「缩量回踩埋伏」不是同一个形态，缺口上沿止损对它也无意义。
      本脚本把它当独立形态重新验证：换入场方式、换止损、换持有期。

样本：与 E08 同一窗口（250 个买点日），池内 = 80 亿+非ST；同时报全样本。
定义：T0 = i1-2，①缺口/T0 放量、②R7 全过、③回踩 2 日收盘不补缺、
      ④回踩期最高价超出 T0 最高价 8%~18%（PULLBACK_MAX_NEWHIGH=3% 被刷掉的那部分）。
"""
import os
import sqlite3
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e08_scanner as E

LOOKBACK = 265
NDATES = 250
MAXF = 20
MIN_MV = 800000.0

conn = sqlite3.connect(E.DB_PATH, timeout=30.0)
latest = str(conn.execute('SELECT MAX(trade_date) FROM daily_cache').fetchone()[0])
dates = E._trade_dates(conn, latest, LOOKBACK)
df = E._load_window(conn, dates[0], dates[-1])
basic = E._load_basic()
conn.close()
dpos = {d: i for i, d in enumerate(dates)}
targets = dates[-(NDATES + MAXF + 1):-(MAXF + 1)]
print("窗口 %s ~ %s ｜买点日 %s ~ %s（%d 个）"
      % (dates[0], dates[-1], targets[0], targets[-1], len(targets)))

df['v'] = pd.to_numeric(df['close'], errors='coerce') * pd.to_numeric(df['adj_factor'], errors='coerce')
VA = df.pivot(index='trade_date', columns='ts_code', values='v').reindex(dates).to_numpy(dtype=np.float32)
BM = {}
for k in range(1, MAXF + 1):
    with np.errstate(invalid='ignore'):
        r = VA[k:] / VA[:-k] - 1.0
    BM[k] = dict(zip(dates[:len(dates) - k], np.nanmean(r, axis=1) * 100.0))

conn2 = sqlite3.connect(E.DB_PATH, timeout=60.0)
q = ("SELECT ts_code, trade_date, total_mv FROM daily_basic_cache WHERE trade_date IN (%s)"
     % ",".join("?" * len(targets)))
mvdf = pd.read_sql_query(q, conn2, params=tuple(targets))
conn2.close()
MV = {(r.ts_code, str(r.trade_date)): r.total_mv for r in mvdf.itertuples()}


def _basic_stage1(a, i0):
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


def _run(qc, qh, ql, i, entry, horizon, stop=None, tgt=None, trail_ma5=False):
    """从第 i 根之后开始持有。stop/tgt 为价格（前复权）；日内先判止损"""
    n = len(qc)
    for k in range(1, horizon + 1):
        j = i + k
        if j >= n:
            break
        if not (np.isfinite(ql[j]) and np.isfinite(qh[j])):
            continue
        if stop is not None and ql[j] <= stop:
            return stop / entry - 1.0, '止损'
        if tgt is not None and qh[j] >= tgt:
            return tgt / entry - 1.0, '止盈'
        if trail_ma5:
            m = np.nanmean(qc[max(0, j - 4):j + 1])
            if np.isfinite(m) and qc[j] < m:
                return qc[j] / entry - 1.0, '跌破MA5'
    j = min(i + horizon, n - 1)
    return qc[j] / entry - 1.0, '到期'


RULES = [
    ('R1 持有5日', dict(horizon=5)),
    ('R2 持有10日', dict(horizon=10)),
    ('R3 持有20日', dict(horizon=20)),
    ('R4 止损=建仓日低点,5日', dict(horizon=5, stop='low1')),
    ('R5 止损=建仓日低点,10日', dict(horizon=10, stop='low1')),
    ('R6 止损-5%,5日', dict(horizon=5, stop='p5')),
    ('R7 止损-5%,10日', dict(horizon=10, stop='p5')),
    ('R8 跌破MA5离场,10日', dict(horizon=10, trail=True)),
    ('R9 -5%止损/+10%止盈,10日', dict(horizon=10, stop='p5', tgt='u10')),
    ('R10 -5%止损/+15%止盈,10日', dict(horizon=10, stop='p5', tgt='u15')),
]

rows = []
for code, g in df.groupby('ts_code', sort=False):
    if E._is_bse(code) or len(g) < E.WIN_MIN_BARS:
        continue
    g = g.reset_index(drop=True)
    name = ''
    if code in basic.index:
        name = str(basic.loc[code].get('name') or '')
    if 'ST' in name.upper() or '退' in name:
        continue
    a = E.Bars(code, g)
    pos = {d: i for i, d in enumerate(a.dates)}
    for d in targets:
        i1 = pos.get(d)
        if i1 is None or i1 < E.ENTRY_PULLBACK_DAYS:
            continue
        i0 = i1 - E.ENTRY_PULLBACK_DAYS
        r = _basic_stage1(a, i0)
        if r is None:
            continue
        gap, hp = r
        if not _r7_ok(a, i0, gap):
            continue
        seg = slice(i0 + 1, i1 + 1)
        closes, highs = a.qc[seg], a.qh[seg]
        if len(closes) != E.ENTRY_PULLBACK_DAYS or not np.isfinite(closes).all():
            continue
        if float(np.nanmin(closes)) < hp:
            continue
        over = float(np.nanmax(highs)) / a.qh[i0] - 1.0
        if not (0.08 < over <= 0.18):
            continue
        # 回踩量比（仅供分组）
        v0 = float(a.vol[i0])
        vratio = float(np.nanmean(a.vol[seg])) / v0 if v0 > 0 else np.nan
        gidx = dpos.get(d)
        if gidx is None or gidx + MAXF >= len(dates):
            continue
        entry_c = float(a.qc[i1])
        if not (np.isfinite(entry_c) and entry_c > 0):
            continue
        # 事件研究：逐日相对收益与超额
        ret = {}
        ex = {}
        for k in range(1, MAXF + 1):
            j = pos.get(dates[gidx + k])
            if j is None or not np.isfinite(a.qc[j]):
                ret[k] = ex[k] = np.nan
            else:
                ret[k] = (a.qc[j] / entry_c - 1.0) * 100.0
                ex[k] = ret[k] - BM[k].get(d, np.nan)
        # MFE / MAE（10 日内）
        hi10 = lo10 = np.nan
        js = [pos.get(dates[gidx + k]) for k in range(1, 11)]
        js = [j for j in js if j is not None]
        if js:
            hi10 = (np.nanmax(a.qh[js]) / entry_c - 1.0) * 100.0
            lo10 = (np.nanmin(a.ql[js]) / entry_c - 1.0) * 100.0
        # 两个入场：E1=i1 收盘；E2=i1+1 开盘
        res = {}
        i2 = i1 + 1
        e2ok = i2 < len(a) and np.isfinite(a.qo[i2]) and a.qo[i2] > 0
        for rname, cfg in RULES:
            st = cfg.get('stop')
            tg = cfg.get('tgt')
            stop_px = None
            if st == 'low1':
                stop_px = float(a.ql[i1])
            elif st == 'p5':
                stop_px = entry_c * 0.95
            tgt_px = entry_c * 1.10 if tg == 'u10' else (entry_c * 1.15 if tg == 'u15' else None)
            v, _ = _run(a.qc, a.qh, a.ql, i1, entry_c, cfg['horizon'],
                        stop=stop_px, tgt=tgt_px, trail_ma5=cfg.get('trail', False))
            res['E1|' + rname] = v * 100.0
            if e2ok:
                e2 = float(a.qo[i2])
                st2 = float(a.ql[i2]) if st == 'low1' else (e2 * 0.95 if st == 'p5' else None)
                tg2 = e2 * 1.10 if tg == 'u10' else (e2 * 1.15 if tg == 'u15' else None)
                v2, _ = _run(a.qc, a.qh, a.ql, i2, e2, cfg['horizon'],
                             stop=st2, tgt=tg2, trail_ma5=cfg.get('trail', False))
                res['E2|' + rname] = v2 * 100.0
        mv = MV.get((code, d))
        rows.append(dict(date=d, code=code, name=name, gap=gap * 100.0, over=over * 100.0,
                         vratio=vratio, pct_i1=float(a.pct[i1]), pct_i2=float(a.pct[i1 - 1]),
                         pct_i3=float(a.pct[i1 - 2]) if i1 >= 2 else np.nan,
                         limit_i1=bool(a.pct[i1] >= E._limit_thr(code) - 0.3),
                         mfe10=hi10, mae10=lo10,
                         mv=float(mv) if mv is not None else np.nan,
                         **{'r%d' % k: ret[k] for k in range(1, MAXF + 1)},
                         **{'ex%d' % k: ex[k] for k in range(1, MAXF + 1)},
                         **res))

R = pd.DataFrame(rows)
R['pool'] = R['mv'] > MIN_MV
R.to_csv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '_e08_a2_events.csv'),
         index=False, encoding='utf-8-sig')
print("A2 事件 %d 条（全样本），池内 %d 条" % (len(R), int(R['pool'].sum())))


def dedup(s, gap=20):
    s = s.sort_values('date').reset_index(drop=True)
    keep, last = [], {}
    for i, (d, c) in enumerate(zip(s['date'], s['code'])):
        gi = dpos.get(d, 0)
        if c in last and gi - last[c] < gap:
            continue
        last[c] = gi
        keep.append(i)
    return s.loc[keep]


def stat(x):
    x = pd.Series(x).dropna()
    if len(x) == 0:
        return "n=0"
    return "n=%d 均%+.2f 中%+.2f 胜%.0f%%" % (len(x), x.mean(), x.median(), 100.0 * (x > 0).mean())


print("\n== 1. 事件研究：相对建仓价（i1 收盘）的绝对/超额收益 ==")
for k in (1, 2, 3, 5, 10, 15, 20):
    print("  D+%-2d 池内 绝对 %s ｜ 超额 %s" % (k, stat(R.loc[R['pool'], 'r%d' % k]),
                                              stat(R.loc[R['pool'], 'ex%d' % k])))
print("  全样本对照：D+5 绝对 %s ｜ 超额 %s" % (stat(R['r5']), stat(R['ex5'])))
print("\n  MFE10 池内 %s ｜ MAE10 池内 %s" % (stat(R.loc[R['pool'], 'mfe10']),
                                             stat(R.loc[R['pool'], 'mae10'])))

print("\n== 2. 可买入性 / 追高幅度 ==")
P = R[R['pool']]
print("  i1 当日涨停（收盘封板，实际难买）占比 %.1f%%（%d/%d）"
      % (100.0 * P['limit_i1'].mean(), int(P['limit_i1'].sum()), len(P)))
print("  i1 当日涨幅 中位 %+.2f%% ｜ i1-1 中位 %+.2f%% ｜ i1-2(T0) 中位 %+.2f%%"
      % (P['pct_i1'].median(), P['pct_i2'].median(), P['pct_i3'].median()))
print("  建仓价距 T0 最高价（超出幅度）中位 %+.2f%%，区间 %.2f~%.2f%%"
      % (P['over'].median(), P['over'].min(), P['over'].max()))

print("\n== 3. 规则组合（池内）：E1=次日收盘前一日即 i1 收盘买，E2=i1+1 开盘买 ==")
tab = []
for rname, _ in RULES:
    for ent in ('E1', 'E2'):
        col = ent + '|' + rname
        if col not in R:
            continue
        s = P[col]
        u = dedup(P)[col]
        tab.append(dict(规则=rname, 入场=ent, n=len(s.dropna()),
                        n去重=len(u.dropna()),
                        均=s.mean(), 中=s.median(), 胜=100.0 * (s > 0).mean(),
                        去重均=u.mean(), 去重胜=100.0 * (u > 0).mean()))
T = pd.DataFrame(tab)
print(T.round(2).to_string(index=False))

print("\n== 4. 稳定性：按月（池内，R2 持有10日 与 R7 止损-5%/10日）==")
P = P.copy()
P['m'] = P['date'].str[:6]
mm = P.groupby('m').agg(n=('date', 'size'), r10均=('r10', 'mean'), r10中=('r10', 'median'),
                        ex10均=('ex10', 'mean'),
                        R7均=('E1|R7 止损-5%,10日', 'mean'),
                        R7胜=('E1|R7 止损-5%,10日', lambda x: 100.0 * (x > 0).mean()))
print(mm.round(2).to_string())

print("\n== 5. 稳定性：市值 / 超出幅度 分组（池内，R2 持有10日）==")
P['mv亿'] = P['mv'] / 1e4
P['mv档'] = pd.cut(P['mv亿'], [80, 150, 300, 800, 1e9],
                   labels=['80~150亿', '150~300亿', '300~800亿', '>800亿'])
print(P.groupby('mv档', observed=False).agg(n=('date', 'size'), r10均=('r10', 'mean'),
                                            ex10均=('ex10', 'mean'),
                                            胜=('r10', lambda x: 100.0 * (x > 0).mean())).round(2).to_string())
P['超出档'] = pd.cut(P['over'], [8, 10, 12, 15, 18], labels=['8~10%', '10~12%', '12~15%', '15~18%'])
print(P.groupby('超出档', observed=False).agg(n=('date', 'size'), r10均=('r10', 'mean'),
                                             ex10均=('ex10', 'mean'),
                                             胜=('r10', lambda x: 100.0 * (x > 0).mean())).round(2).to_string())

print("\n== 6. 全样本（不过 80 亿门槛）同表 ==")
A = R
tab2 = []
for rname, _ in RULES:
    col = 'E1|' + rname
    s = A[col]
    u = dedup(A)[col]
    tab2.append(dict(规则=rname, n=len(s.dropna()), 均=s.mean(), 中=s.median(),
                     胜=100.0 * (s > 0).mean(), 去重均=u.mean(), 去重胜=100.0 * (u > 0).mean()))
print(pd.DataFrame(tab2).round(2).to_string(index=False))

out = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_e08_a2_out.txt')
with open(out, 'w', encoding='utf-8') as f:
    f.write("A2 独立回测 %s\n" % latest)
    f.write(T.round(3).to_string(index=False) + "\n\n")
    f.write(mm.round(3).to_string() + "\n\n")
    f.write(pd.DataFrame(tab2).round(3).to_string(index=False) + "\n")
print("\n结果已写 %s" % out)
