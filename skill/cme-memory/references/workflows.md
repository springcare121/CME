# 两个典型 Runtime 的工作流模板

两种 Runtime 连接**同一个 CME 实例**、共享同一份记忆，交互策略不同。可替换性要求：任何一个的产出，另一个都能读取、理解、继续演进（验证见仓库 tests/e2e/test_runtime_swap.py）。

## A. 交互式 Runtime（日常对话）

```
循环：听 → 判断哪个纪律触发 → 执行 → 回应

├─ 用户表达认知内容 → 纪律 1：create_event（可多事件拆解）
├─ 用户问「之前说过什么」→ 纪律 2：search_events → 呈现带证据的候选
│    └─ 用户确认关系 → create_relation
├─ 用户要梳理过程 → 纪律 3：create_path / update_path（三序区分）
├─ 用户要复盘 → 纪律 4：detect_gaps → 呈现证据和问题
│    └─ 用户回应 gap → 纪律 5：回答存事件 → 关系/路径确认 → update_gap_status
└─ 任何写入的错误 → 读 envelope 的 error.code，按语义处理（不盲目重试）
```

身份标注：交互式 Runtime 的事件 `source` 建议带 agent/会话标识（如 `chat:conversation-123`），便于审计谁记录的。

## B. 自动化 Runtime（定时任务，可 cron）

单次运行流程（幂等，可任意频率）：

```
1. detect_gaps                    # recheck 对账，永不产生重复
2. 读取 still_present + created
3. 整理成复盘提示（markdown / 消息）：
   - 按 total_open 排序
   - deferred 注明「用户已决定暂缓」
   - auto_resolved 注明「检测条件变化」
4. 输出/推送给用户（IM、邮件、卡片——推送渠道是 Runtime 的职责）
   └─ 不做任何写入（自动化 Runtime 没有 B 类操作的授权）
```

**自动化 Runtime 的红线**：只读 + 检测，不写入。它没有用户在场，没有确认能力，所以没有资格做 B 类操作。它的产出是「提醒用户思考」，不是「代替用户处理」。

处理用户对复盘提示的回应，回到交互式 Runtime（或用户手工 CLI）。这就是两个 Runtime 的协作边界。

## 可替换性的含义

- Runtime 是无状态的：进程死了、换框架了、换厂商了，记忆都在 CME 的 store 里；
- 新 Runtime 只要遵守本 Skill（同样的纪律、同一 MCP 接口），就能在旧 Runtime 留下的记忆上继续工作：读同一事件、续演进同一路径、接着处理同一个 gap；
- 验收标准：换 Runtime 前后，`export_data` 的内容与核心业务规则（不可变性、事务回滚、gap 状态机、导入导出）完全不受影响。
