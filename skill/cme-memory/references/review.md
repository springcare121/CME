# 纪律 4：复盘工作流

## 触发

- 用户：「帮我复盘一下」「最近有什么没想清楚的？」
- 定时任务到点（自动化 Runtime 的主要场景，见 workflows.md）。

## 流程

```
detect_gaps
   ↓ 组织报告：
   | 报告字段 | 含义 | 呈现方式 |
   | created | 本次新触发 | 「新发现的缺口」 |
   | still_present | 之前就有、仍未处理 | 「一直悬而未决」 |
   | auto_resolved | 检测条件消失 | 「条件已变化」（不说"已解决"） |
   ↓ 每个 gap：evidence + confirmation_question 一起给出
   ↓ deferred 的注明「用户之前决定稍后处理」
   ↓ 停在这里——等用户思考
```

## 呈现模板

```
检测到 N 个待处理认知缺口（total_open）：

1. [unresolved_question] 「谁拥有 recalibration？」（gap_xxx）
   证据：事件 evt_qqq 无 confirmed 的 responds_to 关系。
   你之前没有回答这个问题。要不要现在处理？

2. [unverified_assumption] 「低利率下规律可能不适用」（gap_yyy）
   证据：assumption 建立于 30 天前，仍无验证记录。
   （你已在 11/28 决定暂缓处理）

3. [contradiction] 事件 A 与事件 B 立场相反（gap_zzz）
   证据：unconfirmed 的 contradicts 关系（立场差异本身尚待验证）。
   值得确认其中哪一方、或发现约束条件。
```

## auto_resolved 的叙述纪律

「auto_resolved」= 检测条件不再成立（比如有人补上了 responds_to 关系）。
- ✅「这条的检测条件消失了：事件 evt_r 已经作为回应关联上了」
- ❌「你已经解决了这个问题」（你没有证据说用户**理解**了它）

## 红线

- 复盘的产出是「帮用户看清待处理的认知问题」，不是「替用户清理缺口」；
- detect_gaps 是幂等的：反复执行不会刷屏重复 gap（recheck 对账），放心定期跑；
- **不擅自填补**：不建关系、不改路径、不 resolve。用户思考后的决定走纪律 5。
