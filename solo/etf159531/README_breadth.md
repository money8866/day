# 市场宽度—趋势二元择时策略 V1.0（中证2000 / 159531）

每日盘后运行的 A 股二元仓位管理系统。仓位只有两档：

- **重仓 80%**
- **空仓 0%**

用**市场宽度**决定是否入场，用**指数趋势**决定是否继续持有，用**独立风险指标**决定是否必须退出。
不接入券商、不自动下单，只输出下一交易日的目标仓位与完整决策依据。

> 所有阈值都是待验证的策略假设。程序不会、也不能保证历史或未来的收益率、胜率或最大回撤；
> 20% 只是账户最大回撤控制目标，极端行情下实际回撤可能突破。

---

## 1. 目录与模块

```
etf159531/
├── breadth_main.py          # 命令行入口（daily / report / state / signals / fetch / backtest / compare / schedule）
├── config_breadth.yaml      # 全部策略参数
├── breadth/
│   ├── store.py             # SQLite：全A行情/复权/停牌/ST/成分/状态/信号/事件/净值
│   ├── data.py              # TuShare 同步、增量缓存、数据就绪校验
│   ├── universe.py          # 历史时点股票池过滤 + B20/B60/B120/DeltaB20
│   ├── indicators.py        # 指数均线、区间收益、连续跌破天数
│   ├── risk.py              # 独立风险控制（4 项）
│   ├── engine.py            # 二元仓位状态机（确定性逐日回放）
│   ├── account.py           # 真实账户净值/持仓读取（可选）
│   ├── backtest.py          # 回放验证：入场滞后 / 持仓时间 / 风险退出与 Calmar
│   ├── report.py            # Markdown + JSON 报告
│   └── scheduler.py         # APScheduler 每日 18:30
├── data/breadth.db          # 独立数据库（与 ETF 五层策略互不影响）
├── reports/breadth/         # 每日报告
└── tests/test_breadth_*.py  # 单元测试
```

复用现有工程的 `settings.py`（配置/日志/Token）、`database.py`（SQLite 基础）、
`data_provider.py`（TuShare 限流与重试、日历、指数/ETF 行情）与 `portfolio.py` 的账户思路。

---

## 2. 安装与配置

```bash
cd etf159531
pip install -r requirements.txt
```

Token 只从环境变量读取，禁止写入代码或日志：

```bash
# Windows PowerShell
setx TUSHARE_TOKEN "你的token"
# 或在项目根目录创建 .env（参考 .env.example）
```

如本机已通过 `tushare` 保存过 Token，程序会回退使用（日志只说明来源，不输出内容）。

关键参数见 `config_breadth.yaml`：

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `position.heavy` | 0.80 | 重仓比例 |
| `entry.b20_min` / `b60_min` / `delta_b20_min` | 0.60 / 0.45 / 0.05 | 空仓入场三条件 |
| `entry.price_confirm` | "" | 实验项：`ma20` / `ma60` 要求指数站上均线 |
| `entry.delta_window` | 0 | 实验项：0 = 沿用 `breadth.delta_window`（5 日） |
| `breadth.windows` | [20, 60, 120] | 宽度均线窗口（B120 仅观察） |
| `index_trend.exit_ma` / `exit_confirm_days` | 60 / 2 | 连续 2 日收盘 < MA60 趋势退出 |
| `risk.b20_extreme` | 0.20 | B20 < 20% 极端弱势 |
| `risk.b60_deteriorate` | 0.25 | B60 < 25% 结构恶化 |
| `risk.index_return5_min` | -0.08 | 指数 5 日收益 ≤ -8% |
| `risk.cycle_drawdown_max` | 0.12 | 持仓周期账户回撤 ≥ 12% |
| `risk.b20_soft` | false | 实验项：B20<20% 只禁入场、不清仓 |
| `risk.confirm_days` | 1 | 实验项：风险清仓需连续 N 日确认 |
| `cooldown.risk_clear_days` | 5 | 风险清仓后至少空仓 5 个完整交易日 |
| `universe.min_list_days` | 120 | 上市不足 120 交易日剔除 |
| `data.history_trade_days` | 320 | 首次同步窗口（含 120 日预热） |
| `data.calendar_start` | 20230801 | 交易日历回补起点（覆盖回测样本） |
| `backtest.lag_lookback` | 120 | 入场滞后：向前寻找指数低点的交易日窗口 |
| `account.mode` | simulated | simulated / real / none |

---

## 3. 运行命令

```bash
# 每日盘后（自动判断是否交易日；非交易日跳过）
python breadth_main.py --mode daily

# 指定历史日期重算（只使用该日及以前的数据）
python breadth_main.py --mode daily --date 20261120

# 只用本地缓存，不访问 TuShare
python breadth_main.py --mode daily --date 20261120 --no-fetch

# 重新生成某日报告（需该日保存过完整信号）
python breadth_main.py --mode report --date 20261120

# 查看当前持久化状态 / 历史信号
python breadth_main.py --mode state
python breadth_main.py --mode signals

# 只同步数据（首次建议先运行一次）
python breadth_main.py --mode fetch --full

# 常驻调度（每个工作日 18:30）
python breadth_main.py --mode schedule

# 历史回放验证（入场滞后 / 持仓时间 / 风险退出与 Calmar）
python breadth_main.py --mode backtest --history-days 816
python breadth_main.py --mode backtest --start 20240101 --end 20261211 --no-fetch

# 逐项改进对照（入场门槛 / 价格确认 / 风险分层与确认 / 组合）
python breadth_main.py --mode compare --history-days 816
```

退出码：`0` 正常/非交易日跳过，`2` 数据未就绪（DATA_ERROR，不产生可执行指令），`3` 其它错误。

### 首次运行

首次会回补最近 320 个交易日的全A股日线、复权因子与停牌数据（约 960 次接口调用），
耗时取决于网络与 TuShare 限速。之后每次只补缺失日期 + 最近 10 个交易日（可配置）。

`--mode backtest` 建议配合 `--history-days 816` 一次性回补 2023-08 以来约 3.3 年的数据
（中证2000 指数自 2023-08 起有行情，159531 于 2023-09-18 上市）。

---

## 4. 策略规则摘要

### 4.1 市场宽度

对每个交易日、每只**当日有效**股票：

```
B20  = 复权收盘 > 20日均线 的股票数 / 有效股票数
B60  = 复权收盘 > 60日均线 的股票数 / 有效股票数
B120 = 复权收盘 > 120日均线 的股票数 / 有效股票数   （仅观察）
DeltaB20 = B20(t) - B20(t-5)                        （百分点）
```

有效股票池（全部按历史时点判断）：

1. 剔除 ST / *ST（`namechange` 历史名称区间）；
2. 剔除当日停牌 / 零成交（`suspend_d` + 零成交 + 行情缺失）；
3. 剔除当时未上市或已退市（`stock_basic` 的 `list_date` / `delist_date`，含已退市证券）；
4. 剔除上市不足 120 个交易日；
5. 剔除均线窗口内行情不完整、复权因子缺失的股票；
6. 可选：切换为 `index_members` 模式，使用 `index_weight` 的**月度历史成分**（按最近一次已公布成分，不使用未来成分）。

### 4.2 信号与优先级

每日收盘后严格按以下优先级判断：

1. **独立风险控制** → `SELL_RISK`
2. **趋势退出** → `SELL_TREND`
3. **风险冷静期** → `COOLDOWN`
4. **市场宽度入场** → `BUY`
5. **维持当前仓位** → `HOLD_LONG` / `HOLD_CASH`

| 场景 | 条件 |
| --- | --- |
| 空仓入场 | B20 ≥ 60% 且 B60 ≥ 45% 且 DeltaB20 ≥ 5pp，且无趋势退出、无风险、无冷静期 |
| 重仓持有 | 未触发趋势退出与任何风险项时继续 80%（不要求宽度仍满足入场条件） |
| 趋势退出 | 中证2000 连续 2 个交易日收盘 < MA60 |
| 风险清仓 | B20<20% / B60<25% / 指数5日收益≤-8% / 持仓周期账户回撤≥12% |
| 冷静期 | 风险清仓**实际完成日**起至少 5 个完整交易日禁止买入；趋势清仓无冷静期 |

### 4.3 执行与状态

- t 日收盘后计算信号，**t+1 交易日开盘执行**；报告不假设按 t 日收盘价成交。
- 仓位只有在模拟成交后才更新；报告区分「昨日收盘仓位 / 当前仓位 / 下一交易日目标 / 待执行订单」。
- 同一交易日重复运行是**幂等**的：状态机从固定起点确定性回放，结果完全一致，不会重复下单。
- 关键数据缺失、目标日数据未发布或指标不完整 → `DATA_ERROR` / `DATA_NOT_READY`，停止生成新指令并告警。

### 4.4 账户净值与回撤

`account.mode`：

- `simulated`（默认）：按 159531 收盘收益模拟净值，报告中明确标注「模拟」，不代表真实账户。
- `real`：读取 `account_breadth/nav.csv`（真实账户总资产 + 外部出入金），换算为**剔除出入金的单位净值**；
  同时可读取 `account_breadth/position.csv` 计算真实持仓权重。
- `none`：不评估账户回撤，报告中标记「未评估」，不得据此判定账户风控通过。

```csv
# account_breadth/nav.csv
trade_date,nav,cashflow
20260102,1000000,0
20260103,1012000,0
20260106,1012000,50000

# account_breadth/position.csv（可选）
trade_date,cash,etf_shares,other_assets
20260106,200000,650000,0
```

持仓周期回撤 = `1 - 当前净值 / 本轮建仓以来最高净值`；每次重新入场后重置周期峰值。
账户历史最高净值与历史最大回撤独立维护，**不因重新入场而重置**。

---

## 5. 每日报告

`reports/breadth/breadth_YYYYMMDD.md` 与同名 `.json`，包含：

1. 市场概况：指数收盘、当日/近5日/近20日涨跌、有效股票数、B20/B60/B120、DeltaB20、MA20/60/120、相对 MA60 位置与连续跌破天数；
2. 条件检查：入场、趋势退出、风险控制逐项「当前值 / 阈值 / 是否满足 / 数据日期 / 是否已评估」；
3. 最终仓位决策：昨日仓位、当前仓位、下一交易日目标、信号、风险状态、冷静期剩余、周期回撤、历史最大回撤、待执行订单；
4. 明确中文决策解释与数据质量/风险提示。

---

## 6. 历史回放验证

```bash
python breadth_main.py --mode backtest --history-days 816
```

输出 `reports/breadth/backtest_<起始>_<结束>.md` 与同名 `.json`，回答三个问题：

1. **入场是否滞后**：每次建仓距「前 120 个交易日内指数收盘低点」的交易日数、低点以来反弹幅度、
   三项宽度条件中最后满足的一项（binding condition）、建仓后 5/20/60 日指数表现与 20 日最大不利。
2. **持仓时间是否充分**：持仓周期数、中位/平均持有交易日、短于 10 日占比、仓位暴露、
   有持仓交易日占比、已了结周期胜率与周期收益。
3. **风险退出是否改善 Calmar**：在同一面板上分别关闭风险清仓、关闭趋势退出、两者都关闭做对照，
   比较总收益 / CAGR / 最大回撤 / Calmar；并统计每次清仓后 20 日指数走势
   （继续下跌 ≥5% 记「避开下跌」，上涨 ≥5% 记「过早离场」）。

对照实验只关闭对应退出规则，入场条件、执行时点、净值口径完全一致。
结果受样本长度限制：报告会显式标注风险清仓次数与样本年数，样本内差异不足以证明规则长期有效。

### 6.1 逐项改进对照

```bash
python breadth_main.py --mode compare --history-days 816
```

输出 `reports/breadth/compare_<起始>_<结束>.md` 与同名 `.json`。每个变体只改一个规则维度：

| 分组 | 变体 | 改动 |
| --- | --- | --- |
| 入场 | `entry_b20_55` | B20 门槛 60% → 55% |
| 入场 | `entry_b20_55_ma20` / `_ma60` | 降低门槛 + 指数收盘 > MA20 / MA60 |
| 入场 | `entry_delta3` | DeltaB20 由 5 日改为 3 日（阈值不变） |
| 风险 | `risk_b20_soft` | B20<20% 只禁止入场，不清仓、不触发冷静期 |
| 风险 | `risk_confirm2` | 风险清仓需连续 2 日确认 |
| 风险 | `risk_dd15` | 持仓周期回撤阈值 12% → 15% |
| 组合 | `combo` | 事先声明：B20≥55%+MA20 & 软风险 & 2 日确认 |
| 组合 | `combo_risk2` | 事后拼接：2 日确认 + 回撤阈值 15% |

报告包含：总表（年化 / 回撤 / Calmar / 滞后 / 持有 / 交易次数及相对基线的差值）、
入场明细、风险退出明细、组合与静态基准，以及逐项结论。
组合变体属于事后拼接，存在数据窥探风险，不能直接当作最终参数。

## 7. 自动调度

### 方式一：内置调度器

```bash
python breadth_main.py --mode schedule
```

工作日 18:30（Asia/Shanghai）触发，内部再按 `trade_cal` 判断是否交易日；非交易日不生成信号。

### 方式二：Windows 任务计划程序

1. 任务计划程序 → 创建基本任务 → 每天 18:30；
2. 操作 → 启动程序：
   - 程序：`C:\path\to\python.exe`
   - 参数：`breadth_main.py --mode daily`
   - 起始于：`D:\mystock\solo\etf159531`
3. 勾选「如果任务失败，按以下频率重新启动」，例如每 10 分钟、最多 3 次。

### 方式三：Linux cron

```cron
30 18 * * 1-5 cd /path/to/etf159531 && /usr/bin/python3 breadth_main.py --mode daily >> logs/cron.log 2>&1
```

程序内部已对 TuShare 调用做指数退避重试；数据未发布时最多重试 3 次，仍失败则输出
`DATA_NOT_READY`，不会用上一交易日数据冒充当日数据。

---

## 8. 单元测试

```bash
cd etf159531
python -m pytest tests/test_breadth_universe.py tests/test_breadth_engine.py \
                 tests/test_breadth_risk_report.py tests/test_breadth_backtest.py \
                 tests/test_breadth_improvements.py -q
```

覆盖：宽度与股票池过滤、ST/停牌/上市退市、无未来数据、入场三条件、趋势退出、
风险优先级、冷静期、周期回撤与历史回撤、账户未评估、回放幂等、报告输出，
以及回测模块的净值/回撤/Calmar 口径、持仓周期识别、入场滞后、规则开关对照，
和价格确认、Delta 窗口、风险分层/连续确认等改进实验。

测试使用合成数据，仅用于验证逻辑；正式报告中的数值全部来自真实 TuShare 数据。

---

## 9. 已知边界

- 宽度基于全A股收盘数据，要求当日行情已完整发布；18:30 运行时若接口延迟会输出 `DATA_NOT_READY`。
- 模拟净值使用 159531 未复权收盘收益估算，未计入佣金、滑点、折溢价与现金分红再投资差异。
- 趋势判断标的是中证2000 指数，实际执行标的是 159531 ETF，两者存在跟踪误差。
- 回测验证受样本长度限制（中证2000 指数自 2023-08、159531 自 2023-09-18 起有数据），
  年化指标与 Calmar 由短样本外推，风险清仓次数少时不足以证明规则长期有效；
  结果不含交易成本，且用当日收益近似开盘成交。
- 程序仅用于决策辅助，不构成投资建议，不保证任何收益或回撤水平。
