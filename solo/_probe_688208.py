# -*- coding: utf-8 -*-
"""单票个案核对：688208 道通科技 2026-10-26 跳空缺口（疑似诱多）"""
import os
import sqlite3
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e08_scanner as E

CODE = '688208.SH'
conn = sqlite3.connect(E.DB_PATH, timeout=30.0)

df = pd.read_sql_query(
    "SELECT trade_date, open, high, low, close, pre_close, pct_chg, vol, amount FROM daily_cache "
    "WHERE ts_code=? AND trade_date>='20260801' AND trade_date<='20261201' "
    "ORDER BY trade_date", conn, params=(CODE,))
adj = pd.read_sql_query(
    "SELECT trade_date, adj_factor FROM adj_factor_cache WHERE ts_code=? "
    "AND trade_date>='20260801' ORDER BY trade_date", conn, params=(CODE,))
bas = pd.read_sql_query(
    "SELECT trade_date, turnover_rate_f, volume_ratio, circ_mv, total_mv, pe_ttm, pb "
    "FROM daily_basic_cache WHERE ts_code=? AND trade_date>='20260801' ORDER BY trade_date",
    conn, params=(CODE,))
conn.close()

d = df.merge(adj, on='trade_date', how='left').merge(bas, on='trade_date', how='left')
d = d.reset_index(drop=True)
d['上影%'] = (d['high'] - d[['open', 'close']].max(axis=1)) / (d['high'] - d['low']) * 100
d['实体%'] = (d['close'] - d['open']) / d['open'] * 100
d['收盘位置%'] = (d['close'] - d['low']) / (d['high'] - d['low']) * 100
d['量/前5均'] = d['vol'] / d['vol'].shift(1).rolling(5).mean()
d['缺口%'] = (d['low'] - d['high'].shift(1)) / d['high'].shift(1) * 100
d['距60日低%'] = (d['close'] / d['close'].rolling(60).min() - 1) * 100

cols = ['trade_date', 'open', 'high', 'low', 'close', 'pct_chg', 'vol', '上影%', '实体%',
        '收盘位置%', '量/前5均', '缺口%', 'turnover_rate_f', 'volume_ratio', 'circ_mv', 'total_mv', '距60日低%']
pd.set_option('display.width', 250)
pd.set_option('display.max_columns', 50)
show = d[(d['trade_date'] >= '20261013') & (d['trade_date'] <= '20261120')][cols].copy()
for c in show.columns:
    if c != 'trade_date':
        show[c] = show[c].astype(float).round(2)
print("\n==== 日线明细（原始价）====")
print(show.to_string(index=False))

# 以 20261026 为 T0 定位
idx = d.index[d['trade_date'] == '20261026']
if len(idx) == 0:
    print("\n[!] 20261026 无数据（非交易日或停牌）")
    sys.exit()
i = int(idx[0])
T = d.iloc[i]
print("\n==== T0 = 20261026 关键量价 ====")
print("开盘 %.2f 最高 %.2f 最低 %.2f 收盘 %.2f 涨幅 %+.2f%%"
      % (T['open'], T['high'], T['low'], T['close'], T['pct_chg']))
print("缺口：Low %.2f vs 前日 High %.2f → %+.2f%%"
      % (T['low'], d.iloc[i - 1]['high'], (T['low'] / d.iloc[i - 1]['high'] - 1) * 100))
print("实体 %+.2f%% ｜ 上影占振幅 %.1f%% ｜ 收盘处于当日 %.1f%% 位置 ｜ 量 %.2f 倍前5日均量"
      % (T['实体%'], T['上影%'], T['收盘位置%'], T['量/前5均']))
print("换手率(自由流通) %.2f%% ｜ 量比 %.2f ｜ 流通市值 %.0f 亿 ｜ 总市值 %.0f 亿"
      % (T['turnover_rate_f'], T['volume_ratio'], T['circ_mv'] / 1e4, T['total_mv'] / 1e4))
print("T0 距 60 日低点 %+.1f%%" % T['距60日低%'])
p = d.iloc[i - 1]
print("T-1 = %s 涨幅 %+.2f%% 量 %.2f 倍其前5日均量 实体 %+.2f%% 上影 %.1f%%"
      % (p['trade_date'], p['pct_chg'], p['量/前5均'], p['实体%'], p['上影%']))

print("\n==== T0 之后逐日 ====")
gap_top = float(d.iloc[i - 1]['high'])
for k in range(1, 16):
    if i + k >= len(d):
        break
    r = d.iloc[i + k]
    flag = []
    if r['low'] <= gap_top:
        flag.append('盘中补缺')
    if r['close'] <= gap_top:
        flag.append('收盘补缺')
    if r['high'] >= T['high']:
        flag.append('创新高')
    print("T+%-2d %s 收%.2f (%+5.2f%%) 量%.2fx 上影%4.1f%% 收盘位置%5.1f%% %s"
          % (k, r['trade_date'], r['close'], r['pct_chg'], r['量/前5均'],
             r['上影%'], r['收盘位置%'], ' '.join(flag)))

e = float(d.iloc[i + 2]['close']) if i + 2 < len(d) else np.nan
print("\n若按 E08 在 T+2 收盘买入：建仓 %.2f，缺口上沿(止损) %.2f，距成本 %+.2f%%"
      % (e, gap_top, (e / gap_top - 1) * 100))
if np.isfinite(e):
    for k in (5, 10, 20):
        if i + 2 + k < len(d):
            print("  持有 %d 日：%+6.2f%%（收 %.2f）"
                  % (k, (d.iloc[i + 2 + k]['close'] / e - 1) * 100, d.iloc[i + 2 + k]['close']))
    lo = d.iloc[i + 3:i + 22]['low'].min() if i + 3 < len(d) else np.nan
    print("  之后 20 日内最低 %.2f（相对建仓价 %+.2f%%）" % (lo, (lo / e - 1) * 100))
