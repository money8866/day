# -*- coding: utf-8 -*-
"""新主线启动通道 fast_lane_ex20_min 回放验证。

背景
----
2026-12-02：ex60>=5 硬门槛把「ex20 极强但 ex60 尚未转正」的启动段主线
（电子 ex20=+26.7 / ex60=-2.37）整段否掉。直接调低 ex60 门槛在
_bt_ex60_threshold_eval.py 中已被证明全线下滑（验证段 >5% 27.6%→22~25%）。

本方案改为「单条件豁免」：仅当 ex20 极强时跳过 ex60 检查，
其余条件（ex20>=0、趋势、min_days_strong）不变。

纪律：沿用权威口径（未来 20 日相对等权行业 ETF 基准超额作事实标签，
前后半段分割），训练段+验证段均不劣于现状才启用。

用法：python _bt_fast_lane_eval.py
产物：_bt_out/fast_lane_eval_daily.csv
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

# None = 现状（关闭通道）
LANES = [None, 10.0, 15.0, 20.0, 25.0]
rows = []
for lane in LANES:
    cfg = copy.deepcopy(base_cfg)
    cfg["relative_strength"]["fast_lane_ex20_min"] = lane
    em._RESULT_CACHE.clear()
    em._STRONG_DAYS_CACHE.clear()
    for d in dates:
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
        rows.append({"fast_lane": "off" if lane is None else lane,
                     "d": str(d), "ind": ind, "fwd_ex": fwd_ex})
    print(f"  fast_lane={lane} 完成 {len(dates)} 天")

df = pd.DataFrame(rows)
df.to_csv(os.path.join(OUT, "fast_lane_eval_daily.csv"),
          index=False, encoding="utf-8-sig")

mid = len(dates) // 2
d1 = set(str(x) for x in dates[:mid])
d2 = set(str(x) for x in dates[mid:])
print(f"\n训练段 {dates[0]}~{dates[mid - 1]}　验证段 {dates[mid]}~{dates[-1]}")
print(f"{'通道':>8}{'覆盖':>7}{'训练>5%':>9}{'验证>5%':>9}{'验证>8%':>9}"
      f"{'验证均值':>10}{'验证中位':>10}{'切换率':>8}")
for lane in LANES:
    tag = "off" if lane is None else lane
    s = df[df.fast_lane == tag]
    v = s[s.fwd_ex.notna()]
    covered = 100 * float((s["ind"].notna()).mean())
    if not len(v):
        print(f"{str(tag):>8}{covered:>7.1f}  无样本")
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
    print(f"{str(tag):>8}{covered:>7.1f}{hit5t:>9.1f}{hit5v:>9.1f}{hit8v:>9.1f}"
          f"{b.fwd_ex.mean():>10.2f}{b.fwd_ex.median():>10.2f}{sw:>8.1f}")

print("\n=== 各方案 top1 行业分布（全样本，前 6）===")
for lane in LANES:
    tag = "off" if lane is None else lane
    s = df[(df.fast_lane == tag) & df["ind"].notna()]["ind"].value_counts()
    print(f"  {str(tag):>5}: " + ", ".join(f"{k} {v}天" for k, v in s.head(6).items()))
