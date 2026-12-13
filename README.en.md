# codex-crew 0.5.6

English | [简体中文](README.md)

A lightweight Codex collaboration skill. Use programs for deterministic work and keep simple tasks in the primary session. Delegate complete deliverables only when the benefit covers added context, handoff and audit costs; reuse the original worker for revisions. The primary model inspects actual outputs and continues the authorized task chain. Models are optional paths, not a mandatory three-model pipeline; context controls are maintained in the [operating rules](templates/AGENTS.md#路由与范围).

The [eligible primary session](scripts/policy_contract.py) keeps the user's reasoning effort. Bounded work uses GPT-6 Luna/max; necessary independent complex work uses GPT-6.1 Sol/xhigh. Startup evidence and eligibility are maintained in [SKILL.md](SKILL.md). Models and roles are not a mandatory pipeline.

## What's new in 0.5.6

If you're upgrading from 0.5.3, you can now use GPT-6.2 Sol, GPT-6.2 Astra or GPT-6.3 Astra as the coordinator at your selected reasoning effort.

- **Resume from an accepted file.** The original worker gets the file path, version, next step and runnable command. Before using `/compact` in a long chat, save the remaining queue, worker identity, brief and acceptance receipts. Resume in the same chat.
- **Avoid duplicate progress checks.** The agent that starts a command tracks it. The coordinator can advance independent work and checks the actual output before starting a dependent task. Long logs stay local, with a summary, exceptions and a link to the original.
- **Inspect usage on demand.** Review historical usage by date, model, reasoning effort and role, with cached and uncached input shown separately. The handoff tool can fill in file hashes, task identifiers and evidence from completed checks.

For example, when reviewing a batch of documents, try this request:

> Have the original worker continue from the last accepted file. Check the revision before exporting it. If a source is missing, flag the affected document and continue with the others.

[Download 0.5.6 and its SHA-256 checksum](https://github.com/LuyuTeaRoom/codex-crew/releases/tag/v0.5.6) · [Execution and usage examples](references/execution-tools.md)

## Install

Place this repository in a local skill directory or link it from `~/.agents/skills/codex-crew`. Check existing entries and roles first. Merge only required [project settings](templates/project-config.toml) and [operating rules](templates/AGENTS.md), preserving permissions and user configuration. Worker templates are [Luna](templates/agent-luna.toml) and [Sol](templates/agent-sol.toml).

Workers read the original brief and [short contract](templates/worker-handoff.md); the primary verifies the returned contract and actual artifacts. Luna outputs receive the existing [Sol audit](templates/sol-audit.md). Detailed reports, usage measurement and additional independent review are enabled when requested or needed for the task's risk.

## Optional tools

`current_session.py` reads current-thread configuration evidence when needed; `policy_contract.py` checks brief/result contracts. On macOS/Linux, `single_item.py` requires an external `task_process.py` selected with `--manager`; that manager is not installed by this repository. `measure_usage.py` independently reads local rollout JSONL files and reports deduplicated usage, cached/uncached inputs and snapshot/complete status. `audit_recent_usage.py` groups local usage by date range, model, role and parent task. See [tool usage](references/execution-tools.md).

## Checks

```sh
python3 -B scripts/validate.py
python3 -B -m unittest discover -s tests -v
```

Only external-manager integration cases are skipped when the manager is unavailable. See [verification](references/verification-guide.md) and [0.5.6 release notes](RELEASE-0.5.6.md).
