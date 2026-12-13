# codex-crew 0.5.6

[English](README.en.md) | 简体中文

用于 Codex 的轻量协作 skill：按完整交付物分工，由主模型持续推进、验收和接续。程序能直接完成的工作不派给模型，简单任务直接完成；有界工作在覆盖上下文、交接和审计开销后优先交 Luna，修订复用原 Worker。模型不是固定三模型流水线，上下文控制见[运行契约](templates/AGENTS.md#路由与范围)。计量、详细报告和额外审查按需使用。

## 0.5.6 更新

从 0.5.3 升级后，GPT-6.2 Sol、GPT-6.2 Astra 和 GPT-6.3 Astra 都可以担任主协调者，沿用当前会话的推理强度。

- **从上次验收处继续。** 修订时，原 Worker 收到已验收文件的路径、版本、续办位置和可运行命令。需要在长聊天中使用 `/compact` 时，先保存剩余队列、Worker 身份、简报和验收回执，压缩后在同一聊天接续。
- **减少重复查询。** 谁启动命令，谁跟踪进度。主模型可以先推进独立工作，检查实际产物后再启动依赖项。长日志保存在本地，回传摘要、异常和原件位置。
- **按需查看用量。** 可以按日期、模型、推理强度和角色核对历史记录，分别查看缓存和非缓存输入。交接工具可自动填入文件哈希、任务标识和检查证据。

例如，处理一批文档时，可以这样要求：

> 让原 Worker 从上次验收通过的文件继续。先核对修订稿，通过后再导出。缺少原件的部分先标明原因，继续处理其他文件。

[下载 0.5.6 和 SHA-256 校验文件](https://github.com/LuyuTeaRoom/codex-crew/releases/tag/v0.5.6) · [执行与用量示例](references/execution-tools.md)

## 模型与职责

| 责任 | 模型 | 推理强度 |
|---|---|---|
| 协调、关键判断、整合与验收 | [获准的当前主模型](scripts/policy_contract.py) | 用户当前选择 |
| 有界调查、整理、实现 | GPT-6 Luna | max |
| 必要的复杂独立工作或行为审查 | GPT-6.1 Sol | xhigh |

启动证据与条件见 [SKILL.md](SKILL.md)。不自动切换主模型或档位，不增加常驻协调层。完整流程集中在[运行契约](templates/AGENTS.md)。

## 部署

将仓库放入本机技能目录，或在 `~/.agents/skills/codex-crew` 建立指向仓库的符号链接。先检查已有入口，避免重复安装。

需要 Worker 时，按 [agent-luna.toml](templates/agent-luna.toml) 和 [agent-sol.toml](templates/agent-sol.toml) 检查现有角色的实际模型和强度；已有角色优先复用。项目配置参考 [project-config.toml](templates/project-config.toml)，只合并实际需要的字段和规则，保留原权限及用户配置。修改前备份。

Worker 只读原简报、必要来源与[短契约](templates/worker-handoff.md)。结果由主协调者核对实际产物；Luna 结果经 [Sol 审计](templates/sol-audit.md)。

## 按需工具

- `scripts/current_session.py`：需要派工但配置证据不足时，读取本线程当前回合。
- `scripts/policy_contract.py`：校验原始简报与固定九字段返回契约。
- `scripts/single_item.py`：在 macOS/Linux 上启动或查询一项已放行的命令；依赖外部 `task_process.py`，可用 `--manager` 指定。此仓库不安装该管理器。
- `scripts/measure_usage.py`：独立离线读取已有 Codex rollout，按响应ID去重、区分缓存/非缓存和快照/完整回合。
- `scripts/audit_recent_usage.py`：按日期范围汇总本机记录，核对模型、角色和父子任务的用量。

调用方法见[工具说明](references/execution-tools.md)。任务接续仍由主模型或已明确授权的固定执行链负责。

## 检查

```sh
python3 -B scripts/validate.py
python3 -B -m unittest discover -s tests -v
```

外部进程管理器未安装时，仅相关集成用例跳过，其余单元测试照常执行。检查方法见[验证指南](references/verification-guide.md)，本版变化见[0.5.6说明](RELEASE-0.5.6.md)。
