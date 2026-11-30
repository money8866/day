# -*- coding: utf-8 -*-
"""
DDF 深跌·放量·低估选股 V1.0  (Deep Drop + Flow)

三支柱选股：
  A 跌幅深（弹性）      —— 距 250 日最高价的回撤幅度
  B 近期放量（资金介入）—— 5 日 / 60 日均量比 + 近 10 日放量阳线数
  C 基本面质量 / 低估   —— ROE、净利增速、PE_TTM、PB、市值（排除垃圾股）

数据源（本地缓存，无联网、无未来函数）：
  daily_cache          日线（close/high/low/vol/amount/pct_chg，为不复权原始价）
  adj_factor_cache     复权因子 → 本地还原前复权序列（close×adj/末因子）
  daily_basic_cache    当日 pe_ttm / pb / total_mv / 换手 / 量比
  fina_indicator_cache 财务指标（按 ann_date <= 决策日 做 as-of 对齐）
  stock_basic.csv      名称 / 行业 / 上市日

用法：
  python deep_drop_flow_scan.py                 # 最新收盘日
  python deep_drop_flow_scan.py --date 20261127
  python deep_drop_flow_scan.py --top 40 --min-score 60
"""
import argparse
import os
import sqlite3
import sys
from datetime import datetime

import numpy as np
import pandas as pd

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = r"D:\mystock\cache_daily\stock_data.db"
BASIC_CSV = r"D:\mystock\cache_daily\stock_basic.csv"
REPORT_DIR = os.path.join(BASE_DIR, "report_daily")

# ═════════════════════════════════════════════
# 参数区（全部门槛集中于此）
# ═════════════════════════════════════════════
CFG = {
    # -- 数据窗口 --
    "lookback_days": 300,        # 读取的交易日数
    "dd_window": 250,            # 深跌回撤统计窗口
    "min_bars": 200,             # 最少K线（次新股剔除）

    # -- A 跌幅深（弹性）--
    "min_drawdown": 0.25,        # 距 250 日最高回撤下限（>=25%）
    "dd_score_full": 0.65,       # 回撤达到 65% 时拿满 A 分

    # -- B 近期放量（资金介入）--
    "min_vr5_60": 1.15,          # 5 日均量 / 60 日均量 下限
    "vr_score_full": 2.20,       # 量比达到 2.2 时拿满 B 主分
    "flow_win": 10,              # 放量阳线统计窗口
    "flow_pct": 1.0,             # 阳线定义：当日涨幅 > 1%
    "flow_vr": 1.20,             # 放量定义：当日量 > 1.2 × 60 日均量

    # -- 止跌确认（避免接飞刀）--
    "stop_fall_days": 5,         # 近 5 日跌幅不得低于 -10%
    "stop_fall_pct": -0.10,
    "need_up_bar_3d": True,      # 近 3 日至少 1 根阳线

    # -- C 基本面 / 低估（排除垃圾股）--
    "min_mv_yi": 80.0,           # 总市值下限（亿元）
    "max_pe": 60.0,              # PE_TTM 上限
    "min_pe": 0.0,               # 必须盈利（PE>0）
    "max_pb": 6.0,               # PB 上限
    "min_roe": 0.0,              # ROE 下限（必须为正）
    "min_np_yoy": -30.0,         # 净利同比下限（%）
    "max_debt_ratio": 85.0,      # 资产负债率上限（%）

    # -- 流动性 --
    "min_amt60_yi": 1.0,         # 60 日均成交额（亿元）
    "min_amt_today_yi": 0.8,     # 当日成交额（亿元）

    # -- 输出 --
    "top_n": 30,
    "min_score": 55.0,           # 入榜最低总分
}

GRADE = [(85, "S"), (75, "A"), (65, "B"), (55, "C")]


# ═════════════════════════════════════════════
# 数据加载
# ═════════════════════════════════════════════
def get_conn():
    return sqlite3.connect(DB_PATH, timeout=30.0)


def latest_trade_date(conn) -> str:
    row = conn.execute("SELECT MAX(trade_date) FROM daily_cache").fetchone()
    return str(row[0]) if row and row[0] else ""


def load_dates(conn, end_date: str, n: int) -> list:
    rows = conn.execute(
        "SELECT DISTINCT trade_date FROM index_daily_cache "
        "WHERE ts_code='000001.SH' AND trade_date<=? ORDER BY trade_date DESC LIMIT ?",
        (end_date, n),
    ).fetchall()
    return sorted(str(r[0]) for r in rows)


def load_bars(conn, start_date: str, end_date: str) -> pd.DataFrame:
    """日线（顺序全表扫描，避免按索引随机读）"""
    df = pd.read_sql_query(
        "SELECT ts_code,trade_date,high,low,close,pct_chg,vol,amount "
        "FROM daily_cache WHERE trade_date>=? AND trade_date<=?",
        conn, params=(start_date, end_date),
    )
    df["trade_date"] = df["trade_date"].astype(str)
    for c in ("high", "low", "close", "pct_chg", "vol", "amount"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def load_adj(conn, start_date: str, end_date: str) -> pd.DataFrame:
    df = pd.read_sql_query(
        "SELECT ts_code,trade_date,adj_factor FROM adj_factor_cache "
        "WHERE trade_date>=? AND trade_date<=?",
        conn, params=(start_date, end_date),
    )
    df["trade_date"] = df["trade_date"].astype(str)
    df["adj_factor"] = pd.to_numeric(df["adj_factor"], errors="coerce")
    return df


def load_basic(conn, trade_date: str) -> pd.DataFrame:
    df = pd.read_sql_query(
        "SELECT ts_code,turnover_rate,volume_ratio,total_mv,pe_ttm,pb "
        "FROM daily_basic_cache WHERE trade_date=?",
        conn, params=(trade_date,),
    )
    return df


def load_fina(conn, trade_date: str) -> pd.DataFrame:
    """as-of 取每只股票 ann_date <= 决策日 的最新一期财务指标（防未来函数）"""
    df = pd.read_sql_query(
        "SELECT ts_code,ann_date,end_date,netprofit_yoy,roe,debt_to_assets "
        "FROM fina_indicator_cache WHERE ann_date<=?",
        conn, params=(trade_date,),
    )
    if df.empty:
        return df
    df = df.sort_values(["ts_code", "ann_date", "end_date"])
    return df.drop_duplicates("ts_code", keep="last").reset_index(drop=True)


def load_info() -> pd.DataFrame:
    if not os.path.exists(BASIC_CSV):
        return pd.DataFrame(columns=["ts_code", "name", "industry", "list_date"])
    return pd.read_csv(BASIC_CSV, dtype={"ts_code": str, "list_date": str})


# ═════════════════════════════════════════════
# 逐股指标
# ═════════════════════════════════════════════
def _one(g: pd.DataFrame, cfg: dict) -> dict:
    n = len(g)
    if n < cfg["min_bars"]:
        return None
    close = g["close"].to_numpy(dtype=float)
    high = g["high"].to_numpy(dtype=float)
    vol = g["vol"].to_numpy(dtype=float)
    amt = g["amount"].to_numpy(dtype=float)
    pct = g["pct_chg"].to_numpy(dtype=float)
    if not np.isfinite(close[-1]) or close[-1] <= 0:
        return None

    w = min(cfg["dd_window"], n)
    hi = float(np.nanmax(high[-w:]))
    dd = close[-1] / hi - 1.0 if hi > 0 else 0.0

    v60 = float(np.nanmean(vol[-60:]))
    vr5_60 = float(np.nanmean(vol[-5:]) / v60) if v60 > 0 else np.nan

    fw = min(cfg["flow_win"], n)
    up_vol_days = int(np.sum((pct[-fw:] > cfg["flow_pct"]) & (vol[-fw:] > cfg["flow_vr"] * v60)))
    up_bars_3 = int(np.sum(pct[-3:] > 0)) if n >= 3 else 0

    ret5 = close[-1] / close[-6] - 1.0 if n >= 6 else np.nan
    amt60 = float(np.nanmean(amt[-60:])) / 1e5      # 千元 → 亿元
    amt_today = amt[-1] / 1e5

    return {
        "ts_code": g["ts_code"].iloc[0],
        "close": close[-1],
        "drawdown": dd,
        "vr5_60": vr5_60,
        "up_vol_days": up_vol_days,
        "up_bars_3": up_bars_3,
        "ret5": ret5,
        "amt60_yi": amt60,
        "amt_today_yi": amt_today,
    }


def build_metrics(bars: pd.DataFrame, adj: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    bars = bars.merge(adj, on=["ts_code", "trade_date"], how="left")
    bars = bars.sort_values(["ts_code", "trade_date"], kind="mergesort")
    # 复权因子缺失按组内前后向填充，避免单日缺失造成假跳空
    bars["adj_factor"] = (bars.groupby("ts_code")["adj_factor"]
                          .ffill().bfill().fillna(1.0))
    last_adj = bars.groupby("ts_code")["adj_factor"].transform("last")
    ratio = bars["adj_factor"] / last_adj
    bars["close"] = bars["close"] * ratio
    bars["high"] = bars["high"] * ratio

    rows = []
    for _, g in bars.groupby("ts_code", sort=False):
        r = _one(g, cfg)
        if r:
            rows.append(r)
    return pd.DataFrame(rows)


# ═════════════════════════════════════════════
# 评分
# ═════════════════════════════════════════════
def _scale(v, lo, hi, s_lo, s_hi):
    if not np.isfinite(v):
        return 0.0
    if hi <= lo:
        return s_lo
    t = (v - lo) / (hi - lo)
    t = min(max(t, 0.0), 1.0)
    return s_lo + t * (s_hi - s_lo)


def score_row(r, cfg: dict) -> dict:
    # A 跌幅深（0~30）
    a = _scale(abs(r["drawdown"]), cfg["min_drawdown"], cfg["dd_score_full"], 8.0, 30.0)

    # B 放量（0~30）：主分 0~22 + 放量阳线 0~8
    b_main = _scale(r["vr5_60"], 1.10, cfg["vr_score_full"], 6.0, 22.0)
    b_flow = min(int(r["up_vol_days"]) * 2.0, 8.0)
    b = b_main + b_flow

    # C 质量（0~20）
    roe = r.get("roe")
    np_yoy = r.get("netprofit_yoy")
    if not np.isfinite(roe):
        c_q = 0.0
    elif roe >= 15:
        c_q = 12.0
    elif roe >= 8:
        c_q = 9.0
    elif roe > 0:
        c_q = 5.0
    else:
        c_q = 0.0
    if not np.isfinite(np_yoy):
        c_q += 0.0
    elif np_yoy >= 30:
        c_q += 8.0
    elif np_yoy >= 0:
        c_q += 6.0
    elif np_yoy >= -20:
        c_q += 3.0

    # C 估值（0~20）
    pe, pb = r.get("pe_ttm"), r.get("pb")
    if not np.isfinite(pe) or pe <= 0:
        c_pe = 0.0
    elif pe <= 15:
        c_pe = 12.0
    elif pe <= 25:
        c_pe = 9.0
    elif pe <= 40:
        c_pe = 6.0
    elif pe <= cfg["max_pe"]:
        c_pe = 3.0
    else:
        c_pe = 0.0
    if not np.isfinite(pb) or pb <= 0:
        c_pb = 0.0
    elif pb <= 1.5:
        c_pb = 8.0
    elif pb <= 3.0:
        c_pb = 6.0
    elif pb <= 5.0:
        c_pb = 3.0
    else:
        c_pb = 0.0

    total = a + b + c_q + c_pe + c_pb
    grade = next((g for th, g in GRADE if total >= th), "-")
    return {
        "score_dd": round(a, 1),
        "score_flow": round(b, 1),
        "score_quality": round(c_q, 1),
        "score_value": round(c_pe + c_pb, 1),
        "score": round(total, 1),
        "grade": grade,
    }


# ═════════════════════════════════════════════
# 主流程
# ═════════════════════════════════════════════
def scan(end_date: str, cfg: dict = CFG) -> tuple:
    conn = get_conn()
    try:
        dates = load_dates(conn, end_date, cfg["lookback_days"])
        if not dates:
            raise RuntimeError("无交易日数据")
        end_date = dates[-1]
        start_date = dates[0]
        bars = load_bars(conn, start_date, end_date)
        adj = load_adj(conn, start_date, end_date)
        basic = load_basic(conn, end_date)
        fina = load_fina(conn, end_date)
    finally:
        conn.close()

    m = build_metrics(bars, adj, cfg)
    m = m.merge(basic, on="ts_code", how="left")
    m = m.merge(fina[["ts_code", "roe", "netprofit_yoy", "debt_to_assets", "end_date"]],
                on="ts_code", how="left")
    m = m.merge(load_info(), on="ts_code", how="left")

    if m.empty:
        return end_date, m, m

    m["total_mv_yi"] = pd.to_numeric(m["total_mv"], errors="coerce") / 10000.0
    for c in ("pe_ttm", "pb", "roe", "netprofit_yoy", "debt_to_assets", "volume_ratio", "turnover_rate"):
        m[c] = pd.to_numeric(m.get(c), errors="coerce")

    m = m[m["ts_code"].str.match(r"^(60|68|00|30)")]
    m = m[~m["ts_code"].str.endswith(".BJ")]
    m = m[~m["name"].astype(str).str.contains("ST|退|N |C ", na=False)]

    # ── 硬门槛 ──
    cond = (
        (m["drawdown"] <= -cfg["min_drawdown"])
        & (m["vr5_60"] >= cfg["min_vr5_60"])
        & (m["ret5"] >= cfg["stop_fall_pct"])
        & (m["amt60_yi"] >= cfg["min_amt60_yi"])
        & (m["amt_today_yi"] >= cfg["min_amt_today_yi"])
        & (m["total_mv_yi"] >= cfg["min_mv_yi"])
        & (m["pe_ttm"] > cfg["min_pe"]) & (m["pe_ttm"] <= cfg["max_pe"])
        & (m["pb"] > 0) & (m["pb"] <= cfg["max_pb"])
        & (m["roe"] > cfg["min_roe"])
        & (m["netprofit_yoy"] > cfg["min_np_yoy"])
        & (m["debt_to_assets"] <= cfg["max_debt_ratio"])
    )
    if cfg["need_up_bar_3d"]:
        cond &= (m["up_bars_3"] >= 1)
    cand = m[cond].copy()

    if not cand.empty:
        scored = pd.DataFrame([score_row(r, cfg) for _, r in cand.iterrows()], index=cand.index)
        cand = pd.concat([cand, scored], axis=1)
        cand = cand.sort_values(["score", "vr5_60"], ascending=False).reset_index(drop=True)
    return end_date, m, cand


def _pct(v, digits=1):
    return f"{v * 100:.{digits}f}%" if pd.notna(v) else "-"


def write_report(date, cand, out_dir=REPORT_DIR) -> str:
    os.makedirs(out_dir, exist_ok=True)
    top = cand.head(CFG["top_n"])
    lines = [
        f"# 深跌·放量·低估 选股 {date}",
        "",
        f"过滤后候选 {len(cand)} 只，入榜 Top{len(top)}（满分100，三支柱：深跌30 / 放量30 / 质量+低估40）",
        "",
        "| # | 代码 | 名称 | 行业 | 收盘 | 回撤250 | 5/60量比 | 放量阳线 | PE_TTM | PB | 市值(亿) | ROE | 净利同比 | 总分 | 评级 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for i, r in top.iterrows():
        lines.append(
            f"| {i + 1} | {r['ts_code']} | {r.get('name', '')} | {r.get('industry', '') or '-'} "
            f"| {r['close']:.2f} | {_pct(r['drawdown'])} | {r['vr5_60']:.2f} | {int(r['up_vol_days'])} "
            f"| {r['pe_ttm']:.1f} | {r['pb']:.2f} | {r['total_mv_yi']:.0f} "
            f"| {r['roe']:.1f} | {r['netprofit_yoy']:.1f}% | {r['score']:.1f} | {r['grade']} |"
        )
    lines += ["", "分解分：深跌 / 放量 / 质量 / 估值", ""]
    for i, r in top.head(15).iterrows():
        lines.append(
            f"{i + 1}. {r.get('name', '')} {r['ts_code']} — "
            f"{r['score_dd']:.0f} / {r['score_flow']:.0f} / {r['score_quality']:.0f} / {r['score_value']:.0f}"
            f"　回撤{_pct(r['drawdown'])}　量比{r['vr5_60']:.2f}　PE{r['pe_ttm']:.1f}　PB{r['pb']:.2f}"
        )
    lines += [
        "",
        "数据源：D:\\mystock\\cache_daily\\stock_data.db（daily_cache / daily_basic_cache / fina_indicator_cache）",
        f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}　·　非投资建议",
    ]
    path = os.path.join(out_dir, f"deep_drop_flow_{date}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    cols = ["ts_code", "name", "industry", "close", "drawdown", "vr5_60", "up_vol_days",
            "ret5", "pe_ttm", "pb", "total_mv_yi", "roe", "netprofit_yoy", "debt_to_assets",
            "amt60_yi", "score_dd", "score_flow", "score_quality", "score_value", "score", "grade"]
    cand[[c for c in cols if c in cand.columns]].to_csv(
        os.path.join(out_dir, f"deep_drop_flow_{date}.csv"), index=False, encoding="utf-8-sig")
    return path


def main():
    ap = argparse.ArgumentParser(description="深跌·放量·低估选股（本地缓存）")
    ap.add_argument("--date", default="", help="决策日 YYYYMMDD，默认最新")
    ap.add_argument("--top", type=int, default=CFG["top_n"])
    ap.add_argument("--min-score", type=float, default=CFG["min_score"])
    ap.add_argument("--no-report", action="store_true", help="只打印不落盘")
    args = ap.parse_args()

    CFG["top_n"] = args.top
    conn = get_conn()
    latest = latest_trade_date(conn)
    conn.close()
    end_date = args.date or latest

    date, pool, cand = scan(end_date)
    if cand.empty:
        print(f"[{date}] 无通过全部门槛的标的（全市场 {len(pool)} 只参与计算）")
        return

    cand = cand[cand["score"] >= args.min_score]
    print(f"[{date}] 全市场 {len(pool)} 只 → 通过三支柱门槛 {len(cand)} 只（总分≥{args.min_score}）")
    show = cand.head(args.top)
    for i, r in show.iterrows():
        print(f"{i + 1:>2}. {r['ts_code']} {r.get('name', ''):<6} 得分 {r['score']:>5.1f}({r['grade']}) "
              f"回撤{_pct(r['drawdown']):>7} 量比{r['vr5_60']:.2f} PE{r['pe_ttm']:.1f} PB{r['pb']:.2f} "
              f"市值{r['total_mv_yi']:.0f}亿 ROE{r['roe']:.1f} 净利{r['netprofit_yoy']:.0f}%")
    if not args.no_report:
        p = write_report(date, cand)
        print(f"\n报告：{p}")
        print(f"明细：{os.path.join(REPORT_DIR, f'deep_drop_flow_{date}.csv')}")


if __name__ == "__main__":
    sys.exit(main())
