#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""资讯 + 技术面「共振观察池」（纸上验证，不下单）

流程：
  1. SSH 读取服务器 news.db 当日财联社栏目稿（news_item）与已有 AI 信号（ai_signals）
  2. 对尚无 AI 识别的栏目稿，调用服务器 /api/cls_company 补齐（AI 结果自动落 ai_signals）
  3. 每只被识别出的股票，用本地 stock_cache 日线算硬门槛 + 技术确认
  4. 输出三档：共振（资讯+技术确认）/ 仅资讯观察 / 放弃（原因）
     报告写到 resonance_out/RESONANCE_YYYYMMDD.md + .json（留存用于后续纸上验证）

用法：
  python news_resonance_pool.py                     # 跑最近交易日
  python news_resonance_pool.py --date 20261218
  python news_resonance_pool.py --no-ai             # 不自动调 AI，只用已有 ai_signals
  python news_resonance_pool.py --stats             # 统计历史记录的前向收益（纸上验证）

规则说明：
  - 硬门槛：非北交所 / 非ST / 总市值≥80亿 / 当日涨停或一字板→跳过 / 当日涨幅>7%不追
  - 共振（2026-12-27 收紧）：站上MA20 且 MA20走平/向上，形态为「放量突破」或「二波启动」，
    且 技术分≥90、量比≥1.2、资讯分≥20、综合分(资讯×0.4+技术×0.6)≥60；
    另加大盘风控：创业板指收盘<MA20 且 MA20向下时暂停共振
  - 纯记录不下单；T+1 开盘后的实际表现由 --stats 统计
  - 默认把「共振」档写入 Web 选股跟踪池（stock_pick.strategy_id='resonance'），
    写入后调用 pick_web/sync_db.py 同步服务器副本，选股页即可看到
"""
from __future__ import annotations

import argparse
import base64
import glob
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta

import pandas as pd

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(BASE_DIR, "resonance_out")

SSH_KEY = r"C:\Users\kongx\.ssh\id_rsa"
SSH_HOST = "root@115.159.221.46"
REMOTE_DB = "/var/www/StockPick/news/data/news.db"
NEWS_API = "http://127.0.0.1:8002/api/cls_company"

# 与 news_web/app.py 的 CLS_COLUMN_PREFIXES 保持一致（财联社栏目稿白名单）
CLS_COLUMN_PREFIXES = (
    "金牌纪要库", "公告全知道", "风口研报", "盘中宝", "电报解读",
    "机构调研", "财联社早知道", "研选", "玩转ETF", "点金互动易",
    "机构龙虎榜解读", "九点特供", "掘金行业龙头", "大佬持仓跟踪",
    "季报高增长", "风口专家会议",
)
_CLS_SQL_FILTER = "(" + " OR ".join(
    "title LIKE '【%s%%'" % p for p in CLS_COLUMN_PREFIXES) + ")"

# 栏目对资讯强度的权重（长前缀优先匹配）
COLUMN_WEIGHTS = {
    "风口研报·公司": 30,
    "机构调研": 28,
    "盘中宝": 26,
    "电报解读": 24,
    "机构龙虎榜解读": 22,
    "公告全知道": 20,
    "风口研报": 18,
    "九点特供": 16,
    "点金互动易": 16,
    "掘金行业龙头": 16,
    "风口专家会议": 14,
    "季报高增长": 14,
    "财联社早知道": 14,
}

# 技术门槛参数
MIN_TOTAL_MV = 80.0          # 总市值下限（亿元）
MAX_CHASE_PCT = 7.0          # 当日涨幅超过此值视为追高

# 共振门槛（2026-12-27 收紧：按 12-18~12-25 实盘信号复盘，缩量/低分/低质资讯是主要亏损源）
TECH_SCORE_MIN = 90          # 最低技术分（原 60）
VOL_RATIO_MIN = 1.2          # 量能确认：量比必须 >= 1.2（缩量"二波启动"不算）
NEWS_SCORE_MIN = 20          # 资讯质量：资讯分 >= 20（主角级或高权重栏目高置信度）
COMBO_SCORE_MIN = 60         # 综合分（资讯×0.4 + 技术×0.6）下限

# 说明：用户偏好 双创 优先，这里只用于基准指数选择，不直接加减分
BM_GEM = "399006.SZ"         # 创业板指
BM_HS300 = "000300.SH"       # 沪深300


def _log(msg: str) -> None:
    print(msg, flush=True)


def _dash(date: str) -> str:
    return "%s-%s-%s" % (date[:4], date[4:6], date[6:8])


def norm_date(s: str) -> str:
    s = str(s).strip()
    if re.fullmatch(r"\d{8}", s):
        return s
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s.replace("-", "")
    raise SystemExit("日期格式应为 YYYYMMDD 或 YYYY-MM-DD，收到: %s" % s)


# ══════════════════════════════════════════════════════════════════════
# 服务器 news.db 读取 / 远程 AI 调用
# ══════════════════════════════════════════════════════════════════════
def remote_json(sql: str) -> list[dict]:
    """把 SQL 用 base64 送到服务器执行，返回 sqlite3 -json 的结果。"""
    b64 = base64.b64encode(sql.encode("utf-8")).decode("ascii")
    remote = "echo %s | base64 -d | sqlite3 -json %s" % (b64, REMOTE_DB)
    try:
        r = subprocess.run(
            ["ssh", "-i", SSH_KEY, "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
             SSH_HOST, remote],
            capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=120)
    except Exception as e:
        raise RuntimeError("ssh 调用失败: %s" % e)
    if r.returncode != 0:
        raise RuntimeError("远端 SQL 执行失败: %s" % ((r.stderr or "").strip()[:300]))
    out = (r.stdout or "").strip()
    if not out:
        return []
    return json.loads(out)


def fetch_events(date: str) -> list[dict]:
    """当日财联社栏目稿（按时间升序）。"""
    d = _dash(date)
    sql = (
        "SELECT uid, ts, title, text, IFNULL(url,'') AS url, IFNULL(stocks,'[]') AS stocks "
        "FROM news_item WHERE source='cls' AND substr(ts,1,10)='%s' AND %s "
        "ORDER BY ts" % (d, _CLS_SQL_FILTER)
    )
    rows = remote_json(sql)
    for r in rows:
        try:
            r["stocks"] = json.loads(r.get("stocks") or "[]")
        except Exception:
            r["stocks"] = []
        r["column"] = cls_column(r.get("title") or "", r.get("text") or "")
    return rows


def fetch_signals(date: str) -> list[dict]:
    """当日 ai_signals（AI 识别出的公司）。"""
    d = _dash(date)
    sql = (
        "SELECT news_uid, publish_time, IFNULL(column_name,'') AS column_name, "
        "IFNULL(title,'') AS title, IFNULL(url,'') AS url, code, IFNULL(name,'') AS name, "
        "IFNULL(role,'') AS role, IFNULL(reason,'') AS reason, IFNULL(confidence,'') AS confidence, "
        "IFNULL(is_related,0) AS is_related, IFNULL(summary,'') AS summary "
        "FROM ai_signals WHERE substr(publish_time,1,10)='%s' ORDER BY publish_time, id" % d
    )
    return remote_json(sql)


def cls_column(title: str, text: str) -> str:
    """从标题/正文开头【】里取栏目名（去空格）。"""
    src = title if title.startswith("【") else text
    if not src.startswith("【"):
        return ""
    end = src.find("】")
    if end <= 1:
        return ""
    return src[1:end].replace(" ", "").strip()


def remote_ai_analyze(ev: dict) -> dict:
    """通过服务器 API 触发一次 AI 识别（结果服务端会写入 ai_signals）。"""
    payload = {
        "url": ev.get("url") or "",
        "title": ev.get("title") or "",
        "text": ev.get("text") or "",
        "time": ev.get("ts") or "",
        "stocks": ev.get("stocks") or [],
    }
    b64 = base64.b64encode(json.dumps(payload, ensure_ascii=False).encode("utf-8")).decode("ascii")
    remote = (
        "curl -s --max-time 120 -X POST %s -H 'Content-Type: application/json' "
        "--data-binary \"$(echo %s | base64 -d)\"" % (NEWS_API, b64)
    )
    r = subprocess.run(
        ["ssh", "-i", SSH_KEY, "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
         SSH_HOST, remote],
        capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=150)
    out = (r.stdout or "").strip()
    if not out:
        return {"ok": False, "error": (r.stderr or "empty response")[:200]}
    try:
        return json.loads(out)
    except Exception:
        return {"ok": False, "error": out[:200]}


def ensure_ai_signals(events: list[dict], date: str, no_ai: bool = False) -> tuple[int, int]:
    """对没有 AI 信号的栏目稿调用 AI 补齐。返回 (调用次数, 成功次数)。"""
    if no_ai:
        return 0, 0
    have = {r["news_uid"] for r in fetch_signals(date)}
    todo = [e for e in events if e.get("uid") and e["uid"] not in have]
    if not todo:
        return 0, 0
    _log("[ai] 需要补齐 AI 识别: %d 条栏目稿" % len(todo))
    called = ok = 0
    for i, ev in enumerate(todo, 1):
        _log("  (%d/%d) %s" % (i, len(todo), (ev.get("title") or "")[:38]))
        res = remote_ai_analyze(ev)
        called += 1
        if res.get("ok"):
            ok += 1
            cs = res.get("companies") or []
            _log("      -> %s" % ("、".join("%s(%s)" % (c.get("name"), c.get("code")) for c in cs) or "未识别"))
        else:
            _log("      -> 失败: %s" % str(res.get("error"))[:120])
    return called, ok


# ══════════════════════════════════════════════════════════════════════
# 资讯分
# ══════════════════════════════════════════════════════════════════════
def column_weight(col: str) -> int:
    col = (col or "").replace(" ", "")
    for k in sorted(COLUMN_WEIGHTS, key=len, reverse=True):
        if col == k or col.startswith(k):
            return COLUMN_WEIGHTS[k]
    return 12


def calc_news_score(events: list[dict]) -> float:
    """单只股票的资讯分（0-100）：栏目类型 × 置信度 × 角色 × 合集分散度 + 关联标的加分。"""
    best = 0.0
    for ev in events:
        base = column_weight(ev.get("column") or ev.get("column_name") or "")
        conf = {"高": 1.0, "中": 0.75, "低": 0.45}.get(ev.get("confidence") or "", 0.6)
        role = 1.0 if (ev.get("role") == "主角") else 0.65
        n = ev.get("n_companies") or 1
        multi = 1.0 / (1.0 + 0.35 * max(0, n - 1))
        s = base * conf * role * multi + (8 if ev.get("is_related") else 0)
        best = max(best, s)
    return round(min(100.0, best + 5.0 * max(0, len(events) - 1)), 1)


# ══════════════════════════════════════════════════════════════════════
# 技术面确认（本地 stock_cache 日线）
# ══════════════════════════════════════════════════════════════════════
def _to_ts_code(code: str) -> str:
    code = str(code).strip().zfill(6)
    if code.startswith(("60", "68")):
        return code + ".SH"
    if code.startswith(("00", "30")):
        return code + ".SZ"
    if code.startswith(("43", "83", "87", "92")):
        return code + ".BJ"
    return code + (".SH" if code[0] == "6" else ".SZ")


def _limit_pct(ts_code: str) -> float:
    return 19.8 if ts_code.startswith(("300", "301", "688", "689")) else 9.8


def _fnum(x):
    try:
        v = float(x)
        return None if pd.isna(v) else v
    except Exception:
        return None


class MarketData:
    """缓存 stock_basic 与基准指数，避免重复 IO。"""

    def __init__(self, date: str):
        import stock_cache as sc
        self.sc = sc
        self.date = date
        self.d0 = datetime.strptime(date, "%Y%m%d")
        self.start = (self.d0 - timedelta(days=460)).strftime("%Y%m%d")
        self.basic: dict = {}
        try:
            sb = sc.load_stock_basic()
            if sb is not None and not sb.empty:
                for r in sb.to_dict("records"):
                    self.basic[r["ts_code"]] = r
        except Exception as e:
            _log("[warn] stock_basic 读取失败: %s" % e)
        self._idx: dict = {}

    def index_df(self, bm: str):
        if bm in self._idx:
            return self._idx[bm]
        df = None
        try:
            df = self.sc.get_index_cache(bm, self.start, self.date)
        except Exception:
            df = None
        if df is not None and not df.empty:
            df = df[df["trade_date"].astype(str) <= self.date].sort_values("trade_date").reset_index(drop=True)
        self._idx[bm] = df
        return df

    def index_returns(self, bm: str) -> tuple[float, float]:
        """基准指数的 5 日 / 20 日涨幅（收盘口径）。"""
        if bm == BM_HS300:
            df = self.index_df(BM_HS300)
            if df is None or len(df) < 21 or str(df.iloc[-1]["trade_date"]) != self.date:
                df = self.index_df(BM_GEM)
        else:
            df = self.index_df(bm)
        if df is None or len(df) < 21 or str(df.iloc[-1]["trade_date"]) != self.date:
            return 0.0, 0.0
        closes = df["close"].astype(float)
        r5 = closes.iloc[-1] / closes.iloc[-6] - 1 if len(df) >= 6 else 0.0
        r20 = closes.iloc[-1] / closes.iloc[-21] - 1 if len(df) >= 21 else 0.0
        return float(r5), float(r20)

    def market_regime(self) -> tuple[bool, str]:
        """大盘风控：创业板指收盘 < MA20 且 MA20 拐头向下 → 趋势破坏，暂停共振。"""
        df = self.index_df(BM_GEM)
        if df is None or len(df) < 26 or str(df.iloc[-1]["trade_date"]) != self.date:
            return True, ""
        closes = df["close"].astype(float)
        ma20 = closes.rolling(20).mean()
        c = float(closes.iloc[-1])
        m = float(ma20.iloc[-1])
        m_prev5 = float(ma20.iloc[-6])
        if c < m and m < m_prev5:
            return False, "创业板指%.0f<MA20 %.0f且MA20向下，大盘趋势破坏" % (c, m)
        return True, ""


def evaluate_tech(code: str, name: str, date: str, md: MarketData) -> dict:
    """硬门槛 + 技术评分。返回 dict（含排除原因 / 技术分 / 形态 / 关键指标）。"""
    ts_code = _to_ts_code(code)
    out = {
        "code": code, "name": name or "", "ts_code": ts_code, "industry": "",
        "excludes": [], "reasons": [], "tech_score": 0, "pattern": "",
        "above_ma20": False, "ma20_up": False,
    }
    info = md.basic.get(ts_code) or {}
    if not out["name"]:
        out["name"] = info.get("name") or ""
    out["industry"] = info.get("industry") or ""
    nm = out["name"] or name or ""

    if ts_code.endswith(".BJ"):
        out["excludes"].append("北交所")
    if "ST" in nm or "退" in nm:
        out["excludes"].append("ST/退市风险")

    sc = md.sc
    try:
        df = sc.cached_daily(ts_code, md.start, date)
    except Exception as e:
        df = None
        out["reasons"].append("日线获取失败:%s" % str(e)[:40])
    if df is None or len(df) < 25:
        if not out["reasons"]:
            out["reasons"].append("日线数据不足25天")
        out["excludes"].append("行情数据不足")
        return out
    df = df.copy()
    df["trade_date"] = df["trade_date"].astype(str)
    df = df[df["trade_date"] <= date].sort_values("trade_date").reset_index(drop=True)
    if df.empty or df.iloc[-1]["trade_date"] != date:
        out["excludes"].append("停牌/当日无行情")
        return out

    last = df.iloc[-1]
    close = float(last["close"])
    open_ = float(last["open"])
    high = float(last["high"])
    low = float(last["low"])
    pre_close = _fnum(last.get("pre_close")) or close
    pct_chg = _fnum(last.get("pct_chg")) or 0.0
    vol = float(last["vol"])

    closes = df["close"].astype(float)
    highs = df["high"].astype(float)
    lows = df["low"].astype(float)
    vols = df["vol"].astype(float)
    ma5 = closes.rolling(5).mean().iloc[-1]
    ma10 = closes.rolling(10).mean().iloc[-1]
    ma20_s = closes.rolling(20).mean()
    ma20 = ma20_s.iloc[-1]
    ma20_5ago = ma20_s.iloc[-6] if len(df) >= 26 and not pd.isna(ma20_s.iloc[-6]) else ma20
    v5 = vols.iloc[-6:-1].mean()
    v20 = vols.iloc[-21:-1].mean() if len(df) >= 22 else v5
    vol_ratio = vol / v5 if v5 > 0 else 0.0
    shrink = v5 / v20 if v20 > 0 else 1.0

    n60 = min(60, len(df))
    hi60 = float(highs.iloc[-n60:].max())
    lo60 = float(lows.iloc[-n60:].min())
    prior_gain60 = (hi60 / lo60 - 1) if lo60 > 0 else 0.0
    drawdown60 = (close / hi60 - 1) if hi60 > 0 else 0.0
    new_high_20 = len(df) >= 21 and close >= float(highs.iloc[-21:-1].max())

    ret5 = (close / float(closes.iloc[-6]) - 1) if len(df) >= 6 else 0.0
    ret20 = (close / float(closes.iloc[-21]) - 1) if len(df) >= 21 else 0.0
    bm = BM_GEM if ts_code.startswith(("300", "301", "688", "689")) else BM_HS300
    bm5, bm20 = md.index_returns(bm)
    rel5 = ret5 - bm5
    rel20 = ret20 - bm20

    # 市值 / 换手（daily_basic 缓存）
    turnover = None
    mv_yi = None
    try:
        bdf = sc.get_daily_basic(ts_code, date, date)
        if bdf is not None and not bdf.empty:
            turnover = _fnum(bdf.iloc[-1].get("turnover_rate"))
            tmv = _fnum(bdf.iloc[-1].get("total_mv"))
            if tmv is not None:
                mv_yi = round(tmv / 10000.0, 1)
    except Exception:
        pass

    limit_th = _limit_pct(ts_code)
    is_limit_up = pct_chg >= limit_th - 0.05
    is_yizi = is_limit_up and (open_ / pre_close - 1) * 100 >= limit_th - 0.5

    # 形态判断
    is_yang = close > open_ and pct_chg > 0
    breakout_ok = new_high_20 and vol_ratio >= 1.3 and is_yang
    wave2_cond = (prior_gain60 >= 0.25 and -0.35 <= drawdown60 <= -0.03 and shrink <= 0.95)
    wave2_ok = wave2_cond and pct_chg > 0 and close > open_ and close >= float(ma5)
    wave2_watch = wave2_cond and not wave2_ok
    if breakout_ok:
        pattern = "放量突破"
    elif wave2_ok:
        pattern = "二波启动"
    elif wave2_watch:
        pattern = "二波观察"
    else:
        pattern = "无"

    # 技术评分（100 分制）
    score = 0
    above_ma20 = close >= float(ma20)
    ma20_up = float(ma20) >= float(ma20_5ago)
    if above_ma20:
        score += 10
        out["reasons"].append("站上MA20")
    if ma20_up:
        score += 10
        out["reasons"].append("MA20走平/向上")
    if close >= float(ma10):
        score += 5
        out["reasons"].append("站上MA10")
    if close >= float(ma5):
        score += 5
        out["reasons"].append("站上MA5")
    if vol_ratio >= 1.5:
        score += 15
        out["reasons"].append("量比%.2f放大" % vol_ratio)
    elif vol_ratio >= 1.0:
        score += 8
        out["reasons"].append("量比%.2f" % vol_ratio)
    if is_yang:
        score += 10
        out["reasons"].append("阳线收涨")
    elif pct_chg > 0:
        score += 4
    if breakout_ok:
        score += 25
        out["reasons"].append("放量突破20日新高")
    elif wave2_ok:
        score += 25
        out["reasons"].append("二波启动(前波%.0f%%/回撤%.0f%%/缩量%.2f)" % (
            prior_gain60 * 100, drawdown60 * 100, shrink))
    elif wave2_watch:
        score += 12
        out["reasons"].append("二波观察(前波%.0f%%/回撤%.0f%%/缩量%.2f)" % (
            prior_gain60 * 100, drawdown60 * 100, shrink))
    if rel5 > 0:
        score += 10
        out["reasons"].append("5日强于基准%.1f%%" % (rel5 * 100))
    if rel20 > 0:
        score += 10
        out["reasons"].append("20日强于基准%.1f%%" % (rel20 * 100))

    # 硬门槛
    if mv_yi is not None and mv_yi < MIN_TOTAL_MV:
        out["excludes"].append("总市值%.0f亿<%d亿" % (mv_yi, int(MIN_TOTAL_MV)))
    if is_limit_up:
        out["excludes"].append("当日涨停%s，次日难买入" % ("(一字)" if is_yizi else ""))
    elif pct_chg > MAX_CHASE_PCT:
        out["excludes"].append("当日涨幅%.1f%%>%g%%，不追高" % (pct_chg, MAX_CHASE_PCT))

    out.update({
        "close": round(close, 2), "pct_chg": round(pct_chg, 2),
        "total_mv": mv_yi, "turnover": round(turnover, 2) if turnover is not None else None,
        "vol_ratio": round(vol_ratio, 2), "shrink": round(shrink, 2),
        "ma5": round(float(ma5), 2), "ma10": round(float(ma10), 2),
        "ma20": round(float(ma20), 2),
        "ret5": round(ret5 * 100, 2), "ret20": round(ret20 * 100, 2),
        "rel5": round(rel5 * 100, 2), "rel20": round(rel20 * 100, 2),
        "prior_gain60": round(prior_gain60 * 100, 1),
        "drawdown60": round(drawdown60 * 100, 1),
        "above_ma20": above_ma20, "ma20_up": ma20_up,
        "is_limit_up": is_limit_up, "is_yizi": is_yizi,
        "tech_score": int(round(score)), "pattern": pattern,
    })
    return out


# ══════════════════════════════════════════════════════════════════════
# 主流程
# ══════════════════════════════════════════════════════════════════════
def build_pool(date: str, no_ai: bool = False, no_pool: bool = False,
               sync: bool = True) -> dict:
    """生成某交易日的共振观察池（写 resonance_out，默认同时写入 Web 选股跟踪池）。"""
    _log("=" * 60)
    _log("资讯+技术共振观察池  %s" % _dash(date))
    _log("=" * 60)
    events = fetch_events(date)
    _log("财联社栏目稿: %d 条" % len(events))
    if not events:
        _log("当日无栏目稿，退出。")
        return {"date": date, "items": [], "events_count": 0}

    called, ok = ensure_ai_signals(events, date, no_ai=no_ai)
    if called:
        _log("AI 补齐: 调用 %d 次，成功 %d 次" % (called, ok))
    signals = fetch_signals(date)
    _log("AI 识别信号: %d 条（公司-资讯对）" % len(signals))
    if not signals:
        _log("无 AI 信号（可用 --no-ai 或检查服务端 DEEPSEEK_API_KEY），退出。")
        return {"date": date, "items": [], "events_count": len(events)}

    # 每条资讯下的公司数（用于合集降权）
    n_comp_by_uid: dict = {}
    for s in signals:
        n_comp_by_uid[s["news_uid"]] = n_comp_by_uid.get(s["news_uid"], 0) + 1

    # 按股票聚合
    by_code: dict = {}
    for s in signals:
        code = str(s.get("code") or "").strip()
        if not re.fullmatch(r"\d{6}", code):
            continue
        ev = {
            "time": s.get("publish_time") or "",
            "column": s.get("column_name") or "",
            "title": s.get("title") or "",
            "url": s.get("url") or "",
            "confidence": s.get("confidence") or "",
            "role": s.get("role") or "",
            "reason": s.get("reason") or "",
            "summary": s.get("summary") or "",
            "is_related": bool(s.get("is_related")),
            "n_companies": n_comp_by_uid.get(s["news_uid"], 1),
            "news_uid": s.get("news_uid") or "",
        }
        item = by_code.setdefault(code, {"code": code, "name": s.get("name") or "", "events": []})
        if not item["name"]:
            item["name"] = s.get("name") or ""
        item["events"].append(ev)

    md = MarketData(date)
    mkt_ok, mkt_note = md.market_regime()
    if not mkt_ok:
        _log("[风控] %s" % mkt_note)
    results = []
    for code, item in sorted(by_code.items()):
        events_c = item["events"]
        news_score = calc_news_score(events_c)
        tech = evaluate_tech(code, item["name"], date, md)
        tscore = tech.get("tech_score") or 0
        combo = round(news_score * 0.4 + tscore * 0.6, 1)
        gates: list[str] = []
        bucket = "仅资讯观察"
        if tech["excludes"]:
            bucket = "放弃"
        else:
            if not (tech["above_ma20"] and tech["ma20_up"]):
                gates.append("均线趋势未确认")
            if tech["pattern"] not in ("放量突破", "二波启动"):
                gates.append("形态未确认(%s)" % (tech["pattern"] or "无"))
            if tscore < TECH_SCORE_MIN:
                gates.append("技术分%d<%d" % (tscore, TECH_SCORE_MIN))
            if (tech.get("vol_ratio") or 0) < VOL_RATIO_MIN:
                gates.append("量比%.2f<%g" % (tech.get("vol_ratio") or 0, VOL_RATIO_MIN))
            if news_score < NEWS_SCORE_MIN:
                gates.append("资讯分%g<%d" % (news_score, NEWS_SCORE_MIN))
            if combo < COMBO_SCORE_MIN:
                gates.append("综合分%g<%d" % (combo, COMBO_SCORE_MIN))
            if not mkt_ok:
                gates.append(mkt_note)
            if not gates:
                bucket = "共振"
        rec = dict(tech)
        rec.update({
            "name": tech.get("name") or item["name"],
            "news_score": news_score,
            "combo_score": combo,
            "gates": gates,
            "bucket": bucket,
            "events": events_c,
        })
        results.append(rec)

    order = {"共振": 0, "仅资讯观察": 1, "放弃": 2}
    results.sort(key=lambda r: (order.get(r["bucket"], 9),
                                -(r.get("combo_score") or 0)))
    pool = {
        "date": date,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "events_count": len(events),
        "signals_count": len(signals),
        "market_note": mkt_note or "正常",
        "items": results,
    }
    save_outputs(pool)
    if not no_pool:
        sync_to_pick_pool(pool)
        if sync:
            sync_db_to_web()
    print_summary(pool)
    return pool


def print_summary(pool: dict) -> None:
    counts = {"共振": 0, "仅资讯观察": 0, "放弃": 0}
    for it in pool["items"]:
        counts[it["bucket"]] = counts.get(it["bucket"], 0) + 1
    _log("-" * 60)
    _log("共振 %d 只 / 仅资讯观察 %d 只 / 放弃 %d 只" % (
        counts["共振"], counts["仅资讯观察"], counts["放弃"]))
    for it in pool["items"]:
        _log("  [%s] %s %s  资讯%s 技术%s %s" % (
            it["bucket"], it["code"], it.get("name") or "", it.get("news_score"),
            it.get("tech_score"), it.get("pattern") or "",
        ))
        if it.get("excludes"):
            _log("       剔除: %s" % "；".join(it["excludes"]))


def save_outputs(pool: dict) -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    date = pool["date"]
    json_path = os.path.join(OUT_DIR, "RESONANCE_%s.json" % date)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(pool, f, ensure_ascii=False, indent=1)

    lines = []
    lines.append("# 资讯+技术共振观察池 · %s" % _dash(date))
    lines.append("")
    lines.append("生成时间：%s ｜ 栏目稿 %d 条 ｜ AI 信号 %d 条 ｜ 去重标的 %d 只" % (
        pool.get("generated_at", ""), pool.get("events_count", 0),
        pool.get("signals_count", 0), len(pool.get("items", []))))
    lines.append("")
    lines.append("大盘风控：%s ｜ 共振门槛：技术分≥%d、量比≥%g、资讯分≥%d、综合分≥%d" % (
        pool.get("market_note") or "正常", TECH_SCORE_MIN, VOL_RATIO_MIN,
        NEWS_SCORE_MIN, COMBO_SCORE_MIN))
    lines.append("")
    lines.append("（仅纸上记录观察，不下单；次日不追高，回踩5日线/开盘观察）")
    lines.append("")

    for bucket, title in (("共振", "一、共振观察池（资讯 + 技术确认）"),
                          ("仅资讯观察", "二、仅资讯观察（技术未确认）"),
                          ("放弃", "三、放弃（硬门槛剔除）")):
        items = [it for it in pool.get("items", []) if it["bucket"] == bucket]
        lines.append("## %s（%d 只）" % (title, len(items)))
        if not items:
            lines.append("无")
            lines.append("")
            continue
        lines.append("| 代码 | 名称 | 资讯分 | 技术分 | 综合分 | 形态 | 收盘 | 涨幅 | 量比 | 市值(亿) |")
        lines.append("|---|---|---|---|---|---|---|---|---|---|")
        for it in items:
            lines.append("| %s | %s | %s | %s | %s | %s | %s | %s%% | %s | %s |" % (
                it["code"], it.get("name") or "", it.get("news_score", ""),
                it.get("tech_score", ""), it.get("combo_score", ""), it.get("pattern") or "",
                it.get("close", ""), it.get("pct_chg", ""),
                it.get("vol_ratio", ""), it.get("total_mv", "")))
        lines.append("")
        for it in items:
            lines.append("**[%s %s] 资讯%s / 技术%s / 综合%s**" % (
                it["code"], it.get("name") or "", it.get("news_score"),
                it.get("tech_score"), it.get("combo_score", "")))
            if it.get("excludes"):
                lines.append("- 剔除原因：%s" % "；".join(it["excludes"]))
            if it.get("gates"):
                lines.append("- 未达共振门槛：%s" % "；".join(it["gates"]))
            if it.get("reasons"):
                lines.append("- 技术：%s" % "；".join(it["reasons"]))
            for ev in it.get("events", []):
                lines.append("- 来源：[%s] %s · 置信度%s%s · %s" % (
                    ev.get("time", "")[:16], ev.get("column") or "",
                    ev.get("confidence") or "", " ·关联标的" if ev.get("is_related") else "",
                    (ev.get("title") or "")[:46]))
            lines.append("")

    md_path = os.path.join(OUT_DIR, "RESONANCE_%s.md" % date)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    _log("已输出: %s" % md_path)
    _log("已输出: %s" % json_path)


# ══════════════════════════════════════════════════════════════════════
# 写入选股跟踪池（stock_pick_db / stock_picks.db）并同步到 Web
# ══════════════════════════════════════════════════════════════════════
STRATEGY_ID = "resonance"
STRATEGY_NAME = "资讯技术共振池（财联社AI+技术确认）"


def sync_to_pick_pool(pool: dict) -> int:
    """把「共振」档结果写入 Web 选股跟踪池（strategy_id=resonance）。"""
    items = [it for it in pool.get("items", []) if it.get("bucket") == "共振"]
    try:
        import stock_pick_db as spd
    except Exception as e:
        _log("[pick池] 导入 stock_pick_db 失败: %s" % e)
        return 0
    picks = []
    for i, it in enumerate(items, 1):
        ev0 = (it.get("events") or [{}])[0]
        reasons = it.get("reasons") or []
        reason = "资讯%.0f/技术%d，%s；来源：%s(%s)" % (
            it.get("news_score") or 0, it.get("tech_score") or 0,
            it.get("pattern") or "共振",
            ev0.get("column") or "", ev0.get("confidence") or "—")
        if reasons:
            reason += "；" + "、".join(reasons[:4])
        picks.append({
            "ts_code": it.get("ts_code") or _to_ts_code(it["code"]),
            "stock_name": it.get("name") or "",
            "close": it.get("close"),
            "pct_chg": it.get("pct_chg"),
            "signal": it.get("pattern") or "共振",
            "action": "次日观察（不追高）",
            "score": round((it.get("news_score") or 0) * 0.4
                           + (it.get("tech_score") or 0) * 0.6, 1),
            "rank_no": i,
            "industry": it.get("industry") or "",
            "reason": reason,
            # 以下为策略自有字段，record_picks 会自动序列化进 indicators JSON
            "news_score": it.get("news_score"),
            "tech_score": it.get("tech_score"),
            "vol_ratio": it.get("vol_ratio"),
            "turnover": it.get("turnover"),
            "total_mv": it.get("total_mv"),
            "rel5": it.get("rel5"),
            "rel20": it.get("rel20"),
            "ma5": it.get("ma5"), "ma10": it.get("ma10"), "ma20": it.get("ma20"),
            "tech_reasons": reasons,
            "news_sources": [
                {"time": e.get("time"), "column": e.get("column"),
                 "confidence": e.get("confidence"), "role": e.get("role"),
                 "is_related": e.get("is_related"), "title": (e.get("title") or "")[:80]}
                for e in (it.get("events") or [])
            ],
        })
    try:
        n = spd.record_picks(STRATEGY_ID, STRATEGY_NAME, picks,
                             pick_date=pool["date"], replace=True)
    except Exception as e:
        _log("[pick池] 写入失败: %s: %s" % (type(e).__name__, e))
        return 0
    _log("[pick池] 已写入 stock_pick: 共振 %d 只（strategy=%s, date=%s）" % (
        n, STRATEGY_ID, pool["date"]))
    return n


def sync_db_to_web() -> bool:
    """把本地 stock_picks.db 快照同步到服务器（Web 选股跟踪池读的是服务器副本）。"""
    sync_py = os.path.join(BASE_DIR, "pick_web", "sync_db.py")
    if not os.path.exists(sync_py):
        return False
    try:
        r = subprocess.run([sys.executable, sync_py], capture_output=True, text=True,
                           encoding="utf-8", errors="ignore", timeout=180)
        if r.returncode == 0:
            _log("[pick池] 已同步到服务器 Web")
            return True
        _log("[pick池] 同步服务器失败: %s" % ((r.stdout or r.stderr or "").strip()[-200:]))
    except Exception as e:
        _log("[pick池] 同步服务器异常: %s" % e)
    return False


# ══════════════════════════════════════════════════════════════════════
# 纸上验证：历史记录的前向收益统计
# ══════════════════════════════════════════════════════════════════════
def _forward_stats(pool: dict, asof: str) -> list[dict]:
    """对一份历史观察池计算 T+1 开盘买入后的 3/5/10 日收益（含超额）。"""
    import stock_cache as sc
    d0 = datetime.strptime(pool["date"], "%Y%m%d")
    start = (d0 - timedelta(days=30)).strftime("%Y%m%d")
    rows = []
    for it in pool.get("items", []):
        if it.get("bucket") not in ("共振", "仅资讯观察"):
            continue
        ts_code = it.get("ts_code") or _to_ts_code(it["code"])
        bm = BM_GEM if ts_code.startswith(("300", "301", "688", "689")) else BM_HS300
        try:
            df = sc.cached_daily(ts_code, start, asof)
            idf = sc.get_index_cache(bm, start, asof)
            if idf is None or idf.empty:
                idf = sc.get_index_cache(BM_GEM, start, asof)
        except Exception:
            continue
        if df is None or df.empty:
            continue
        df = df.copy()
        df["trade_date"] = df["trade_date"].astype(str)
        df = df[df["trade_date"] > pool["date"]].sort_values("trade_date").reset_index(drop=True)
        if df.empty:
            rows.append({"code": it["code"], "name": it.get("name"), "bucket": it["bucket"],
                         "status": "无后续交易日"})
            continue
        entry = df.iloc[0]
        entry_open = float(entry["open"])
        pre_close = _fnum(entry.get("pre_close")) or entry_open
        lim = _limit_pct(ts_code)
        if (entry_open / pre_close - 1) * 100 >= lim - 0.5:
            rows.append({"code": it["code"], "name": it.get("name"), "bucket": it["bucket"],
                         "status": "T+1开盘涨停无法买入"})
            continue
        irow = None
        if idf is not None and not idf.empty:
            idf = idf.copy()
            idf["trade_date"] = idf["trade_date"].astype(str)
            idf = idf[idf["trade_date"] > pool["date"]].sort_values("trade_date").reset_index(drop=True)
            if not idf.empty:
                irow = idf.iloc[0]
        rec = {"code": it["code"], "name": it.get("name"), "bucket": it["bucket"],
               "status": "ok", "entry_open": round(entry_open, 2)}
        for h in (3, 5, 10):
            if len(df) >= h:
                exit_close = float(df.iloc[h - 1]["close"])
                ret = exit_close / entry_open - 1
                rec["ret%d" % h] = round(ret * 100, 2)
                if irow is not None and idf is not None and len(idf) >= h:
                    i_open = float(irow["open"])
                    i_exit = float(idf.iloc[h - 1]["close"])
                    bm_ret = i_exit / i_open - 1
                    rec["excess%d" % h] = round((ret - bm_ret) * 100, 2)
        rows.append(rec)
    return rows


def cmd_stats(asof: str | None = None) -> None:
    """统计历史观察池的纸上验证结果。"""
    import stock_cache as sc
    if not asof:
        try:
            asof = sc.get_effective_date()
        except Exception:
            asof = datetime.now().strftime("%Y%m%d")
    files = sorted(glob.glob(os.path.join(OUT_DIR, "RESONANCE_*.json")))
    if not files:
        _log("暂无历史观察池记录（先运行 python news_resonance_pool.py）")
        return
    all_rows = []
    for fp in files:
        try:
            pool = json.load(open(fp, encoding="utf-8"))
        except Exception:
            continue
        if not pool.get("items"):
            continue
        for r in _forward_stats(pool, asof):
            r["date"] = pool["date"]
            all_rows.append(r)

    ok_rows = [r for r in all_rows if r.get("status") == "ok"]
    _log("=" * 60)
    _log("共振观察池 纸上验证统计  (数据截至 %s)" % asof)
    _log("=" * 60)
    _log("已记录信号 %d 条；可评估 %d 条；尚待后续交易日 %d 条" % (
        len(all_rows), len(ok_rows),
        len([r for r in all_rows if r.get("status") == "无后续交易日"])))
    summary = {}
    for bucket in ("共振", "仅资讯观察"):
        for h in (3, 5, 10):
            vals = [r["ret%d" % h] for r in ok_rows
                    if r["bucket"] == bucket and ("ret%d" % h) in r]
            exs = [r["excess%d" % h] for r in ok_rows
                   if r["bucket"] == bucket and ("excess%d" % h) in r]
            if not vals:
                continue
            key = "%s_%d日" % (bucket, h)
            summary[key] = {
                "n": len(vals),
                "win_rate": round(sum(1 for v in vals if v > 0) / len(vals) * 100, 1),
                "avg_ret": round(sum(vals) / len(vals), 2),
                "avg_excess": round(sum(exs) / len(exs), 2) if exs else None,
                "win_rate_excess": round(sum(1 for v in exs if v > 0) / len(exs) * 100, 1) if exs else None,
            }
            s = summary[key]
            _log("  %-14s n=%-3d 胜率%5.1f%%  均收益%+6.2f%%  超额%+6.2f%%  超额胜率%5.1f%%" % (
                key, s["n"], s["win_rate"], s["avg_ret"],
                s["avg_excess"] if s["avg_excess"] is not None else 0.0,
                s["win_rate_excess"] if s["win_rate_excess"] is not None else 0.0))
    if not summary:
        _log("  暂无可评估样本（信号日期之后还没有足够的交易日数据）")
    out = {"asof": asof, "total_signals": len(all_rows), "evaluated": len(ok_rows),
           "summary": summary, "rows": all_rows}
    with open(os.path.join(OUT_DIR, "stats.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    _log("已写出: %s" % os.path.join(OUT_DIR, "stats.json"))


def latest_trade_date() -> str:
    """默认交易日：收盘后优先今天（若本地已有今日行情），否则用缓存里的最近交易日。"""
    try:
        import stock_cache as sc
    except Exception:
        return datetime.now().strftime("%Y%m%d")
    try:
        eff = sc.get_effective_date()
    except Exception:
        eff = ""
    now = datetime.now()
    today = now.strftime("%Y%m%d")
    if now.weekday() < 5 and now.hour >= 15 and today >= (eff or today):
        try:
            if sc.get_daily_by_date_count(today) > 1000:
                return today
            sc.daily_market(today, silent=True)
            if sc.get_daily_by_date_count(today) > 1000:
                return today
        except Exception:
            pass
    return eff or today


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="资讯+技术共振观察池（纸上验证）")
    ap.add_argument("--date", default="", help="交易日 YYYYMMDD 或 YYYY-MM-DD，默认最近交易日")
    ap.add_argument("--no-ai", action="store_true", help="不调用 AI 补齐，只用已有 ai_signals")
    ap.add_argument("--no-pool", action="store_true", help="不写入选股跟踪池（stock_pick）")
    ap.add_argument("--no-sync", action="store_true", help="写入跟踪池后不同步到服务器 Web")
    ap.add_argument("--stats", action="store_true", help="统计历史记录的前向收益")
    ap.add_argument("--asof", default="", help="统计截止交易日（配合 --stats）")
    args = ap.parse_args(argv)

    if args.stats:
        cmd_stats(norm_date(args.asof) if args.asof else None)
        return 0

    if args.date:
        date = norm_date(args.date)
    else:
        date = latest_trade_date()
    build_pool(date, no_ai=args.no_ai, no_pool=args.no_pool, sync=not args.no_sync)
    return 0


if __name__ == "__main__":
    sys.exit(main())
