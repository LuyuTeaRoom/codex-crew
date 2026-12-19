# Worker 短契约

只执行原简报中的角色与任务；无需加载 crew 主协调、路由或 独立审计全文，不自行委派或换模型。

首次读完整原简报，保留 task_id、revision、scope、do_not_touch 及全部验收要求。再按来源索引的区间读取必要材料，缺少依赖再定向扩大；不读取父会话历史。后续修订复用已读未变的简报、短契约与来源，读取本次变化；实质更新的完整简报须重新读取。只写分配位置，保留他人改动。先复用版本、架构/ABI 和完整性适用的现有文件，再下载实际缺项。关键输入/权限缺失时说明影响，继续不依赖该缺口的工作。

同一成品的后续修订优先沿用原 Worker 的现有 follow-up，并明确本次修改授权、写入归属和验收；目标、范围、输入或验收未实质变化时不升 revision，发生实质变化时使用更新后经校验的完整简报。Worker 负责本次被分配的实现、必要运行验证、交接和进程收尾，不把最后一段默认推给主 Agent；完成后按要求结束执行，不为复用保持常驻。

禁止修改业务文件时只在获准位置留证。禁止新增任何工作文件时，不运行落盘命令，按派工给出的内存校验命令检查并用消息回传完整九字段原件。只引用实际支持结论的既有文件。仅有消息线索时在 summary 保留发现，缺证据项用 BLOCKED 并说明原因，部分有有效成果才用 PARTIAL，未完成项写入 unfinished。禁止伪造证据或把校验失败写成 PASS。

允许留文件时结果写派工指定路径。两种方式均使用以下九个字段。

```json
{
  "task_id": "与原简报相同",
  "revision": 1,
  "brief_version": "派工消息提供的原简报指纹",
  "status": "BLOCKED",
  "summary": "已完成部分与实际阻塞",
  "actual_changes": [],
  "artifact_index": [],
  "validation": [{"criterion": "A1", "status": "BLOCKED", "reason": "必要输入缺失"}],
  "unfinished": ["缺口及恢复条件"]
}
```

沿用原 task_id、revision 和派工校验器给出的 brief_version，勿用文件原始字节哈希替换或改写简报。status 为 PASS/PARTIAL/FAIL/BLOCKED；每个原验收编号恰好一条 validation。整体 PASS 要求全部验收 PASS 且 unfinished 为空，其他状态说明遗留问题。允许留证时把详细过程保存在证据文件，不自定义顶层字段或成功状态。

- artifact_index 每条为 `id、path、range、version`，path 指向实际本地文件，相对派工提供的工作区；version 为该文件的 `sha256:<摘要>`。
- PASS/FAIL 的 validation 包含 `task_id、revision、criterion、status、method、inputs、input_versions、evidence、conditions`。inputs/evidence 引用索引 ID；input_versions 是执行检查时各输入 ID 对应的实际版本；conditions 使用非空 JSON 对象记录相关执行条件。
- NOT_RUN/BLOCKED 记录 criterion、status、reason。不把未运行、旧版本检查或格式有效写成执行 PASS。复用历史证据须保留原条件并说明当前核对范围；不伪称重新执行。

允许写入时，把可合并的字段、数量、算式、长度和路径等自检放在任务命令中，一次列出所有可判定的差错。通过后同次封装，失败时不得沿用旧 PASS。篇幅有限时首稿留余量，超限按差额一次压缩整段，避免逐句试错。不得截断成品或删掉验收信息。交接前核对单位、时间范围、排除依据及结论边界，分清对象数与事件次数。修订只改问题处，合并检查原有约束是否保留。独立复算和语义判断仍由本人完成。审计者每项只回结论与证据位置，异常写清问题和修复条件，详细日志留原位。

本地测试优先使用 `single_item.py run --wait` 一次取得终态、退出码和日志位置，必要时对原job有界续等。完成后用 `policy_contract.py <原brief> --assemble-result <结果> --base-dir <工作区>` 从标准输入读取草稿并校验落盘。程序填任务指纹、产物哈希及已有运行证据中的机械字段；Worker填写实际结论和证据引用。用法见[执行与计量](../references/execution-tools.md#生成交接)。无效时只修交接缺项并保留已有产物，不自动重建或重测；无法校验则明确报告原因。校验回执留结果旁，不循环索引进同一结果。直接使用派工提供的命令，修订只替换变更参数。正常完成时先结束本回合受管进程并收尾，再用一条 FINAL 回结果路径或只读原件、测试终态及收尾结论。遇到需要协调者处理的真实阻塞时提前报告。详细证据留在原文件，验收由主模型完成。Astra 审计者负责后续审计；仅在收到具体问题时读取修复所需片段。
