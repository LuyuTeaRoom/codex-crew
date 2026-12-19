# 单项执行与本地用量计量

单项执行 CLI 依赖外部 `task_process.py`，可用 `--manager` 指定；计量 CLI 可独立读取本地 rollout。这两个标准库工具不创建队列，也不会调用模型。单项工具每次只启动一条显式命令；下一项是否放行仍由主协调者判断。

主模型用一次命令校验原简报和当前结果契约、核对实际产物及必要证据、落验收回执。命令默认只返回结论、异常与证据位置，语义或异常判断再定向补读；在同一决策轮保存决定，再调用 `run` 启动已放行的下一项。可将本项启动、等待、结果摘要读取合并为一次工具往返。完整结果和日志留原位，回传状态、退出码、关键产物、异常及来源；需要核对内容时再定向读取。

## 目录清单与差异

只比较普通文件的相对路径、字节数和 SHA-256。忽略符号链接、空目录和权限变化。输出用扫描目录外的新文件，已有文件不覆盖。第一次命令生成清单并返回摘要，主模型按任务要求核对内容，保留已验收的 SHA-256。

```sh
python3 -B scripts/file_manifest.py old-tree --output baseline.json
```

主模型放行后，单独执行比较。传入验收时保留的指纹，勿从待核对的清单临时重算。基线不符或目录不可读则失败，不生成差异文件。输出按 added、removed、modified 列出变化，终端只显示数量、路径和指纹。语义、权限等其他要求另行核对。

```sh
python3 -B scripts/file_manifest.py new-tree --baseline baseline.json --sha256 "$ACCEPTED_SHA256" --output changes.json
```

## 启动一项工作

按本次工具可等待时长、剩余期限和沟通要求给 `WAIT_SECONDS` 赋值。允许提前返回时优先用较长窗口。

`scripts/single_item.py run` 要求给出工作目录、chat/thread ID、turn ID、job 名、进程期限、job 索引和命令。命令以 argv 形式传入，不经过 shell：

```sh
python3 -B scripts/single_item.py run \
  --cwd /tmp/task-a \
  --task THREAD_ID --turn TURN_ID \
  --name task-a --timeout 300 --wait "$WAIT_SECONDS" \
  --result /tmp/task-a/result.json \
  --job-index /tmp/task-a/jobs.json \
  -- python3 -B /path/to/task.py --input /path/to/input.json
```

`--timeout` 是进程管理器的执行上限；`--wait` 是本次调用等待并轮询 job 的最长时间。等待结束仍在运行时，输出保留原 job ID、`RUNNING` 状态、退出码（尚无时为 `null`）、日志路径和 job 索引路径。后续查询优先使用同一个索引的有界等待，在程序内合并采样，不会再启动任务：

```sh
python3 -B scripts/single_item.py status \
  --job-id JOB_ID --job-index /tmp/task-a/jobs.json --wait "$WAIT_SECONDS"
```

`status --wait`默认0，保持立即查询；`run --wait`和`status --wait`均接受有限非负秒数，实际值按当前工具等待限制和进度沟通要求选择。等待期间轻量观察本地状态文件，变化、异常、到期或定期复核时由管理器确认。返回的 `wait.samples` 是检查次数，`wait.manager_queries` 是实际管理器状态查询次数，两者均区别于主模型请求数。另有 limit_seconds、elapsed_seconds 和 exhausted；等待耗尽且进程仍运行时继续返回RUNNING，执行期限耗尽才返回TIMED_OUT。内部采样只在最终回传时读取结果文件。

可用 `--manager /path/to/task_process.py` 覆盖管理器位置，也可设置 `CODEX_PROCESS_MANAGER`；默认位置是 `${CODEX_HOME:-~/.codex}/process_manager/task_process.py`。若当前会话设置了 `CODEX_THREAD_ID`，`--task` 必须与其相同，这样后续 `status` 才能查询同一个 chat 的 job。结果文件缺失或不是 JSON 时，`result.state` 分别为 `missing` 或 `invalid_json`，进程状态与退出码仍单独返回。`PROCESS_FAILED` 不会因结果文件中出现某个状态字段变成成功。

普通测试命令可省略 `--result`，一次回传终态、退出码和日志索引；结果状态为 `not_requested`。运行前用重复的 `--check-input ID PATH` 把实际检验的输入文件版本记录到同一个job索引。相对路径以 `--cwd` 为准。日志全文按需读取。

## 生成交接

```sh
python3 -B scripts/policy_contract.py brief.json --base-dir /path/to/workspace \
  --assemble-result result.json --job-index jobs.json < draft.json
```

草稿写实际结论、改动、产物索引、逐项验收和遗留。产物索引给出id、path、range；程序补哈希、任务ID、修订和简报指纹。已执行的 `validation` 条目写 criterion、status、inputs、evidence；引用受管命令时给 `job_id`，程序沿用启动前记录的输入版本并生成命令、日志位置和退出码。未关联命令的检查提供已有检查凭据及当时的 `input_versions`。实际未执行的检查记录原因。由原契约校验草稿生成的九字段结果，再落盘；证据版本不匹配时退回。主模型仍核对实际产物和必要证据，再决定接续。

有任务专用检查时，派工给一条可执行命令。比如 `python3 -B check_report.py && python3 -B "$policy" "$brief" --base-dir "$workspace" --assemble-result result.json < draft.json`。检查程序复用任务输入，一次报告独立错误，有错返回非零。给出可操作的差额。比如周报按首尾去空白后的字符数验收，超长时同时给当前长度、上限和至少应减少的字符数。正文只改一次再复核，仍超限时检查计数口径与重复内容。不同任务沿用各自的长度单位。检查所用版本写入草稿。只在本次命令成功且回执有效时采用新结果。失败时保留已有成品，不能通过流水线或收尾命令掩盖退出码。真实 FAIL、PARTIAL、BLOCKED 按原交接路径如实记录。

主模型验收 Luna 时在原 `--result` 命令加 `--audit-summary`。仅校验有效时在同一回执附 `audit`，含结果原始字节 SHA-256、任务与修订、状态、改动、逐项输入与证据 ID 或未执行原因、遗留项。`evidence_locations` 按证据 ID 去重，给出文件位置和范围，相对路径以 `--base-dir` 为准。原件保留路径、范围、方法、条件和版本。无需另存摘要。有效的 PARTIAL 或 BLOCKED 仍须处理。

## 短审计

Astra 审计者核对原件后提供实际审计者、明确决定及逐项发现。以下只示例一个验收项。将路径、判断和证据位置换成本次实际内容。

```bash
python3 -B "$policy" "$brief" --result "$result" --base-dir "$workspace" --audit-note "$receipt" <<'JSON' || exit $?
{"auditor":"gpt-6.3-astra/high","decision":"RETURN","findings":{"A1":"report.md 第 3 行合计与 data.csv 第 2–9 行差 2，修正后复核。"}}
JSON
```

命令按当前原件重新校验，要求与主模型保存的完整 `--audit-summary` 回执一致。仅成功时返回 `note`，可以作为独立审计记录保存。只接受声明为 `gpt-6.3-astra/high` 的审计者，拒绝缺项、重复项和对非 PASS 的 ACCEPT。命令成功仅表示记录有效，须读取决定。审计者身份、内容和结论由主模型据真实执行记录核对。无可用回执或受只读限制时沿用原审计方式，校验异常先处理，不能绕过。


## 精简回传与文件数量

结果视图在内存中生成，完整结果继续使用调用者指定的原文件。长摘要和大型列表提供有界预览、条目总数及省略标记；关键状态、验证、未完成和错误保留可见概要。result.summary与truncations合计默认最多12000个JSON字符，长summary文本最多1200字符、列表预览最多3项；原件路径、哈希和进程信息另计。validation_status_counts统计全部验证条目，失败、阻塞和未执行条目优先预览。truncations说明原件字段位置、原总数和已展示数量。回传附原件摘要和字段位置，需要完整内容时按字段定向读取。进程状态、退出码、结果文件状态分别判断，摘要不能替代业务验收。

每个工作包使用一个固定目录和一份job索引，连续查询与同项修订复用原路径。新验证产物放在技能发现目录外的任务工作区，例如 `work/crew-validation/`。避免把含 SKILL.md 的快照放回技能目录，Git 忽略规则不能保证宿主忽略。已有证据保留原位，源码测试仍在 tests/。一次查询不新增summary副本、采样快照或时间戳目录；无变化不改写索引。job索引的固定锁文件继续复用。管理器仍保留每个实际启动进程的状态和日志，用于确认退出及审计。

文件分两类管理：交付物、原始结果、验收及计量证据保留；只清理由本次任务产生、已确认无用的临时内容。任务验收和进程收尾后，可以按任务目录整体归档；后续清理先列出候选，再人工确认保留期限与删除范围。现有历史目录、运行中任务及其证据不自动删除。普通交付按需保存一份最终说明，避免再复制整套证据到多个位置。

## 计量本地 rollout

单来源可直接给路径、thread、turn 和角色：

```sh
python3 -B scripts/measure_usage.py \
  --rollout /path/to/rollout.jsonl \
  --thread-id THREAD_ID --turn-id TURN_ID --role coordinator \
  --output /path/to/usage.json
```

多来源合用一个 JSON 文件，每轮修订按实际 turn 列出。加 `--by-role-model` 同次返回角色和模型用量及 `coordinator_waits`。只计主模型在指定日志中可见的 `wait_agent` 调用，按线程、回合和调用 ID 去重。observed 为可见次数，timed_out 为明确超时次数，unknown_outcome 为缺少可判定结果的次数。日志裁剪或快照可能漏掉调用。相对 rollout 路径以该 JSON 文件所在目录为基准：

```json
{
  "sources": [
    {"path": "coordinator.jsonl", "thread_id": "THREAD_A", "turn_id": "TURN_A", "role": "coordinator"},
    {"path": "worker.jsonl", "thread_id": "THREAD_B", "turn_id": "TURN_B", "role": "worker"}
  ]
}
```

```sh
python3 -B scripts/measure_usage.py \
  --source-json /path/to/sources.json --by-role-model --output /path/to/usage.json
```

每个来源优先读取带原生 response ID 的响应 usage，并按 ID 去重；同一来源没有这类数据时，使用 `token_count.info.total_token_usage` 的累计差分。一个来源不会把响应 usage 和累计差分相加。累计差分没有 response ID，因此不会伪造 ID，报告也会说明这类来源无法跨来源按响应 ID 去重。重复配置的同一 rollout/thread/turn 只计一次。

报告按 coordinator 和 worker 分列。`cached_input_tokens` 是 `input_tokens` 的子集，`reasoning_output_tokens` 是 `output_tokens` 的子集；违反这两项关系的输入会被拒绝。总量不会把子集或 `total_tokens` 再加一次。`non_cached_input_tokens` 仅在 input 与 cached 值都已知时计算。缺失计量写为 `null`。只有观察到目标 turn 的结束事件才标为 `complete`；进行中的 turn 是 `snapshot`，未找到目标 turn 则为 `not_found`。不完整来源不会被标成完整总额。

计量只读取已有 rollout，不重放或重新执行工作。它统计可观察到的 usage，不补造尚未写入日志的尾部计量，也不判断任务内容是否正确或是否通过主协调者验收。

评测开始时确定统一的截止点；记录一次任务验收与进程收尾，复用本工具生成一份用量结果。进行中的回合交付一次带截止时间的快照；回合结束后需要完整总量时离线补齐。报告按“实际结果、直接原因、优化动作”组织，用响应次数与平均输入、缓存/非缓存、输出来解释 token 变化，用准备、执行、验收和收尾区间解释耗时。

## 模型级归因与历史审计

`measure_usage.py`在原角色维度之外记录模型和推理强度。模型取原生响应明确身份或对应回合的`turn_context`，缺失为unknown，不从Worker名称或线程最后一次设置推断。响应证据保留ID、时间、源行号和可取得的`root_turn_id`；同一回合切换模型时分别归因。保留原CLI、角色汇总和缺失值语义。

批量接口`extract_rollout`一次流式读取同一路径的各回合，`build_report_from_extracted`对已筛选的事件汇总和去重；用于历史审计时无需按回合反复读取整份日志。

`audit_recent_usage.py`只读本地线程索引及rollout，按响应时间筛选日期，包含旧聊天在窗口内继续的活动。日期参数按指定时区解释，结束日期包含当天。例如审计两个完整自然周：

```sh
python3 -B scripts/audit_recent_usage.py \
  --start-date 2026-11-16 --end-date 2026-11-29 \
  --timezone Asia/Shanghai --output-dir /path/to/audit
```

本机长扫描按现有进程管理约定启动。`--discover-only`只生成来源清单；`--prepare-only`保存精简元数据；`--reuse-prepared`复用同一日期窗口的元数据，避免重新扫描原文。压缩日志通过已有`zstd`命令流式读取，不自动安装依赖，不修改原日志。

输出包含来源清单、模型/强度与角色汇总、逐回合记录、父子任务关联及覆盖缺口。crew具名角色、与Worker关联的主回合、调用过crew路径的回合分别列示；出现路径或角色不等于完整流程已验收。系统辅助会话另列，不混入用户任务费用估值。审查用途只在文本或Agent路径有线索时标记，不能把所有同模型调用算作审查。

可用`--rates-json /path/to/rates.json`传入有来源与核实日期的费率，`rates`按模型名映射`[非缓存输入, 缓存输入, 输出]`的每百万token费率。未提供费率或未识别模型时保留未计价数量；Standard同费率估值不是历史账单或套餐额度。失败、重试和未完成回合继续保留，质量、业务成功与净节省仍需对应产物或同条件对照。

## 历史协作统计

`audit_recent_usage.py` 的 `collaboration` 统计实际关联。用父线程与唯一原生根回合核对主回合，按子线程与子回合去重。跨期续办只计窗口内活动。窗口外主回合列入 roots_outside_window，缺少父记录列入 roots_not_observed。spawn_attempts 是尝试次数，含失败。failed_spawns 只计能用调用 ID 核对的明确错误回执。差值不能当作实际启动数。

`crew_linked_parent_turns` 和 `crew_exact_task_members` 要求双方简报指纹相符。自定义角色也可匹配。只有同名角色或路径不足以确认。未知归属见 crew_unknown_workers。缺用量时保留有活动证据的回合，不推算花费。计量不判定业务验收，acceptance 保持 unknown。

`crew_related_union`、`crew_root_tasks` 与终端的 crew_models 保留宽口径费用，含规则查阅、维护及主模型自身业务。不要将其解释为委派增量。旧版预处理索引可回读，但 coverage.brief_fingerprints_collected 为 false 时不能确认归属。要核对归属请在新输出目录重新处理原日志。
