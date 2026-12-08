# -*- coding: utf-8 -*-
"""T0 特征补充：同月内去均值（排除行情时点混杂）+ 正式信号子样本显著性"""
import os

import numpy as np
import pandas as pd

p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_e08_t0feat.csv')
R = pd.read_csv(p)
R['m'] = R['date'].astype(str).str[:6]
for c in ('ex5', 'ex10'):
    R[c + '_dm'] = R[c] - R.groupby('m')[c].transform('mean')      # 同月内去均值


def st(x, tag):
    x = pd.Series(x).dropna()
    if len(x) < 3:
        print("  %-22s n=%d（样本不足）" % (tag, len(x)))
        return
    t = x.mean() / (x.std(ddof=1) / np.sqrt(len(x)))
    print("  %-22s n=%-4d 均%+6.2f 中%+6.2f 胜%3.0f%% t=%5.2f"
          % (tag, len(x), x.mean(), x.median(), 100 * (x > 0).mean(), t))


print("== 全部候选：同月内去均值的 ex5（剔除月份行情差异）==")
st(R.loc[R['up'] < 30, 'ex5_dm'], '上影<30%')
st(R.loc[(R['up'] >= 30) & (R['up'] < 50), 'ex5_dm'], '上影30~50%')
st(R.loc[(R['up'] >= 50) & (R['up'] < 70), 'ex5_dm'], '上影50~70%')
st(R.loc[R['up'] >= 70, 'ex5_dm'], '上影>70%')
print()
st(R.loc[R['vmul'] < 2.5, 'ex5_dm'], '量1.5~2.5x')
st(R.loc[(R['vmul'] >= 2.5) & (R['vmul'] < 4), 'ex5_dm'], '量2.5~4x')
st(R.loc[R['vmul'] >= 4, 'ex5_dm'], '量>4x')
print()
st(R.loc[(R['up'] >= 50) & (R['vmul'] >= 2.5), 'ex5_dm'], '上影>=50且量>=2.5')
st(R.loc[(R['up'] < 50) & (R['vmul'] < 2.5), 'ex5_dm'], '上影<50且量<2.5')
print()
st(R.loc[R['formal'], 'ex5'], '正式信号（原始）')
st(R.loc[R['formal'] & (R['vmul'] < 2.5), 'ex5'], '  正式 & 量<2.5x')
st(R.loc[R['formal'] & (R['vmul'] >= 2.5), 'ex5'], '  正式 & 量>=2.5x')
st(R.loc[R['formal'] & (R['vmul'] < 2.5), 'ex5_dm'], '  正式 & 量<2.5x（去月均）')
st(R.loc[R['formal'] & (R['vmul'] >= 2.5), 'ex5_dm'], '  正式 & 量>=2.5x（去月均）')
st(R.loc[R['formal'] & (R['up'] < 50), 'ex5'], '  正式 & 上影<50%')
st(R.loc[R['formal'] & (R['up'] >= 50), 'ex5'], '  正式 & 上影>=50%')
print("\n相关：ex5 与 上影 %.3f ｜ 与 量能 %.3f ｜ 与 实体 %.3f ｜ 与 收盘位置 %.3f"
      % (R['ex5'].corr(R['up']), R['ex5'].corr(R['vmul']), R['ex5'].corr(R['body']),
         R['ex5'].corr(R['cls'])))
print("正式信号内：ex5 与 量能 %.3f ｜ 与 上影 %.3f"
      % (R.loc[R['formal'], 'ex5'].corr(R.loc[R['formal'], 'vmul']),
         R.loc[R['formal'], 'ex5'].corr(R.loc[R['formal'], 'up'])))
print("\n正式信号 量能分档：")
F = R[R['formal']]
F['vb'] = pd.cut(F['vmul'], [1.5, 2.0, 2.5, 3.5, 6, 100], labels=['1.5~2', '2~2.5', '2.5~3.5', '3.5~6', '>6'])
for b, s in F.groupby('vb', observed=False):
    if len(s):
        st(s['ex5'], str(b))
