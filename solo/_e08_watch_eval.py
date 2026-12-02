# -*- coding: utf-8 -*-
"""E08 观察池收益评估（临时脚本）

目的：量化被 E08 尾部条件刷掉的「差一步」候选，如果按同样规则买入，收益到底如何，
      以此判断 ④不新高 / ⑤缩量 是否过严、观察池是否值得输出。

分层（每个买点日 i1，T0 = i1-2，全部条件用当前口径 = 含 R7）：
  正式   : ①+T0 → R7 → ③不补缺 → ④不新高 → ⑤缩量 → ⑥无大阴 → ⑦未再突破 → ⑧止损距离 全过
  A_创新高: ③过、④失败（回踩期间仍创新高，观察池主体）。按超出幅度再分 A1/A2/A3
  B_没缩量: ④过、⑤失败。按量比再分 B1/B2
  C_尾部  : ⑤过、⑥⑦⑧任一失败（大阴 / 已再突破 / 止损贴成本）
  D_补缺  : ③失败（回踩期收盘回补缺口）
  E_R7剔除: ①过、R7 失败（前日非中阳 / 缩量长阳 / 缺口>4%）

指标：
  · r5 / r10：建仓日收盘（i1 收盘）起 5 / 10 个交易日的收益（前复权，同一日历窗口）
  · ex5 / ex10：相对同期全市场个股等权买入持有收益的超额
  · plan：按 E08 规则模拟（硬止损=缺口上沿 High_T-1 盘中破即出；止盈①=建仓价+缺口浪高；
          第 5 个交易日收盘未达止盈①即了结），同日先判止损（保守）
  · 每层报 n / 去重叠 n / 均值 / 中位 / 胜率；n<30 标注「样本不足」

用法：python _e08_watch_eval.py
"""
import os
import sqlite3
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e08_scanner as E

LOOKBACK = 265           # 载入窗口（需覆盖 120 根 + 60 日预热 + 未来 10 日）
NDATES = 250             # 买点日个数（取倒数第 11 天往前 NDATES 天）
FWD = 10                 # 未来收益确认窗口（交易日）
MIN_MV = 800000.0        # 万元，=80 亿

conn = sqlite3.connect(E.DB_PATH, timeout=30.0)
latest = str(conn.execute('SELECT MAX(trade_date) FROM daily_cache').fetchone()[0])
dates = E._trade_dates(conn, latest, LOOKBACK)
print("载入 %s ~ %s（%d 交易日）" % (dates[0], dates[-1], len(dates)))
df = E._load_window(conn, dates[0], dates[-1])
basic = E._load_basic()
conn.close()
print("日线 %d 行 / %d 只" % (len(df), df['ts_code'].nunique()))

dpos = {d: i for i, d in enumerate(dates)}
targets = dates[-(NDATES + FWD + 1):-(FWD + 1)]
print("买点日 %s ~ %s（%d 个，右侧留 %d 日做未来收益）"
      % (targets[0], targets[-1], len(targets), FWD))

# ── 全市场等权基准：后复权价格矩阵 close*adj_factor ──
df['v'] = pd.to_numeric(df['close'], errors='coerce') * pd.to_numeric(df['adj_factor'], errors='coerce')
V = df.pivot(index='trade_date', columns='ts_code', values='v').reindex(dates)
VA = V.to_numpy(dtype=np.float32)
def _bm(k):
    with np.errstate(invalid='ignore'):
        r = VA[k:] / VA[:-k] - 1.0
    return np.nanmean(r, axis=1) * 100.0
BM = {k: dict(zip(dates[:len(dates) - k], _bm(k))) for k in (5, FWD)}
print("基准已构建：全市场 %d 只等权" % VA.shape[1])

# ── 交易日总市值（用于 80 亿池过滤）──
conn2 = sqlite3.connect(E.DB_PATH, timeout=60.0)
q = ("SELECT ts_code, trade_date, total_mv FROM daily_basic_cache WHERE trade_date IN (%s)"
     % ",".join("?" * len(targets)))
mvdf = pd.read_sql_query(q, conn2, params=tuple(targets))
conn2.close()
MV = {(r.ts_code, str(r.trade_date)): r.total_mv for r in mvdf.itertuples()}


def _basic_stage1(a, i0):
    """旧口径阶段一（缺口>=1%、T0 放量阳线、距60日低点<50%），不含 R7"""
    if i0 - 1 - E.T0_VOL_MA < 0 or i0 < E.LOW_WINDOW:
        return None
    hp = a.qh[i0 - 1]
    if not np.isfinite(hp) or hp <= 0:
        return None
    gap = (a.ql[i0] - hp) / hp
    if gap < E.GAP_MIN:
        return None
    if E.T0_MUST_BULLISH and a.c[i0] <= a.o[i0]:
        return None
    if not np.isfinite(a.pct[i0]) or a.pct[i0] < E.T0_MIN_PCT:
        return None
    base_v = np.nanmean(a.vol[i0 - E.T0_VOL_MA:i0])
    if not (base_v > 0) or not np.isfinite(a.vol[i0]) or a.vol[i0] < E.T0_VOL_MULT * base_v:
        return None
    low60 = np.nanmin(a.ql[i0 - E.LOW_WINDOW + 1:i0 + 1])
    if low60 <= 0 or (a.qc[i0] / low60 - 1.0) >= E.RISE_FROM_LOW_MAX:
        return None
    return gap, hp


def _r7_ok(a, i0, gap):
    p = i0 - 1
    if not np.isfinite(a.pct[p]) or a.pct[p] < E.PREV_PCT_MIN:
        return False
    if a.pct[p] >= E.PREV_LONG_PCT:
        pv5 = np.nanmean(a.vol[p - 4:p + 1])
        if not (pv5 > 0) or not np.isfinite(a.vol[p]) or a.vol[p] < E.PREV_LONG_VOL_MIN * pv5:
            return False
    return gap <= E.GAP_MAX


def _classify(a, i0, i1, hp):
    """返回 (层名, 细节dict)。按当前口径逐级判定"""
    seg = slice(i0 + 1, i1 + 1)
    closes, highs, vols, pcts = a.qc[seg], a.qh[seg], a.vol[seg], a.pct[seg]
    if len(closes) != E.ENTRY_PULLBACK_DAYS or not np.isfinite(closes).all():
        return None, {}
    if float(np.nanmin(closes)) < hp:
        return 'D_补缺', {}
    seg_high = float(np.nanmax(highs))
    over = seg_high / a.qh[i0] - 1.0
    if seg_high > a.qh[i0] * (1.0 + E.PULLBACK_MAX_NEWHIGH):
        tag = 'A1_创新高<=8%' if over <= 0.08 else ('A2_创新高8~18%' if over <= 0.18 else 'A3_创新高>18%')
        return tag, {'over': over}
    v0 = float(a.vol[i0])
    v_avg = float(np.nanmean(vols))
    if not (v0 > 0) or v_avg > E.ENTRY_VOL_AVG_MAX * v0:
        ratio = v_avg / v0 if v0 > 0 else np.nan
        tag = 'B1_量比<=1.2' if (np.isfinite(ratio) and ratio <= 1.2) else 'B2_量比>1.2'
        return tag, {'vratio': ratio}
    if float(np.nanmin(pcts)) < E.PULLBACK_MAX_PCT_DOWN:
        return 'C1_大阴线', {}
    if (np.isfinite(a.pct[i1]) and a.pct[i1] >= E.REBRK_MIN_PCT
            and a.qc[i1] > np.nanmax(a.qh[i0:i1])
            and a.vol[i1] >= E.REBRK_VOL_MULT * v_avg):
        return 'C2_已再突破', {}
    if a.qc[i1] < hp * (1.0 + E.ENTRY_STOP_DIST_MIN):
        return 'C3_止损贴成本', {}
    return '正式', {}


def _sim(a, i1, i0):
    """按 E08 规则模拟：硬止损=High_T-1、止盈①=建仓+缺口浪高、第5日时间止损"""
    entry = float(a.c[i1])
    stop = float(a.h[i0 - 1])
    wave = float(a.h[i0] - a.l[i0 - 1])
    if not (entry > 0 and np.isfinite(entry) and np.isfinite(stop) and wave > 0):
        return None, None
    t1 = entry + wave
    for k in range(1, E.TIME_STOP_DAYS + 1):
        j = i1 + k
        if j >= len(a):
            return None, None
        lo, hi = a.l[j], a.h[j]
        if not (np.isfinite(lo) and np.isfinite(hi)):
            continue
        if lo <= stop:
            return stop / entry - 1.0, '止损'
        if hi >= t1:
            return t1 / entry - 1.0, '止盈①'
    j = i1 + E.TIME_STOP_DAYS
    if j >= len(a) or not np.isfinite(a.c[j]):
        return None, None
    return a.c[j] / entry - 1.0, '时间止损'


rows = []
for code, g in df.groupby('ts_code', sort=False):
    if E._is_bse(code) or len(g) < E.WIN_MIN_BARS:
        continue
    g = g.reset_index(drop=True)
    name = ''
    if code in basic.index:
        name = str(basic.loc[code].get('name') or '')
    if 'ST' in name.upper() or '退' in name:
        continue
    a = E.Bars(code, g)
    pos = {d: i for i, d in enumerate(a.dates)}
    for d in targets:
        i1 = pos.get(d)
        if i1 is None or i1 < E.ENTRY_PULLBACK_DAYS:
            continue
        i0 = i1 - E.ENTRY_PULLBACK_DAYS
        r = _basic_stage1(a, i0)
        if r is None:
            continue
        gap, hp = r
        if not _r7_ok(a, i0, gap):
            layer, extra = 'E_R7剔除', {}
        else:
            layer, extra = _classify(a, i0, i1, hp)
            if layer is None:
                continue
        # 未来收益（同一日历窗口，前复权）
        gidx = dpos.get(d)
        if gidx is None or gidx + FWD >= len(dates):
            continue
        rets = {}
        for k in (5, FWD):
            fd = dates[gidx + k]
            j = pos.get(fd)
            if j is None or not np.isfinite(a.qc[j]) or not np.isfinite(a.qc[i1]):
                rets[k] = np.nan
            else:
                rets[k] = (a.qc[j] / a.qc[i1] - 1.0) * 100.0
        plan, reason = _sim(a, i1, i0)
        entry_raw = float(a.c[i1])
        stop_raw = float(a.h[i0 - 1])
        if np.isfinite(stop_raw) and np.isfinite(entry_raw) and stop_raw >= entry_raw:
            plan, reason = None, '止损位>建仓价'      # 已回补缺口，止损规则不适用，模拟无意义
        mv = MV.get((code, d))
        rows.append(dict(date=d, code=code, name=name, layer=layer, gap=gap,
                         entry_to_stop=(entry_raw / stop_raw - 1.0) * 100.0
                         if (np.isfinite(stop_raw) and stop_raw > 0) else np.nan,
                         mv=float(mv) if mv is not None else np.nan,
                         r5=rets[5], r10=rets[FWD],
                         ex5=rets[5] - BM[5].get(d, np.nan),
                         ex10=rets[FWD] - BM[FWD].get(d, np.nan),
                         plan=(plan * 100.0) if plan is not None else np.nan,
                         reason=reason or '', **extra))

R = pd.DataFrame(rows)
R['pool'] = (R['mv'] > MIN_MV)
R.to_csv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '_e08_watch_events.csv'),
         index=False, encoding='utf-8-sig')
print("\n候选事件 %d 条（全样本）；其中 80 亿+非ST 池内 %d 条" % (len(R), int(R['pool'].sum())))

ORDER = ['正式', 'A1_创新高<=8%', 'A2_创新高8~18%', 'A3_创新高>18%',
         'B1_量比<=1.2', 'B2_量比>1.2', 'C1_大阴线', 'C2_已再突破', 'C3_止损贴成本',
         'D_补缺', 'E_R7剔除']


def _agg(x):
    x = x.dropna()
    if len(x) == 0:
        return dict(n=0, mean=np.nan, med=np.nan, win=np.nan)
    return dict(n=len(x), mean=x.mean(), med=x.median(), win=100.0 * (x > 0).mean())


def _dedup20(s, gap=20):
    """去重叠：同一只股票 20 个交易日内只保留首条（信号高度重叠会虚增样本）"""
    s = s.sort_values('date').reset_index(drop=True)
    keep, last = [], {}
    for i, (d, c) in enumerate(zip(s['date'], s['code'])):
        gi = dpos.get(d, 0)
        if c in last and gi - last[c] < gap:
            continue
        last[c] = gi
        keep.append(i)
    return s.loc[keep]


def _table(sub, title):
    out = []
    for L in ORDER:
        s = sub[sub['layer'] == L]
        if len(s) == 0:
            continue
        r5, r10 = _agg(s['r5']), _agg(s['r10'])
        e5, e10 = _agg(s['ex5']), _agg(s['ex10'])
        pl = _agg(s['plan'])
        uni = _dedup20(s)
        pu = _agg(uni['plan'])
        eu = _agg(uni['ex5'])
        ru = _agg(uni['r5'])
        out.append(dict(层=L, n=len(s), 去重n=len(uni),
                        r5均=r5['mean'], r5中=r5['med'], r5胜=r5['win'],
                        ex5均=e5['mean'], ex5中=e5['med'], ex5胜=e5['win'],
                        r10均=r10['mean'], ex10均=e10['mean'], ex10胜=e10['win'],
                        plan均=pl['mean'], plan中=pl['med'], plan胜=pl['win'],
                        去重r5均=ru['mean'], 去重ex5均=eu['mean'], 去重plan均=pu['mean'],
                        止损率=100.0 * (s['reason'] == '止损').mean(),
                        达标率=100.0 * (s['reason'] == '止盈①').mean(),
                        无效模拟=100.0 * (s['reason'] == '止损位>建仓价').mean()))
    t = pd.DataFrame(out)
    if t.empty:
        print("\n== %s == 无样本" % title)
        return t
    t['样本'] = np.where(t['n'] < 30, '不足', '')
    print("\n== %s（80亿池内）==" % title if '池内' in title else "\n== %s ==" % title)
    fmt = t.copy()
    for c in ['r5均', 'r5中', 'r5胜', 'ex5均', 'ex5中', 'ex5胜', 'r10均', 'ex10均', 'ex10胜',
              'plan均', 'plan中', 'plan胜', '去重r5均', '去重ex5均', '去重plan均',
              '止损率', '达标率', '无效模拟']:
        fmt[c] = fmt[c].map(lambda v: ('%.2f' % v) if pd.notna(v) else '-')
    print(fmt.to_string(index=False))
    return t


print("\n" + "=" * 118)
print("A. 全样本（不过市值/池过滤，仅剔北交所/ST/上市不足一年）")
print("=" * 118)
TA = _table(R, "全样本")
print("\n" + "=" * 118)
print("B. 80 亿+非ST 池内（与正式信号同口径，可直接对比）")
print("=" * 118)
TB = _table(R[R['pool']], "池内")

# ── A 类按缺口幅度再切一刀，看「创新高」里有没有可救的 ──
print("\n== C. A_创新高 按 缺口幅度 / 超出幅度 交叉（池内）==")
A = R[(R['pool']) & (R['layer'].str.startswith('A'))].copy()
if len(A):
    A['gap分段'] = pd.cut(A['gap'] * 100, [0, 1.5, 2.5, 4.0], labels=['1~1.5%', '1.5~2.5%', '2.5~4%'])
    A['超出分段'] = pd.cut(A['over'] * 100, [-100, 5, 10, 100], labels=['<=5%', '5~10%', '>10%'])
    gb = A.groupby(['gap分段', '超出分段'], observed=False)['ex5']
    pv = pd.concat([gb.count().unstack(), gb.mean().unstack().round(2)],
                   axis=1, keys=['n', 'ex5均'])
    print(pv.to_string())
else:
    print("（无）")

# ── 明细：池内各层事件列出前 15 条，便于人工核对 ──
print("\n== D. A 类事件的月度分布（池内，检验是否被单一主线行情主导）==")
A['m'] = A['date'].str[:6]
if len(A):
    mm = A.groupby(['m', 'layer'])['ex5'].agg(['count', 'mean']).round(2)
    print(mm.to_string())
    print("\n正式信号同口径按月：")
    F = R[(R['pool']) & (R['layer'] == '正式')].copy()
    F['m'] = F['date'].str[:6]
    print(F.groupby('m')['ex5'].agg(['count', 'mean']).round(2).to_string())
else:
    print("（无）")

print("\n== E. 池内 A 类事件明细（按日期）==")
sel = A.sort_values('date') if len(A) else A
cols = ['date', 'code', 'name', 'layer', 'gap', 'over', 'r5', 'ex5', 'r10', 'plan', 'reason']
show = sel[cols].copy()
for c in ('gap', 'over'):
    show[c] = (show[c] * 100).round(2)
for c in ('r5', 'ex5', 'r10', 'plan'):
    show[c] = show[c].round(2)
print(show.to_string(index=False) if len(show) else "（无）")

out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_e08_watch_eval_out.txt')
with open(out_path, 'w', encoding='utf-8') as f:
    f.write("观察池收益评估 %s\n" % latest)
    for t in (TA, TB):
        f.write(t.round(3).to_string(index=False) + "\n\n")
print("\n结果已写 %s" % out_path)
