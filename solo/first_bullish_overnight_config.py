# -*- coding: utf-8 -*-
"""首阳·温量·隔夜（FirstBullishOvernight v1）策略全局配置

所有阈值 / 权重 / 区间 / 时间窗口 / 数据源参数集中于此，引擎函数内不再硬编码阈值。
百分比类因子统一使用「百分数数值」（3 表示 3%）。
"""

# ════════════════════════════════════════════════════════════
# 策略标识（独立开关 / 版本）
# ════════════════════════════════════════════════════════════
STRATEGY_ID = "first_bullish_overnight_v1"
STRATEGY_NAME_CN = "首阳·温量·隔夜"
STRATEGY_NAME_EN = "FirstBullishOvernight"
STRATEGY_VERSION = "1.0"

# 独立开关：False = 实时主程序完全不调度本策略（也不做14:00快照），不影响其他策略
ENABLED = True

# ════════════════════════════════════════════════════════════
# 运行时间窗口（北京时间，A股交易日历；HH:MM）
# ════════════════════════════════════════════════════════════
TIME_WINDOW = {
    "pool_start": "14:30",     # 14:30-14:44 初步扫描，建立候选池
    "update_start": "14:45",   # 14:45-14:49 持续更新筛选结果
    "formal_start": "14:50",   # 14:50 生成正式选股信号
    "formal_end": "14:56",     # 14:50-14:56 实时更新排名/风险；14:56 保存最终候选
    "stop_new": "14:57",       # 14:57 以后停止产生新的入场信号
    "market_snapshot": "14:00",  # 14:00 记录全A等权涨幅（供 M5 使用）
}

# 各阶段允许的最小刷新间隔（秒）
PHASE_REFRESH = {
    "pool": 60,      # 14:30-14:44 每轮更新候选池
    "update": 60,    # 14:45-14:49 每轮更新
    "formal": 60,    # 14:50-14:56 每轮更新排名与风险状态
}

# ════════════════════════════════════════════════════════════
# 数据源（全部为项目现有数据源）
#   日线/市值/复权：本地 stock_data.db（tushare 盘后缓存）
#   股票基础信息：stock_basic.csv
#   实时行情：新浪批量行情 hq.sinajs.cn（与主程序 fetch_all_quotes 同源）
#   分钟线：东方财富 push2his kline（与主程序东财备用源同属东财行情；klt=1 当日分钟，klt=5 近32日5分钟）
# ════════════════════════════════════════════════════════════
DATA_SOURCE = {
    "cache_dir": r"D:\mystock\cache_daily",
    "stock_data_db": r"D:\mystock\cache_daily\stock_data.db",
    "stock_basic_csv": r"D:\mystock\cache_daily\stock_basic.csv",
    "theme_map_json": r"D:\mystock\cache_daily\theme_stock_map_latest.json",
    "fbo_db": r"D:\mystock\cache_daily\first_bullish_overnight.db",
    "market_1400_cache": r"D:\mystock\cache_daily\fbo_market_1400.json",
    # 新浪批量行情
    "sina_url": "https://hq.sinajs.cn/list=",
    "sina_batch": 600,
    "sina_workers": 4,
    "sina_timeout": 12,
    # 东财分钟 K 线
    "em_kline_url": "https://push2his.eastmoney.com/api/qt/stock/kline/get",
    "em_trends_url": "https://push2his.eastmoney.com/api/qt/stock/trends2/get",
    "em_klt1_lmt": 300,        # 当日 1 分钟线（约 240 根）
    "em_klt5_lmt": 1700,       # 5 分钟线（约 32 个交易日）
    "em_klt1_ttl": 300,        # 1 分钟线缓存秒数（TTL 间用每轮实时行情采样延伸分时因子，降低请求压力）
    "em_klt5_ttl": 3600,       # 5 分钟线缓存秒数（历史同期量/历史预览/次日跟踪）
    "em_threads": 3,           # 并行预取线程数（配合 em_min_req_gap 全局限速，避免触发东财限流）
    "em_timeout": 8,
    "em_min_req_gap": 0.4,     # 相邻分钟请求最小间隔(秒) ≈ 2.5 req/s
    # 新浪分钟 K 线（与主程序实时行情同源：新浪财经；东财分钟通道不可用时的回退通道）
    "sina_minute_url": "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData",
    "sina_scale1_lmt": 250,    # 1 分钟线（约 1 个交易日+ 前日尾盘；volume 单位股，amount 单位元）
    "sina_scale5_lmt": 1440,   # 5 分钟线（约 30 个交易日；供历史同期量/历史预览；实测 1440 可用、2000 返回 null）
    "sina_min_req_gap": 0.08,  # 新浪相邻请求最小间隔(秒)
    # 历史窗口（交易日数；RET60 需 61 根，均线/形态需额外缓冲）
    "history_bars": 90,
}

# ════════════════════════════════════════════════════════════
# 第一阶段：硬性过滤（18 条，逐条配置）
# ════════════════════════════════════════════════════════════
HARD_FILTER = {
    # 1 非ST / 非*ST / 非退市整理 / 非停牌（名称关键字 + 行情有效性）
    "name_exclude_keywords": ("ST", "退"),
    # 2 上市交易日数 ≥ 120 日
    "min_list_days": 120,
    # 3 流通市值 ≥ 20 亿（circ_mv 单位为万元 → 20亿 = 200000 万元）
    "min_circ_mv": 200000.0,
    # 4 今日成交额 ≥ 1.5 亿元（引擎内统一换算为元比较）
    "min_amount": 1.5e8,
    # 5 今日涨幅 ∈ [3%, 7%]
    "pct_min": 3.0,
    "pct_max": 7.0,
    # 6 今日阳线实体涨幅 ≥ 2%
    "body_min": 2.0,
    # 7 开盘涨幅 ∈ [-3%, 2%]
    "open_r_min": -3.0,
    "open_r_max": 2.0,
    # 8 过去 5 个交易日无「单日涨幅≥3%且收阳」的K线（首阳）
    "first_bull_lookback": 5,
    "first_bull_pct": 3.0,
    # 9 过去 10 个交易日无收盘涨停
    "limit_up_lookback": 10,
    "max_limit_up_recent": 0,
    # 10 前 20 日累计涨幅 ≤ 15%（RET20，截至 T-1）
    "ret20_max": 15.0,
    # 11 VR5 ∈ [1.2, 3.0]
    "vr5_min": 1.2,
    "vr5_max": 3.0,
    # 12 换手率 ∈ [1.5%, 15%]
    "turnover_min": 1.5,
    "turnover_max": 15.0,
    # 13 当前价格高于当日 VWAP（VWAP_DEV > 0）
    "require_above_vwap": True,
    # 14 CLV ≥ 0.65
    "clv_min": 0.65,
    # 15 距离日内最高价回撤 ≤ 2%（HIGH_DD）
    "high_dd_max": 2.0,
    # 16 尾盘涨幅贡献率 ≤ 60%
    "tail_contrib_max": 60.0,
    # 17 排除当日触及涨停后回落超过 3%
    "limit_touch_fade_max": 3.0,
    # 18 排除已知重大风险事件（现有数据源仅支持名称类风险；公告类接口缺失时自动降级并标记）
    "exclude_major_risk": True,
    "risk_event_keywords": ("立案", "调查", "处罚", "警示", "退市", "问询", "诉讼", "冻结", "违规", "减持"),
}

# ════════════════════════════════════════════════════════════
# 扩展模式（标准模式初筛候选 < trigger_below 只时自动运行）
# 仅放宽下列 5 项，其余保留（见 EXTENSION["keep"] 说明）
# ════════════════════════════════════════════════════════════
EXTENSION = {
    "trigger_below": 5,
    "first_bull_lookback": 3,     # 首阳回看 5 → 3 日
    "vr5_min": 1.15,              # VR5 下限 1.2 → 1.15
    "min_amount": 1.0e8,          # 成交额下限 1.5亿 → 1亿
    "pct_max": 8.0,               # 当日涨幅上限 7% → 8%
    "ret20_max": 20.0,            # 前20日累计涨幅上限 15% → 20%
    "top_n": 10,                  # 扩展候选输出 Top10
    # 保留项（仅记录说明，不参与计算）
    "keep": "涨幅≥3%、阳线实体≥2%、现价>VWAP、CLV≥0.65、尾盘贡献率≤60%、风险事件过滤、市场环境控制",
    "relaxed_labels": {
        "first_bull_lookback": "首阳回看 5日→3日",
        "vr5_min": "VR5下限 1.2→1.15",
        "min_amount": "成交额下限 1.5亿→1亿",
        "pct_max": "涨幅上限 7%→8%",
        "ret20_max": "前20日涨幅上限 15%→20%",
    },
}

# ════════════════════════════════════════════════════════════
# 核心因子参数
# ════════════════════════════════════════════════════════════
FACTOR = {
    # 历史窗口
    "ret5_lag": 6, "ret20_lag": 21, "ret60_lag": 61, "ret3_lag": 4,
    "high_low_win": 60,
    "amp_win": 10,
    "bull10_pct": 5.0,
    "bull10_win": 10,
    "min_history_bars": 61,        # 不足 61 根不计算长周期因子
    "is_ex_rights_tol": 0.002,     # |pre_close/adjc[-1]-1| 超过即判定除权除息并缩放历史
    # 首阳因子
    "first_bull_pct": 3.0,
    # 均线
    "ma_windows": (5, 10, 20, 60),
    "ma_slope_lag": 6,             # MA20_SLOPE = MA20[T-1]/MA20[T-6]-1
    # 温和放量
    "vr5_win": 5, "vr20_win": 20,
    "vol_contract_short": 5, "vol_contract_long": 20,
    "vr_pre_min_ratio": 0.85,      # 预筛：VR5 下限 × 0.85（给进度外推留误差带）
    "vr_pre_max_ratio": 1.20,      # 预筛：VR5 上限 × 1.20
    # 形态 A
    "pattern_a_spread_max": 5.0,
    "pattern_a_amp10_max": 18.0,
    "pattern_a_vol_contract_max": 1.1,
    "pattern_a_slope_min": -1.0,
    # 形态 B
    "pattern_b_dd_win": 7,          # 昨日收盘相对前 7 日最高价回撤
    "pattern_b_dd_min": 3.0,
    "pattern_b_dd_max": 10.0,
    "pattern_b_vol_short": 3,
    "pattern_b_vol_long": 10,
    "pattern_b_low5_ma20_keep": 0.97,
    "pattern_b_ma60_win": 60,
    # 形态 C
    "pattern_c_ret20_max": -10.0,
    "pattern_c_ret60_max": -20.0,
    "pattern_c_pos60_max": 0.40,
    "pattern_c_vr5_min": 1.5,
    # 板块
    "ind_ret3_lag": 4,              # IND_RET3 = close[T-1]/close[T-4]-1（行业等权）
    "concept_max": 2,               # 个股概念最多取前 2 个（防概念过多取最大值偏差）
    # 涨跌停幅度（%）
    "limit_rate_main": 10.0,
    "limit_rate_gem": 20.0,
    "limit_rate_st_main": 5.0,
    "limit_rate_st_gem": 20.0,
}

# ════════════════════════════════════════════════════════════
# 第二阶段：100 分多因子评分（互斥区间：从上到下优先匹配，未命中得 default）
#   ranges: [(lo, hi, pts)] 闭区间，None=无界；ge: [(下界, pts)] 降序；le: [(上界, pts)] 升序
# ════════════════════════════════════════════════════════════
SCORE_GROUPS = {
    "A": {"name": "首根中阳线", "cn": "首阳得分", "max": 15},
    "B": {"name": "温和放量", "cn": "温量得分", "max": 15},
    "C": {"name": "股价位置", "cn": "位置得分", "max": 10},
    "D": {"name": "横盘蓄势与突破", "cn": "突破得分", "max": 15},
    "E": {"name": "K线质量", "cn": "K线得分", "max": 10},
    "F": {"name": "分时承接能力", "cn": "承接得分", "max": 20},
    "G": {"name": "板块共振", "cn": "板块得分", "max": 10},
    "H": {"name": "市值与流动性", "cn": "流动性得分", "max": 5},
}

SCORE_ITEMS = {
    # ── A 首根中阳线 15 ──
    "A1": {"group": "A", "max": 5, "field": "R", "kind": "ranges", "default": 0,
           "ranges": [(3.5, 5.5, 5), (3.0, 3.5, 4), (5.5, 6.5, 3), (6.5, 7.0, 1)]},
    "A2": {"group": "A", "max": 4, "field": "BODY", "kind": "ge", "default": 0,
           "ge": [(3.5, 4), (3.0, 3), (2.5, 2), (2.0, 1)]},
    "A3": {"group": "A", "max": 3, "field": "OPEN_R", "kind": "ranges", "default": 1,
           "ranges": [(-1.0, 1.0, 3), (-2.0, 1.5, 2)]},
    "A4": {"group": "A", "max": 3, "field": "RET5", "kind": "ranges", "default": 0,
           "ranges": [(-5.0, 3.0, 3), (-10.0, -5.0, 2), (5.0, 8.0, 1)]},
    # ── B 温和放量 15 ──
    "B1": {"group": "B", "max": 6, "field": "VR5", "kind": "ranges", "default": 0,
           "ranges": [(1.5, 2.2, 6), (1.3, 1.5, 5), (2.2, 2.5, 4), (1.2, 1.3, 3), (2.5, 3.0, 2)]},
    "B2": {"group": "B", "max": 3, "field": "VR20", "kind": "ranges", "default": 0,
           "ranges": [(1.3, 2.0, 3), (1.1, 2.5, 2), (1.0, 3.0, 1)]},
    "B3": {"group": "B", "max": 3, "field": "VOL_CONTRACT", "kind": "ranges", "default": 0,
           "ranges": [(0.65, 0.95, 3), (None, 0.65, 2), (0.95, 1.1, 2), (1.1, 1.3, 1)]},
    "B4": {"group": "B", "max": 3, "field": "TURN", "kind": "ranges", "default": 1,
           "ranges": [(3.0, 8.0, 3), (2.0, 10.0, 2)]},
    # ── C 股价位置 10 ──
    "C1": {"group": "C", "max": 4, "field": "POS60", "kind": "ranges", "default": 0,
           "ranges": [(0.30, 0.65, 4), (0.15, 0.75, 3), (0.0, 0.85, 2)]},
    "C2": {"group": "C", "max": 3, "field": "RET20", "kind": "ranges", "default": 1,
           "ranges": [(-8.0, 5.0, 3), (-15.0, -10.0, 2)]},
    "C3": {"group": "C", "max": 3, "field": "BIAS20", "kind": "ranges", "default": 0,
           "ranges": [(1.0, 6.0, 3), (0.0, 8.0, 2), (-3.0, 10.0, 1)]},
    # ── D 横盘蓄势与突破 15 ──
    "D1": {"group": "D", "max": 5, "field": "MA_SPREAD", "kind": "le", "default": 0,
           "le": [(3.0, 5), (5.0, 4), (8.0, 2)]},
    "D2": {"group": "D", "max": 4, "kind": "custom", "rule": "breakout",
           "break_dist_max": 3.0, "near_break": 1.0},
    "D3": {"group": "D", "max": 3, "kind": "custom", "rule": "ma_struct", "slope_ge": 0.0},
    "D4": {"group": "D", "max": 3, "field": "AMP10", "kind": "ranges", "default": 0,
           "ranges": [(6.0, 15.0, 3), (None, 20.0, 2), (None, 25.0, 1)]},
    # ── E K线质量 10 ──
    "E1": {"group": "E", "max": 5, "field": "CLV", "kind": "ge", "default": 0,
           "ge": [(0.90, 5), (0.85, 4), (0.80, 3), (0.75, 2), (0.65, 1)]},
    "E2": {"group": "E", "max": 3, "field": "BODY_RATIO", "kind": "ge", "default": 0,
           "ge": [(0.75, 3), (0.60, 2), (0.45, 1)]},
    "E3": {"group": "E", "max": 2, "field": "AMP", "kind": "custom", "rule": "amp",
           "mid": (3.5, 7.0), "pts_mid": 2, "any_max": 10.0, "pts_other": 1},
    # ── F 分时承接能力 20 ──
    "F1": {"group": "F", "max": 5, "field": "AFTERNOON_VWAP_RATIO", "kind": "ge", "default": 0,
           "ge": [(0.90, 5), (0.80, 4), (0.70, 3), (0.60, 2), (0.50, 1)]},
    "F2": {"group": "F", "max": 3, "field": "VWAP_DEV", "kind": "ranges", "default": 0,
           "ranges": [(0.8, 2.5, 3), (0.3, 3.5, 2)], "pos_default": 1},
    "F3": {"group": "F", "max": 4, "field": "TAIL_MDD", "kind": "le", "default": 0,
           "le": [(0.5, 4), (0.8, 3), (1.2, 2), (1.5, 1)]},
    "F4": {"group": "F", "max": 3, "field": "TAIL_CONTRIBUTION", "kind": "ranges", "default": 0,
           "ranges": [(-10.0, 25.0, 3), (-20.0, 40.0, 2), (-30.0, 60.0, 1)]},
    "F5": {"group": "F", "max": 3, "field": "R1400", "kind": "ranges", "default": 0,
           "ranges": [(0.0, 1.5, 3), (-0.5, 2.0, 2), (-1.0, 3.0, 1)]},
    "F6": {"group": "F", "max": 2, "field": "R1430_BASE", "kind": "ge", "default": 0,
           "ge": [(3.0, 2), (2.0, 1)]},
    # ── G 板块共振 10 ──
    "G1": {"group": "G", "max": 3, "field": "IND_RANK", "kind": "le", "default": 0,
           "le": [(10.0, 3), (20.0, 2), (30.0, 1)]},
    "G2": {"group": "G", "max": 2, "field": "IND_UP_RATIO", "kind": "ge", "default": 0,
           "ge": [(70.0, 2), (55.0, 1)]},
    "G3": {"group": "G", "max": 2, "field": "EXCESS_R", "kind": "ranges", "default": 0,
           "ranges": [(1.0, 4.0, 2), (0.0, 5.0, 1)]},
    "G4": {"group": "G", "max": 3, "field": "THEME_LIMIT_COUNT", "kind": "ge", "default": 0,
           "ge": [(3, 3), (2, 2), (1, 1)]},
    # ── H 市值与流动性 5 ──
    "H1": {"group": "H", "max": 3, "field": "MV_YI", "kind": "ranges", "default": 0,
           "ranges": [(40.0, 150.0, 3), (20.0, 300.0, 2), (300.0, 500.0, 1)]},
    "H2": {"group": "H", "max": 2, "field": "AMT_YI", "kind": "custom", "rule": "amount",
           "ranges": [(3.0, 15.0, 2)], "min_else": (1.5, 1)},
}

# ════════════════════════════════════════════════════════════
# 风险扣分（在基础 100 分后额外扣分，总上限 20 分）
#   same_group_dedup=True：同一风险组只取组内最大扣分，避免重复扣分
# ════════════════════════════════════════════════════════════
RISK_PENALTY = {
    "cap": 20.0,
    "same_group_dedup": True,
    "items": [
        {"id": "ret60_high", "desc": "前60日累计涨幅>40%", "pts": 5, "group": "high_pos",
         "kind": "gt", "field": "RET60", "threshold": 40.0},
        {"id": "ret5_high", "desc": "前5日累计涨幅>8%", "pts": 5, "group": "prior_gain",
         "kind": "gt", "field": "RET5", "threshold": 8.0},
        {"id": "ma20_slope_down", "desc": "MA20_SLOPE<-3%", "pts": 5, "group": "ma_trend",
         "kind": "lt", "field": "MA20_SLOPE", "threshold": -3.0},
        {"id": "pos60_high", "desc": "股价接近60日高位", "pts": 4, "group": "high_pos",
         "kind": "gt", "field": "POS60", "threshold": 0.90},
        {"id": "tail_vol_up", "desc": "尾盘成交量异常放大", "pts": 5, "group": "tail_vol",
         "kind": "tail_and", "field": "TAIL_VOL_RATIO", "threshold": 3.0,
         "field2": "R1430", "threshold2": 1.0, "op2": "gt"},
        {"id": "tail_vol_down", "desc": "尾盘放量走弱", "pts": 6, "group": "tail_vol",
         "kind": "tail_and", "field": "TAIL_VOL_RATIO", "threshold": 2.0,
         "field2": "R1430", "threshold2": -0.5, "op2": "lt"},
        {"id": "industry_weak", "desc": "所属行业当日走弱", "pts": 4, "group": "industry_weak",
         "kind": "lt", "field": "IND_R", "threshold": -1.0},
        {"id": "industry_hot3", "desc": "所属行业近3日涨幅过大", "pts": 3, "group": "industry_hot3",
         "kind": "gt", "field": "IND_RET3", "threshold": 10.0},
        {"id": "bull_count10", "desc": "近10日已有≥2根涨幅≥5%阳线", "pts": 4, "group": "bull_count",
         "kind": "ge", "field": "BULL_COUNT_10", "threshold": 2},
        {"id": "limit_touch_unsealed", "desc": "盘中触及涨停但当前未封板", "pts": 5,
         "group": "limit_touch", "kind": "flag", "field": "limit_touch_unsealed"},
        {"id": "three_up_gain", "desc": "过去3日连阳且累计涨幅>5%", "pts": 3, "group": "prior_gain",
         "kind": "flag", "field": "three_up_gain"},
    ],
}

# ════════════════════════════════════════════════════════════
# 行情环境评分（独立计算，不叠加到个股 100 分）
# ════════════════════════════════════════════════════════════
MARKET_SCORE = {
    "M1": {"max": 25, "desc": "全市场上涨家数占比(%)", "ge": [(65.0, 25), (55.0, 20), (45.0, 15), (35.0, 8)], "default": 0},
    "M2": {"max": 20, "desc": "全A等权涨幅(%)", "ge": [(1.0, 20), (0.5, 16), (0.0, 12), (-0.5, 6)], "default": 0},
    "M3": {"max": 15, "desc": "涨停跌停家数比", "ge": [(5.0, 15), (3.0, 12), (2.0, 8), (1.0, 4)], "default": 0},
    "M4": {"max": 20, "desc": "昨日涨停股今日平均涨幅(%)", "ge": [(3.0, 20), (2.0, 16), (1.0, 12), (0.0, 8), (-1.0, 4)], "default": 0},
    "M5": {"max": 20, "desc": "14:00后全A等权涨幅(%)", "ge": [(0.5, 20), (0.3, 16), (0.0, 12), (-0.3, 6)], "default": 0},
}

# 市场状态 → 个股最低入选分（按 MARKET_SCORE 从高到低匹配）
MARKET_STATUS = [
    {"min": 80.0, "status": "强势市场", "min_stock_score": 75.0},
    {"min": 60.0, "status": "偏强市场", "min_stock_score": 80.0},
    {"min": 40.0, "status": "震荡市场", "min_stock_score": 85.0},
    {"min": 20.0, "status": "偏弱市场", "min_stock_score": 90.0},
    {"min": 0.0, "status": "弱势市场", "min_stock_score": None},   # 暂停正式推荐
]

# 市场风险熔断（任一触发 → 全部标记观察，禁止正式推荐）
MARKET_CIRCUIT_BREAKER = {
    "up_ratio_lt": 20.0,          # 全市场上涨家数占比 < 20%
    "eq_pct_lt": -2.0,            # 全A等权跌幅 > 2%
    "after_1400_lt": -1.0,        # 14:00后全A等权跌幅 > 1%
    "prev_zt_avg_lt": -3.0,       # 昨日涨停股今日平均跌幅 > 3%
}

# ════════════════════════════════════════════════════════════
# 形态分类（A 平台突破型 / B 趋势回调重启型 / C 超跌反转型 / D 普通首阳型）
# ════════════════════════════════════════════════════════════
PATTERN = {
    "priority": ["B", "A", "C", "D"],   # 主标签优先级
    "names": {
        "A": "A型·平台突破型",
        "B": "B型·趋势回调重启型",
        "C": "C型·超跌反转型",
        "D": "D型·普通首阳型",
    },
    "short": {"A": "A型", "B": "B型", "C": "C型", "D": "D型"},
    "score_bonus": 0.0,   # 形态初期不额外加分，仅记录统计
}

# ════════════════════════════════════════════════════════════
# 最终排名与信号等级
# ════════════════════════════════════════════════════════════
RANKING = {
    "grade_table": [(90.0, "S+"), (85.0, "S"), (80.0, "A"), (75.0, "B"), (70.0, "C"), (0.0, "D")],
    "full_top_n": 15,
    "formal_top_n": 3,
    "formal_same_industry_max": 1,       # 正式推荐同行业最多 1 只
    "min_effective_weight": 85.0,        # 有效评分权重 < 85 分仅输出观察候选
    "tie_breakers": ["score_F", "score_B", "score_D", "clv", "tail_mdd_asc", "score_H"],
}

# ════════════════════════════════════════════════════════════
# 实时信号失效 / 追价风险（14:50-14:56）
# ════════════════════════════════════════════════════════════
INVALIDATION = {
    "price_below_vwap": True,     # 1 当前价格跌破 VWAP
    "pct_below": 3.0,             # 2 当前涨幅跌破 3%
    "clv_below": 0.65,            # 3 CLV 跌破 0.65
    "drop_from_first_pct": -1.0,  # 4 相对首次信号价格下跌超过 1%
    # 5 市场触发风险熔断（引擎判断）
    # 6 新增重大风险事件（新增风险标签）
    # 7 最终评分低于市场准入要求
    "chase_above_pct": 0.5,       # 相对首次信号价格上涨超过 0.5% → 追价风险，暂缓推荐
}

# 信号状态枚举（展示/落库）
SIGNAL_STATUS = {
    "formal": "正式推荐",
    "observe": "观察候选",
    "pool": "候选池",
    "extended": "扩展候选",
    "invalid": "已失效",
    "chase": "追价风险·暂缓",
    "preview": "预览观察",
}

# 数据完整度 / 降级说明
DATA_QUALITY = {
    "min_effective_weight_formal": 85.0,   # 低于此值仅观察
    "require_intraday_core": True,         # 分时承接核心数据缺失禁止正式推荐
    "intraday_core_fields": ("AFTERNOON_VWAP_RATIO", "TAIL_MDD", "VWAP_DEV"),
}

# 输出列定义（主表列顺序，详见 format_console）
TABLE_COLUMNS = [
    "排名", "股票代码", "股票名称", "所属行业", "形态分类", "信号等级", "综合得分",
    "当前价格", "当日涨幅", "实体涨幅", "VR5", "VR20", "换手率", "成交额", "流通市值",
    "前5日涨幅", "前20日涨幅", "60日价格位置", "均线收敛度", "CLV", "VWAP偏离度",
    "午后均价线上方占比", "尾盘最大回撤", "尾盘贡献率", "行业排名", "风险扣分",
    "信号状态", "推荐理由",
]

# 过滤漏斗阶段名称（按顺序）
FUNNEL_STAGES = [
    ("raw", "原始股票数量"),
    ("base_risk", "基础风险过滤后数量"),
    ("first_bull", "首阳过滤后数量"),
    ("vol_volume", "温和放量过滤后数量"),
    ("price_pos", "股价位置过滤后数量"),
    ("kline_quality", "K线质量过滤后数量"),
    ("intraday_core", "分时承接过滤后数量"),
    ("final_candidates", "最终候选数量"),
]
