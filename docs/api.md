# CME 服务 API（P1–P4，Python 内部接口）

对外接口是 `CognitiveMemoryEngine` 门面及其五个服务（P2 起含 SMAS）。P5 的 CLI、HTTP API、MCP Server **必须**通过这些服务实现，不得各自实现业务规则（规格 7.3、15.2-11）。

```python
from cme import CognitiveMemoryEngine, SmasQuery

engine = CognitiveMemoryEngine("cme.db")   # 打开/创建本地库（P2 起自动从 SQLite 重建 SMAS 运行时索引）
engine.close()                              # 关闭
# 或用上下文管理器：
with CognitiveMemoryEngine("cme.db") as engine:
    ...
```

## 错误层次

所有服务抛出的异常都继承 `cme.core.exceptions.CMEError(message, code=...)`：

| 异常 | 语义 |
| --- | --- |
| `InvalidIDError` | ID 前缀/格式不匹配 |
| `CMEValidationError` | 输入未通过模型校验 |
| `NotFoundError(entity_type, entity_id)` | 目标对象不存在 |
| `ReferenceIntegrityError` | 引用了不存在的对象 |
| `DuplicateError` | 唯一性冲突（同 (type,name) 锚点、同三元组关系等） |
| `ConstraintViolationError` | 业务规则冲突（手动创建 supersedes、无证据 causes 等） |
| `ImmutableError` | 试图修改不可变字段（继承 ConstraintViolationError） |
| `StorageError` | 底层存储故障 |

## AnchorService — `engine.anchors`

| 方法 | 说明 |
| --- | --- |
| `create_anchor(*, anchor_type, name, definition=None, aliases=None, parent_anchor_ids=None, related_anchor_ids=None, status=ACTIVE, anchor_id=None)` | 创建锚点。`(type,name)` 冲突 → `DuplicateError`；父/相关锚点不存在 → `ReferenceIntegrityError` |
| `get_anchor(anchor_id)` | 读取；不存在 → `NotFoundError` |
| `update_anchor(anchor_id, *, name=None, definition=None, aliases=None, parent_anchor_ids=None, related_anchor_ids=None, status=None)` | 更新；`None` 表示保持原值。重命名时旧名自动存入 aliases |
| `search_anchors(*, query=None, anchor_type=None, status=None)` | 子串检索 name/definition/aliases（锚点目录检索，与 SMAS 事件检索互补） |

## EventService — `engine.events`

| 方法 | 说明 |
| --- | --- |
| `create_event(*, event_type, raw_content, normalized_content=None, source=None, occurred_at=None, recorded_at=None, anchor_ids=None, context=None, lifecycle_status=ACTIVE, validation_status=None, stance=NEUTRAL, supersedes_event_ids=None, event_id=None)` | 创建事件。单事务完成：事件落库 + 被取代事件置 `superseded` + 关系表写入 supersedes 镜像；成功后增量更新 SMAS 运行时索引。锚点/取代目标不存在 → `ReferenceIntegrityError` |
| `get_event(event_id)` | 读取；`supersedes_event_ids` 从关系表重建 |
| `update_event(event_id, **updates)` | 只允许 `normalized_content` / `anchor_ids` / `context` / `lifecycle_status` / `validation_status` / `stance`。身份字段（raw_content、event_type、source、occurred_at、recorded_at、supersedes_event_ids）→ `ImmutableError`。成功后重新提取维度，索引同步 |
| `search_events(...)` | 平面 SQL 检索（无断言关系的兜底通道）；多维关联检索请用 `engine.smas` |
| `get_relations(event_id, *, direction="both")` | 事件的关系列表；`direction ∈ outgoing / incoming / both` |

## SmasService — `engine.smas`（P2）

稀疏多维关联空间：运行时 posting list 索引 + 两阶段查询 + 候选关联扩展。

### 维度模型（规格 4.2）

| 维度名 | 取值 | 来源 |
| --- | --- | --- |
| `anchor:<anchor_type>` | `anc_*` | 事件的每个锚点按其类型分桶（topic/domain/role/scenario/...） |
| `event_type` | observation/judgment/... | 认知类型 |
| `source_type` | user_input/... | 事件来源 |
| `context:<key>` | 离散标识值 | 结构化情境中"键像标识符、值像标识符"的条目（如 `project_id: proj-alpha`）；自由文本永不入索引 |

时间**不是** SMAS 维度（高基数，规格 4.2-C），由查询层过滤。

### query — 多维集合查询（两阶段）

```python
from cme import SmasQuery

result = engine.smas.query(
    SmasQuery(
        include=[("anchor:topic", topic.anchor_id), ("anchor:domain", domain.anchor_id)],  # AND
        any_of=[("anchor:role", r1.anchor_id), ("anchor:scenario", s.anchor_id)],           # OR
        exclude=[("event_type", "question")],                                                # NOT
        occurred_after=dt, occurred_before=dt,   # 时间窗口（查询层，非哈希维度）
        lifecycle_status="active",               # 默认只看活跃事件；None 放开
        context_filters={"project_id": "proj-alpha"},  # 结构化情境等值过滤
        min_hits=2,                              # 命中维度数下限（跨维度发现调参）
        limit=50,
    )
)
result.hits[0].event          # 完整 CognitiveEvent（可追溯）
result.hits[0].hit_dimensions # 命中的维度键（证据）
result.hits[0].hit_count      # 命中维度数（排序依据，非因果强度）
result.candidates_total       # Phase 1 候选数（过滤前）
result.truncated              # limit 截断标记
```

排序规则：命中维度数降序 → 时间近因 → ID 稳定排序。**命中数只表示维度重叠度，不表示因果或逻辑正确性**（规格 4.5）。

### expand — 候选关联扩展（跨维度发现）

```python
expansion = engine.smas.expand(seed_event_id, limit=50)
expansion.seed_dimensions   # 种子事件的全部维度键
expansion.hits              # 其他事件按共享维度数排序（种子排除在外）
```

以种子事件的**全部维度**为查询面，发现与其多维交叉的其他事件——包括不共享任何主题标签、但领域/角色/场景/认知类型重叠的事件。**expand 只产生候选，不写任何关系**；确认必须显式走 `RelationService.create_relation`（规格 4.7）。

### rebuild / stats — 索引维护

| 方法 | 说明 |
| --- | --- |
| `rebuild()` | 从 SQLite 全量重建运行时索引，返回索引事件数。引擎打开时自动执行；写入路径增量维护与重建结果可证明等价（测试保证） |
| `stats()` | `indexed_events` / `dimension_values` / `dimensions` 运行时统计 |

SQLite 是唯一事实存储，内存 posting list 随时可丢弃、可重建（规格 4.6）。

## RelationService — `engine.relations`

| 方法 | 说明 |
| --- | --- |
| `create_relation(*, relation_type, from_event_id, to_event_id, source=USER, confirmation_status=UNCONFIRMED, evidence=None, annotation=None, relation_id=None)` | 创建关系。`supersedes` → `ConstraintViolationError`；`causes` 无证据且未确认 → `ConstraintViolationError`；端点不存在 → `ReferenceIntegrityError`；三元组重复 → `DuplicateError` |
| `get_relation(relation_id)` | 读取 |
| `update_relation(relation_id, **updates)` | 只允许 `confirmation_status` / `evidence` / `annotation` / `source`；身份字段 → `ImmutableError` |
| `list_relations_for_event(event_id, *, direction="both", relation_type=None)` | 某事件的关系 |
| `list_relations(*, relation_type=None, confirmation_status=None)` | 全库关系过滤查询 |

> SMAS 发现的候选关系**不会自动写入**本表；把候选转为事实的唯一途径是显式调用 `create_relation`（通常以 `unconfirmed` 起步），经用户/Agent 确认——"候选不得自动成为已确认关系"（规格 15.2-5）。

## PathService — `engine.paths`

| 方法 | 说明 |
| --- | --- |
| `create_path(*, name, description=None, status=ACTIVE, path_id=None)` | 创建路径，初始 `current_version=0` |
| `get_path(path_id)` / `update_path(path_id, **updates)` | 读取；更新 name/description/status（结构变更走 add_version，`current_version` 不可直接改） |
| `create_node(*, path_id, event_id, anchor_ids=None, chain_annotation=None, node_id=None)` | 在路径中引用事件。路径必须存在且 active；同路径同事件同解释 → `ConstraintViolationError` |
| `get_node(node_id)` / `update_node(node_id, **updates)` | 读取；更新 `chain_annotation`/`anchor_ids`——节点进入任何快照后解释冻结 → `ImmutableError` |
| `list_nodes(path_id)` | 路径全部节点 |
| `get_nodes_for_event(event_id)` | 一个事件被哪些路径节点引用（跨路径视图） |
| `add_version(path_id, *, node_ids, additional_node_ids=None, path_edges=None, annotation=None, path_version_id=None)` | 保存新版本快照并推进 `current_version`（单事务）。节点必须属于本路径；结构约束见 data-model.md §7 |
| `get_version(path_id, version)` / `get_current_version(path_id)` / `list_versions(path_id)` | 读取快照与历史。尚无快照时 `get_current_version` → `NotFoundError` |

> P3 的分支、汇聚、重排、拆分等高层操作都基于 `add_version` 构建，不改变快照不可变性。

### 编排层（P3，规格 5.1/5.3）

每个方法都遵循规格 5.3 的修改纪律：读取当前版本 → 构造候选结构 → 校验 → 落为**新的不可变快照**（旧版本永不原地修改），注册表推进与快照写入在 `add_version` 的单事务内完成。

| 方法 | 说明 |
| --- | --- |
| `create_path_from_events(*, name, event_ids, annotations=None, description=None, path_id=None)` | 从已有事件组织一条逻辑链：建路径 + 逐事件建节点 + 版本 1 快照。等价于 create_path + create_node(...) + add_version |
| `append_events(path_id, *, event_ids, annotations=None)` | 在当前主干**尾部**追加事件（新版本）。同事件重复进入需不同 `chain_annotation` |
| `reorder_trunk(path_id, *, node_ids)` | 重排主干顺序（节点集合必须与当前主干完全一致，否则 `ConstraintViolationError`）。补充节点与边原样继承 |
| `add_supplement_events(path_id, *, event_ids, annotations=None)` | 添加补充节点（进入版本但不进主干），作为 branches/converges 等边的端点 |
| `add_path_edges(path_id, *, edges)` / `remove_path_edges(path_id, *, edge_ids)` | 在当前版本上增删补充关系边；边不可重复主干相邻顺序（模型层拒绝） |
| `split_path(path_id, *, node_ids, name, description=None)` | 把主干中的一组节点拆出为**新独立路径**：事件按原顺序在新路径重新引用（节点不跨路径，事件跨路径复用）；原路径新版本移除这些节点，端点触及被拆节点的边一并移除（边不跨路径，规格 5.4）；两条路径的联系是共享事件而非跨路径边。返回 `(新路径, 原路径新版本, 新路径当前版本)` |
| `merge_paths(source_path_id, *, into_path_id)` | 事件级合并：把 source 主干事件接续到 target 主干尾部。已在 target 当前结构中的事件跳过；事件是 target 的成员但当前未被引用（如被拆出过）则**复用已有节点**重新引用；全新事件才建新节点。source 路径不被修改，双方历史完整保留 |

**候选转化纪律（规格 4.7）**：SMAS `expand` 产出的候选必须经 `relations.create_relation(..., confirmation_status=UNCONFIRMED, evidence=[维度证据])` → 人工/Agent 判断 → `update_relation(confirmation_status=CONFIRMED)` 之后，才由编排层组织进路径。系统不自动把候选提升为已确认关系，也不会代替用户做判断。

## GapService — `engine.gaps`（P4）

缺口检测是**有规则、有证据、有状态、有确认机制**的确定性引擎：不对路径做 LLM 自由解读，而是对存储状态执行注册规则（`cme.core.detection.rules.RULES`），产出带来源证据的候选，由服务层持久化并管理生命周期（规格第 6 章）。

| 方法 | 说明 |
| --- | --- |
| `recheck(*, assumption_window_days=30, now=None)` | 执行全部规则并与已存 gap 对账：新触发 → `created`；触发仍在 → `still_present`；触发消失 → `auto_resolved`（自动落 resolved + `auto:` 说明）。`dismissed`/`resolved` 在同一规则版本内永不复活；**非当前规则版本的记录不参与对账**（规则升级差异可归因）。返回 `DetectionReport`（含 `rule_set` 规则集溯源、`total_open`） |
| `get_gap(gap_id)` / `list_gaps(*, status=None, gap_type=None)` | 读取与筛选 |
| `confirm(gap_id, *, annotation=None)` | 用户确认缺口真实、值得处理 |
| `dismiss(gap_id, *, annotation=None)` | 用户驳回——终态，本规则版本内重检不复活 |
| `defer(gap_id, *, annotation=None)` | 暂缓——保持打开，重检仍计入 `still_present` |
| `resolve(gap_id, *, resolution_event_ids=None, note=None)` | 显式解决；可链接处理缺口时产生的新认知事件（ids 校验存在性 → `ReferenceIntegrityError`；仅作可追溯性链接，**不自动建立任何关系**） |
| `annotate(gap_id, annotation)` | 追加备注，不改状态（空串 → `CMEValidationError`） |

**状态机**：`detected`/`suggested` → confirmed / dismissed / deferred / resolved；`confirmed`/`deferred` → dismissed / deferred / resolved 互转；`dismissed`/`resolved` 为终态（非法转移 → `ConstraintViolationError`）。

**四类规则（MVP，rule_version=1.0）**：

| 规则 | 触发条件（确定性、结构性） | 初始状态 |
| --- | --- | --- |
| GAP-001 missing_link | 路径当前版本主干上的 decision/action 节点，在本版本结构内既无 logical_support 边指向它，也无同版本引用事件的 confirmed supports/refines 关系；superseded 事件不触发 | detected |
| GAP-002 unresolved_question | active question 无 confirmed responds_to 关系指向它；unconfirmed 回应不关闭缺口 | detected |
| GAP-003 contradiction | contradicts 关系两端事件均 active；confirmed → detected，unconfirmed → suggested（立场差异本身尚待验证） | detected / suggested |
| GAP-004 unverified_assumption | active assumption/judgment 的 validation_status 为 unverified/null，超过可配置验证窗口（`assumption_window_days`，按 recorded_at），且无来自 feedback 事件的 confirmed supports/responds_to | detected |

**边界纪律**：

- 每条 gap 携带 `rule_id` + `rule_version` + `trigger_signature`（去重键，数据库 UNIQUE 兜底）、来源字段（`source_event_ids`/路径/关系依据）、`evidence`（说明查了什么、没查到什么）与 `confirmation_question`（Agent 可直接拿去问用户的问题）。
- **缺口状态 ≠ 事实状态**：处理 gap 的任何操作都不修改它指向的事件、关系或路径版本。发现矛盾不等于知道谁对谁错。
- 处理缺口产生的新认知（回答、理由、反馈）以普通 CognitiveEvent 存储；建关系、更新路径版本是**显式独立决策**；之后重检通过 `auto_resolved` 呈现差异——检测引擎因此参与认知的持续演进，而不只是检查工具。
