# Stability Analysis Agent

**An open-source Coding Agent for app stability engineering.** It turns Crash, ANR, and OOM incident materials into reviewable root-cause analyses and code fixes. A full analysis runs as a bounded multi-turn investigation: it keeps requesting context while evidence is missing, and it stops when the evidence is sufficient or the budget is spent. When needed, it dispatches a few specialized sub-agents for logs, code, threads, knowledge, and review. Sub-agents submit structured reports to the main loop.

The CLI and Daemon accept materials and present progress and reports. One analysis is carried by a `RunContext` through investigation, code intelligence, repair, and verification.

[简体中文](./README.md) | **English**

[![PyPI](https://img.shields.io/pypi/v/stability-analysis-agent.svg)](https://pypi.org/project/stability-analysis-agent/)
[![Python](https://img.shields.io/badge/Python-3.9%2B-blue.svg)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](./LICENSE)

## Why Stability Problems Need a Dedicated Agent

Stability logs are noisy, address-heavy, and spread across disconnected sources. General-purpose AI coding tools usually need a developer to organize the incident materials before they can reason about them. A dedicated Agent turns those materials into usable diagnostic evidence.

| Stability problem | Limitation of general-purpose AI coding tools | What this Agent provides |
|---|---|---|
| Noisy logs hide the important thread and call stack | Developers must manually filter the relevant crash information | Structured parsing of exception type, crash thread, and key frames |
| Native stacks contain memory addresses only | The model cannot infer a function or source location from an address alone | Address symbolization using matching symbol files |
| The crash location is not always the root cause | Surface-level stack reading leads to guesses | A Crash evidence chain built from the fault address, registers, and call relationships |
| Logs, symbols, and source are separate | Developers must collect and paste context by hand | Automatic correlation and source-context extraction |
| Similar failures happen repeatedly | Analysis knowledge is lost between conversations | Rules and vector-memory retrieval for similar cases |

Investigation is split across logs, code, threads, and knowledge, and a conclusion must cite evidence already in hand. A fix is first a proposal under review. Writing it into the workspace still passes permission checks, an isolated workspace, and verification.

## Architecture at a Glance

### Coding Agent

The core uses code the way a coding agent does. Code intelligence locates symbols, follows call relationships, and retrieves history and related source. The programming layer applies a patch, verifies it, and can roll it back. A repair proposal and an actual edit stay separate: the model may recommend a change, while writing the workspace remains subject to permission and verification.

### Multi-turn Investigation

A full analysis with `scope=full` enters a bounded context loop by default. Each round, the main loop decides whether more evidence is needed, such as a function body, callers, a field, or cross-file context. Confirmed facts, the current hypothesis, and the previous round's conclusion are kept. Rounds, model calls, tool calls, and time all have budgets. The loop stops when the evidence is sufficient or the budget is spent.

### Multi-agent

Sub-agents divide work by the shape of the problem, and the main loop assembles one conclusion. A malformed log goes to the log agent, the default path uses the code agent, thread, lock, or race signals go to the thread agent, and an existing fix proposal goes to the review agent. Knowledge mining fills in material asynchronously beside the main loop. Sub-agents submit structured reports and cannot invent log lines or source facts. A round runs about one or two sub-agents, call counts are capped, and those calls share the main loop's budget.

### Layers

| Layer | Location | Responsibility |
|---|---|---|
| Shells | `cli/`, `daemon/`, `web/` | Accept logs, symbol files, and source; show progress and reports |
| One run | `domain/` | `RunContext` holds this analysis's request, plan, evidence, and decision |
| Orchestration | `core/orchestration` | Executor, direct / LangChain / LangGraph engines, model gateway, and run budget |
| Investigation | `core/agents`, `core/planning`, `core/reasoning`, `core/context` | Multi-turn context loop, plus log, code, thread, knowledge, and review sub-agents |
| Code intelligence | `core/intelligence` | Symbol location, call relationships, source and history retrieval |
| Programming and repair | `core/programming`, `core/services` | Patch, apply, verify, and roll back |
| Actions and permissions | `core/actions` | Tool gateway, path permissions, and runtime actions |
| Evaluation and gates | `core/evaluation` | Evidence grade, repair admission, and verification results |
| Knowledge and memory | `core/rag`, `core/knowledge_plane`, `core/knowledge`, `core/memory` | Similar cases, knowledge packs, history mining, and run memory |
| Platform tools | `tools/`, `workflows/` | Log parsing, symbolization, and Crash, ANR, and Native Leak analysis entry points |

```text
CLI / Daemon / Web
        ↓
RunContext (one analysis)
        ↓
orchestration → multi-turn investigation and sub-agents → code intelligence → programming and repair → evaluation
        ↓
tools / workflows
```

Platform analysis still enters through the existing Workflows. `core/pipeline` defines the shared stages — prepare, analyze, verify, and finalize — for those Workflows to align with. The command-line usage stays the same. Historical import paths such as `tool_system`, `services`, and `rag` still work; their implementations now live under `core/`. A new platform or problem type is added with a Tool, Workflow, or Skill. Evidence grades, review rules, and repair gates are described in [Professional Investigation and Repair Boundaries](./docs/architecture/PROFESSIONAL_INVESTIGATION.md).

## Installation

### Recommended

Requires Python 3.9+. Python 3.10–3.12 is recommended. The default installation includes similar-case retrieval.

```bash
pip install stability-analysis-agent
```

For mainland China network environments, add a pip mirror to the command. For installation failures, Python versions, SSL, and ML dependency issues, see [Installation and Dependency Troubleshooting](./docs/cli/INSTALL_TROUBLESHOOTING.md).

## Quick Start

### Run the Bundled Demo

Clone the repository and start the interactive CLI. Choose “快速开始修复（推荐）” (Quick Start Fix), follow the prompts to configure an LLM and a stack symbolizer, then enter the bundled Demo log, symbol library, and source paths. The flow parses the log, symbolizes the stack, builds the evidence chain, locates source, runs AI analysis, and applies a source fix:

```bash
git clone https://github.com/baidu-maps/stability-analysis-agent.git
cd stability-analysis-agent
sa-agent
```

The first-run menu items to use are:

```text
请选择要执行的操作
❯ 1) 快速开始修复（推荐）
  2) 设置
  3) 帮助
  q) 退出
```

Then follow this path:

```text
1) 快速开始修复（推荐）
  → If no model is configured, enter “大模型与路由设置”
  → If no symbolizer is detected, enter “配置堆栈地址解析工具”
  → Enter the Crash log, symbol directory, and source directory
  → Confirm the execution plan and start the full analysis and source repair
```

The bundled Demo uses these paths:

```text
Crash log:  examples/crash_cases/demo_basic/logs/mac/NullPtr_SIGSEGV_2026-04-08_10-43-08.crash
Symbol dir: examples/crash_cases/demo_basic/lib/mac
Source dir: examples/crash_cases/demo_basic/code_dir
```

### View the Final Result

The Demo's null-pointer Crash is located and fixed. The source changes from:

```cpp
int* p = nullptr;
*p = 42;
```

to:

```cpp
int* p = nullptr;
if (p != nullptr) {
    *p = 42;
} else {
    std::cerr << "错误: 尝试解引用空指针" << std::endl;
}
```

The original file is kept as a backup, and the edit can be reviewed with `git diff`.

The same run also writes a developer-facing final report:

```text
reports/<timestamp>/final_output.md
```

The report answers:

- What happened
- What the root cause is
- Why that conclusion holds
- Which source needs to change
- What fix was applied
- What material is still missing

Its main sections are:

- `故障基本信息`: exception type, signal, crash thread, platform, and crash module
- `三级根因定位`: problem category, triggering mechanism, and specific root cause
- `证据链`: fault address, symbolized frames, source evidence, call chain, and thread information
- `置信度与证据等级`: confidence and the evidence behind it
- `责任归属`: the responsible module, function, or code area
- `修复建议`: code-level fixes and necessary defensive measures
- `需补充材料`: logs, source, or runtime information still needed
- `总结`: cause, fix result, and follow-up recommendations

## Supported Platforms and Capability Boundaries

The built-in Crash analysis path covers iOS, macOS, Android, HarmonyOS, Linux, and Windows. It parses logs, symbolizes stacks, analyzes evidence, extracts source context, and applies AI fixes. Each platform connects through its own log parser, symbolizer, and Workflow. Supported formats are listed in [Crash Log Formats](./docs/tools/CRASH_LOG_FORMATS.md).

Platform differences stay in those adapters. Adding a platform means adding a log-format adapter, a symbolizer, and an analysis Workflow. The core execution framework stays as it is. Third parties can also extend the project with a Tool, Workflow, or Skill.

ANR, OOM, Jank, and JavaScript/ArkTS already have dedicated analysis components. Capabilities and extension points are documented in [Diagnostic Tools](./docs/tools/), the [Tool System Extension Guide](./docs/tools/tool_system/TOOL_SYSTEM_EXTENSION.md), and the [Skill System](./docs/skills/README.md).

## Troubleshooting and Contact

- For usage questions, bugs, and feature requests, open a [GitHub Issue](https://github.com/baidu-maps/stability-analysis-agent/issues).
- For installation, CLI, and extension questions, start with [Installation and Dependency Troubleshooting](./docs/cli/INSTALL_TROUBLESHOOTING.md), the [CLI Guide](./docs/cli/CLI_GUIDE.md), and the [Tool System Extension Guide](./docs/tools/tool_system/TOOL_SYSTEM_EXTENSION.md).
- For security vulnerabilities, follow the [Security Policy](./SECURITY.md) and contact the maintainer privately. Do not disclose details in a public issue.
- When filing an issue, include the version, operating system, command, log format, and a sanitized report. Do not upload API keys or unredacted production data.

Maintainer: [@liuhong996](https://github.com/liuhong996) · [hong9988.dev@gmail.com](mailto:hong9988.dev@gmail.com)

Version history and important changes are tracked in [GitHub Releases](https://github.com/baidu-maps/stability-analysis-agent/releases) and [CHANGELOG.md](./CHANGELOG.md). The project is licensed under [Apache-2.0](./LICENSE). Contribution and DCO requirements are documented in [CONTRIBUTING.md](./CONTRIBUTING.md).

Issues, documentation improvements, and code contributions are welcome.

## Documentation Map

| What you need | Documentation |
|---|---|
| Installation, dependencies, and environment failures | [docs/cli/INSTALL_TROUBLESHOOTING.md](./docs/cli/INSTALL_TROUBLESHOOTING.md) |
| Common CLI usage | [docs/cli/CLI_GUIDE.md](./docs/cli/CLI_GUIDE.md) |
| Complete CLI parameters | [docs/cli/CLI_COMMANDS_REFERENCE.md](./docs/cli/CLI_COMMANDS_REFERENCE.md) |
| Local Web panel | [docs/cli/WEB_UI_GUIDE.md](./docs/cli/WEB_UI_GUIDE.md) |
| Crash log formats | [docs/tools/CRASH_LOG_FORMATS.md](./docs/tools/CRASH_LOG_FORMATS.md) |
| C++, ANR, OOM, JS, and Jank diagnostics | [docs/tools/](./docs/tools/) |
| Skill and extension system | [docs/skills/README.md](./docs/skills/README.md) |
| Layers and module boundaries | [Architecture at a Glance](#architecture-at-a-glance) above · [docs/architecture/README.md](./docs/architecture/README.md) |
| Multi-agent investigation, evidence review, and repair gates | [PROFESSIONAL_INVESTIGATION.md](./docs/architecture/PROFESSIONAL_INVESTIGATION.md) |
| Agent Runtime, Harness lifecycle, and safety boundaries | [AGENT_RUNTIME_LIFECYCLE.md](./docs/architecture/AGENT_RUNTIME_LIFECYCLE.md) · [HARNESS_MIGRATION.md](./docs/cli/HARNESS_MIGRATION.md) |
| Multi-turn context investigation and request protocol | [CONTEXT_LOOP_CONTRACT.md](./docs/architecture/CONTEXT_LOOP_CONTRACT.md) |
| Daemon, Run API, and event streaming | [DAEMON_SERVER_GUIDE.md](./docs/cli/DAEMON_SERVER_GUIDE.md) |
| Post-fix build, test, and verification loop | [VERIFICATION_PROVIDERS.md](./docs/tools/VERIFICATION_PROVIDERS.md) |
| Testing, regression, and Harness evaluation | [docs/testing/README.md](./docs/testing/README.md) · [EVALUATION_MATRIX.md](./docs/testing/EVALUATION_MATRIX.md) |
| Roadmap | [docs/ROADMAP.md](./docs/ROADMAP.md) |
| License and contribution requirements | [LICENSE](./LICENSE) · [CONTRIBUTING.md](./CONTRIBUTING.md) |

## Where to Go Next

- First run: follow [Run the Bundled Demo](#run-the-bundled-demo).
- Have your own Crash log: replace the Demo log, symbol, and source paths with your own.
- Integrate with a team workflow: read the [Skill System](./docs/skills/README.md) and the [CLI Guide](./docs/cli/CLI_GUIDE.md).
- Understand the implementation: read [Architecture at a Glance](#architecture-at-a-glance) above and [Professional Investigation and Repair Boundaries](./docs/architecture/PROFESSIONAL_INVESTIGATION.md).

If this project helps you diagnose or fix a stability issue, consider giving it a [Star on GitHub](https://github.com/baidu-maps/stability-analysis-agent). It helps more developers discover the project and gives useful feedback for later platform and capability work.
