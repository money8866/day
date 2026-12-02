# -*- coding: utf-8 -*-
"""mainline 相对强度门槛 min_excess_60d 回放对比。

背景
----
2026-12-02 盘中主线判定错误：电子/通信/计算机 ex20 大幅领先且当日领涨，
但 ex60 未达 5.0 硬门槛被全部否决，主线落到当日仅 +0.74% 的「美容护理」
（后查明该 ETF 实为港股医药，属行业归属错配，已在 etf_mainline.py 修正）。

脚本目的：用项目既有的权威口径（未来 20 日相对等权行业 ETF 基准超额作事实标签、
前后半段分割验证）检验 ex60 门槛从 5.0 放宽后的得失，避免凭当日盘面拍脑袋改参数。

用法：python _bt_ex60_threshold_eval.py
产物：_bt_out/ex60_threshold_eval_daily.csv
"""
import os
import sys
import copy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import pandas as pd
import etf_mainline as em

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "_bt_out")
os.makedirs(OUT, exist_ok=True)

base_cfg = em.load_config()
panel = em.load_etf_panel()
series = em.compute_industry_series(panel, base_cfg)
idx_all = sorted(panel["trade_date"].unique())
pos_of = {d: i for i, d in enumerate(idx_all)}

nav_mat = {ind: s.set_index("trade_date")["nav"].reindex(idx_all).values
           for ind, s in series.items()}
usable = [v for v in nav_mat.values() if not np.isnan(v).any()]
bench = np.mean(usable, axis=0)
print(f"行业 {len(series)} 个 / 基准取 {len(usable)} 个无缺失行业 / 交易日 {len(idx_all)} 天")

last = len(idx_all) - 21
dates = [d for d in idx_all[60:last] if str(d) >= "20260101"]
print(f"评估区间 {dates[0]} ~ {dates[-1]}（{len(dates)} 个交易日）")

THRESHOLDS = [5.0, 3.0, 1.0, 0.0, -3.0, -6.0]
rows = []
for th in THRESHOLDS:
    cfg = copy.deepcopy(base_cfg)
    cfg["relative_strength"]["min_excess_60d"] = th
    # detect_mainlines 的结果缓存 key 不含 ex60 门槛，必须手动清空
    em._RESULT_CACHE.clear()
    em._STRONG_DAYS_CACHE.clear()
    for k, d in enumerate(dates):
        res = em.detect_mainlines(d, cfg, panel)
        inds = res.get("industries") or []
        ind = inds[0] if inds else None
        i = pos_of[d]
        fwd_ex = None
        if ind and i + 20 < len(bench):
            nv = nav_mat[ind]
            if not np.isnan(nv[i]) and not np.isnan(nv[i + 20]):
                fwd_ex = ((nv[i + 20] / nv[i] - 1) * 100
                          - (bench[i + 20] / bench[i] - 1) * 100)
        rows.append({"ex60_min": th, "d": str(d), "ind": ind, "fwd_ex": fwd_ex})
    print(f"  ex60>={th:+.1f} 完成 {len(dates)} 天")

df = pd.DataFrame(rows)
df.to_csv(os.path.join(OUT, "ex60_threshold_eval_daily.csv"),
          index=False, encoding="utf-8-sig")

mid = len(dates) // 2
d1 = set(str(x) for x in dates[:mid])
d2 = set(str(x) for x in dates[mid:])
print(f"\n训练段 {dates[0]}~{dates[mid - 1]}　验证段 {dates[mid]}~{dates[-1]}")
print(f"{'ex60门槛':>9}{'覆盖':>7}{'训练>5%':>9}{'验证>5%':>9}{'验证>8%':>9}"
      f"{'验证均值':>10}{'验证中位':>10}{'切换率':>8}")
for th in THRESHOLDS:
    s = df[df.ex60_min == th]
    v = s[s.fwd_ex.notna()]
    covered = 100 * float((s["ind"].notna()).mean())
    if not len(v):
        print(f"{th:>9.1f}{covered:>7.1f}  无样本")
        continue
    a = v[v.d.isin(d1)]
    b = v[v.d.isin(d2)]
    inds = s["ind"].tolist()
    pairs = [(inds[k], inds[k + 1]) for k in range(len(inds) - 1)
             if inds[k] and inds[k + 1]]
    sw = 100 * sum(1 for x, y in pairs if x != y) / max(1, len(pairs))
    hit5t = 100 * float((a.fwd_ex > 5).mean()) if len(a) else 0.0
    hit5v = 100 * float((b.fwd_ex > 5).mean()) if len(b) else 0.0
    hit8v = 100 * float((b.fwd_ex > 8).mean()) if len(b) else 0.0
    print(f"{th:>9.1f}{covered:>7.1f}{hit5t:>9.1f}{hit5v:>9.1f}{hit8v:>9.1f}"
          f"{b.fwd_ex.mean():>10.2f}{b.fwd_ex.median():>10.2f}{sw:>8.1f}")

print("\n=== 各门槛 top1 行业分布（全样本，前 6）===")
for th in THRESHOLDS:
    s = df[(df.ex60_min == th) & df["ind"].notna()]["ind"].value_counts()
    print(f"  ex60>={th:+.1f}: " + ", ".join(f"{k} {v}天" for k, v in s.head(6).items()))
