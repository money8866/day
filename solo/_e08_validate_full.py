# -*- coding: utf-8 -*-
"""E08 两条候选改动全历史验证（2023-01 ~ 最新）

改动 A（T0 质量门槛）：
  A1 = T0 量能 < 2.5x
  A2 = T0 量能 < 2.5x 且 T0 上影占振幅 < 50%
改动 B（⑧ 补口）：
  B1 = 回踩两日「每日」收盘距缺口上沿 >= 1.5%（现行只查第 2 日）

按年分块载入（每块含 90 日预热 + 11 日前瞻），全样本 = 通过 ①缺口/T0 + ②R7 的候选。
"""
import os
import sqlite3
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e08_scanner as E

YEARS = [2023, 2024, 2025, 2026]
FWD = 10
WARM = 90

conn = sqlite3.connect(E.DB_PATH, timeout=60.0)
latest = str(conn.execute('SELECT MAX(trade_date) FROM daily_cache').fetchone()[0])
all_dates = E._trade_dates(conn, latest, 1050)
basic = E._load_basic()
print("数据最新 %s ｜ 交易日 %s ~ %s（%d）" % (latest, all_dates[0], all_dates[-1], len(all_dates)))
gpos = {d: i for i, d in enumerate(all_dates)}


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
    return gap, hp, a.vol[i0] / bv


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
    """③~⑦（不含 ⑧），返回 (bool, buf1, buf2, v_avg/v0)"""
    seg = slice(i0 + 1, i1 + 1)
    cl, hi, vo, pc = a.qc[seg], a.qh[seg], a.vol[seg], a.pct[seg]
    if len(cl) != 2 or not np.isfinite(cl).all():
        return False, np.nan, np.nan, np.nan
    b1 = a.qc[i1 - 1] / hp - 1.0
    b2 = a.qc[i1] / hp - 1.0
    v0 = a.vol[i0]
    va = np.nanmean(vo)
    vr = va / v0 if v0 > 0 else np.nan
    if np.nanmin(cl) < hp:
        return False, b1, b2, vr
    if np.nanmax(hi) > a.qh[i0] * (1 + E.PULLBACK_MAX_NEWHIGH):
        return False, b1, b2, vr
    if not (v0 > 0) or va > E.ENTRY_VOL_AVG_MAX * v0:
        return False, b1, b2, vr
    if np.nanmin(pc) < E.PULLBACK_MAX_PCT_DOWN:
        return False, b1, b2, vr
    if (np.isfinite(a.pct[i1]) and a.pct[i1] >= E.REBRK_MIN_PCT
            and a.qc[i1] > np.nanmax(a.qh[i0:i1]) and a.vol[i1] >= E.REBRK_VOL_MULT * va):
        return False, b1, b2, vr
    return True, b1, b2, vr


def _plan(a, i1, i0):
    entry, stop = float(a.c[i1]), float(a.h[i0 - 1])
    wave = float(a.h[i0] - a.l[i0 - 1])
    if not (entry > 0 and np.isfinite(stop) and wave > 0) or stop >= entry:
        return np.nan
    t1 = entry + wave
    for k in range(1, E.TIME_STOP_DAYS + 1):
        j = i1 + k
        if j >= len(a):
            return np.nan
        if a.l[j] <= stop:
            return (stop / entry - 1.0) * 100.0
        if a.h[j] >= t1:
            return (t1 / entry - 1.0) * 100.0
    return (a.c[i1 + E.TIME_STOP_DAYS] / entry - 1.0) * 100.0


rows = []
for Y in YEARS:
    idx = [i for i, d in enumerate(all_dates) if d[:4] == str(Y)]
    if len(idx) < 15:
        continue
    idx = idx[:-FWD - 1]                     # 尾部留 11 日做前瞻
    win = all_dates[max(0, idx[0] - WARM): idx[-1] + FWD + 1]
    targets = [all_dates[i] for i in idx]
    df = E._load_window(conn, win[0], win[-1])
    df['v'] = pd.to_numeric(df['close'], errors='coerce') * pd.to_numeric(df['adj_factor'], errors='coerce')
    VA = df.pivot(index='trade_date', columns='ts_code', values='v').reindex(win).to_numpy(dtype=np.float32)
    BM = {}
    for k in (5, FWD):
        with np.errstate(invalid='ignore'):
            BM[k] = dict(zip(win[:len(win) - k],
                             np.nanmean(VA[k:] / VA[:-k] - 1.0, axis=1) * 100.0))
    q = ("SELECT ts_code, trade_date, total_mv FROM daily_basic_cache WHERE trade_date IN (%s)"
         % ",".join("?" * len(targets)))
    mvdf = pd.read_sql_query(q, conn, params=tuple(targets))
    MVd = {(r.ts_code, str(r.trade_date)): r.total_mv for r in mvdf.itertuples()}
    wpos = {d: i for i, d in enumerate(win)}
    n0 = len(rows)
    for code, g in df.groupby('ts_code', sort=False):
        if E._is_bse(code) or len(g) < E.WIN_MIN_BARS:
            continue
        g = g.reset_index(drop=True)
        nm = str(basic.loc[code].get('name') or '') if code in basic.index else ''
        if 'ST' in nm.upper() or '退' in nm:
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
            gap, hp, vmul = r
            if not _r7(a, i0, gap):
                continue
            ok, b1, b2, vr = _tail(a, i0, i1, hp)
            if not ok:
                continue
            rng = a.h[i0] - a.l[i0]
            if not (rng > 0):
                continue
            up = (a.h[i0] - max(a.o[i0], a.c[i0])) / rng * 100.0
            gi = wpos.get(d)
            if gi is None or gi + FWD >= len(win):
                continue
            r5 = r10 = np.nan
            for k, key in ((5, 5), (FWD, 10)):
                j = pos.get(win[gi + k])
                if j is not None and np.isfinite(a.qc[j]):
                    v = (a.qc[j] / a.qc[i1] - 1.0) * 100.0
                    if k == 5:
                        r5 = v
                    else:
                        r10 = v
            rows.append(dict(date=d, year=Y, code=code, name=nm,
                             gap=gap * 100, up=up, vmul=vmul, vr=vr,
                             b1=b1 * 100, b2=b2 * 100,
                             r5=r5, r10=r10,
                             ex5=r5 - BM[5].get(d, np.nan), ex10=r10 - BM[FWD].get(d, np.nan),
                             plan=_plan(a, i1, i0),
                             formal=(b2 >= E.ENTRY_STOP_DIST_MIN),
                             formal_b1=(b1 >= E.ENTRY_STOP_DIST_MIN and
                                        b2 >= E.ENTRY_STOP_DIST_MIN),
                             mv=float(MVd.get((code, d), np.nan))))
    print("  %d 年：候选 %d 条（window %s~%s）" % (Y, len(rows) - n0, win[0], win[-1]))

conn.close()
R = pd.DataFrame(rows)
R.to_csv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '_e08_validate.csv'),
         index=False, encoding='utf-8-sig')
print("\n候选合计 %d 条 ｜ 正式(现行) %d ｜ 正式+两日缓冲 %d"
      % (len(R), int(R['formal'].sum()), int(R['formal_b1'].sum())))


def dedup(s, gap=20):
    s = s.sort_values('date').reset_index(drop=True)
    keep, last = [], {}
    for i, (d, c) in enumerate(zip(s['date'], s['code'])):
        g = gpos.get(d, 0)
        if c in last and g - last[c] < gap:
            continue
        last[c] = g
        keep.append(i)
    return s.loc[keep]


def st(x, tag, t=True):
    x = pd.Series(x).dropna()
    if len(x) < 5:
        return "%-30s n=%d（样本不足）" % (tag, len(x))
    tt = x.mean() / (x.std(ddof=1) / np.sqrt(len(x))) if t else np.nan
    return ("%-30s n=%-4d 均%+6.2f 中%+6.2f 胜%3.0f%% t=%5.2f"
            % (tag, len(x), x.mean(), x.median(), 100 * (x > 0).mean(), tt))


print("\n" + "=" * 100)
print("一、正式信号：现行 vs 两条改动（全历史合并，含去重）")
print("=" * 100)
F = R[R['formal']]
Fb = R[R['formal_b1']]
Fa1 = F[F['vmul'] < 2.5]
Fa2 = F[(F['vmul'] < 2.5) & (F['up'] < 50)]
for tag, s in (('现行正式信号', F), ('+⑧两日缓冲>=1.5%', Fb),
               ('+量能<2.5x', Fa1), ('+量能<2.5x&上影<50%', Fa2)):
    print(st(s['ex5'], tag + ' 超额5日'))
    print(st(s['plan'], tag + ' 规则模拟', t=False))
    u = dedup(s)
    print(st(u['ex5'], tag + ' 超额5日(去重)'))
    print(st(u['plan'], tag + ' 规则模拟(去重)', t=False))
    print()

print("=" * 100)
print("二、逐年稳定性：正式信号 vs 加过滤（超额5日均值 / 中位 / 胜率 / n）")
print("=" * 100)
hdr = "%-6s %-22s %-22s %-22s %-22s" % ('年份', '现行', '+两日缓冲', '+量<2.5', '+量<2.5&上影<50')
print(hdr)
for Y in YEARS:
    cells = []
    for s in (R[(R['formal']) & (R['year'] == Y)],
              R[(R['formal_b1']) & (R['year'] == Y)],
              R[(R['formal']) & (R['vmul'] < 2.5) & (R['year'] == Y)],
              R[(R['formal']) & (R['vmul'] < 2.5) & (R['up'] < 50) & (R['year'] == Y)]):
        x = s['ex5'].dropna()
        cells.append("n=%-3d 均%+5.2f 中%+5.2f 胜%3.0f%%"
                     % (len(x), x.mean() if len(x) else np.nan,
                        x.median() if len(x) else np.nan,
                        100 * (x > 0).mean() if len(x) else np.nan))
    print("%-6d %-22s %-22s %-22s %-22s" % (Y, *cells))

print("\n" + "=" * 100)
print("三、全候选：T0 量能分档 × 年份（超额5日均值 / n）")
print("=" * 100)
R['vb'] = pd.cut(R['vmul'], [1.5, 2, 2.5, 4, 6, 1000],
                 labels=['1.5~2', '2~2.5', '2.5~4', '4~6', '>6'])
pv = R.pivot_table(index='vb', columns='year', values='ex5', aggfunc=['mean', 'count'], observed=False)
print(pv.round(2).to_string())

print("\n" + "=" * 100)
print("四、全候选：T0 上影分档 × 年份（超额5日均值 / n）")
print("=" * 100)
R['ub'] = pd.cut(R['up'], [-1, 30, 50, 70, 1000], labels=['<30%', '30~50%', '50~70%', '>70%'])
pv2 = R.pivot_table(index='ub', columns='year', values='ex5', aggfunc=['mean', 'count'], observed=False)
print(pv2.round(2).to_string())

print("\n" + "=" * 100)
print("五、组合（全候选）：上影>=50 & 量>=2.5 vs 反向，逐年")
print("=" * 100)
bad = R[(R['up'] >= 50) & (R['vmul'] >= 2.5)]
good = R[(R['up'] < 50) & (R['vmul'] < 2.5)]
for tag, s in (('上影>=50&量>=2.5', bad), ('上影<50&量<2.5', good)):
    print("\n%s 合计：%s" % (tag, st(s['ex5'], '超额5日')))
    print("  " + st(s['ex5'], '去重', t=True) if False else "  " + st(dedup(s)['ex5'], '去重'))
    for Y in YEARS:
        x = s[s['year'] == Y]['ex5'].dropna()
        if len(x):
            print("    %d: n=%-3d 均%+6.2f 中%+6.2f 胜%3.0f%%"
                  % (Y, len(x), x.mean(), x.median(), 100 * (x > 0).mean()))

print("\n" + "=" * 100)
print("六、被剔除的信号去哪了：现行正式 − 各改动 = 剔除组的表现")
print("=" * 100)
for tag, keep in (('⑧两日缓冲剔除', Fb), ('量能>=2.5x剔除', Fa1), ('上影>=50%剔除', F[F['up'] >= 50])):
    if tag.startswith('⑧'):
        rem = F.merge(Fb[['date', 'code']], on=['date', 'code'], how='left', indicator=True)
        rem = rem[rem['_merge'] == 'left_only']
    else:
        rem = F.merge(keep[['date', 'code']], on=['date', 'code'], how='left', indicator=True)
        rem = rem[rem['_merge'] == 'left_only']
    print(st(rem['ex5'], tag))
    print(st(rem['plan'], tag + ' 模拟', t=False))

out = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_e08_validate_out.txt')
with open(out, 'w', encoding='utf-8') as f:
    f.write("全历史验证 %s\n" % latest)
    f.write(R.round(3).to_string(index=False))
print("\n明细已写 %s" % out)
