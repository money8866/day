# -*- coding: utf-8 -*-
"""2026-12-17 A股盘后复盘数据采集：宽基/涨跌分布/31申万一级行业行情+5日资金流/周期基准"""
import subprocess, json, re, sys, time

DATE = "2026-12-17"
DATE_C = "20261217"
OUT = "D:/mystock/_data_1217"
import os
os.makedirs(OUT, exist_ok=True)

def run(args, retries=3):
    for i in range(retries):
        try:
            r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=60)
            s = r.stdout or ""
            if s.strip():
                return s
        except Exception as e:
            pass
        time.sleep(1)
    return ""

def parse_md_table(s):
    lines = [l for l in s.splitlines() if l.strip().startswith("|")]
    if len(lines) < 2:
        return []
    hdr = [c.strip() for c in lines[0].strip().strip("|").split("|")]
    rows = []
    for l in lines[2:]:
        cells = [c.strip() for c in l.strip().strip("|").split("|")]
        if len(cells) == len(hdr):
            rows.append(dict(zip(hdr, cells)))
    return rows

# ---------- 1. 宽基指数：当日 + 周期基准日 ----------
BROAD = {
    "sh000001": "上证指数", "sz399001": "深证成指", "sz399006": "创业板指",
    "sh000688": "科创50", "sh000300": "沪深300", "sh000016": "上证50",
    "sz399905": "中证500", "bj899050": "北证50",
}
codes = ",".join(BROAD.keys())
# 基准日: 上月末交易日 11-30, 上季末 09-30, 上年末 2025-12-31
BASE_DATES = {"now": None, "mtd": "2026-11-30", "qtd": "2026-09-30", "ytd": "2025-12-31"}
broad = {}
for tag, d in BASE_DATES.items():
    args = ["westock", "quote", codes]
    if d:
        args += ["--date", d]
    s = run(args)
    rows = parse_md_table(s)
    broad[tag] = {r["code"]: r for r in rows if r.get("code") in BROAD}
    print(f"[broad {tag}] {len(broad[tag])}/8")

# ---------- 2. 涨跌分布 ----------
s = run(["westock", "changedist"])
with open(f"{OUT}/changedist.txt", "w", encoding="utf-8") as f:
    f.write(s)
print("[changedist] saved")

# ---------- 3. 31 申万一级行业 ----------
SW1 = {
    "pt01801010": "农林牧渔", "pt01801030": "基础化工", "pt01801040": "钢铁",
    "pt01801050": "有色金属", "pt01801080": "电子", "pt01801110": "家用电器",
    "pt01801120": "食品饮料", "pt01801130": "纺织服饰", "pt01801140": "轻工制造",
    "pt01801150": "医药生物", "pt01801160": "公用事业", "pt01801170": "交通运输",
    "pt01801180": "房地产", "pt01801200": "商贸零售", "pt01801210": "社会服务",
    "pt01801230": "综合", "pt01801710": "建筑材料", "pt01801720": "建筑装饰",
    "pt01801730": "电力设备", "pt01801740": "国防军工", "pt01801750": "计算机",
    "pt01801760": "传媒", "pt01801770": "通信", "pt01801780": "银行",
    "pt01801790": "非银金融", "pt01801880": "汽车", "pt01801890": "机械设备",
    "pt01801950": "煤炭", "pt01801960": "石油石化", "pt01801970": "环保",
    "pt01801980": "美容护理",
}
# 行情批量
sw1_q = {}
for i in range(0, len(SW1), 16):
    chunk = list(SW1.keys())[i:i+16]
    s = run(["westock", "quote", ",".join(chunk)])
    for r in parse_md_table(s):
        if r.get("code") in SW1:
            sw1_q[r["code"]] = r
print(f"[sw1 quote] {len(sw1_q)}/31")

# 5日资金流：单代码区间
sw1_flow = {}
for code, name in SW1.items():
    s = run(["westock", "fund", "flow", code, "--start", "2026-12-11", "--end", DATE], retries=3)
    rows = parse_md_table(s)
    if rows:
        sw1_flow[code] = rows
    else:
        print(f"[flow gap] {name} {code}")
print(f"[sw1 flow] {len(sw1_flow)}/31")

# ---------- 4. 行业榜（涨跌幅 + 主力净流入）----------
rank_chg = run(["westock", "sector", "ranking", "--kind", "industry", "--type", "changePct"])
rank_flow = run(["westock", "sector", "ranking", "--kind", "industry", "--type", "mainNetInflow"])
with open(f"{OUT}/rank_chg.txt", "w", encoding="utf-8") as f: f.write(rank_chg)
with open(f"{OUT}/rank_flow.txt", "w", encoding="utf-8") as f: f.write(rank_flow)
print("[rank] saved")

# ---------- 5. 大盘资金总览 ----------
ov = {}
for typ in ["main_net_inflow", "up_down", "turnover"]:
    s = run(["westock", "market-overview", "--type", typ])
    ov[typ] = s
with open(f"{OUT}/overview.txt", "w", encoding="utf-8") as f:
    f.write(json.dumps(ov, ensure_ascii=False, indent=2))
print("[overview] saved")

# ---------- 汇总落盘 ----------
data = {"date": DATE, "broad": broad, "sw1_q": sw1_q, "sw1_flow": sw1_flow,
        "sw1_names": SW1, "broad_names": BROAD}
with open(f"{OUT}/data.json", "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)
print("[DONE] data.json saved")
