# SX Bet 精确市场链接设计

## 目标

跨平台分析中的 SX Bet 链接必须打开 `sx.bet` 官方投注页面，并直接定位到当前结果行对应的赛事、盘口类型和市场哈希。表格、合并 CSV 与逐档成交明细继续复用同一个 `market_url`，不分别拼接地址。

## 已验证的官方路由

SX Bet 当前官网接受以下路由：

```text
https://sx.bet/soccer/{league_slug}/{bet_group}/{event_id}/{target_market}/{market_hash}
```

其中：

- `league_slug` 由官方 `leagueLabel` 小写化并将空格替换为连字符；非 ASCII 字符按 URL 路径编码。
- 1X2 使用 `bet_group=1X2`，主胜、平局、客胜分别使用 `TEAM_ONE_1X2`、`TIE_1X2`、`TEAM_TWO_1X2`。
- 大小球使用 `bet_group=game-lines` 与 `target_market=OVER_UNDER`。
- 亚洲让球使用 `bet_group=game-lines` 与 `target_market=SPREAD`。
- `event_id` 使用官方 `sportXeventId`，`market_hash` 使用官方 `marketHash`。

官网已用一个当前足球市场验证：携带大小球市场哈希的地址会选择对应的 2.5 档位，而不是仅打开赛事或联赛首页。

## 实现边界

在 SX Bet 目录解析层增加一个小型 URL 构造函数。它只消费同一条官方市场记录以及解析后得到的 proposition，不发起额外请求，也不改变比赛匹配、订单簿、资金分配或分类逻辑。

`CanonicalMarket.market_url` 改为完整官网深链。现有数据流会自然把它传递到订单簿、分析结果、页面表格、CSV 和明细按钮，因此前端无需单独修补。`CanonicalEvent.market_url` 改为对应联赛入口，避免继续保留无信息量的官网首页地址。

若缺少构造精确链接所需的官方字段，解析层沿用现有严格校验：缺少市场哈希或无法识别 proposition 的市场不进入目录；缺少联赛标签时只回退到 SX Bet 足球入口，不伪造联赛路径。

## 测试与验收

先修改发现层单元测试，使其要求三类盘口分别生成完整 `sx.bet` 深链，并确认旧实现因返回 `api.sx.bet` 而失败。实现后运行发现层与跨平台聚焦测试、完整 `pytest`、Ruff 和差异检查。

最终重启本地服务，重新分析后确认页面、CSV 和详情均收到同一官网地址；再用一条只读官方 API 市场记录核对生成路径包含正确的 `sportXeventId`、目标市场类型与 `marketHash`。
