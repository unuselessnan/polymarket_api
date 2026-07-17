# Polymarket 足球盘口分析

一个面向 Polymarket 足球赛事的本地数据分析仪表盘。应用包含单场盘口分析和多赛事精确比分策略回测，并使用官方 CLOB 一分钟历史价格。

默认示例是 2026 世界杯 Brazil vs. Norway：`gameId=90086997`。

## 功能

- 通过 Gamma API 解析比赛并合并 `game_id`、`parent_event_id` 关联事件。
- 支持无 gameId 的角球、球员等子事件回溯到主比赛。
- 按关联事件组和 `sportsMarketType` 筛选盘口。
- 通过 CLOB `/batch-prices-history` 每批加载最多 20 个 token，只请求开赛前一小时至官方终场时间，保留官方时间点且不插值。
- 默认显示“具体比分”的全部 17 条主结果曲线，可全选、清空、反选、仅显示或屏蔽指定盘口。
- 支持主结果/反向结果切换；价格以 0–100% 隐含概率展示。
- 横轴转换为 Asia/Shanghai 时区，范围固定在开赛前一小时至官方终场，并标记开赛与结束时刻。
- 已结束比赛长期缓存；进行中比赛约 55 秒缓存并每 60 秒刷新。
- 单批历史失败不会阻断其他曲线，页面会显示失败或无历史原因。
- 动态发现世界杯、英超、欧冠等足球赛事，支持单赛事、多赛事、整赛季和自定义日期回测。
- 回测每场等额买入 1-0 与 0-1 Yes 盘口，默认赛前 60 分钟入场，两个比分可分别设置止盈百分比。
- 使用本地 SQLite 持久缓存比赛和价格点；已完整结束的比赛冻结复用，进行中比赛在策略页打开时每 60 秒增量更新。
- 展示合并指标、按赛事统计、累计盈亏曲线、逐场交易明细和数据排除原因。

## 安装

需要 Python 3.11 或更高版本，无需 Polymarket API 密钥。

```powershell
python -m pip install -e ".[dev]"
```

## 运行

```powershell
python -m streamlit run src/polymarket_dashboard/app.py
```

浏览器打开 Streamlit 给出的本地地址，保留默认输入 `90086997`，点击“加载比赛”。也可以输入：

- Event ID，例如 `654615`
- gameId，例如 `90086997`
- 事件 slug
- `https://polymarket.com/event/{slug}` 形式的赛事 URL

纯数字同时匹配到不同 Event ID 与 gameId 时，页面会要求选择目标比赛。

页面顶部可切换“单场盘口”和“策略回测”。策略回测的基本流程是：

1. 选择一个或多个足球赛事。
2. 选择整赛季或自定义日期区间。
3. 设置每个比分的投入金额，以及 1-0、0-1 各自的止盈百分比。
4. 点击“同步并回测”。之后调整金额或止盈参数只会读取本地缓存重新计算，不会重新下载历史。

300% 止盈表示目标价是买入价的 3 倍，例如 0.10 买入、0.30 卖出。未触发止盈的盘口持有至官方 0/1 结算。回测不包含手续费、点差和滑点，因此页面结果均标记为理论毛收益。

## 使用说明

- “盘口组”默认选择具体比分；多类型组默认选择成交量最高的市场类型。
- “主结果”对应 Gamma 返回的第一个 outcome，通常是 Yes、Over 或第一支球队；“反向结果”对应第二个 outcome。
- 多选框支持搜索。Plotly 图例单击隐藏一条曲线，双击隔离一条曲线。
- 图表默认使用鼠标左键水平拖动；滚轮缩放后，点击图表可用 `← / →` 按当前可见跨度的 10% 平移，且不会越过数据窗口边界。
- 图表使用官方一分钟数据，缺失时间点保持缺失，不生成替代价格。
- 图表下方的明细表包含 Market ID、盘口类型、outcomes、成交量、当前/最终概率、状态与历史数据情况。
- 策略缓存默认保存在 `data/polymarket_cache.sqlite3`。关闭页面后数据仍保留；进行中的比赛会在下次打开策略页时补齐缺口。
- 未结束或尚未完成盘口结算的比赛不会进入策略汇总。

## 测试与检查

```powershell
python -m pytest -q
python -m ruff check .
```

项目测试覆盖标识解析、数字歧义、子事件回溯、盘口去重、outcome-token 映射、20 token 分批、重试与部分失败、SQLite 持久缓存、增量同步、策略盈亏计算、图表时区/概率/生命周期，以及 Streamlit 主要交互。

## 数据来源

- [Polymarket API 文档](https://docs.polymarket.com/cn/api-reference/introduction)
- [Gamma API](https://gamma-api.polymarket.com/)
- [CLOB 批量价格历史](https://docs.polymarket.com/api-reference/markets/get-batch-prices-history)

本项目只读取公开数据，不包含交易、钱包或下单。赛事与历史价格只持久化到本机 SQLite，不上传用户数据。
