# 纪律 1：记录认知事件——捕获协议

## 事件类型选择表

| 用户在做什么 | event_type | 说明 |
| --- | --- | --- |
| 描述看到/经历的事实 | `observation` | 外部事实，非用户观点 |
| 表达观点/评估 | `judgment` | 带不确定性的主观判断 |
| 做出决定 | `decision` | 明确的选择 |
| 提出问题 | `question` | 未解问题的种子——**不要省略** |
| 未经证实的预设 | `assumption` | Gap Detector 的 GAP-004 会追踪它的验证窗口 |
| 对既有判断的反馈 | `feedback` | 修正、否定、强化 |

## 捕获完整上下文，而不是只要结论

反例（只有结论）：
```
用户说了一长段为什么行业上限是最先失效的……
→ 只记录: "行业上限会最先失效"
```
丢失了：依据、适用条件、用户的犹豫。

正例（拆解为多个事件）：
```
"央行流动性收紧时，sector caps 大约领先一个季度失效"  → judgment
"2013 和 2018 两次都是这个节奏"                        → observation（依据）
"这个规律在低利率环境可能不适用"                        → assumption（边界条件）
"要不要验证一下 2020 年那次?"                           → question
```
四个事件，各自挂同一 anchor（topic: 行业限额模型），共享 context。

## 不确定性的表达

- 用户说「我觉得大概」「可能」「假设」→ `judgment` 或 `assumption`，**不要**把它改写成肯定的 `decision`；
- `validation_status` 留空（unverified）——GAP-004 会按验证窗口检查它，这是特性不是缺陷；
- 用户的疑问一定记 `question`——它将来触发 GAP-002（unresolved_question），成为复盘的线索。

## 红线

- `raw_content` 逐字。不得转述、不得总结、不得「优化」用户表达。
- Agent 自己的推断不写入 CME。你的分析输出在对话里，属于你；记忆属于用户的认知。
- 拿不准是否原话：复述给用户确认后再记。
- `source_type` 如实标注（`chat_message` / `document_reference` / `inference_product`），`source_id` 定位具体来源（如会话 id）——可审计性要求区分对话记录与自动化产出。
