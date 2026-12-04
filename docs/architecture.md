# CME 架构说明（P1 + P2）

## 1. 分层结构

```
              ┌────────────────────────────────┐
              │  P5: CLI / HTTP / MCP          │  ← 只做协议转换，不写业务规则
              ├────────────────────────────────┤
              │  CognitiveMemoryEngine         │  ← 门面：组装存储 + 服务 + SMAS 索引
              ├────────────────────────────────┤
              │  services/  业务规则层          │  ← 唯一写入口：校验、不可变性、事务
              ├──────────────────────────┬─────┤
              │  smas/  运行时关联空间(P2) │索引hook↑ 服务层写成功后同步更新
              │  （posting list，可重建）  │     │
              ├──────────────────────────┴─────┤
              │  repositories/  持久化层       │  ← SQL 全部在这里，无业务规则
              ├────────────────────────────────┤
              │  models/  数据模型层            │  ← Pydantic 校验，结构约束
              └────────────────────────────────┘
                        ↓
                  SQLite 单文件库（唯一事实存储）
```

依赖方向严格自上而下；模型层不依赖存储，存储不依赖服务。SMAS 运行时索引是 SQLite 事实的**可丢弃缓存**：写入时由服务层增量维护，任何时候可以从 SQLite 完整重建（规格 4.6）。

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
| 事件与维度的关联 | `events` + `event_anchors` + `context` 列 | SMAS 运行时索引只是其投影，无独立事实 |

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

### 3.6 SMAS：持久化数据与运行时索引的分离（P2）

- **运行时结构**：内存中 `posting_list[(dimension, value)] -> set[event_id]`（规格 4.3 MVP 形态），反向表 `event_id -> dimension keys` 支持单事件 O(维度数) 的增量更新。
- **维度模型**：`anchor:<anchor_type>`（按锚点类型分桶，这使 domain/role/scenario/topic 成为互相独立又可组合的轴）、`event_type`、`source_type`、`context:<key>`（仅结构化离散值；自由文本永不做基础哈希键，规格 4.2-B/D）。时间戳不做维度（高基数，规格 4.2-C），由查询层过滤。
- **两阶段查询**（规格 4.5）：Phase 1 在 posting list 上做 AND/OR/NOT 集合运算产出候选与命中维度；Phase 2 用时间窗口、生命周期、结构化情境过滤并按命中维度数排序。哈希入口查找是平均 O(1)，但整个查询的成本由集合交并的实际命中规模决定，不得宣称"SMAS 查询 O(1)"（规格 14.3）。
- **增量与重建等价**：`EventService` 写成功后调用 `index_event`/`deindex_event` 增量维护；`SmasService.rebuild()` 从 SQLite（`events` + `event_anchors` + `anchors` 轻量投影，不装配完整模型）全量重建。测试用 snapshot 对比证明两条路径产生完全一致的索引（规格 4.6 可重复性）。引擎打开时自动重建。
- **发现的边界**（规格 4.7）：`expand` 按共享维度数为种子事件发现候选关联——它能找到不共享任何 topic、但在领域/角色/场景/认知类型多维交叉的事件；但它**只返回候选与命中维度证据**，绝不写关系表。确认是独立的显式步骤（`RelationService.create_relation`）。

## 4. 后续阶段预留的扩展点

| 预留 | 位置 |
| --- | --- |
| 逻辑链引擎（P3） | `PathService.add_version` 是所有结构变更的底座；分支/汇聚/重排在其上叠加 |
| 缺口对象（P4） | `gap_` 前缀已预留；Gap Detector 规则可复用 SMAS 候选生成做输入 |
| 情境对象（P2/P4） | `ctx_` 前缀已在 ID 规范中预留 |
| 导入批次（P5.4） | `imp_` 前缀已预留；导入后调用 `smas.rebuild()` 即可同步索引；`schema_version`（PRAGMA user_version）为后续迁移做准备 |
| 索引性能（P2+） | MVP 全量重建已满足 10k 规模（见 README 基准）；更大规模可考虑 WAL + 批量事务写、posting list 持久化镜像加速启动 |
