# -*- coding: utf-8 -*-
"""P2 口径全历史重算（2023-01 ~ 最新）——直接调用 e08_scanner 真实函数

与上一轮 _e08_validate_full.py 的区别：不再复刻判定逻辑，改为逐日调用
  E._stage1()（含 R7 + T0 量能 1.5~2.5x 上限）→ E.scan_entry()（③~⑧）
保证与实际生产口径完全一致（含市值门槛取自 E.MIN_TOTAL_MV）。

产出：
  1) 逐年 / 逐月信号数（0 信号月单独标注）
  2) 逐年收益：5日绝对/超额、E08 规则模拟（硬止损=缺口上沿、止盈①、第5日时间止损）
  3) 与旧口径（80 亿、无量能上限）对比
  4) 信号台账 CSV
"""
import os
import sqlite3
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, r'd:\mystock\solo')
import e08_scanner as E

YEARS = [2023, 2024, 2025, 2026]
FWD, WARM = 10, 90
OUT_CSV = os.path.join(r'd:\mystock\solo', '_e08_p2_ledger.csv')

conn = sqlite3.connect(E.DB_PATH, timeout=60.0)
latest = str(conn.execute('SELECT MAX(trade_date) FROM daily_cache').fetchone()[0])
all_dates = E._trade_dates(conn, latest, 1050)
basic = E._load_basic()
print("数据最新 %s ｜ 交易日 %s ~ %s（%d）｜ MIN_TOTAL_MV=%.0f万(%.0f亿) T0量%.1f~%.1fx"
      % (latest, all_dates[0], all_dates[-1], len(all_dates),
         E.MIN_TOTAL_MV, E.MIN_TOTAL_MV / 1e4, E.T0_VOL_MULT, E.T0_VOL_MAX_MULT))


def _sim(a, i1, i0):
    """真实交易规则：硬止损=缺口上沿、止盈①=建仓+缺口浪高、第5日收盘时间止损。全用原始价"""
    entry, stop = float(a.c[i1]), float(a.h[i0 - 1])
    wave = float(a.h[i0] - a.l[i0 - 1])
    if not (entry > 0 and np.isfinite(stop) and wave > 0) or stop >= entry:
        return np.nan, '止损位>=建仓价'
    t1 = entry + wave
    for k in range(1, E.TIME_STOP_DAYS + 1):
        j = i1 + k
        if j >= len(a):
            return np.nan, '数据不足'
        if not (np.isfinite(a.l[j]) and np.isfinite(a.h[j])):
            continue
        if a.l[j] <= stop:
            return (stop / entry - 1.0) * 100.0, '止损'
        if a.h[j] >= t1:
            return (t1 / entry - 1.0) * 100.0, '止盈①'
    j = i1 + E.TIME_STOP_DAYS
    if j >= len(a) or not np.isfinite(a.c[j]):
        return np.nan, '数据不足'
    return (a.c[j] / entry - 1.0) * 100.0, '时间止损'


rows = []
for Y in YEARS:
    idx = [i for i, d in enumerate(all_dates) if d[:4] == str(Y)]
    if len(idx) < 15:
        continue
    idx = idx[:-FWD - 1]
    win = all_dates[max(0, idx[0] - WARM): idx[-1] + FWD + 1]
    targets = [all_dates[i] for i in idx]
    df = E._load_window(conn, win[0], win[-1])
    df['v'] = pd.to_numeric(df['close'], errors='coerce') * pd.to_numeric(df['adj_factor'], errors='coerce')
    VA = df.pivot(index='trade_date', columns='ts_code', values='v').reindex(win).to_numpy(dtype=np.float32)
    with np.errstate(invalid='ignore'):
        bm5 = dict(zip(win[:len(win) - 5], np.nanmean(VA[5:] / VA[:-5] - 1.0, axis=1) * 100.0))
        bm10 = dict(zip(win[:len(win) - FWD], np.nanmean(VA[FWD:] / VA[:-FWD] - 1.0, axis=1) * 100.0))
    q = ("SELECT ts_code, trade_date, total_mv FROM daily_basic_cache WHERE trade_date IN (%s)"
         % ",".join("?" * len(targets)))
    mvdf = pd.read_sql_query(q, conn, params=tuple(targets))
    MV = {(r.ts_code, str(r.trade_date)): r.total_mv for r in mvdf.itertuples()}
    wpos = {d: i for i, d in enumerate(win)}

    n0, n_scan = len(rows), 0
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
            if i1 is None or i1 < E.ENTRY_PULLBACK_DAYS:
                continue
            mv = MV.get((code, d))
            if mv is None or not (float(mv) > E.MIN_TOTAL_MV):
                continue
            sig = E.scan_entry(a, i1)
            if not sig:
                continue
            n_scan += 1
            i0 = i1 - E.ENTRY_PULLBACK_DAYS
            gi = wpos[d]
            r5 = r10 = np.nan
            for k, key in ((5, 5), (FWD, 10)):
                j = pos.get(win[gi + k]) if gi + k < len(win) else None
                if j is not None and np.isfinite(a.qc[j]):
                    v = (a.qc[j] / a.qc[i1] - 1.0) * 100.0
                    if k == 5:
                        r5 = v
                    else:
                        r10 = v
            plan, reason = _sim(a, i1, i0)
            rows.append(dict(date=d, year=Y, ym=d[:6], code=code, name=nm,
                             mv亿=float(mv) / 1e4,
                             gap=sig['gap'] * 100, t0量=sig['t0_vol_mult'],
                             回踩量比=sig['vol_avg_ratio'],
                             建仓价=round(float(a.c[i1]), 2),
                             止损=round(float(a.h[i0 - 1]), 2),
                             止盈1=round(float(a.c[i1] + a.h[i0] - a.l[i0 - 1]), 2),
                             r5=r5, r10=r10,
                             ex5=r5 - bm5.get(d, np.nan),
                             ex10=r10 - bm10.get(d, np.nan),
                             plan=plan, reason=reason))
    print("  %d 年：买点日 %d 个 → 信号 %d 条（窗口 %s~%s）"
          % (Y, len(targets), n_scan, win[0], win[-1]))

conn.close()
R = pd.DataFrame(rows)
R.to_csv(OUT_CSV, index=False, encoding='utf-8-sig')
print("\n合计信号 %d 条，已写 %s" % (len(R), OUT_CSV))


def dedup(s, gap=20):
    s = s.sort_values('date').reset_index(drop=True)
    keep, last = [], {}
    for i, (d, c) in enumerate(zip(s['date'], s['code'])):
        if c in last and i - last[c] < gap:
            continue
        last[c] = i
        keep.append(i)
    return s.loc[keep]


def st(x, tag):
    x = pd.Series(x).dropna()
    if len(x) == 0:
        return "%-24s n=0" % tag
    t = x.mean() / (x.std(ddof=1) / np.sqrt(len(x))) if len(x) > 2 else np.nan
    return ("%-24s n=%-4d 均%+6.2f 中%+6.2f 胜%3.0f%% t=%5.2f"
            % (tag, len(x), x.mean(), x.median(), 100 * (x > 0).mean(), t))


print("\n" + "=" * 96)
print("一、逐年信号数与收益（P2 新口径）")
print("=" * 96)
print("%-6s %-5s %-26s %-26s %-24s" % ('年份', 'n', '超额5日', '规则模拟', '止损/达标/超时'))
for Y in YEARS:
    s = R[R['year'] == Y]
    if len(s) == 0:
        continue
    e, p = s['ex5'].dropna(), s['plan'].dropna()
    rr = s['reason'].value_counts()
    print("%-6d %-5d 均%+6.2f 中%+6.2f 胜%3.0f%%  均%+6.2f 中%+6.2f 胜%3.0f%%  %d/%d/%d"
          % (Y, len(s), e.mean(), e.median(), 100 * (e > 0).mean(),
             p.mean(), p.median(), 100 * (p > 0).mean(),
             rr.get('止损', 0), rr.get('止盈①', 0), rr.get('时间止损', 0)))
print("\n" + "-" * 96)
print(st(R['ex5'], '全期 超额5日'))
print(st(R['plan'], '全期 规则模拟'))
print(st(dedup(R)['ex5'], '全期 超额5日(去重)'))
print(st(dedup(R)['plan'], '全期 规则模拟(去重)'))

print("\n" + "=" * 96)
print("二、逐月信号数（P2）——检查分布是否合理")
print("=" * 96)
cnt = R.groupby('ym').size()
months = sorted(set(R['ym']) | {d[:6] for d in all_dates if d >= '20230101'})
cnt = cnt.reindex(months, fill_value=0)
line = []
for m in months:
    line.append('%s:%d' % (m[2:], cnt[m]))
for i in range(0, len(line), 8):
    print('  ' + '  '.join(line[i:i + 8]))
zero = int((cnt == 0).sum())
mx = max((len(list(g)) for k, g in __import__('itertools').groupby(cnt == 0) if k), default=0)
print("\n  月均 %.1f ｜ 0 信号月 %d/%d ｜ 最长连续 0 信号 %d 个月 ｜ 单月最多 %d 条(%s)"
      % (cnt.mean(), zero, len(cnt), mx, cnt.max(), cnt.idxmax()))

print("\n" + "=" * 96)
print("三、新旧口径逐年对比")
print("=" * 96)
V = pd.read_csv(r'd:\mystock\solo\_e08_validate.csv', dtype={'date': str})
V['mv亿'] = V['mv'] / 1e4
plt_old = V[(V['formal']) & (V['mv亿'] >= 80)]
plt_old_nocap = V[V['formal']]
print("%-6s %-28s %-28s" % ('年份', '旧口径(80亿,无上限)', 'P2(30亿,量1.5~2.5x)'))
for Y in YEARS:
    o = plt_old[plt_old['year'] == Y]['ex5'].dropna()
    nn = R[R['year'] == Y]['ex5'].dropna()
    print("%-6d n=%-3d 均%+6.2f 中%+6.2f 胜%3.0f%%      n=%-3d 均%+6.2f 中%+6.2f 胜%3.0f%%"
          % (Y, len(o), o.mean(), o.median(), 100 * (o > 0).mean(),
             len(nn), nn.mean(), nn.median(), 100 * (nn > 0).mean()))

print("\n" + "=" * 96)
print("四、合理性检查")
print("=" * 96)
print("  市值分布：中位 %.0f 亿 ｜ 30~50亿 %d 条 ｜ 50~80亿 %d 条 ｜ ≥80亿 %d 条"
      % (R['mv亿'].median(), ((R['mv亿'] < 50)).sum(),
         ((R['mv亿'] >= 50) & (R['mv亿'] < 80)).sum(), (R['mv亿'] >= 80).sum()))
print("  T0 量能：中位 %.2fx ｜ 区间 %.2f~%.2f ｜ 回踩量比 中位 %.2f"
      % (R['t0量'].median(), R['t0量'].min(), R['t0量'].max(), R['回踩量比'].median()))
print("  缺口：中位 %+.2f%% ｜ 区间 %+.2f~%+.2f%%" % (R['gap'].median(), R['gap'].min(), R['gap'].max()))
print("  止损位≥建仓价（规则失效）%d 条" % (R['reason'] == '止损位>=建仓价').sum())
print("  同一股票重复信号最多：")
rep = R['code'].value_counts().head(5)
for c, n in rep.items():
    print("    %s %s %d 次" % (c, R[R['code'] == c]['name'].iloc[0], n))
print("\n  最近 12 条信号：")
print(R.sort_values('date').tail(12)[['date', 'code', 'name', 'mv亿', 'gap', 't0量', '建仓价', 'ex5', 'plan']]
      .round(2).to_string(index=False))
