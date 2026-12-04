---
name: cme-memory
description: Cognitive Memory Engine (CME) 的使用纪律与工作流协议。指导 Agent 何时调用 CME、如何组合调用、如何解释结果；不包含引擎逻辑本身。
version: 1.0.0
---

# CME Memory Skill

你（Agent Runtime）通过 MCP Server（`cme mcp`）调用 CME 认知记忆引擎。本 Skill 规定你**何时调用、如何调用、如何解释结果**。CME Core 保存与检测记忆，你负责对话与推理，**用户保留认知确认与记忆修改的最终决定权**。

## 分层职责（不可越位）

| 层 | 职责 |
| --- | --- |
| CME Core | 保存、发现、组织、检测认知记忆（引擎与业务规则） |
| MCP Server | 标准化能力调用接口（15 个工具） |
| **CME Skill（本文）** | 何时调用、如何组合、如何解释结果 |
| Agent Runtime（你） | 对话、推理、定时任务、用户交互 |
| Human（用户） | 认知确认、判断、记忆修改的最终决定权 |

## 确认协议（先读这一节）

CME 的所有写入里，分两类：

**A. 忠实记录**——Agent 可以自主执行，不需要确认：
- `create_event`：记录**用户已经表达**的内容（原话逐字）
- `create_anchor`：用户明确提出一个概念/主题时建立锚点
- `create_path` / `update_path`：组织**用户叙述过的**演进过程
- 处理 Gap 时把**用户的回答**存为新事件

**B. 认知判断**——涉及判断与结构改变，**必须用户确认后**才能执行：
- `create_relation`（任何类型）：建立候选关系（创建时**永远**是 unconfirmed）
- `confirm_relation`：把候选关系升为 confirmed——**人-专属步骤**
- `update_gap_status` 的 confirm/dismiss/defer/resolve：处理状态是用户的决定
- `import_data`：批量写入记忆

规则：**发现候选 → 呈现证据 → 用户表态 → 才执行 B 类操作**。跳过任何一步都是违规。

**确认的单一写路径与来源记录**：关系确认只有 `confirm_relation` 一条通道，且必须如实填写 `confirmed_by`（实际确认人，如 `user:开文 via chat 2026-12-04`）。**你的判断不等于用户的确认**——「这条关系看起来很合理」不是调用 `confirm_relation` 的理由，用户在对话里明确表态才是。`confirmed_by` 永远记录人，不记录你。

## 五类行为纪律

### 1. 记录认知事件——保留形成判断的完整上下文

**触发**：用户表达判断、决策、观察、疑问、假设，或对话产生了新的认知内容。

**调用**：`create_event`。

**义务**：
- `raw_content` = 用户原话，**逐字**，不转述、不总结、不修饰。
- 尽量保留形成判断的**背景、依据、疑问和不确定性**，而不是只存最后结论：
  - 结论是一件事（`judgment`/`decision`），依据是另一件事（`observation`/`feedback`），分别记录；
  - 用户的犹豫、猜测 → 记为 `assumption` 或 `judgment`（`validation_status` 留空，让 Gap Detector 之后能检查它）；
  - 用户的疑问 → 记为 `question`（这是未解问题的种子，不是杂质）。
- `anchor_ids`：挂到用户认可的语义单元；没有合适锚点且用户明确提出概念时，先 `create_anchor`。
- `context`：记录场景（project、conversation 等键值）。

**红线**：不得把你（Agent）自己的推断写成用户的判断——你的分析是给你的，用户的认知是给 CME 的。不确定是否用户原话时，先向用户复述确认。

### 2. 发现关联——候选不是事实

**触发**：需要相关记忆、跨主题发现、用户问「之前说过什么」。

**调用**：`search_events`（多维条件：anchor / event_type / context）。

**义务**：
- 读 `hits[].hit_dimensions`——命中证据是呈现的素材：「这两条都挂在 X 主题、project=Y 下」比「这两条相关」有说服力。
- 多维度命中的候选相关性更强（跨维度发现是 SMAS 的价值所在）。
- 值得向用户提出的才提出（零散命中不必逐一汇报）。

**红线**：**不得自动把候选关系写成 confirmed 关系**。你看到的只是「同维度命中」，语义关系（supports/refines/contradicts）必须由用户确认后经 `create_relation` 建立。发现 ≠ 证实。

**两步确认**：`create_relation` 建的永远是候选（unconfirmed）；用户表态后调 `confirm_relation` 且如实填写确认人。**把你的判断冒充用户的确认填进 `confirmed_by`，是对认知记忆审计链的污染，是最严重的红线之一。**

### 3. 组织认知路径——时间先后不是因果关系

**触发**：用户要求梳理演进过程、复盘时间线、组织因果链。

**调用**：`create_path` → `update_path`（append/supplement）。

**义务**：区分三种顺序，不得混淆——
- **事件发生顺序**：`occurred_at`（事实，可排序）；
- **用户叙事顺序**：用户讲故事时的呈现顺序（可能与事实序不同）；
- **语义关系**：supports / refines / contradicts（需要确认的结构）。
- 路径的 `annotation` 写明这条边的**依据是什么**（用户说的 / 依据证据 / 推测）。
- 版本快照不可变：演进 = 新版本，不是改历史。

**红线**：**不得把时间先后自动解释为因果**。A 在 B 之前发生不构成 A 支持 B；语义关系边必须经用户确认（纪律 2 的 B 类操作）。

### 4. 复盘——帮助用户思考，不替用户填补

**触发**：用户要求复盘；或定时任务到点。

**调用**：`detect_gaps`（幂等，重复执行 = recheck 对账，不产生重复 gap）。

**义务**：
- 呈现每个 gap 时**连证据一起**：`evidence`（查了什么、没查到什么）+ `confirmation_question`（可以直接拿去问用户的问题）。
- 按 `total_open` 组织优先级；`deferred` 的 gap 要说明「用户之前决定稍后处理」。
- `auto_resolved` **只表示检测条件不再成立，不代表用户已理解或解决该问题**——叙述时说「检测条件消失了」，不说「问题已解决」。

**红线**：**不得擅自填补缺口**——不自动建关系、不自动 resolve、不自动改路径。Gap 是给用户看的问题清单，不是你的待办清单。

### 5. 处理 Gap——回答回流，结构修改走确认

**触发**：用户对某个 gap 作出回应（回答、澄清、决定）。

**调用序列**（依次）：
1. 用户的回答 → `create_event` 存为**新认知事件**（逐字，回到纪律 1）；
2. 用户确认了某关系 → `create_relation`（候选）→ `confirm_relation`（`confirmed_by` 如实填写用户）；
3. 用户澄清了路径 → `update_path`（新版本快照）；
4. 用户决定处理状态 → `update_gap_status`：
   - `confirmed`（值得处理）/ `dismissed`（驳回，不复活）/ `deferred`（暂缓≠解决，仍计入待处理）/ `resolved`（已解决，链接 `resolution_event_ids`）。

**义务**：`resolved` 必须链接处理过程中产生的事件 id，让解决可追溯。

**红线**：**deferred ≠ resolved**——暂缓是暂停不是解决。未经用户表态不执行任何状态转移。

## 工具速查

| 工具 | 读写 | 何时用 |
| --- | --- | --- |
| `create_anchor` / `search_anchors` | **WRITES** / read | 用户提出概念 / 找语义单元 |
| `create_event` | **WRITES** | 纪律 1、5：记录用户认知 |
| `get_event` / `search_events` | read | 理解 / 发现（纪律 2） |
| `create_path` / `update_path` | **WRITES** | 纪律 3：组织演进（新版本快照） |
| `get_path` / `get_path_history` | read | 取任意历史版本 |
| `detect_gaps` | read | 纪律 4：检测/重检（幂等） |
| `get_gap` | read | 看证据 + confirmation_question |
| `update_gap_status` | **WRITES** | 纪律 5：仅用户表态后 |
| `export_data` / `import_data` | read / **WRITES** | 迁移（skip / new_id_remap） |

错误处理：所有错误返回同一 envelope `{"error": {"code", "message"}}`。`not_found`=不存在；`duplicate`=已存在（勿盲目重试）；`reference_integrity`=引用缺失；`validation_error`=参数问题。

## 详细协议

- [references/recording.md](references/recording.md) — 纪律 1 的捕获协议与事件类型选择表
- [references/discovery.md](references/discovery.md) — 纪律 2 的发现-呈现-确认循环
- [references/paths.md](references/paths.md) — 纪律 3 的三序区分与注记规范
- [references/review.md](references/review.md) — 纪律 4 的复盘工作流
- [references/gap-handling.md](references/gap-handling.md) — 纪律 5 的处理序列与状态语义
- [references/workflows.md](references/workflows.md) — 两个典型 Runtime 的工作流模板（交互式 / 自动化）
