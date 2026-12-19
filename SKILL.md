---
name: codex-crew
description: 仅用于实际委派可独立验收的工作包，或审查和维护 codex-crew 规则。按当前权限核对模型、写入范围、证据交接和必要审计。普通任务直接完成。
license: MIT
metadata:
  version: 0.5.10
  author: codex-crew contributors
---

# codex-crew 0.5.10

主模型负责目标、判断和逐项验收。哈希、固定转换和统计优先用程序，跳过派工资格查询和交接。目录清单用 [file_manifest.py](references/execution-tools.md#目录清单与差异)，主模型验收后用已保存的指纹放行比较。混合任务只考虑委派需要判断且收益覆盖交接与审计成本的部分。保留用户指定的真实协作验证和必要风险审查。

## 启动条件

只在准备派工时核对当前主会话。许可名单见 [COORDINATOR_MODELS](scripts/policy_contract.py)，沿用用户选择的模型和推理强度，不设速度或强度门槛。依次使用当前运行时、本线程本回合的 turn_context、用户对当前设置的明确说明。已知不符即停止新增派工，不用低优先级值覆盖冲突证据。

证据不足时运行 `python3 -B scripts/current_session.py`，仅传已知的 runtime/user model 和 effort，以 `crew_start_allowed` 为准。未知时主模型继续可做的工作，不猜测、不切模型。回合内复用，换回合或设置变化后下次派工前重查，已有任务沿用冻结契约并核实收尾。

## 工作角色与模型选择

| 工作 | 路径 | 约束 |
|---|---|---|
| 编排、连续判断、整合、最终验收 | 当前主模型 | 保持用户设置，不另起协调者 |
| 有界调查、整理、实现 | `codex_luna_max_worker` / `gpt-6-luna` / `max` | 先计入独立审计成本 |
| Luna 成品审计、必要独立审查 | `codex_astra_high_auditor` / `gpt-6.3-astra` / `high` | 单独上下文，即使主模型相同也不可用自审替代 |

审计只用上表固定组合，不降级到其他模型或主会话。命名角色未加载时，仅可用原生接口显式指定相同模型和强度并核实实返，记录调用路径。无法确认时阻塞受影响的验收，保留原件。用户所选主模型与档位不受审计角色影响。

按完整成品划分输入、写入归属、接口和验收，不按读取、实现、测试拆人。通常 0–1 个 Worker，独立交付或必要审查才增加，遵守并发上限。复用原 Worker 修订，禁止递归委派。只使用当前 Codex 原生可调用且获准的 GPT。命名角色按 `worker_allowed` 核实当前可用列表、精确模型和强度。Spark 仅限明确指定且可用。供应商授权不扩大范围，不接第三方路由。路径不符不自动换模型，主模型继续可做的部分。

## 必要的委派流程

1. 读取[运行契约](templates/AGENTS.md)，按[简报格式](templates/long-horizon-contract.md)保留完整任务和约束，先区分禁止改业务文件与[禁止新建工作文件](templates/long-horizon-contract.md#只读交接)，用 `policy_contract.py <brief> --base-dir <workspace>` 校验；仅发送 `packet_valid=true` 的原件。派工给出原 brief、返回路径或消息交接方式、校验所得 `brief_version`、[Worker短契约](templates/worker-handoff.md)和可直接运行的测试、交接及本回合收尾命令。量化检查同时给出实际值、目标范围和差额。派工使用 `fork_turns="none"`。指纹不写回原 brief。
2. 原 Worker 首次读取完整 brief 和必要输入后直接执行；这次读取同时验证实际路径，无需空跑或另报READY。Worker 不加载协调/路由/审计全文，只按本任务读取必要技能与来源。
3. Luna 合并可程序化自检，通过后在同一命令生成并校验九字段结果。主模型用原 brief [独立校验回传](templates/long-horizon-contract.md#返回结果校验)，单独取退出码和完整回执。缺失、报错、指纹不符或未通过的项不得放行。逐项核对原件，Luna 依照[Astra 审计](templates/astra-audit.md)验收。主模型一次取回关键原件和逐项短结论，完整日志留在证据位置，有疑点再展开。格式问题只补交接，保留产物。完成或失败后结束 Worker 执行。

主模型持续推进[已授权队列](templates/AGENTS.md#已授权队列的持续推进)。启动方跟踪原任务，主模型先推进独立项，有终态回传即验收。确需等待时用可提前返回的较长窗口，单纯等待超时沿原通道续等，不另查状态。逐项验收后才放行依赖项，受阻只暂停相关分支。已有任务沿用冻结契约。

长聊天的历史明显拖累后续推进时，按需使用[长聊天的压缩接续](templates/AGENTS.md#长聊天的压缩接续)。

## 按需资料与检查

普通任务只交付结果、必要证据与遗留事项。计量、详细报告和额外独立审查按用户要求或实际风险启用。单任务在截止点用 `measure_usage.py --by-role-model` 一次汇总用量与等待次数，历史区间用 `audit_recent_usage.py`。见[执行与计量](references/execution-tools.md)、[排查说明](references/TROUBLESHOOTING.md)和[部署](README.md#部署)。

维护时按改动做格式、配置和引用检查；实现或行为有变化再做相关回归。具体方法见[验证指南](references/verification-guide.md)，不默认启动全部测试或模型对照。见[0.5.10 说明](RELEASE-0.5.10.md)。
