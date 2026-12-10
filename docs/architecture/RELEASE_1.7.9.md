# 1.7.9.1 / 1.7.9.2 关键改动

本文记录开源仓库在 2026-12-08 的两次提交。更细的执行边界仍以专文为准，不在这里重复。

| 版本 | 提交 | 时间 | 说明 |
|------|------|------|------|
| 1.7.9.1 | `6c466d3cdedf7362f0cae4aaff5683baada0ab11` | 2026-12-08 16:14 +0800 | 核心能力收进 `core/`，补上代码智能、fast 检索、专业调查和 C++ 声明级改码 |
| 1.7.9.2 | `a10e7fe2c47f9ca440b9ecb9217fc7aa5443308b` | 2026-12-08 18:29 +0800 | 修复 wheel 丢掉 `core.output`，并补上统一报告模型 |

`6c466d3` 相对上一版 `1.7.9`（`4656c1a`）改动 583 个文件：新增 296、修改 282、删除 5。命令行用法没有变；历史导入路径仍然可用，实现已经归到 `core/`。`round_0` 提示词骨架没有因为这次调查边界而改写。

## 1.7.9.1：实现收进 `core/`

一次分析由 `domain.RunContext` 串起。它保存这次运行的请求、计划、证据、预算、代码智能和编程执行器，避免 daemon 长驻进程把两次任务的可变状态混在执行器上。

`core/pipeline.py` 提供准备、分析、验证、收尾这些共享阶段。各平台分析仍从现有 Workflow 进入。

| 层 | 位置 | 做什么 |
|---|---|---|
| 一次运行 | `domain/` | `RunContext` 及这次分析的请求、计划、证据和裁决 |
| 编排 | `core/orchestration` | 执行器、direct / LangChain / LangGraph、模型网关和运行预算 |
| 调查 | `core/agents`、`core/planning`、`core/reasoning`、`core/context` | 多轮上下文循环，以及日志、代码、线程、知识、复核等子 Agent |
| 代码智能 | `core/intelligence` | 符号定位、调用关系、源码与历史检索 |
| 编程与修复 | `core/programming`、`core/services` | 补丁、应用、验证和回滚 |
| 动作与权限 | `core/actions` | 工具调用网关、路径权限和运行时动作 |
| 评测与门禁 | `core/evaluation` | 证据等级、修复准入和验证结果 |
| 知识与记忆 | `core/rag`、`core/knowledge_plane`、`core/knowledge`、`core/memory` | 相似案例、知识包、历史挖掘和运行记忆 |
| 输出 | `core/output` | 阶段产物与堆栈解析报告 |
| 壳层与平台工具 | `cli/`、`daemon/`、`tools/`、`workflows/` | 接收材料、展示报告；日志解析、符号化和各平台入口 |

子 Agent 只向主循环提交结构化报告，不能凭空增加日志或源码事实。修复方案先作为提案，写入工作区仍走权限、隔离工作区和验证。

### 旧路径改为兼容转发

下列顶层包不再放实现，导入会转到 `core` 里的对应模块：

| 旧路径 | 现在转到 |
|---|---|
| `services/` | `core.services` |
| `rag/` | `core.rag` |
| `skill_system/` | `core.skill_system` |
| `knowledge_plane/` | `core.knowledge_plane` |
| `prompts/` | `core.prompts` |
| `protocol/` | `core.protocol` |
| `tool_system/` | `core.orchestration`（惰性转发，避免启动时和 `services` 循环导入） |

RAG 种子数据从 `rag/seed_data/` 挪到 `core/rag/seed_data/`。`services/investigation_controller.py` 及其测试删除，调查职责改由上下文循环和子 Agent 承担。

wheel 的包列表在这次提交里加上了 `domain` 和上述 `core.*` 子包，版本号从 `1.7.9` 改为 `1.7.9.1`。

## 1.7.9.1：新增能力

### 代码智能

`CodeIntelligence` 是面向 Agent 的定位与检索门面。`CodeIntelConfig` 为每项能力指定一个权威后端，避免 ctags、rg、clang、语义索引并行做同一件事。可选后端包括符号（ctags / rg / walk）、文件（index / walk）、文本（rg / python）、调用边（auto / clang / rg / both / off）、语义索引、LSP 和 compile database。

`core/intelligence` 同时提供 clang / clangd 适配、语法索引、语义分块、代码图、混合检索、锚点局部搜索、仓库扫描和修复历史查询。大仓库默认关闭语义索引，改走词法检索，以控制延迟。

### fast 检索边界

代码定位/理解产品档位为 **`fast` / `deep`**（当前调试默认 `fast`）。`intel_profile=fast` 收紧首轮和多轮的源码检索：默认不做 ctags 预热和全仓符号索引，锚点搜索只把显式文件列表交给 rg，并带目录数、文件数、调用次数和时间预算。未命中不回退全仓。预算耗尽或后端不可用标为 degraded，不当成符号不存在。LLM 调用次数、墙钟预算与模型 failover 与 deep 一致，不再因 fast+apply 预扣改码名额或只允许切一次模型。

fast 另限制默认分析轮次并下调 04b 扫描量。它不改模型选择，也不是端到端硬超时。旧名 `balanced`/`precise` 归一为 deep。细节见 [CODE_SEARCH_FAST_PROFILE.md](./CODE_SEARCH_FAST_PROFILE.md)。

### 专业调查与证据挑战

确定性解析和符号化先产出日志与源码锚点。需要时再按问题派出日志、代码、线程、知识和复核 Agent。源码和日志里可追溯的观测才是 fact；历史修复、模型解释、静态线程候选和修复提案是 inference 或 unverified。复核 Agent 只能挑战已有证据，不能新增事实。

同一次运行的分析、摘要、调查、挑战和改码补全共用一个 LLM 预算视图。隔离改码失败时不再静默改到原目录，没有审批就停在待授权。细节见 [PROFESSIONAL_INVESTIGATION.md](./PROFESSIONAL_INVESTIGATION.md)。

### C++ 同步与声明级改码

`core/services/cpp_sync_declaration.py` 只在分析文本里出现明确的两行声明块、且锚点成员在可达头文件里唯一存在时，才规划 `std::mutex` 成员声明和 `#include <mutex>`。函数替换引入了新的 `m_*Mutex` / `m_*Lock`、却无法绑定声明时，直接拒绝，不根据散文发明成员，也不在这一步写文件。

配套测试包括 `test/agent_py_tool/test_cpp_sync_declaration.py`、`test/agent_py_tool/test_read_file_class_declaration.py` 和 `test/repair/test_cpp_syntax_gate.py`。

### 测试

`test/core/` 补了架构边界、clang/clangd、fast 检索与流程契约、多 Agent、计划执行、沙箱隔离和 LLM 超时切换等用例。仓库根目录 `README.md` 的架构一览与这次分层对齐。

## 1.7.9.2：把 `core.output` 打进 wheel

1.7.9.1 已经把 `core.output` 写进包列表，但根目录 `.gitignore` 使用了不带前导斜杠的 `output/`。这条规则同时匹配仓库根的构建目录和包目录 `core/output/`，hatchling 按 VCS 排除规则打包时把整个包丢掉了。

这次提交做了三件事：

- `.gitignore` 改为只忽略仓库根的 `/output/`。
- 补进此前被忽略规则挡在版本库外的 `core/output/__init__.py` 和 `core/output/report.py`。`RunReport` 从一次运行的已有结论收集分析正文、门禁、评判和改码结果，并渲染 Markdown / JSON；它不重新计算结论。同目录里原有的阶段产物和堆栈解析报告保持不变。
- `scripts/pypi_release/build_python_dist.sh` 在脱离源码树的目录里解开 wheel，确认 `core/output` 的四个模块都在，并实际导入 `save_analyze_round_artifact` 和 `core.reasoning.analyze_pipeline`。

版本号改为 `1.7.9.2`，说明写在 `CHANGELOG.md`。

## 相关文档

- [README.md 架构一览](../../README.md#架构一览)
- [专业调查、证据挑战与修复运行边界](./PROFESSIONAL_INVESTIGATION.md)
- [Fast 代码检索的执行边界](./CODE_SEARCH_FAST_PROFILE.md)
- [多轮上下文调查](./CONTEXT_LOOP_CONTRACT.md)
- [PyPI 发版脚本](../scripts/PYPI_RELEASE_SCRIPTS.md)
