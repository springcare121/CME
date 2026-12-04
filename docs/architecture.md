# CME 架构说明（P1–P6）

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
- **事务可重入 + rollback-only 语义**（P2 复核后确立）：嵌套 `transaction()` 调用并入最外层事务（no-op）；任一内层块抛异常即把整个外层事务标记为 doomed——即使中间调用方吞掉了异常，最外层退出时也不会提交任何部分写入，而是回滚并抛 `TransactionRolledBackError`。批量导入因此只有两种结局：全部提交，或全部回滚且调用方明确知道失败。
  - 语义边界：服务方法在校验失败（如空内容）时**尚未进入事务块**，没有产生 SQLite 写入，批量导入循环吞掉此类失败后其余行仍可正常提交（受支持的"跳过坏行"模式）；而发生在事务块内部（如主键冲突）的失败必然 doom 整个外层事务。
  - **运行时索引同步回滚**：SMAS 钩子在事务内写索引时会向事务注册 undo 回调；SQLite ROLLBACK 之后按 LIFO 执行，从权威存储重投影该事件（事件已被回滚则清除幽灵投影、若 update 被回滚则恢复旧投影）。运行时索引与 SQLite 不会出现"库里没有、索引里有"的裂缝。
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

### 3.7 Logical Chain Engine：编排层与快照不可变性（P3）

编排方法（create_path_from_events / append_events / reorder_trunk / add_supplement_events / add_path_edges / remove_path_edges / split_path / merge_paths）全部建立在 `PathService.add_version` 之上，遵循规格 5.3 的七步纪律：读当前版本 → 构造候选结构 → 校验节点归属与边合法性 → 新版本快照 → 推进注册表（单事务）→ 旧版本完整保留。没有任何编排操作绕过 `add_version` 直接改结构。

几个关键语义决策：

- **节点是路径成员，版本是引用集**（规格 3.4.7 的直接推论）：节点创建后属于路径，版本快照只是选择引用哪些节点。`split_path` 把节点移出当前版本的引用但节点仍是路径成员；`merge_paths` 把事件带回主干时会**复用已有节点**而非重复建节点（同事件同注释的重复节点本来就违反规格 3.3.4-6）。
- **边不跨路径**（规格 5.4）：split 时端点触及被拆节点的边随节点一起离开结构——跨路径的联系由共享事件与全局关系表达，路径边永远只描述路径内部结构。
- **主干顺序只有 `node_ids`**：reorder_trunk 只改顺序不改集合；任何边的语义都不得隐式覆盖主干相邻顺序（模型层强制，规格 3.4.8-9）。
- **候选转化是显式工作流**（规格 4.7）：expand → unconfirmed 关系（附维度证据）→ 人工/Agent 确认 → confirmed → 才组织进路径。引擎层不提供任何"自动把 SMAS 候选写进路径结构"的捷径。

### 3.8 Cognitive Gap Detector：规则化检测与缺口生命周期（P4）

缺口检测是确定性规则引擎，不是 LLM 自由解读路径。分层与职责：

- **规则注册表（`core/detection/rules.py`）**：四类 MVP 规则的完整元数据（ID / 版本 / 触发条件 / 输入 / 输出 / 正例 / 反例 / 边界行为 / 初始状态 / 确认问题）。规则与结果分离——规则升级 bump `rule_version`，同一存储在 1.0 与 1.1 下的结果差异可归因到规则变化，而非认知内容变化。
- **检测器（`core/detection/detector.py`）**：纯函数式执行——`candidates(store, rules, window, now)` 输出冻结的 `GapCandidate` 列表（key 三元组 = rule_id + rule_version + trigger_signature）。无写入，`now` 由调用方注入；同输入必同输出（可复现性是规格 6.6 的硬要求）。
- **服务层（`GapService`）**：候选持久化 + 生命周期状态机 + `recheck` 对账（created / still_present / auto_resolved）。auto-resolve 只处理**当前规则版本**产生的记录——旧版本的记录不会被本次运行误判为"触发条件已消失"，规则升级的审计线索完整。
- **存储（`gaps` 表）**：`UNIQUE (rule_id, rule_version, trigger_signature)` 是去重契约的数据库兜底——同一规则版本内一个触发条件永远只有一个 gap 记录（含 dismissed/resolved），人类决定因此永不复活。

关键语义决策：

- **缺口状态 ≠ 事实状态**：confirm / dismiss / defer / resolve 只改 gap 自己的记录，指向的事件、关系、路径版本一律不动。检测到矛盾只说明"存在待处理的冲突记录"，不说明谁对谁错。
- **gap 处理的闭环**：Unresolved Question → Agent 用 `confirmation_question` 追问 → 用户新判断存为普通 CognitiveEvent → 用户/Agent **显式**建 responds_to 关系（或更新路径版本）→ 重检显示 `auto_resolved`。缺口处理能产生新认知，但记忆的一切变化都经既有写路径发生。
- **时间窗是参数不是常量**：GAP-004 的验证窗口由调用方传入（`assumption_window_days`），不硬编码——不同 Agent、不同复盘节奏可以有不同配置。
- **规则边界由实现保证并由测试锁定**：GAP-001 的元数据声明 superseded 决策不触发，检测器对事件 lifecycle 显式过滤；GAP-003 未确认的 contradicts 只产生 `suggested`——立场差异本身尚待验证，先按候选处理。

## 4. 后续阶段预留的扩展点

| 预留 | 位置 |
| --- | --- |
| 情境对象（P2/P4） | `ctx_` 前缀已在 ID 规范中预留 |
| ~~导入批次（P5.4）~~ 已落地 | `import_batches` 表（schema_version=4）记录每次导入的策略/计数/问题清单，失败也审计；导入后 `smas.rebuild()` 同步索引 |
| 索引性能（P2+） | MVP 全量重建已满足 10k 规模（见 README 基准）；更大规模可考虑 WAL + 批量事务写、posting list 持久化镜像加速启动 |

## 5. 接口层架构（P5）

### 5.1 包结构与共享层

```
src/cme/interfaces/
    common.py      # 共享序列化（dump_jsonable）+ 错误归一化（error_payload/_code_for）
    cli.py         # typer CLI：协议转换层（+ main() 的统一错误 envelope）
    http_api.py    # FastAPI：create_app(db) 工厂 + 全局锁
    mcp_server.py  # FastMCP：create_mcp_server(db) 工厂，stdio 传输
```

三个接口都只依赖 `cme.engine` 门面（服务层），并复用 `common.py` 的同一套序列化与错误映射——「同一操作，同一结果，同一错误」由共享层结构保证，而非靠三个入口各自实现。

### 5.2 单一写入口是可执行约束

`tests/architecture/test_layering.py` 用 AST 检查强制执行：

- `cme.interfaces` 的任何模块不得导入 `cme.storage`（repositories / sqlite）；
- 不得导入 `sqlite3`；
- CLI/HTTP/MCP 只能通过 `CognitiveMemoryEngine` 的服务门面完成写入。

批量导入不是绕过服务层的特殊通道：`ImportService` 只做编排（解析、冲突判定、引用重映射、审计），实际写入全部调用各 Service 的 `import_*` 通道方法（`import_anchor` / `import_event` / `import_relation` / `import_path` / `import_node` / `import_version` / `import_gap`），这些通道与正常写路径共享同一套校验、唯一性与 SMAS 同步（undo 契约），区别仅在于 ID/时间戳/状态按导出快照原样保留（数据还原语义，不重算派生字段）。

### 5.3 接口进程模型

- **CLI**：每次调用构造短生命周期 engine，进程退出即关闭；错误 envelope 由 `main()` 统一渲染（exit 1 + stderr JSON）。
- **HTTP**：进程内单个长驻 engine；写端点经进程级互斥锁串行化（单写者语义与 SQLite 事务一致）；`lifespan` 管理 engine 的打开与关闭；SQLite 连接以 `check_same_thread=False` 打开，串行性由锁保证。
- **MCP**：stdio 传输，每会话独立 engine；工具失败时 SDK 将共享 envelope 包进 `ToolError`（`isError=true`），JSON 完整保留。

### 5.4 跨接口一致性测试

`tests/integration/test_interface_consistency.py` 对同一业务动作断言四路等价：

1. engine（服务层直调）、CLI（真实子进程，验证 `main()` 的 envelope 渲染路径）、HTTP（ASGI TestClient）、MCP（SDK 内存传输）；
2. 结果等价：同一操作返回字段集合一致、ID 前缀一致、结构一致；
3. 错误等价：duplicate/not_found/validation/reference_integrity 在四个入口产生同一 `error.code`（HTTP 附带对应状态码，CLI exit 1，MCP isError=true）；
4. 回滚等价：经 HTTP 的失败写入不留下部分状态（SMAS 与 store 一致），经 HTTP 的批量导入与 engine 侧遵守同一 rollback-only 契约（test_data_management.py 覆盖完整矩阵）。


## 6. CME Skill 与 Agent Runtime（P6）

### 6.1 分层职责（Agent-independent 的架构基础）

| 层 | 职责 | 仓库位置 |
| --- | --- | --- |
| CME Core | 保存、发现、组织、检测认知记忆 | `src/cme/` |
| MCP Server | 标准化的能力调用接口 | `src/cme/interfaces/mcp_server.py` |
| CME Skill | 指导 Agent 何时调用、如何组合调用、如何解释结果 | `skill/cme-memory/` |
| Agent Runtime | 对话、推理、定时任务、用户交互 | `examples/`（参考实现） |
| Human | 认知确认、判断与记忆修改的最终决定权 | — |

Skill 不是引擎逻辑、不是庞大系统提示词，而是**可执行的工作方法**：五类行为纪律（记录完整性 / 候选≠事实 / 路径三种顺序区分 / 复盘呈现而非填补 / Gap 回答回流），每条纪律在 SKILL.md 落为「何时触发 → 调什么 → Agent 义务 → 红线」四段式协议，细则在 `references/` 六份文档。

### 6.2 Agent Runtime 可替换性（验收场景）

`examples/` 提供两种运行时的最小参考实现，连接同一 CME 实例：

- **interactive_agent.py**（对话式）：MCP stdio 通道；逐字记录用户推理链（含背景/依据/疑问），复盘呈现缺口供用户思考，用户回答作为新事件回流并以显式确认建关系；
- **automation_agent.py**（自动化）：HTTP 通道；面向定时任务——recheck 出缺口后生成复盘提示简报（含证据与 confirmation_question），可挂 cron。

`tests/e2e/test_runtime_swap.py` 是可替换性的可执行证明，五个验收点：

1. 两 Runtime（MCP + HTTP）读取同一套认知记忆；
2. 一方创建的事件（含结构化 source 溯源），另一方通过 SMAS 发现并正确解读；
3. 一方创建的路径版本，另一方继续演进（v1 快照两方读取一致、v2 由另一方追加产生）；
4. 自动化方发现的 Gap，交互式方查看证据、以用户回答闭合（回答事件 + confirmed responds_to 关系 + recheck 消解）；
5. **更换 Runtime（CLI 全量导出重导入模拟换库重启）后数据与核心业务规则完全不受影响**：全对象往返一致、SMAS 重建后等价、关系确认状态/Gap 生命周期保留。

第 5 点是 Agent-independent 的核心证明：Agent 可以更换，认知记忆不失去连续性——因为纪律与数据都在引擎与 Skill 里，不在任何特定 Runtime 的实现里。

### 6.3 确认边界（v1.0 Core 冻结前的最后一次锐化）

用户验收指出：`confirmed_by_user` 布尔参数无法阻止 Agent 在无用户确认时传 true——「Agent 判断这条关系合理」与「用户已经明确确认」必须是两个层次。v1.0 落地为可执行约束：

- **创建永远 unconfirmed**：`create_relation`（MCP）不再接受任何确认标志；HTTP/CLI/引擎层一致。
- **确认是单一人-专属写路径**：`RelationService.confirm(relation_id, *, confirmed_by, note)`。`confirmed_by` 必填且语义上记录**实际确认的人**（模型注释 + Skill 红线 + 测试三重强制）；通用 `update_relation` 的可变字段集移除 `confirmation_status`，传入即抛错——Agent 无法通过任何通用通道走私自己的判断。
- **确认来源持久化**：`confirmed_by` / `confirmed_at` 随关系存储（SCHEMA_VERSION=5，含 v4 库自动迁移）、导出导入保留——审计链是认知记录的一部分。
- **验证矩阵**：service 边界 4 测试（缺确认人/重复确认/PATCH 走私/持久化）+ HTTP 2 断言 + MCP 两步协议测试 + e2e 两步确认 + 往返保留断言。

### 6.4 Skill 视角反哺的接口补全

P6 写 Skill 与 e2e 的过程暴露并修复了两个 P5 接口缺口（Skill 是接口语言的有效验证器）：

- **MCP `create_relation` / `confirm_relation`**：纪律要求「关系建立需显式确认」，但工具集原先没有建立关系的入口；补充后创建永远 unconfirmed、确认是单一人-专属步骤（`confirmed_by` 必填记录实际确认人），通用更新通道不再能改 `confirmation_status`；
- **CLI `gap list`**：api.md 已承诺但实现遗漏，被 e2e 场景抓住；同样补上 `create_event` 的结构化 source（`source_type`/`source_id`），使对话记录与定时产出可审计区分。
