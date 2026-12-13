---
name: codex-crew
description: 仅用于实际委派可独立验收的工作包，或审查和维护 codex-crew 规则。按当前权限核对模型、写入范围、证据交接和必要审计。普通任务直接完成。
license: MIT
metadata:
  version: 0.5.6
  author: codex-crew contributors
---

# codex-crew 0.5.6

主模型负责目标、判断和验收。简单任务自己做，确定性操作用程序。只有可独立交付的工作包在计入上下文、交接和必要审计后仍有收益，才考虑委派。维护本技能不要求具备派工资格。

## 启动条件

只在准备派工时核对当前主会话。许可名单见 [COORDINATOR_MODELS](scripts/policy_contract.py)，沿用用户选择的模型和推理强度，不设速度或强度门槛。依次使用当前运行时、本线程本回合的 turn_context、用户对当前设置的明确说明。已知不符即停止新增派工，不用低优先级值覆盖冲突证据。

证据不足时运行 `python3 -B scripts/current_session.py`，仅传已知的 runtime/user model 和 effort，以 `crew_start_allowed` 为准。未知时主模型继续可做的工作，不猜测、不切模型。回合内复用，换回合或设置变化后下次派工前重查，已有任务沿用冻结契约并核实收尾。

## 工作角色与模型选择

| 工作 | 路径 | 约束 |
|---|---|---|
| 编排、连续判断、整合、最终验收 | 当前主模型 | 保持用户设置，不另起协调者 |
| 可独立验收的调查、实现或审查 | 优先 `codex_luna_max_worker` / `gpt-6-luna` / `max` | Astra 主会话须先计入 Sol 审计成本 |
| 必要的独立复杂工作或行为审查 | `codex_sol_xhigh_worker` / `gpt-6.1-sol` / `xhigh` | Sol 主会话直接审计 Luna，独立审查另用不同上下文 |

按完整成品划分输入、写入归属、接口和验收，不按读取、实现、测试拆人。通常 0–1 个 Worker，独立交付或必要审查才增加，遵守并发上限。复用原 Worker 修订，禁止递归委派。调用前核实当前工具、角色、精确模型及强度。其他模型须用户明确授权，不自动替换 Luna，不默认增加 Spark。路径不符时只用支持且获准的方式，注明差异。

## 必要的委派流程

1. 读取[运行契约](templates/AGENTS.md)，按[简报格式](templates/long-horizon-contract.md)保存完整任务和约束，用 `policy_contract.py <brief> --base-dir <workspace>` 校验；仅发送 `packet_valid=true` 的原件。派工给出原 brief、返回路径、校验所得 `brief_version`、[Worker短契约](templates/worker-handoff.md)和可直接运行的测试、交接及本回合收尾命令，使用 `fork_turns="none"`。指纹不写回原 brief。
2. 原 Worker 首次读取完整 brief 和必要输入后直接执行；这次读取同时验证实际路径，无需空跑或另报READY。Worker 不加载协调/路由/审计全文，只按本任务读取必要技能与来源。
3. Worker 自检后用现有契约工具生成并校验固定九字段结果。主模型以保存的原 brief 运行 `policy_contract.py <brief> --result <result> --base-dir <workspace>`，把契约校验和实际产物核对合在一次验收命令，保留回执并按需补读；Luna 结果按[Sol审计](templates/sol-audit.md)验收。格式问题只补交接，保留产物；完成或失败后结束 Worker 执行。

主模型持续推进整条已授权队列。需要判断的项验收后再放行，受阻只暂停依赖部分；执行、复用、修订和停止边界见[队列约定](templates/AGENTS.md#已授权队列的持续推进)。已有运行任务沿用冻结契约。

长聊天的历史明显拖累后续推进时，按需使用[长聊天的压缩接续](templates/AGENTS.md#长聊天的压缩接续)。

## 按需资料与检查

普通任务只交付结果、必要证据与遗留事项。计量、详细报告和额外独立审查按用户要求或实际风险启用，沿用现有记录。已放行本地命令优先合并等待和摘要回传；完整结果保留原位并定向补读，重复查询复用固定文件。工具调用见[执行与计量](references/execution-tools.md)，故障时读[排查说明](references/TROUBLESHOOTING.md)，部署见[README](README.md#部署)。

维护时按改动做格式、配置和引用检查；实现或行为有变化再做相关回归。具体方法见[验证指南](references/verification-guide.md)，不默认启动全部测试或模型对照。版本说明见[0.5.6记录](RELEASE-0.5.6.md)。
