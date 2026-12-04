# 纪律 5：Gap 处理序列与状态语义

## 处理序列（用户表态后依次执行）

```
用户回答了 gap 指向的问题
   ↓ 1. create_event —— 回答作为新认知事件（逐字，纪律 1 捕获协议）
   ↓ 2. 若用户确认了与原问题的关系：
        create_relation (responds_to, 候选) → 用户表态后 confirm_relation (confirmed_by=真实确认人)  → 下一轮 recheck 时 auto_resolved
   ↓ 3. 若用户澄清了路径：
        update_path（新版本快照）
   ↓ 4. update_gap_status —— 用户决定的处理状态
        resolved 必须带 resolution_event_ids=[刚才的事件]
```

注意：步骤 2 做完之后，**不需要**手动 resolve——下一轮 `detect_gaps` 会把该 gap 记为 auto_resolved。显式 resolve 用于「用户确认问题已处理但检测条件未必变」的场景（例如 dismiss 与 resolve 之间的选择）。

## 四个状态的语义（谁的决定、什么含义）

| 状态 | 含义 | 是否 open | 谁能再次改变 |
| --- | --- | --- | --- |
| `confirmed` | 用户确认这是真实缺口、值得处理 | 是（确认≠解决） | → dismissed/deferred/resolved |
| `dismissed` | 人为驳回 | 否（本规则版本内终态） | 不复活 |
| `deferred` | 暂缓——**暂停不是解决** | 是（仍计入待处理） | → confirmed/dismissed/resolved 三个方向都开放 |
| `resolved` | 已处理完成 | 否（终态） | 不复活；resolution_event_ids 保留追溯链 |

## 红线

- **deferred ≠ resolved**：暂缓是「问题还在，稍后回来」，永远可重新激活；resolved 是「处理完了」。把 deferred 当解决会丢掉整个待处理队列。
- 四个状态转移都必须有用户的明确表态（「先放放」= deferred；「这个不用管了」= dismissed；「搞定了」= resolved）；
- `resolve` 不传 resolution_event_ids 是合法的，但丢失追溯链——尽量链接处理过程中产生的事件；
- **缺口的处理不修改它指向的事实**：回答、理由是新事件；关系、路径是显式确认的结构变更。Gap 状态只是「这个问题的处理进度」，不是事实本身。
