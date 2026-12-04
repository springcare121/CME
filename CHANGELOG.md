# Changelog

## v1.0.0 — 2026-12-04 — CME Core v1.0（基线：fb6a362 + 确认边界锐化）

首个正式版本。基线语义自此冻结：**应用开发通过 Skill、MCP、HTTP 与应用层工作流完成，不为此修改 Core；只有真实应用反复暴露基础模型不足时，才考虑 Core 升级**（见 README「稳定性策略」）。

### 确认边界（本版本对基线的唯一 Core 修改）

用户验收指出：候选关系升为 confirmed 必须是**人的显式确认**，不能是 Agent 的合理性判断。落地：

- `create_relation` 创建的候选**永远 unconfirmed**（MCP 工具不再有任何确认捷径）；
- 确认收敛到单一人-专属写路径 `RelationService.confirm(relation_id, *, confirmed_by, note)`，`confirmed_by` 必填且记录实际确认人；
- 通用 `update_relation` 可变字段移除 `confirmation_status`——Agent 无法经任何通用通道走私自己的判断；
- `confirmed_by` / `confirmed_at` 持久化（SCHEMA_VERSION=5，v4 库自动加列迁移）并随导出导入保留；
- 新增 `confirm_relation`（MCP 工具）与 `POST /relations/{id}/confirm`（HTTP 端点）。

### 已交付能力（P1–P6 汇总）

- **P1 核心模型**：Anchor / CognitiveEvent / EventRelation / LogicalPath / PathNode / PathVersion / CognitiveGap（Pydantic 校验 + SQLite 持久化 + 服务层唯一写入口）。
- **P2 SMAS**：多维稀疏关联空间，运行时 posting list 可随时重建；候选发现 ≠ 事实。
- **P3 Logical Chain Engine**：路径编排（append/branch/merge/split/version），每步产生不可变版本快照。
- **P4 Gap Detector**：四条确定性规则（missing_link / unresolved_question / contradiction / unverified_assumption）+ 生命周期 + recheck 差异（created / still_present / auto_resolved）；auto_resolved ≠ 用户已解决。
- **P5 接口层**：CLI（18 命令）/ HTTP API（FastAPI）/ MCP Server（16 认知任务工具），全部共享同一服务层与同一错误 envelope；AST 架构守卫强制接口层不触碰存储层；cme-json 1.0 导出 + 两阶段导入（skip / new_id_remap 全引用重映射）+ 导入审计（失败也记录）+ 在线备份恢复。
- **P6 CME Skill 与 Runtime 可替换性**：五类行为纪律（SKILL.md + references 六则）；交互式（MCP）/ 自动化（HTTP）两个 Runtime 参考；五点可替换性 e2e 验收（共读记忆 / 跨方发现 / 跨方演进 / 跨方 Gap 协作 / 换 Runtime 数据与规则零影响）。

### 测试

339 passed：175 核心 + 66 P4 + 19 数据管理 + 17 CLI + 21 HTTP + 12 MCP + 8 一致性 + 13 架构守卫 + 5 e2e 可替换性 + 3 杂项。
