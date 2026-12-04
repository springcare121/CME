# 纪律 2：关联发现——发现、呈现、确认循环

## 循环

```
search_events (多维条件)
   ↓ 读 hits[].hit_dimensions（命中证据）
   ↓ 判断：值得呈现吗？
向用户呈现：候选 + 证据（"这两条都挂在 X 主题、project=Y 下"）
   ↓ 用户表态
用户确认语义关系后 → create_relation（候选）→ confirm_relation（confirmed_by 如实填写真实确认人；你的判断不算用户确认）
若不确认 → 什么都不做（候选留在对话里，不进结构）
```

## 查询构造

- 单维度（`anchor_ids`）找同主题；组合维度（anchor + event_type + context）收窄；
- 命中 0 条是有效结果（说明记忆里没有），不是错误，如实告知用户；
- `candidates_total` 与 `hits` 长度差 = 两阶段过滤掉的（时间窗/生命周期），呈现时说明只展示 active 且近期的事件。

## 呈现义务

- 用 `hit_dimensions` 说明**为什么命中**：「都挂在 topic:风险模型 下，且都是 judgment 类型」比「这两条相关」可信；
- 跨维度命中（多个维度同时命中）> 单维度命中，优先呈现；
- 一次呈现 3-5 条最相关的，其余一句带过（「还有 N 条弱相关」）。

## 红线

- **发现 ≠ 证实**。SMAS 只告诉你「同维度」，不告诉你「语义上支持」。
- 任何 `create_relation`（supports/refines/contradicts/responds_to…）都需要用户明确表态后才执行。
- 用户说「好像有点关系」不等于确认——追问：「要建立 supports 关系吗？」得到肯定答复再写。
- confirmed 关系会改变 Gap Detector 的判定（例如关闭 unresolved_question），所以关系确认直接改变记忆系统的「事实」，这正是它必须留给用户的原因。
- `confirmed_by` 是审计链的一部分：未来回看这条关系时，「谁在什么时候确认的」和关系本身一样重要。
