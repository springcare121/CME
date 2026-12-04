# CME 数据模型（P1）

## 1. ID 规范

| 前缀 | 对象 | 说明 |
| --- | --- | --- |
| `evt_` | 认知事件 CognitiveEvent | |
| `anc_` | 全局锚点 GlobalAnchor | |
| `nd_` | 路径节点 PathNode | |
| `pth_` | 路径 LogicalPath | |
| `pv_` | 路径版本 PathVersion | |
| `pe_` | 路径边 PathEdge | |
| `rel_` | 事件关系 EventRelation | 本项目补充前缀（规格 8.1 未分配） |
| `ctx_` | 情境对象（预留） | P2/P4 使用 |
| `gap_` | 认知缺口（预留） | P4 使用 |
| `imp_` | 导入批次（预留） | P5.4 使用 |

- ID 体为 26 字符 ULID（Crockford base32），进程内单调递增。
- 校验规则：前缀必须匹配对象类型；体只允许 `[A-Za-z0-9][A-Za-z0-9_-]*`；空体非法。
- 任何 API 层面接收外部 ID 时都做前缀校验（抛 `InvalidIDError`）。

## 2. GlobalAnchor（全局锚点，规格 3.1）

语义身份对象：表示"同一个概念"，全库复用；事件与节点通过 ID 引用。

| 字段 | 类型 | 约束 |
| --- | --- | --- |
| `anchor_id` | `anc_` ID | |
| `anchor_type` | 枚举 | domain / role / topic / concept / method / scenario / organization / project / source |
| `name` | str | 非空；`(anchor_type, name)` 全库唯一 |
| `definition` | str? | 定义说明 |
| `aliases` | list[str] | 无空串、无重复 |
| `parent_anchor_ids` / `related_anchor_ids` | list | `anc_` 前缀校验、拒绝重复、禁自引用；创建/更新时校验存在性 |
| `status` | 枚举 | active / deprecated |
| `created_at` / `updated_at` | datetime | |

业务规则：
- 重命名时旧名自动追加进 `aliases`（保追溯）。
- 同名同类型重复创建抛 `DuplicateError`（提示用 aliases 承载别义）。

## 3. CognitiveEvent（认知事件，规格 3.2）

| 字段 | 类型 | 可变 | 约束 |
| --- | --- | --- | --- |
| `event_id` | `evt_` ID | 否 | |
| `event_type` | 枚举 | 否 | observation / question / assumption / insight / judgment / decision / action / feedback / reflection / revision / evidence / unknown |
| `raw_content` | str | **否** | 非空；记忆的原始事实，永不篡改 |
| `normalized_content` | str? | 是 | 归一化表述 |
| `source` | SourceInfo | 否 | `source_type` 非空，默认 `user_input`（推荐取值见下） |
| `occurred_at` / `recorded_at` | datetime | 否 | occurred_at 可显式指定；recorded_at 默认当前时间 |
| `anchor_ids` | list | 是 | `anc_` 前缀校验、拒绝重复、存在性校验；顺序保留 |
| `context` | dict | 是 | 自由情境信息 |
| `lifecycle_status` | 枚举 | 是 | active / superseded / retracted |
| `validation_status` | 枚举 | 是 | unverified / supported / rejected / inconclusive；judgment、assumption 默认 unverified |
| `stance` | 枚举 | 是 | positive / negative / neutral |
| `supersedes_event_ids` | list | **否** | 创建时输入；`evt_` 前缀校验、拒绝重复、禁自引用 |
| `created_at` / `updated_at` | datetime | | |

业务规则：
- 身份字段更新抛 `ImmutableError`；修正 = 创建 revision 类新事件 + supersedes。
- 创建 superseding 事件时，单事务内：目标事件 `lifecycle_status → superseded`；关系表写入 `supersedes`（source=system, confirmed）镜像。
- 读取事件时 `supersedes_event_ids` 从关系表重建（单一事实来源）。

**source_type 推荐取值**（自由字符串 + 约定清单，保证可追溯与可信度分析；不设枚举以保留扩展空间）：

| source_type | 语义 |
| --- | --- |
| `user_input` | 用户在对话中的直接表达（默认） |
| `chat_message` | 对话消息（`source_id` 定位会话/发言人） |
| `cron_job` | Agent 定时生成的产出（复盘提示等） |
| `document_reference` | 外部文档引用 |
| `business_system` | 业务系统中的记录 |
| `imported_material` | 用户主动导入的历史材料 |

来源结构化是数字记忆空间的审计基础：对话记录与自动化产出必须可区分，不同来源之间未来可做来源追溯、可信度分析和交叉验证。

## 4. EventRelation（事件间全局关系，规格 3.2.6）

| 字段 | 类型 | 可变 | 约束 |
| --- | --- | --- | --- |
| `relation_id` | `rel_` ID | 否 | |
| `relation_type` | 枚举 | 否 | supersedes / supports / contradicts / refines / responds_to / causes / related_to |
| `from_event_id` / `to_event_id` | `evt_` | 否 | 存在性校验；禁同事件自连 |
| `source` | 枚举 | 是 | user / agent / system |
| `confirmation_status` | 枚举 | 是* | unconfirmed / confirmed / rejected（*确认走专用单一路径，见下） |
| `evidence` | list[str] | 是 | 拒绝重复 |
| `annotation` | str? | 是 | |
| `confirmed_by` | str? | 随确认 | **实际确认人**（如 `user:开文 via chat 2026-12-04`）；Agent 判断不得冒充用户确认 |
| `confirmed_at` | datetime? | 随确认 | 由 `confirm()` 写入 |
| `created_at` / `updated_at` | datetime | | |

业务规则：
- `supersedes` 禁止手动创建（由事件服务独占写路径）。
- `causes` 必须有 evidence 或 confirmed——时间先后不构成因果。
- `(relation_type, from, to)` 三元组唯一，重复抛 `DuplicateError`。
- `unconfirmed` 的关系是"候选事实"（为 P2 SMAS 候选关系预留落点），不计入已确认认知事实。
- **确认边界（v1.0）**：`confirmed` 只有一条写路径——`RelationService.confirm(relation_id, confirmed_by=..., note=...)`。`confirmed_by` 必填且记录**实际确认的人**；通用 `update_relation` 通道**不能**改 `confirmation_status`（传入即抛 `CMEValidationError`），防止 Agent 把自己的判断冒充成用户的确认。只有 unconfirmed 可确认；confirmed/rejected 不可重复确认。确认人与确认时间随关系一同导出/导入（v1.0 schema，SCHEMA_VERSION=5）。

数据库层强制（event_relations 表）：PK 唯一、`from/to → events` 外键、有向三元组 `UNIQUE (from_event_id, to_event_id, relation_type)`（同方向同类型不可重复；**反向关系与不同类型关系是独立事实，可并存**)、`CHECK (from_event_id <> to_event_id)` 禁自环。

## 5. LogicalPath（路径注册表，规格 3.3）

| 字段 | 类型 | 可变 |
| --- | --- | --- |
| `path_id` | `pth_` ID | 否 |
| `name` | str 非空 | 是 |
| `description` | str? | 是 |
| `current_version` | int ≥ 0 | 否（由 add_version 事务推进） |
| `status` | 枚举 active / archived | 是 |
| `created_at` / `updated_at` | datetime | |

## 6. PathNode（路径节点，规格 3.3）

节点 = "某事件在某路径中的一个引用（解释）"。

| 字段 | 类型 | 可变 | 约束 |
| --- | --- | --- | --- |
| `node_id` | `nd_` ID | 否 | |
| `path_id` | `pth_` ID | 否 | 归属路径；创建时校验存在且 active |
| `event_id` | `evt_` ID | 否 | 被引用事件；存在性校验 |
| `anchor_ids` | list | 是 | 规格单 anchor_id 的扩展（"如有多个，应允许扩展为 anchor_ids"） |
| `chain_annotation` | str? | 冻结后否 | 该事件在链路中的解释 |
| `created_at` | datetime | | |

业务规则：
- 同一事件可被任意多个节点引用（跨路径、同路径均可）。
- 同路径内同一事件的两个节点必须 `chain_annotation` 不同（同一解释没有理由出现两次）。服务层抛 `ConstraintViolationError`；数据库层通过**两个部分唯一索引**兜底：`(path_id, event_id) WHERE chain_annotation IS NULL`（NULL 解释至多一个）与 `(path_id, event_id, chain_annotation) WHERE chain_annotation IS NOT NULL`（非 NULL 解释必须互异）。
- 节点进入任一版本快照后 `chain_annotation` 冻结（快照必须稳定）。

数据库层强制（path_nodes 表）：PK 唯一、`path_id → paths` 外键、`event_id → events` 外键、上述两个部分唯一索引。

## 7. PathVersion 与 PathEdge（路径版本快照，规格 3.4）

### PathVersion

| 字段 | 类型 | 约束 |
| --- | --- | --- |
| `path_version_id` | `pv_` ID | |
| `path_id` / `version` | `pth_` / int ≥ 1 | `(path_id, version)` 唯一 |
| `node_ids` | list | 主干序列（顺序即顺序） |
| `additional_node_ids` | list | 补充节点（分支/汇聚的挂载对象） |
| `path_edges` | list[PathEdge] | 关系边 |
| `annotation` | str? | 版本说明 |
| `created_at` | datetime | |

快照不可变：Repository 只提供 insert 与读操作。

### PathEdge

| 字段 | 类型 | 约束 |
| --- | --- | --- |
| `edge_id` | `pe_` ID | 唯一 |
| `from_node_id` / `to_node_id` | `nd_` ID | 禁自环；两端必须都在本版本节点集内 |
| `relation_type` | 枚举 | branches_to / converges_to / logical_support / contradicts / causes / related_to |
| `annotation` | str? | |
| `evidence_event_ids` | list | 证据事件 |
| `confidence` | float [0,1] | |
| `created_at` | datetime | |

数据库层强制（path_versions 表）：PK 唯一、`path_id → paths` 外键、`UNIQUE (path_id, version)`、`CHECK (version >= 1)`。快照内 JSON 数组的节点归属（节点存在且属于本路径）**仅服务层强制**——SQLite 无法对 JSON 数组元素建外键，由 `PathService.add_version` 校验。

**节点是路径成员，版本是引用集**：节点创建后即属于路径（path_nodes 表），版本快照的 `node_ids` / `additional_node_ids` 只是选择引用哪些成员节点。因此同一节点可被任意多个版本引用（规格 3.4.7 的版本复用），也可以在某个版本之后不再被引用但仍是路径成员（split_path 移出主干引用时即如此）；merge_paths 把事件带回主干时会复用已有成员节点，而不是重复创建同解释节点（后者违反 §6 的注释唯一性）。

### 结构校验（规格 3.4.8，模型层强制）

1. 主干列表与补充列表各自不允许重复，且互不重叠；版本必须至少含一个节点。
2. 边的端点必须属于本版本节点集（主干 ∪ 补充）。
3. `edge_id` 与 `(from, to, relation_type)` 均唯一。
4. **边不得重复主干相邻顺序**：主干相邻节点对（两个方向）上不允许出现任何关系边——主干顺序只由 `node_ids` 定义（核心约束 6）。
5. `branches_to` 的目标必须是补充节点。
6. `converges_to` 的起点必须是补充节点。

## 8. SMAS 与持久化的关系（P2）

SMAS（稀疏多维关联空间）**不拥有任何持久化结构**：

- SQLite 中的 `events` / `event_anchors` 表是维度数据的唯一事实来源。锚点类型（不可变）、`event_type`、`source_type`、context 中可归一化为离散标识符的键值对，构成运行时维度。
- posting list 索引是纯内存结构（`PostingListIndex`），随引擎启动由 `SmasService.rebuild()` 从 SQLite 全量重建，运行中由事件服务写入钩子增量维护；两条路径产出的索引完全一致（测试以快照相等断言）。
- `lifecycle_status`、时间戳**不是**维度：前者可变（改状态必须立即影响过滤结果），后者高基数（核心约束 8）。二者在查询第二阶段直接作用于权威存储中的值。

## 9. CognitiveGap（认知缺口，P4，规格 6）

缺口 = 确定性规则对存储状态的**结构性发现**，不是关于世界、也不是关于记忆主人的事实：decision 无记录理由只说明"记忆缺少可追溯依据"，不说明"此人当时没有理由"。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `gap_id` | `gap_*` ULID | 主键 |
| `gap_type` | enum | missing_link / unresolved_question / contradiction / unverified_assumption（规格 6.2 四类 MVP，DB CHECK 四值） |
| `rule_id` + `rule_version` + `trigger_signature` | 三元组 | 溯源与去重键。`UNIQUE (rule_id, rule_version, trigger_signature)`：同一规则版本内一个触发条件永远只有一个 gap 记录（含 dismissed/resolved），重检不复活人类决定；规则升级产生新键，旧记录原样保留，差异可归因到规则变化 |
| `status` | enum | detected / suggested / confirmed / dismissed / deferred / resolved（规格 6.4 四态 + P4 扩展 deferred / resolved）。DB CHECK 六值；resolved 必须有 `resolved_at` |
| `source_event_ids` / `source_path_id` / `source_path_version` / `source_relation_id` | 来源 | 触发所指向的记忆对象（缺口必须有来源证据）；`source_path_id` 有外键约束 |
| `missing_item` | text | 缺的是什么：reason_or_judgment / answer / contradiction_resolution / verification |
| `evidence` | JSON list | 触发依据：查了什么、没查到什么——不是自由解读 |
| `confirmation_question` | text | 由规则确定性生成的确认问题，Agent 可直接向用户提出 |
| `annotation` / `resolution_event_ids` / `resolution_note` | 处理留痕 | 追加式备注；处理缺口时产生的新认知事件（仅可追溯链接，不自动建关系）；解决说明 |
| `detected_at` / `resolved_at` / `created_at` / `updated_at` | 时间 | 标准四时间戳 |

**生命周期状态机**（完整语义约定，P5 前明确）：

| 状态 | 语义 | 是否 open（计入 total_open） | 允许的后续转移 |
| --- | --- | --- | --- |
| `detected` / `suggested` | 规则触发产出的待处理发现（confirmed 关系 → detected；未确认关系 → suggested） | 是 | → confirmed / dismissed / deferred / resolved |
| `confirmed` | 用户已确认"这是真实缺口、值得处理"——**确认 ≠ 解决**，缺口的处理本身尚未发生，所以仍属于 open | 是 | → dismissed / deferred / resolved |
| `deferred` | **暂缓处理，是暂停不是终态**：暂缓 ≠ 解决。用户决定稍后回来处理，缺口保持打开 | 是 | → confirmed（重新进入处理）/ dismissed（改判驳回）/ resolved（实际解决）。recheck 不改变 deferred 状态，只保持 still_present |
| `dismissed` | 人为驳回——本规则版本内的**终态**，重检不复活 | 否 | 无（终态；同规则版本） |
| `resolved` | 问题已经解决（用户显式解决，或重检发现触发条件消失而自动解决）——**终态**，重检不复活 | 否 | 无（终态；同规则版本） |

两点必须区分：

- **deferred ≠ resolved**：deferred 是"问题还在，暂时不处理"，仍统计为待处理缺口；resolved 是"问题已经处理完"。若 deferred 被误当终态，缺口会既不被处理也无法重新进入队列——所以 deferred 永远可以重新激活（confirm / dismiss / resolve 三个方向都开放）。
- **auto_resolved 是规则层面的状态变化**：它只表示"检测条件不再成立"（例如另一个事件补上了 responds_to 关系），**不代表用户已经理解或解决了原来的认知问题**。Agent 不应把 auto_resolved 叙述为"用户已解决了这个问题"；若该认知问题仍值得处理，正确路径是通过新事件、新关系产出新的处理记录，而那会以新触发条件的形态被重新检测。

**与来源对象的关系**：gap 对它指向的事件/关系/路径**只读**。处理缺口产生的新认知走普通事件写路径；建立关系、更新路径版本是显式独立决策。`recheck` 把触发消失的 active gap 自动标记 resolved（附 `auto:` 说明），仅限当前规则版本范围内。

## 10. import_batches（导入批次审计，P5.4）

每次导入（无论成功失败）都在 `import_batches` 表留下一行审计记录：

| 字段 | 说明 |
| --- | --- |
| `import_batch_id` | `imp_` 前缀 ULID，本次导入的唯一标识 |
| `source` | 调用方声明的来源（CLI / HTTP / MCP / 任意字符串） |
| `strategy` | `skip` 或 `new_id_remap`（CHECK 约束） |
| `format_version` | 导入载荷声称的 cme-json 版本 |
| `imported_at` | 执行时间 |
| `created_count` / `skipped_count` / `remapped_count` / `rejected_count` | 四类处置计数 |
| `summary` | JSON 数组：每条被剔除/跳过/重映射对象的问题清单（对象 id、章节、原因） |

`rejected_count` 大于 0 时事务仍然提交（校验失败的坏行在进入事务前被剔除——这是"跳过坏行"语义）；执行期异常则整个事务回滚，但审计行**依然写入**（独立的短事务），保证失败导入可追溯。schema_version = 4。
