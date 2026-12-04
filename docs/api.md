# CME 服务 API（P1，Python 内部接口）

P1 的对外接口是 `CognitiveMemoryEngine` 门面及其四个服务。P5 的 CLI、HTTP API、MCP Server **必须**通过这些服务实现，不得各自实现业务规则（规格 7.3、15.2-11）。

```python
from cme import CognitiveMemoryEngine

engine = CognitiveMemoryEngine("cme.db")   # 打开/创建本地库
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
| `search_anchors(*, query=None, anchor_type=None, status=None)` | 子串检索 name/definition/aliases（P1 基础检索，P2 由 SMAS 接管） |

## EventService — `engine.events`

| 方法 | 说明 |
| --- | --- |
| `create_event(*, event_type, raw_content, normalized_content=None, source=None, occurred_at=None, recorded_at=None, anchor_ids=None, context=None, lifecycle_status=ACTIVE, validation_status=None, stance=NEUTRAL, supersedes_event_ids=None, event_id=None)` | 创建事件。单事务完成：事件落库 + 被取代事件置 `superseded` + 关系表写入 supersedes 镜像。锚点/取代目标不存在 → `ReferenceIntegrityError` |
| `get_event(event_id)` | 读取；`supersedes_event_ids` 从关系表重建 |
| `update_event(event_id, **updates)` | 只允许 `normalized_content` / `anchor_ids` / `context` / `lifecycle_status` / `validation_status` / `stance`。身份字段（raw_content、event_type、source、occurred_at、recorded_at、supersedes_event_ids）→ `ImmutableError` |
| `search_events(*, event_type=None, anchor_id=None, lifecycle_status=None, validation_status=None, occurred_after=None, occurred_before=None, query=None, limit=None)` | P1 基础 SQL 检索；只返回事件，不断言关系。P2 由 SMAS 接管 |
| `get_relations(event_id, *, direction="both")` | 事件的关系列表；`direction ∈ outgoing / incoming / both` |

## RelationService — `engine.relations`

| 方法 | 说明 |
| --- | --- |
| `create_relation(*, relation_type, from_event_id, to_event_id, source=USER, confirmation_status=UNCONFIRMED, evidence=None, annotation=None, relation_id=None)` | 创建关系。`supersedes` → `ConstraintViolationError`；`causes` 无证据且未确认 → `ConstraintViolationError`；端点不存在 → `ReferenceIntegrityError`；三元组重复 → `DuplicateError` |
| `get_relation(relation_id)` | 读取 |
| `update_relation(relation_id, **updates)` | 只允许 `confirmation_status` / `evidence` / `annotation` / `source`；身份字段 → `ImmutableError` |
| `list_relations_for_event(event_id, *, direction="both", relation_type=None)` | 某事件的关系 |
| `list_relations(*, relation_type=None, confirmation_status=None)` | 全库关系过滤查询 |

> SMAS（P2）发现的候选关系以 `confirmation_status=unconfirmed` 写入，经用户/Agent 确认后才算已确认事实——"候选不得自动成为已确认关系"。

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
