# -*- coding: utf-8 -*-
"""检查各表最新日期与最近交易日缺口（临时脚本）"""
import os
import sqlite3

DB = os.path.join(os.environ.get("MSTOCK_CACHE", r"D:\mystock\cache_daily"), "stock_data.db")
con = sqlite3.connect(DB, timeout=120)
for t in ("daily_cache", "adj_factor_cache", "daily_basic_cache", "index_daily_cache"):
    r = con.execute('SELECT MAX(trade_date), COUNT(*) FROM "%s" WHERE trade_date>=?' % t,
                    ("20260101",)).fetchone()
    print("%-20s 最新 %s  2026年行数 %s" % (t, r[0], r[1]))

print("\ndaily_cache 最近10个交易日及股票数:")
for row in con.execute(
        "SELECT trade_date, COUNT(*) FROM daily_cache GROUP BY trade_date "
        "ORDER BY trade_date DESC LIMIT 10").fetchall():
    print("  %s  %d" % row)

print("\nindex 000852.SH 最近8个交易日:")
for row in con.execute(
        "SELECT trade_date, close FROM index_daily_cache WHERE ts_code='000852.SH' "
        "ORDER BY trade_date DESC LIMIT 8").fetchall():
    print("  %s  %s" % row)

print("\ncache_meta:")
for row in con.execute("SELECT * FROM cache_meta").fetchall():
    print("  ", row)
con.close()
