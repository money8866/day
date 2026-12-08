# -*- coding: utf-8 -*-
"""补充：放开门槛新增那批的增量贡献 + 月度信号量（看能否缓解空窗）"""
import os

import numpy as np
import pandas as pd

R = pd.read_csv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '_e08_validate.csv'),
                dtype={'date': str})
R['mv亿'] = R['mv'] / 1e4
R['ym'] = R['date'].str[:6]
F = R[R['formal']].copy()

print("=" * 100)
print("一、放开门槛后「新增」那批的真实表现（增量，不是累计）")
print("=" * 100)
for vf, vn in ((9e9, '不过量能'), (2.5, '量<2.5x')):
    print("\n-- %s --" % vn)
    prev = F[(F['mv亿'] >= 80) & (F['vmul'] < vf)]
    for mv_cut, name in ((50, '80→50亿'), (30, '50→30亿'), (20, '30→20亿'), (0, '20亿→无门槛')):
        now = F[(F['mv亿'] >= mv_cut) & (F['vmul'] < vf)]
        add = now.merge(prev[['date', 'code']], on=['date', 'code'], how='left', indicator=True)
        add = add[add['_merge'] == 'left_only']
        if len(add) == 0:
            continue
        x, p = add['ex5'].dropna(), add['plan'].dropna()
        print("  %-12s 新增 n=%-3d 超额5日 均%+6.2f 中%+6.2f 胜%3.0f%% ｜ 模拟 均%+6.2f 中%+6.2f 胜%3.0f%%"
              % (name, len(add), x.mean(), x.median(), 100 * (x > 0).mean(),
                 p.mean(), p.median(), 100 * (p > 0).mean()))
        prev = now

print("\n" + "=" * 100)
print("二、逐年：增量贡献（相对上一档）")
print("=" * 100)
for vf, vn in ((9e9, '不过量能'), (2.5, '量<2.5x')):
    print("\n-- %s --" % vn)
    print("%-12s %s" % ('档位', '  '.join('%d(n/超额)' % y for y in (2023, 2024, 2025, 2026))))
    prev = F[(F['mv亿'] >= 80) & (F['vmul'] < vf)]
    for mv_cut, name in ((50, '80→50亿'), (30, '50→30亿'), (0, '30亿→无门槛')):
        now = F[(F['mv亿'] >= mv_cut) & (F['vmul'] < vf)]
        add = now.merge(prev[['date', 'code']], on=['date', 'code'], how='left', indicator=True)
        add = add[add['_merge'] == 'left_only']
        cells = []
        for y in (2023, 2024, 2025, 2026):
            x = add[add['year'] == y]['ex5'].dropna()
            cells.append("%+5.2f(n=%-2d)" % (x.mean(), len(x)) if len(x) else "  --(n=0 )")
        print("%-12s %s" % (name, '  '.join(cells)))
        prev = now

print("\n" + "=" * 100)
print("三、月度信号量：现行 vs 放开（含量能过滤），看能否缓解空窗")
print("=" * 100)
schemes = [('>=80亿+量<2.5', F[(F['mv亿'] >= 80) & (F['vmul'] < 2.5)]),
           ('>=50亿+量<2.5', F[(F['mv亿'] >= 50) & (F['vmul'] < 2.5)]),
           ('>=30亿+量<2.5', F[(F['mv亿'] >= 30) & (F['vmul'] < 2.5)]),
           ('无门槛+量<2.5', F[F['vmul'] < 2.5]),
           ('>=80亿(不限量)', F[F['mv亿'] >= 80]),
           ('>=50亿(不限量)', F[F['mv亿'] >= 50])]
months = sorted(F['ym'].unique())
tab = {}
for name, s in schemes:
    c = s.groupby('ym').size()
    tab[name] = [int(c.get(m, 0)) for m in months]
T = pd.DataFrame(tab, index=months)
print("每月信号数（最近 12 个月）：")
print(T.tail(12).to_string())
print("\n全期统计：")
for name in T.columns:
    v = T[name]
    print("  %-16s 合计%4d ｜ 月均%.1f ｜ 0 信号月 %d/%d ｜ 最长连续 0 信号 %d 个月"
          % (name, v.sum(), v.mean(), int((v == 0).sum()), len(v),
             max((len(list(g)) for k, g in __import__('itertools').groupby(v == 0) if k), default=0)))

print("\n" + "=" * 100)
print("四、50~80亿 为何最差：是否集中在特定月份/行业错觉")
print("=" * 100)
S = F[(F['mv亿'] >= 50) & (F['mv亿'] < 80)]
print("n=%d ｜ 超额5日 均%+.2f 中%+.2f 胜%.0f%% ｜ 模拟 均%+.2f 中%+.2f 胜%.0f%%"
      % (len(S), S['ex5'].mean(), S['ex5'].median(), 100 * (S['ex5'] > 0).mean(),
         S['plan'].mean(), S['plan'].median(), 100 * (S['plan'] > 0).mean()))
by_y = S.groupby('year').agg(n=('date', 'size'), ex5均=('ex5', 'mean'), ex5中=('ex5', 'median'),
                             plan均=('plan', 'mean'))
print(by_y.round(2).to_string())
print("\n  同组加量能过滤后：")
SY = S[S['vmul'] < 2.5]
print("  n=%d ｜ 超额5日 均%+.2f 中%+.2f 胜%.0f%% ｜ 模拟 均%+.2f 中%+.2f 胜%.0f%%"
      % (len(SY), SY['ex5'].mean(), SY['ex5'].median(), 100 * (SY['ex5'] > 0).mean(),
         SY['plan'].mean(), SY['plan'].median(), 100 * (SY['plan'] > 0).mean()))
print("\n  50~80亿 里量能分布：<2.5x %d 条 ｜ 2.5~4x %d 条 ｜ >4x %d 条"
      % ((S['vmul'] < 2.5).sum(), ((S['vmul'] >= 2.5) & (S['vmul'] < 4)).sum(),
         (S['vmul'] >= 4).sum()))
