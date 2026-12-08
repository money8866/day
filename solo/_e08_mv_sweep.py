# -*- coding: utf-8 -*-
"""放开市值门槛验证：市值分档 × T0 量能过滤

数据：_e08_validate.csv（2023-01~2026-12 全历史，760 条 ①+② 候选，673 条正式信号）
口径：超额5日 = 相对同期全市场个股等权基准；plan = E08 规则模拟收益
"""
import os

import numpy as np
import pandas as pd

P = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_e08_validate.csv')
R = pd.read_csv(P, dtype={'date': str})
R['mv亿'] = R['mv'] / 1e4

# 去重叠：同一股票 20 个自然序号内的重复信号只留首条（用 date 排名近似）
def dedup(s, gap=20):
    s = s.sort_values('date').reset_index(drop=True)
    keep, last = [], {}
    for i, (d, c) in enumerate(zip(s['date'], s['code'])):
        if c in last and i - last[c] < gap:
            continue
        last[c] = i
        keep.append(i)
    return s.loc[keep]


def st(x, tag, n_min=30):
    x = pd.Series(x).dropna()
    if len(x) == 0:
        return "%-34s n=0" % tag
    t = x.mean() / (x.std(ddof=1) / np.sqrt(len(x))) if len(x) > 2 else np.nan
    mark = '  样本不足' if len(x) < n_min else ''
    return ("%-34s n=%-4d 均%+7.2f 中%+7.2f 胜%3.0f%% t=%5.2f%s"
            % (tag, len(x), x.mean(), x.median(), 100 * (x > 0).mean(), t, mark))


F = R[R['formal']].copy()
print("正式信号 %d 条（现行 80 亿门槛前的全部候选）" % len(F))
print("市值中位 %.0f 亿 ｜ 25%% %.0f 亿 ｜ 75%% %.0f 亿"
      % (F['mv亿'].median(), F['mv亿'].quantile(.25), F['mv亿'].quantile(.75)))

print("\n" + "=" * 110)
print("一、正式信号按市值分档（不看门槛，纯特征）")
print("=" * 110)
cuts = [0, 20, 30, 50, 80, 150, 300, 800, 1e9]
labs = ['<20亿', '20~30亿', '30~50亿', '50~80亿', '80~150亿', '150~300亿', '300~800亿', '>800亿']
F['档'] = pd.cut(F['mv亿'], cuts, labels=labs)
for L in labs:
    s = F[F['档'] == L]
    if len(s) == 0:
        continue
    print(st(s['ex5'], L + ' 超额5日'))
    print(st(s['plan'], L + ' 规则模拟', n_min=1))

print("\n" + "=" * 110)
print("二、市值门槛逐一放开（现行 80 亿 → 50 / 30 / 20 / 0）")
print("=" * 110)
for mv_cut, name in ((80, '>=80亿（现行）'), (50, '>=50亿'), (30, '>=30亿'),
                     (20, '>=20亿'), (0, '不设门槛')):
    s = F[F['mv亿'] >= mv_cut]
    u = dedup(s)
    print("\n-- %s --" % name)
    print(st(s['ex5'], '  超额5日'))
    print(st(s['ex10'], '  超额10日'))
    print(st(s['plan'], '  规则模拟', n_min=1))
    print(st(u['ex5'], '  去重超额5日'))
    print(st(u['plan'], '  去重规则模拟', n_min=1))

print("\n" + "=" * 110)
print("三、市值门槛 × T0 量能<2.5x（双重过滤）")
print("=" * 110)
for mv_cut, name in ((80, '>=80亿'), (50, '>=50亿'), (30, '>=30亿'), (20, '>=20亿'), (0, '不设门槛')):
    s = F[(F['mv亿'] >= mv_cut) & (F['vmul'] < 2.5)]
    u = dedup(s)
    print("\n-- %s + 量<2.5x（n=%d）--" % (name, len(s)))
    print(st(s['ex5'], '  超额5日'))
    print(st(s['plan'], '  规则模拟', n_min=1))
    print(st(u['plan'], '  去重规则模拟', n_min=1))

print("\n" + "=" * 110)
print("四、逐年稳定性：小市值放开是否靠某一年撑着")
print("=" * 110)
print("%-20s %s" % ('组合', '  '.join('%d' % y for y in (2023, 2024, 2025, 2026))))
for mv_cut, name in ((80, '>=80亿'), (50, '>=50亿'), (30, '>=30亿'), (0, '不设门槛')):
    for vf, vn in ((9e9, ''), (2.5, ' +量<2.5')):
        s = F[(F['mv亿'] >= mv_cut) & (F['vmul'] < vf)]
        cells = []
        for y in (2023, 2024, 2025, 2026):
            x = s[s['year'] == y]['ex5'].dropna()
            cells.append("%+5.2f(n=%-3d)" % (x.mean(), len(x)) if len(x) else "  --(n=0 )")
        print("%-20s %s" % (name + vn, '  '.join(cells)))

print("\n" + "=" * 110)
print("五、被 80 亿门槛剔除的那批（<80亿）到底是什么")
print("=" * 110)
S = F[F['mv亿'] < 80]
print(st(S['ex5'], '  全部 <80亿 超额5日'))
print(st(S['plan'], '  全部 <80亿 规则模拟', n_min=1))
print(st(S[S['vmul'] < 2.5]['ex5'], '  <80亿 且 量<2.5x 超额5日'))
print(st(S[S['vmul'] < 2.5]['plan'], '  <80亿 且 量<2.5x 规则模拟', n_min=1))
print("\n  <80亿 内部再分档：")
for L in ['<20亿', '20~30亿', '30~50亿', '50~80亿']:
    s = S[S['档'] == L]
    if len(s):
        print(st(s['ex5'], '    ' + L))
        print(st(s[s['vmul'] < 2.5]['ex5'], '      ' + L + ' +量<2.5'))

print("\n  被剔除样本里市值最小/最大各 3 只（看是否都是垃圾票）：")
show = S.sort_values('mv亿')[['date', 'code', 'name', 'mv亿', 'vmul', 'gap', 'ex5', 'plan']]
print(show.head(3).round(2).to_string(index=False))
print(show.tail(3).round(2).to_string(index=False))

print("\n" + "=" * 110)
print("六、市值与 T0 量能是否共线（小市值是否天然放量更凶）")
print("=" * 110)
print(F.groupby('档', observed=False).agg(n=('date', 'size'), 量能中位=('vmul', 'median'),
                                          上影中位=('up', 'median'),
                                          ex5均=('ex5', 'mean')).round(2).to_string())
print("\n  mv 与 vmul 相关 %.3f ｜ mv 与 ex5 相关 %.3f ｜ vmul 与 ex5 相关 %.3f"
      % (F['mv'].corr(F['vmul']), F['mv'].corr(F['ex5']), F['vmul'].corr(F['ex5'])))
