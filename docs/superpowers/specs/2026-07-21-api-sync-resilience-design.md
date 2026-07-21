# 官方 API 同步韧性设计

## 背景与根因

世界杯近一年回测会同时启动最多 72 个比赛任务。终场归档未命中时，每个任务会依次请求多个 Data API 盘口成交；共享 HTTP 客户端因大量并发请求出现 `PoolTimeout`、`ConnectTimeout` 和 TLS EOF。归档服务把这些错误包装为 `ArchiveCollectionError`，而聚合线程直接调用 `future.result()`，使任意一场归档失败中断整个数据集。

## 目标

- 保留 72 个比赛任务的并发能力，避免降低本地归档命中和轻量任务的吞吐。
- 将单个 `DataApiClient` 的实际在途请求限制为 8 个，重试和退避也占用限额，防止重试风暴。
- 终场比赛归档收集失败时，不写部分分区、不回退损坏数据、不让该场参与回测，但继续处理其余比赛。
- 页面明确显示失败比赛数量和原因；进度按实际完成或失败的任务推进。
- Gamma 赛事目录等无法建立完整比赛集合的全局错误继续终止同步。

## 方案选择

采用“按 API 限流 + 归档单场失败隔离”。相比把全部 worker 降到 8，它不会拖慢归档命中；相比把同步重构为多阶段流水线，它的状态面更小，并直接修复已复现的 Data API 饱和点。

## 设计

### Data API 并发门

`DataApiClient` 新增默认并发上限 8，并允许构造函数注入正整数供测试。每次 `_get` 从第一次请求到最终成功或失败都持有同一个 `BoundedSemaphore`。分页请求逐页获取限额，不会永久占用一个槽位；单页内部的重试与 `Retry-After` 退避保持在槽位内。

### 单场失败隔离

`StrategyDataService.fetch_dataset` 保留 future 到 `_MatchSyncJob` 的映射。future 抛出 `ArchiveCollectionError` 时，主线程生成失败记录并继续；其他异常仍按现有全局失败契约抛出。失败场次不进入 `StrategyDataset.matches`，所以不会进入分配、盈亏或汇总计算，且归档服务的全有或全无写入契约不变。

`SyncReport` 新增 `failed_matches` 和不可变的 `match_failures`。失败消息只包含比赛标题与异常文本，不包含 token 或 condition ID。`match_failed` 进度事件计入完成数，最终进度到达 100%。页面将失败比赛加入同步摘要和官方 API 错误提示。

### 数据与错误契约

- CLOB 历史质量过滤、官方 outcome-token 映射和成交 BUY 执行证明语义不变。
- 归档收集异常不生成正式分区；已存在的校验通过分区继续优先读取。
- 低质量 token 仍按 token 排除；本设计新增的是 API 无法完成整场正式归档时排除整场。
- Gamma 比赛列表、赛事目录或非归档 worker 异常仍终止整次同步，以免把不完整元数据当作完整数据集。

## 验证

- Data API 并发测试用真实线程和受控响应记录最大在途数，证明不超过构造上限。
- 策略同步测试让一场归档抛出 `ArchiveCollectionError`，证明其余比赛完成、失败场不在数据集、报告和进度可见。
- 保留 Gamma 详情致命错误中断同步的回归测试。
- 页面测试证明失败比赛计入摘要及错误提示。
- 最终运行完整 `python -m pytest -q` 与 `python -m ruff check .`，合并后在 Chrome 重跑世界杯近一年 `1-1 / Yes / 300%`。
