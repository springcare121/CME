# Cognitive Memory Engine (CME)

**本地优先、Agent 无关、开源的认知记忆引擎。**

CME 把"记忆"当作一等公民来管理：不只是一堆可检索的文本块，而是一套有结构、有约束、可审计的认知对象系统。

## 核心理念

- **认知事件是记忆的事实**——事件一经创建，原始内容不可篡改；修正必须通过新事件显式取代旧事件（supersedes），历史永远可追溯。
- **路径是认知的组织**——同一批事件可以在不同路径中以不同顺序、不同解释被组织，且路径的每次结构变更都保存为不可变的版本快照。
- **关联空间是发现的机制**（P2，SMAS）——通过多维度锚点发现相关事件，但候选关系必须经过确认才能成为事实。
- **缺口检测是质量检查**（P4，Gap Detector）——用可复现的规则发现记忆中的断链、未解问题和矛盾。

## 当前状态

| 阶段 | 内容 | 状态 |
| --- | --- | --- |
| **P1** | 核心数据模型 + SQLite Repository + 服务层 | ✅ 已完成 |
| P2 | SMAS 多维度关联空间 | 计划中 |
| P3 | Logical Chain Engine（路径 CRUD/分支/汇聚/历史） | 计划中 |
| P4 | Cognitive Gap Detector | 计划中 |
| P5 | CLI / HTTP API / MCP Server / 导入导出 | 计划中 |
| P6 | Agent Skill + 端到端闭环 | 计划中 |

P1 交付内容：锚点、认知事件、事件关系、路径、路径节点、路径版本六个核心对象；完整的数据校验层；SQLite 持久化；服务层门面 `CognitiveMemoryEngine`；单元 + 集成 + 正式验收测试套件。

## 安装

要求 Python 3.11+。

```bash
git clone https://github.com/springcare121/CME.git
cd CME
pip install -e .
# 开发/测试环境：
pip install -e ".[dev]"
```

## 快速上手

```python
from cme import CognitiveMemoryEngine

engine = CognitiveMemoryEngine("cme.db")

# 1. 创建语义锚点（全局复用的身份对象）
anchor = engine.anchors.create_anchor(anchor_type="topic", name="记忆工程")

# 2. 记录认知事件
event = engine.events.create_event(
    event_type="observation",
    raw_content="CME 把认知事件作为记忆事实存储",
    anchor_ids=[anchor.anchor_id],
)

# 3. 将事件组织成逻辑路径，并保存版本快照
path = engine.paths.create_path(name="CME 设计复盘")
node = engine.paths.create_node(path_id=path.path_id, event_id=event.event_id)
version = engine.paths.add_version(path.path_id, node_ids=[node.node_id])

# 4. 事件写错了？创建修正事件显式取代它（原始记录永不篡改）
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
pytest                    # 全部测试
pytest tests/integration/test_acceptance.py   # P1 验收标准（六条）
```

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
│   │   ├── path.py           #   路径（注册表）
│   │   ├── path_node.py      #   路径节点（事件引用）
│   │   ├── path_version.py    #   路径版本快照 + 关系边
│   │   └── ids.py             #   ID 前缀 + ULID 生成
│   └── services/              # 业务规则（唯一写入口）
│       ├── anchor_service.py
│       ├── event_service.py
│       ├── relation_service.py
│       └── path_service.py
└── storage/
    ├── sqlite/                # 连接封装 + DDL
    └── repositories/          # 持久化（SQL 全部在这里）
tests/
├── unit/                      # 模型与 ID 校验
└── integration/               # 服务层 + 正式验收套件
docs/
├── architecture.md
├── data-model.md
└── api.md
```

## 设计约束（为什么用起来"有规矩"）

- **单一事实来源**：事件原始内容只在事件对象上；事件间的全局演进关系（supersedes）只存关系表；路径主干顺序只在版本快照的 `node_ids` 里。
- **不可变优先**：事件身份字段、路径版本快照一经写入不可修改；修正 = 新事件 + 显式取代。
- **引用完整性**：服务层与数据库外键双层校验，悬空引用无法写入。
- **业务逻辑单点实现**：CLI / HTTP API / MCP Server（P5）全部复用同一个服务层，不各自实现规则。

详见 [docs/architecture.md](docs/architecture.md) 与 [docs/data-model.md](docs/data-model.md)。

## License

MIT License — 见 [LICENSE](LICENSE)。
