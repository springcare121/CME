# Cognitive Memory Engine (CME)

**本地优先、Agent 无关、开源的认知记忆引擎。**

CME 把"记忆"当作一等公民来管理：不只是一堆可检索的文本块，而是一套有结构、有约束、可审计的认知对象系统。

## 核心理念

- **认知事件是记忆的事实**——事件一经创建，原始内容不可篡改；修正必须通过新事件显式取代旧事件（supersedes），历史永远可追溯。
- **路径是认知的组织**——同一批事件可以在不同路径中以不同顺序、不同解释被组织，且路径的每次结构变更都保存为不可变的版本快照。
- **关联空间是发现的机制**（P2，SMAS）——通过多维度锚点（领域/角色/场景/主题/认知类型…）定位与关联事件，能发现单一维度检索发现不了的跨维度关联；但候选关系必须经过确认才能成为事实。
- **缺口检测是质量检查**（P4，Gap Detector）——用可复现的确定性规则发现记忆中的断链、未解问题、矛盾和未验证假设；缺口有自己的生命周期，处理缺口产生的新认知会以普通事件回流进记忆。

## 当前状态

| 阶段 | 内容 | 状态 |
| --- | --- | --- |
| **P1** | 核心数据模型 + SQLite Repository + 服务层 | ✅ 已完成 |
| **P2** | SMAS 多维稀疏关联空间 | ✅ 已完成 |
| **P3** | Logical Chain Engine（路径编排/分支/汇聚/拆分/合并/版本演进） | ✅ 已完成 |
| **P4** | Cognitive Gap Detector（规则化缺口检测/生命周期/重检差异） | ✅ 已完成 |
| **P5** | CLI / HTTP API / MCP Server / 导入导出 | ✅ 已完成 |
| **P6** | CME Skill（Agent 操作方法/行为纪律/工作流协议）+ Runtime 可替换性验证 | ✅ 已完成 |

P1 交付：锚点、认知事件、事件关系、路径、路径节点、路径版本六个核心对象；完整数据校验层；SQLite 持久化（外键 + 部分唯一索引 + CHECK 双层约束）；服务层门面 `CognitiveMemoryEngine`。

P2 交付：SMAS 运行时 posting list 索引（维度 = `anchor:<type>` / `event_type` / `source_type` / `context:<key>`）；AND/OR/NOT 集合运算与命中维度统计；两阶段查询（候选生成 → 时间/生命周期/情境过滤排序）；`expand` 跨维度候选关联扩展；SQLite → 运行时索引的完整重建（增量维护与重建可证明等价）；rollback-only 事务语义与索引同步回滚。

P3 交付：Logical Chain Engine 编排层——`create_path_from_events`（从事件组织逻辑链）、`append_events` / `reorder_trunk` / `add_supplement_events`（主干与补充节点编排）、`add_path_edges` / `remove_path_edges`（路径内关系边）、`split_path`（分支成熟为独立路径）/ `merge_paths`（线索汇聚）；全部操作落为新的不可变版本快照，版本历史可完整回溯认知演进；端到端验证「SMAS 发现候选 → 确认 → 组织成认知演进路径」工作流（判断 → 实践修正 → 沉淀方法，跨主题跨场景）。

P4 交付：Cognitive Gap Detector——四类 MVP 缺口的确定性规则引擎（missing_link / unresolved_question / contradiction / unverified_assumption），每条规则携带完整元数据（ID/版本/触发条件/输入/输出/正反例/边界）；检测器纯函数式、可复现（同存储+同规则版本+同参数 ⇒ 同结果），每条 gap 携带来源证据与可向用户提出的确认问题；缺口生命周期独立于事实状态（confirm/dismiss/defer/resolve，终态在规则版本内不复活）；`recheck` 增量对账（created / still_present / auto_resolved），auto-resolve 只作用于当前规则版本的记录；处理缺口产生的新认知以普通事件存储，建关系/改路径仍是显式决策——检测引擎因此参与认知的持续演进闭环。

P5 交付：三种调用接口（CLI / HTTP API / MCP Server）+ 数据管理——全部共享同一服务层与错误语义，接口层零业务规则（AST 架构守卫测试强制）；cme-json 1.0 导出格式与两阶段导入（校验剔除坏行 + 单事务执行/回滚），skip / new_id_remap 两种冲突策略（new_id_remap 同步重映射所有内部引用，含 Gap trigger_signature 内嵌 ID），导入批次完整审计（失败也记录）；SQLite 在线备份/恢复；跨接口一致性测试证明同一操作四路等价（结果、错误、回滚语义）。

## 安装

要求 Python 3.11+。

```bash
git clone https://github.com/springcare121/CME.git
cd CME
pip install -e .
# console script: cme   /   模块入口: python -m cme.interfaces

# 三种调用方式（同一服务层）：
cme --db my.db init
cme --db my.db event add judgment "..." --context project=p1
cme --db my.db serve --port 8000     # HTTP API（uvicorn）
cme --db my.db mcp                   # MCP stdio server（供 Agent 通过 MCP 接入）
# 开发/测试环境：
pip install -e ".[dev]"
```

## 快速上手

```python
from cme import CognitiveMemoryEngine, SmasQuery

engine = CognitiveMemoryEngine("cme.db")

# 1. 创建语义锚点（全局复用的身份对象，多种类型 = 多个维度）
topic = engine.anchors.create_anchor(anchor_type="topic", name="风险建模")
domain = engine.anchors.create_anchor(anchor_type="domain", name="金融")

# 2. 记录认知事件（锚点 + 结构化情境）
event = engine.events.create_event(
    event_type="observation",
    raw_content="信贷利差模型的风险集中在尾部",
    anchor_ids=[topic.anchor_id, domain.anchor_id],
    context={"project_id": "proj-alpha"},
)

# 3. SMAS：多维定位（AND / OR / NOT / 命中统计 / 时间窗口）
result = engine.smas.query(
    SmasQuery(
        include=[("anchor:domain", domain.anchor_id)],
        any_of=[("anchor:topic", topic.anchor_id), ("event_type", "judgment")],
        occurred_after="2026-11-01",
    )
)
for hit in result.hits:
    print(hit.hit_count, hit.hit_dimensions, hit.event.raw_content)

# 4. SMAS：跨维度候选关联——发现与种子事件多维交叉的其他事件，
#    即使它们连一个共同主题都没有；候选不会自动写入任何关系。
expansion = engine.smas.expand(event.event_id)

# 5. 把候选确认为事实必须显式建关系（通常 unconfirmed 起步）
if expansion.hits:
    top = expansion.hits[0]
    engine.relations.create_relation(
        relation_type="related_to",
        from_event_id=event.event_id,
        to_event_id=top.event.event_id,
    )

# 6. 事件写错了？创建修正事件显式取代它（原始记录永不篡改）
revision = engine.events.create_event(
    event_type="revision",
    raw_content="（更正后的表述）",
    supersedes_event_ids=[event.event_id],
)
assert engine.events.get_event(event.event_id).lifecycle_status == "superseded"

engine.close()
```

## 运行测试

```bash
pip install -e ".[dev]"
pytest                                  # 全部测试（241 项）
pytest tests/integration/test_acceptance.py            # P1 验收标准（六条）
pytest tests/integration/test_smas_expand.py           # P2 核心价值：跨维度关联发现
pytest tests/integration/test_chain_workflow.py        # P3 核心价值：认知演进路径工作流
pytest tests/integration/test_gap_workflow.py          # P4 核心价值：缺口→追问→新认知→重检闭环
```

## P2 规模基准（12,000 事件，规格 14）

在单进程 SQLite + 运行时内存索引上（详见 `docs/architecture.md` 3.6）：

| 指标 | 结果（云沙箱） |
| --- | --- |
| 12k 事件写入（含增量索引维护） | ~2.6s（WAL + 批量事务，≈4,600 条/s） |
| 索引全量重建（12k 事件） | ~0.6s |
| 多维 AND 查询（3 维交集） | <2ms |
| OR（4 维并集，~2k 命中） | <3ms |
| expand 候选扩展（种子 6 维） | <10ms |
| 峰值内存 | ~120 MB |

哈希入口查找是平均 O(1)，但查询总成本由集合交并的实际命中规模决定；SMAS 不宣称整体查询 O(1)（规格 14.3）。

## P4 检测基准（2,400 事件 / 100 路径 / 500 关系）

| 指标 | 结果（云沙箱） |
| --- | --- |
| 首次 recheck（全量检测 + 880 条 gap 写入） | ~3.7s（写入为主） |
| 二次 recheck（880 条对账，零写入） | ~46ms |
| 命中精度 | 四规则 80/400/100/300，零误报零漏报 |
| 峰值内存 | ~40 MB |

定时/按需复盘场景（重检为主）的耗时是毫秒级；首次大批量建库由写入主导，与 P2 批量写基准同量级。

## P6：CME Skill 与 Agent Runtime

`skill/cme-memory/` 是 Agent 使用 CME 的操作方法、行为纪律与工作流协议（不是另一个引擎，也不是庞大提示词）：

- **五类行为纪律**（每条为「触发→调用→义务→红线」协议）：记录认知事件保留完整推理链（背景/依据/疑问/不确定性，逐字）；SMAS 候选≠事实，向用户提出而非自动确认；路径编排区分事件顺序/叙事顺序/语义关系，时间先后≠因果；复盘调用 Gap Detector 呈现证据帮用户思考，不擅自填补；用户回答作为新事件回流，关系建立仍需显式确认。
- **两个 Runtime 参考**（`examples/`）：`interactive_agent.py`（MCP 通道，对话式记录+复盘）与 `automation_agent.py`（HTTP 通道，定时 recheck+复盘简报），共享同一份记忆数据。
- **可替换性证明**（`tests/e2e/test_runtime_swap.py`）：两 Runtime 共读记忆、事件跨方发现、路径跨方演进、Gap 跨方协作处理、**换 Runtime 后数据与规则完全不受影响**（cme-json 往返 + SMAS 重建等价）——Agent-independent 的可执行验证。

分层职责：Core 存储与检测 / MCP 标准化能力 / Skill 指导调用与解释 / Runtime 承担对话与任务 / Human 保留认知最终决定权。详见 `docs/architecture.md` §6。

## P5 接口基准（300 样本中位数 / p95，进程内传输，~900 事件单锚点命中）

| 操作 | engine 直调 | HTTP (ASGI) | MCP (内存传输) |
| --- | --- | --- | --- |
| 写入事件 | 1.62ms / 2.20ms | 2.38ms / 3.12ms | 3.65ms / 4.30ms |
| SMAS 检索（命中 900 事件） | 5.70ms / 5.93ms | 15.27ms / 16.07ms | 15.06ms / 16.07ms |

接口开销（相对 engine 直调）约为：HTTP 写 +0.8ms、MCP 写 +2ms；检索的差额主要来自 900 条命中的 JSON 序列化。CLI 为进程模型（每次调用约 1.2s 冷启动，含解释器与依赖加载），适合人工/脚本操作，服务化场景用 HTTP 或 MCP。

## 项目结构

```
src/cme/
├── engine.py                  # CognitiveMemoryEngine 门面
├── core/
│   ├── exceptions.py          # 错误层次（CMEError 及其子类）
│   ├── models/                # Pydantic 数据模型 + 校验
│   │   ├── anchor.py          #   全局锚点
│   │   ├── event.py           #   认知事件
│   │   ├── event_relation.py  #   事件间全局关系
│   │   ├── path.py            #   路径（注册表）
│   │   ├── path_node.py       #   路径节点（事件引用）
│   │   ├── path_version.py    #   路径版本快照 + 关系边
│   │   ├── gap.py             #   认知缺口（P4）
│   │   └── ids.py             #   ID 前缀 + ULID 生成
│   ├── smas/                  # 稀疏多维关联空间（P2）
│   │   ├── dimensions.py      #   维度提取（离散语义维度 + 结构化情境）
│   │   ├── posting.py         #   运行时 posting list 索引
│   │   ├── query.py           #   SmasQuery / SmasHit / SmasResult
│   │   └── service.py         #   查询、候选扩展、重建
│   ├── detection/             # 缺口检测引擎（P4）
│   │   ├── rules.py           #   规则注册表（元数据即数据，规格 6.6）
│   │   └── detector.py        #   确定性检测器（纯函数式执行）
│   ├── services/              # 业务规则（唯一写入口）
│   │   ├── common.py          #   build_model / enum_value 等共享工具
│   │   ├── anchor_service.py
│   │   ├── event_service.py   #   写成功后增量维护 SMAS 索引
│   │   ├── relation_service.py
│   │   ├── path_service.py
│   │   ├── gap_service.py     #   缺口生命周期 + recheck 对账
│   │   ├── export_service.py  #   cme-json 1.0 导出（P5.4）
│   │   └── import_service.py  #   两阶段导入：skip / new_id_remap（P5.4）
│   └── interfaces/            # CLI / HTTP / MCP（P5，纯协议转换层）
│       ├── common.py          #   共享序列化 + 错误 envelope
│       ├── cli.py             #   typer：18 命令（serve / mcp / gap list…）
│       ├── http_api.py        #   FastAPI 工厂 create_app(db)
│       └── mcp_server.py      #   FastMCP（stdio）：16 个认知任务工具
└── storage/
    ├── sqlite/                # 连接封装 + DDL + backup_to
    └── repositories/          # 持久化（SQL 全部在这里）
skill/
└── cme-memory/                # CME Skill（P6）：五类行为纪律 + 工作流协议
    ├── SKILL.md               #   纪律 → 「触发/调用/义务/红线」协议
    └── references/            #   recording / discovery / paths / review /
                                #   gap-handling / workflows 细则
examples/                       # Agent Runtime 参考实现（P6）
├── interactive_agent.py       #   对话式：MCP 通道，逐字记录推理链 + 复盘
└── automation_agent.py       #   自动化：HTTP 通道，定时 recheck + 复盘简报
tests/
├── unit/                       # 模型、ID、posting list、维度提取、规则
├── integration/                # 服务层、SMAS、Gap、数据管理、三接口、一致性
├── architecture/               # AST 架构守卫（接口层不得触碰存储层）
└── e2e/                        # Runtime 可替换性五点验收（P6）
docs/
├── architecture.md
├── data-model.md
└── api.md
```

## CME Core v1.0 基线与稳定性策略

**自本版本（v1.0.0）起，CME Core 语义冻结。**

- **应用开发不修改 Core**：后续应用一律通过 CME Skill、MCP、HTTP 与应用层工作流完成，不为某个具体场景动引擎；
- **升级有门槛**：只有当真实应用反复暴露基础模型的不足时，才考虑 Core 升级——避免认知记忆引擎随应用需求不断膨胀；
- **Agent 可替换**：Agent、模型、工作流都可以换，用户逐渐形成的数字认知记忆持续存在并始终由用户掌握——这是 CME 最核心的设计原则。

记忆的价值随使用时间积累，这与「普通 Agent 的价值体现在当下一轮回答」是本质区别。

版本基线：[CHANGELOG.md](CHANGELOG.md) · git tag `v1.0.0`。

## 设计约束（为什么用起来"有规矩"）

- **单一事实来源**：事件原始内容只在事件对象上；事件间的全局演进关系（supersedes）只存关系表；路径主干顺序只在版本快照的 `node_ids` 里；SMAS 运行时索引只是 SQLite 事实的投影，随时可丢弃重建。
- **不可变优先**：事件身份字段、路径版本快照一经写入不可修改；修正 = 新事件 + 显式取代。
- **引用完整性**：服务层与数据库外键双层校验，悬空引用无法写入。
- **候选 ≠ 事实**：SMAS 发现的关联只进候选列表，确认是独立的显式步骤（`unconfirmed` → `confirmed`）。
- **业务逻辑单点实现**：CLI / HTTP API / MCP Server（P5）全部复用同一个服务层，不各自实现规则；AST 架构守卫测试强制接口层不得 import 存储层。
- **Agent 无关**（P6）：纪律在 Skill、数据在引擎、交互在 Runtime——换 Runtime 不换记忆，`tests/e2e/test_runtime_swap.py` 五点验收可执行地证明这一点。

详见 [docs/architecture.md](docs/architecture.md) 与 [docs/data-model.md](docs/data-model.md)。

## License

MIT License — 见 [LICENSE](LICENSE)。
