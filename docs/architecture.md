# CME 架构说明（P1）

## 1. 分层结构

```
              ┌────────────────────────────┐
              │  P5: CLI / HTTP / MCP      │  ← 只做协议转换，不写业务规则
              ├────────────────────────────┤
              │  CognitiveMemoryEngine     │  ← 门面：组装存储 + 服务
              ├────────────────────────────┤
              │  services/  业务规则层      │  ← 唯一写入口：校验、不可变性、事务
              ├────────────────────────────┤
              │  repositories/  持久化层   │  ← SQL 全部在这里，无业务规则
              ├────────────────────────────┤
              │  models/  数据模型层        │  ← Pydantic 校验，结构约束
              └────────────────────────────┘
                        ↓
                  SQLite 单文件库
```

依赖方向严格自上而下；模型层不依赖存储，存储不依赖服务。

## 2. 单一事实来源（核心设计决策）

| 事实 | 唯一存放处 | 说明 |
| --- | --- | --- |
| 事件的原始内容 | `events.raw_content` | 一经创建不可修改（不可变身份字段） |
| 锚点的定义 | `anchors` | 事件只引用 `anc_` ID，不复制语义 |
| 事件间的全局演进关系 | `event_relations` | 含 supersedes；`supersedes_event_ids` 是创建时的输入镜像，读取时从关系表重建 |
| 路径主干顺序 | `path_versions.node_ids`（按版本快照） | `path_edges` 中不允许出现与主干相邻对同向/反向重复的边 |
| 路径的补充节点 | `path_versions.additional_node_ids` | 通过 branches_to / converges_to 边挂到主干 |
| 路径内部关系 | `path_versions.path_edges` | 只描述版本内节点间的边，不定义主干顺序 |
| 路径的完整历史 | `path_versions`（版本快照，只增不改） | 修改路径 = 新增版本快照，永不覆盖旧版本 |

## 3. 关键机制

### 3.1 事件不可变与 supersedes 镜像

- `raw_content`、`event_type`、`source`、`occurred_at`、`recorded_at`、`supersedes_event_ids` 属于身份字段，创建后不可更新；强行更新抛 `ImmutableError`，提示创建 superseding 事件。
- 修正通过新事件的 `supersedes_event_ids` 完成。创建该事件时在**同一事务**内完成三件事：
  1. 写入新事件；
  2. 把被取代事件的 `lifecycle_status` 置为 `superseded`；
  3. 在关系表写入 `system` 来源、`confirmed` 状态的 `supersedes` 关系（幂等镜像）。
- 手动通过 `RelationService.create_relation(relation_type="supersedes", ...)` 创建 supersedes 关系被拒绝——一个事实只有一条写路径。

### 3.2 路径版本快照

- 节点（`PathNode`）只是"某事件在某路径中的一个引用"，可被多个路径、同一路径多次（不同解释）引用。
- `PathVersion` 是路径在某一时刻的完整结构快照：主干序列 + 补充节点 + 关系边 + 注释。快照**只增不改**（Repository 不提供 update）。
- `LogicalPath.current_version` 指向最新快照；`add_version` 在一个事务内完成快照插入与版本号推进，保证注册表永远指向存在的快照。
- 节点一旦进入任何快照，其 `chain_annotation`（解释）即冻结——修改解释 = 新节点 + 新版本。

### 3.3 ID 设计

- 所有跨系统引用的 ID 都是 `前缀 + ULID`（Crockford base32，26 字符），前缀让 ID 自带类型语义，肉眼可校验（`evt_` / `anc_` / `nd_` / `pth_` / `pv_` / `pe_` / `rel_`）。
- ULID 在进程内通过锁保证单调递增，按字符串排序即按时间排序。
- 禁止使用数据库自增 ID 做跨系统引用；`rel_` 为本项目补充前缀（规格要求关系为核心可导出对象，但未在 8.1 中分配前缀）。

### 3.4 事务与错误映射

- 写操作用 `BEGIN IMMEDIATE` 串行化写事务，避免 SQLite 升级锁死锁。
- sqlite `IntegrityError` 在 Repository 基类统一映射：外键违例 → `ReferenceIntegrityError`，UNIQUE 违例 → `DuplicateError`，CHECK 违例 → `CMEValidationError`，其余 → `StorageError`。
- 错误层次全部继承 `CMEError(message, code)`，上层接口可以按异常类型做差异化处理。

### 3.5 服务层为唯一写入口

- CLI / HTTP API / MCP Server（P5）必须调用 services，不允许各自实现业务规则（约束 15.2-11）。
- 所有"业务规则"（不可变性、引用完整性、重复检查、结构约束）都在 services + models 两层完成，Repository 只做存取。

## 4. P1 之外预留的扩展点

| 预留 | 位置 |
| --- | --- |
| SMAS（P2） | `EventService.search_events` 是 P1 的基础检索，P2 换成 posting list 实现；`event_anchors` 表的按锚点索引结构直接可复用 |
| 逻辑链引擎（P3） | `PathService.add_version` 是所有结构变更的底座；分支/汇聚/重排在其上叠加 |
| 情境对象（P2/P4） | `ctx_` 前缀已在 ID 规范中预留 |
| 缺口对象（P4） | `gap_` 前缀已预留 |
| 导入批次（P5.4） | `imp_` 前缀已预留；`schema_version`（PRAGMA user_version）为后续迁移做准备 |
