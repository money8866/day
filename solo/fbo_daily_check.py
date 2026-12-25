# -*- coding: utf-8 -*-
"""「首阳·温量·隔夜 v1」每日实盘核对清单

一条命令查看当日实盘全链路（只读 fbo_db，不改任何数据）：
  1) 快照统计 fbo_signal：各 snapshot_type / 状态分布 / 正式推荐 / 失效 / 追价
  2) 最新漏斗 fbo_funnel：阶段数量 / 主要淘汰条件 / 市场环境与熔断
  3) 次日跟踪 fbo_track：当日 + 累计均值 / 命中率 / 来源分布（minute5 / daily_degraded）
  4) 待回填交易日 pending

用法：
  python fbo_daily_check.py                  # 默认最近一个有快照的交易日
  python fbo_daily_check.py --date 20261228
  python fbo_daily_check.py --backfill       # 先尝试回填待跟踪的次日行情
"""
import sys
import json
import sqlite3
import argparse
from datetime import datetime

if sys.platform == 'win32':
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

SNAP_ORDER = ('final_1456', 'first_1450', 'latest', 'update', 'pool', 'preview')
SNAP_LABEL = {
    'pool': '候选池(14:30-14:44)',
    'update': '盘中更新(14:45-14:49)',
    'first_1450': '首次正式信号(14:50)',
    'latest': '盘中实时更新(14:50-14:56)',
    'final_1456': '最终快照(14:56)',
    'preview': '历史/手动预览',
}
LINE = '═' * 104
SUB = '─' * 104


def _fv(x, nd=2):
    try:
        if x is None:
            return '—'
        return f"{float(x):.{nd}f}"
    except (TypeError, ValueError):
        return '—'


def _pct(x, nd=2):
    try:
        if x is None:
            return '—'
        return f"{float(x):+.{nd}f}%"
    except (TypeError, ValueError):
        return '—'


def _q(store, sql, params=()):
    try:
        conn = store._conn()
        conn.row_factory = sqlite3.Row
        rows = conn.execute(sql, params).fetchall()
        conn.close()
        return [dict(r) for r in rows]
    except Exception:
        return []


# ════════════════════════════════════════════════════════════
# 数据读取 / 统计
# ════════════════════════════════════════════════════════════
def snapshot_types_of(store, trade_date):
    return _q(store,
              'SELECT snapshot_type, COUNT(*) AS n, MIN(signal_time) AS t0, MAX(signal_time) AS t1 '
              'FROM fbo_signal WHERE trade_date=? GROUP BY snapshot_type', (trade_date,))


def primary_snapshot(store, trade_date):
    """当日最具权威性的快照类型：final > first > latest > update > pool > preview"""
    present = [r['snapshot_type'] for r in snapshot_types_of(store, trade_date)]
    for st in SNAP_ORDER:
        if st in present:
            return st
    return present[0] if present else None


def load_funnel(store, trade_date, snapshot_type):
    rows = _q(store, 'SELECT funnel_json, market_json FROM fbo_funnel WHERE trade_date=? AND snapshot_type=?',
              (trade_date, snapshot_type))
    if not rows:
        return None, None
    try:
        funnel = json.loads(rows[0].get('funnel_json') or '{}')
    except Exception:
        funnel = {}
    try:
        market = json.loads(rows[0].get('market_json') or '{}')
    except Exception:
        market = {}
    return funnel, market


def _mean(rows, key):
    vals = [float(r[key]) for r in rows if r.get(key) is not None]
    return sum(vals) / len(vals) if vals else None


def track_summary(rows):
    """fbo_track 行 → 统计（均值只对有值的样本求，缺失不按 0 计）"""
    rows = rows or []
    out = {
        'n': len(rows),
        'avg_open_ret': _mean(rows, 'next_open_ret'),
        'avg_0945_ret': _mean(rows, 'next_0945_ret'),
        'avg_1000_ret': _mean(rows, 'next_1000_ret'),
        'avg_1030_ret': _mean(rows, 'next_1030_ret'),
        'avg_close_ret': _mean(rows, 'next_close_ret'),
        'avg_am_max_gain': _mean(rows, 'next_am_max_gain'),
        'avg_am_max_dd': _mean(rows, 'next_am_max_dd'),
        'hit': {},
        'sources': {},
    }
    for hk in ('hit_1', 'hit_1_5', 'hit_2', 'hit_3'):
        vals = [int(r.get(hk) or 0) for r in rows if r.get('next_am_max_gain') is not None]
        out['hit'][hk] = (sum(vals) / len(vals) * 100.0) if vals else None
    for r in rows:
        s = r.get('source') or '—'
        out['sources'][s] = out['sources'].get(s, 0) + 1
    return out


# ════════════════════════════════════════════════════════════
# 渲染
# ════════════════════════════════════════════════════════════
def render_report(store, trade_date, out=print):
    out(LINE)
    out(f"「首阳·温量·隔夜 v1」每日实盘核对清单  |  交易日 {trade_date}  |  生成 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    out(LINE)

    # ── 1. 快照统计 ──
    out('【1】信号快照 fbo_signal')
    snaps = snapshot_types_of(store, trade_date)
    if not snaps:
        out('  （该交易日无任何快照）')
    else:
        out(f"  {'快照类型':<34}{'条数':>5}  {'时间范围':<21} 状态分布")
        for r in snaps:
            st = r['snapshot_type']
            sts = _q(store,
                     'SELECT signal_status, COUNT(*) AS n FROM fbo_signal '
                     'WHERE trade_date=? AND snapshot_type=? GROUP BY signal_status',
                     (trade_date, st))
            dist = ' / '.join(f"{x['signal_status'] or '—'}×{x['n']}" for x in sts)
            t0 = r.get('t0') or '—'
            t1 = r.get('t1') or '—'
            out(f"  {SNAP_LABEL.get(st, st) + '[' + st + ']':<34}{r['n']:>5}  {t0 + '~' + t1 if t0 != t1 else t0:<21} {dist}")
        pst = primary_snapshot(store, trade_date)
        rows = store.load_signals(trade_date, pst) if pst else []
        out(SUB)
        out(f"  权威快照: {SNAP_LABEL.get(pst, pst)}[{pst}]  共 {len(rows)} 条（按排名）")
        for r in rows[:15]:
            if r.get('first_price') is not None:
                sig_txt = f"首次信号:{r.get('first_signal_time') or r.get('signal_time') or '—'}@{_fv(r.get('first_price'))}"
            else:
                sig_txt = f"快照:{r.get('signal_time') or '—'}"
            inv = ''
            if r.get('invalid_reason'):
                inv = f"  失效({r.get('invalid_time') or '—'}): {r.get('invalid_reason')}"
            rl = r.get('risk_labels') or ''
            rl_txt = f"  风险:{rl}" if rl else ''
            out(f"  #{str(r.get('rank') if r.get('rank') is not None else '—'):<3} {r.get('ts_code', ''):<10} {r.get('name', ''):<8} "
                f"[{r.get('industry', '') or '—'}]  状态:{r.get('signal_status') or '—'}  得分:{_fv(r.get('final_score'), 1)}({r.get('grade') or '—'})  "
                f"形态:{r.get('pattern') or '—'}  现价:{_fv(r.get('signal_price'))}  {sig_txt}{rl_txt}{inv}")
            if r.get('reason'):
                reason = str(r.get('reason'))
                out(f"      理由: {reason if len(reason) <= 92 else reason[:92] + '…'}")
        if len(rows) > 15:
            out(f"  （仅展示前 15 条，其余 {len(rows) - 15} 条见库内 fbo_signal）")

    # ── 2. 漏斗 / 市场环境 ──
    out(SUB)
    out('【2】过滤漏斗与市场环境 fbo_funnel')
    if not snaps:
        out('  （该交易日无漏斗记录）')
    else:
        pst = primary_snapshot(store, trade_date)
        funnel, market = load_funnel(store, trade_date, pst)
        if funnel is None:
            out('  （该交易日无漏斗记录）')
        else:
            stages = funnel.get('stages') or []
            if stages:
                out('  阶段: ' + ' → '.join(f"{s.get('label', s.get('key'))}={s.get('count')}" for s in stages))
            conds = sorted((funnel.get('cond_rejects') or []), key=lambda c: -int(c.get('count') or 0))
            top_conds = [c for c in conds if int(c.get('count') or 0) > 0][:10]
            if top_conds:
                out('  主要淘汰条件(Top10): ' + '；'.join(
                    f"{c.get('id')} {c.get('desc')} 淘汰{c.get('count')}({_fv(c.get('ratio'), 1)}%)" for c in top_conds))
            sd = funnel.get('score_dist') or {}
            if sd:
                out('  分数段分布: ' + '  '.join(f"{k}:{v}" for k, v in sd.items()))
            if market:
                ms = market.get('market_score')
                base = f"  市场环境: {_fv(ms, 1)}分  {market.get('status') or '—'}"
                if market.get('min_stock_score') is not None:
                    base += f"  个股最低入选:{_fv(market.get('min_stock_score'), 0)}"
                if market.get('normalized'):
                    base += f"（可用项 {_fv(market.get('raw_score'), 0)}/{_fv(market.get('full_score'), 0)} 归一化; 缺失 {','.join(market.get('missing') or []) or '无'}）"
                out(base)
                cb = '触发熔断: ' + '；'.join(market.get('breaker_reasons') or []) if market.get('circuit_breaker') else '熔断: 未触发'
                out(f"  {cb}")
                mi = market.get('items') or {}
                parts = []
                for k in ('M1', 'M2', 'M3', 'M4', 'M5'):
                    it = mi.get(k) or {}
                    if it.get('available'):
                        parts.append(f"{k}={_fv(it.get('value'))}({it.get('score'):g}/{it.get('max'):g})")
                    else:
                        parts.append(f"{k}=缺失")
                if parts:
                    out('  市场细项: ' + '  '.join(parts))

    # ── 3. 次日跟踪 ──
    out(SUB)
    out('【3】次日跟踪 fbo_track（仅实盘正式信号回填；日线/分钟均来自现有本地缓存与行情通道）')
    all_track = store.load_track(None)
    day_track = [r for r in all_track if str(r.get('trade_date')) == str(trade_date)]
    if all_track:
        cum = track_summary(all_track)
        out(f"  累计: {cum['n']} 条 | 次日开盘 {_pct(cum['avg_open_ret'])} | 09:45 {_pct(cum['avg_0945_ret'])} | "
            f"10:00 {_pct(cum['avg_1000_ret'])} | 10:30 {_pct(cum['avg_1030_ret'])} | 收盘 {_pct(cum['avg_close_ret'])}")
        out(f"        上午最大涨幅均值 {_pct(cum['avg_am_max_gain'])} | 上午最大回撤均值 {_pct(cum['avg_am_max_dd'])} | "
            f"命中≥1% {_fv(cum['hit']['hit_1'], 1)}% / ≥1.5% {_fv(cum['hit']['hit_1_5'], 1)}% / "
            f"≥2% {_fv(cum['hit']['hit_2'], 1)}% / ≥3% {_fv(cum['hit']['hit_3'], 1)}% | 来源 {cum['sources']}")
        if day_track:
            d = track_summary(day_track)
            out(f"  当日({trade_date}): {d['n']} 条 | 次日开盘 {_pct(d['avg_open_ret'])} | 09:45 {_pct(d['avg_0945_ret'])} | "
                f"10:00 {_pct(d['avg_1000_ret'])} | 10:30 {_pct(d['avg_1030_ret'])} | 收盘 {_pct(d['avg_close_ret'])}")
            out(f"        上午最大涨幅均值 {_pct(d['avg_am_max_gain'])} | 最大回撤均值 {_pct(d['avg_am_max_dd'])} | "
                f"命中≥1% {_fv(d['hit']['hit_1'], 1)}% / ≥2% {_fv(d['hit']['hit_2'], 1)}% | 来源 {d['sources']}")
        else:
            out(f"  当日({trade_date}): 尚未回填（需次一交易日日线/分钟数据就绪后由回填任务补齐）")
        out(SUB)
        out(f"  {'信号日':<9} {'代码':<10} {'入场价':>7} {'次日':<9} {'开盘':>8} {'09:45':>8} {'10:00':>8} {'10:30':>8} "
            f"{'上午最高':>8} {'上午最低':>8} {'收盘':>8} 来源")
        for r in sorted(all_track, key=lambda x: (str(x.get('trade_date') or ''), str(x.get('ts_code') or '')), reverse=True)[:20]:
            out(f"  {str(r.get('trade_date') or ''):<9} {str(r.get('ts_code') or ''):<10} {_fv(r.get('entry_price')):>7} "
                f"{str(r.get('next_trade_date') or '—'):<9} {_pct(r.get('next_open_ret')):>8} {_pct(r.get('next_0945_ret')):>8} "
                f"{_pct(r.get('next_1000_ret')):>8} {_pct(r.get('next_1030_ret')):>8} {_pct(r.get('next_am_max_gain')):>8} "
                f"{_pct(r.get('next_am_max_dd')):>8} {_pct(r.get('next_close_ret')):>8} {r.get('source') or '—'}")
        if len(all_track) > 20:
            out(f"  （仅展示最近 20 条，共 {len(all_track)} 条）")
    else:
        out('  （暂无任何回填记录：正式信号出现后的次一交易日盘后由回填任务写入）')

    # ── 4. 待回填 ──
    out(SUB)
    out('【4】待回填的正式信号交易日 pending')
    pending = store.pending_trade_dates()
    if pending:
        out('  ' + '、'.join(pending) + '（次日日线同步到本地 daily_cache 后会自动回填，或手动 python first_bullish_overnight.py --backfill ALL）')
    else:
        out('  无')
    out(LINE)


def run_backfill(out=print):
    """回填 pending 交易日的次日跟踪（与主程序盘后/启动自动回填同逻辑）"""
    from first_bullish_overnight_store import FBOSnapshotStore
    import first_bullish_overnight as fbo
    store = FBOSnapshotStore()
    pending = store.pending_trade_dates()
    if not pending:
        out('[回填] 无待回填的正式信号快照日期')
        return 0
    mp = fbo.MinuteProvider(fbo.DEFAULT)
    total = 0
    for d in pending[:10]:
        n = store.backfill_tracking(d, minute_provider=mp)
        out(f'[回填] {d}: {n} 条')
        total += n
    return total


def main(argv=None):
    ap = argparse.ArgumentParser(description='「首阳·温量·隔夜 v1」每日实盘核对清单')
    ap.add_argument('--date', default=None, help='交易日 YYYYMMDD（默认：最近一个有快照的交易日）')
    ap.add_argument('--backfill', action='store_true', help='先尝试回填待跟踪的次日行情（fbo_track）')
    args = ap.parse_args(argv)

    from first_bullish_overnight_store import FBOSnapshotStore
    store = FBOSnapshotStore()

    if args.backfill:
        run_backfill()

    trade_date = args.date
    if not trade_date:
        dates = _q(store, 'SELECT DISTINCT trade_date FROM fbo_signal ORDER BY trade_date')
        trade_date = dates[-1]['trade_date'] if dates else datetime.now().strftime('%Y%m%d')
    render_report(store, trade_date)


if __name__ == '__main__':
    main()
