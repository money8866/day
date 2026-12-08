# -*- coding: utf-8 -*-
"""改动复核：用 e08_scanner 真实函数，在指定日期重算全池信号（不写报告/不写库）"""
import sqlite3
import sys

import numpy as np

sys.path.insert(0, r'd:\mystock\solo')
import e08_scanner as E

for D in ('20261109', '20261111'):
    conn = sqlite3.connect(E.DB_PATH, timeout=30.0)
    dates = E._trade_dates(conn, D, E.LOOKBACK_BARS)
    df = E._load_window(conn, dates[0], dates[-1])
    mv_map = E._load_total_mv(conn, D)
    basic = E._load_basic()
    conn.close()
    hit = []
    for code, g in df.groupby('ts_code', sort=False):
        if E._is_bse(code) or len(g) < E.WIN_MIN_BARS:
            continue
        nm = str(basic.loc[code].get('name') or '') if code in basic.index else ''
        if 'ST' in nm.upper() or '退' in nm:
            continue
        mv = mv_map.get(code)
        if mv is None or not (float(mv) > E.MIN_TOTAL_MV):
            continue
        g = g.reset_index(drop=True)
        if str(g['trade_date'].iloc[-1]) != D:
            continue
        a = E.Bars(code, g)
        sig = E.scan_entry(a, len(g) - 1)
        if sig:
            hit.append((code, nm, sig['t0_vol_mult'], sig['gap'] * 100,
                        float(mv) / 1e4, float(a.c[-1])))
    print("\n%s ｜ 池内信号 %d 只（MIN_TOTAL_MV=%.0f 万=%.0f亿，T0量%.1f~%.1fx）"
          % (D, len(hit), E.MIN_TOTAL_MV, E.MIN_TOTAL_MV / 1e4,
             E.T0_VOL_MULT, E.T0_VOL_MAX_MULT))
    for h in sorted(hit, key=lambda x: -x[4]):
        print("   %s %-8s T0量%.2fx 缺口%+.2f%% 市值%.0f亿 建仓%.2f"
              % (h[0], h[1], h[2], h[3], h[4], h[5]))
