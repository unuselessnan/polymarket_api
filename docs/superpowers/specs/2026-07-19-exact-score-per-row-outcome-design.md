# 准确比分逐行 Yes/No 方向设计

## 目标

策略回测页的 17 个准确比分配置行使用统一三列布局：`比分勾选｜方向｜止盈百分比`。每个比分都有独立的 `Yes/No` 单选控件，默认 `Yes`，也可选择该市场的官方 `No` outcome。所有行的列宽、控件起点和垂直位置一致。

本功能只调整策略回测页；单场盘口页现有的全局“结果方向”与曲线多选保持不变。

## 交互与状态

- 在比分列表上方显示一次列标题“比分 / 方向 / 止盈（%）”。
- 标题行和每个比分行都使用 `st.columns([1.0, 1.4, 3.0], vertical_alignment="bottom", gap="medium")`。第一列保留现有勾选框，第二列放横向 `Yes/No` 单选并隐藏逐行标签，第三列放止盈输入。
- 17 行的方向初始值全部为 `Yes`。Streamlit rerun、勾选切换及止盈修改不重置方向。
- 未勾选的比分不参与同步或回测，但其方向和止盈值保留在本次会话中；再次勾选时继续使用保留值。
- 页面文案明确：方向选择决定使用 Gamma `outcomes` 中匹配标签的官方 CLOB token；止盈仍验证同一 token 的真实 SELL 成交。

## 数据模型与数据流

- 新增 `OutcomeLabel = Literal["Yes", "No"]`；`BacktestConfig.selected_outcomes` 使用 `(score, outcome)` 元组序列。值只允许 `Yes` 或 `No`，比分不得重复且必须属于 `selected_scores`。为兼容已有调用，未显式列出的已选比分按 `Yes` 处理；UI 构造配置时为每个已选比分显式传入当前方向。
- 同步范围键加入 `比分:方向`，切换任一已选比分的方向后必须重新从官方 API 同步，不能复用另一 outcome 的会话数据。
- 将仅支持 Yes 的 outcome 查找改为大小写无关的通用查找：每个请求的标签在 Gamma `outcomes` 中必须恰好匹配一次，且对应 `clobTokenIds` 可用；失败必须显示到页面。
- CLOB 历史、Data API SELL 成交、结算价格都使用所选 outcome 的同一个官方 token/index。`No` 不由 `1 - Yes` 推导，也不从 Yes 历史替换。
- `MarketBacktestData`、`LegResult` 和 `ScoreSummary` 增加 `outcome_label`。结果表新增“方向”列，逐场明细和图表标题显示“比分 + Yes/No”，避免把 No 腿误认为 Yes 腿。
- 其余数据契约不变：`fidelity=1`、官方时间戳、同一 UTC 分钟保留最后点、中性价剔除并计数、缺分钟断线、进场分钟不得借价、止盈只认所选 token 的真实 SELL、数据只保留在 Streamlit 会话。

## 文档与兼容性

- 更新 `AGENTS.md` 的准确比分 token 规则：每条准确比分序列必须使用 UI/配置所选的官方 `Yes` 或 `No` outcome token，默认 `Yes`；禁止合成 No 价格。
- 更新 README 的策略行、默认方向、成交验证和结果字段说明。
- 不新增数据库、缓存表或 API 请求来源；现有未传 outcome 的代码路径继续使用 Yes，保持旧行为。

## 测试与验收

- UI 测试确认 17 行结构均为 `checkbox + radio + number_input`，列标题与固定列比例一致，全部 radio 默认 Yes，单独切换 No 后跨 rerun 保留。
- 配置测试覆盖默认 Yes、显式 No、重复比分、未知比分、非法 outcome；同步范围键在方向变化时不同。
- 同步测试覆盖 Gamma 返回 `Yes/No` 或 `No/Yes` 两种顺序，验证选中的 token、settlement index、历史和成交 asset 都一致；缺失或重复 outcome 时明确失败。
- 回测测试覆盖 No 腿的赛前进场、止盈 SELL、结算赢/输和汇总方向字段；Yes 现有行为全部回归。
- 页面测试确认结果表和明细图可区分同一比分的 Yes/No，方向切换后必须重新同步。
- 运行完整 `pytest` 与 Ruff，并用官方 API 对 Brazil vs. Norway 的一个准确比分 No token 做真实数据验收；API 失败不得静默回退。
