# 专业调查、证据挑战与修复运行边界

## 角色与真实接线

确定性 parser/symbolizer 先产出日志与源码锚点。RunContext 持有 CI、
ProgrammingExecutor、trace、预算和证据存储，WorkflowContext 借用这些能力。
analyze_pipeline 显式传递 prepare，ContextLoop 按实际请求符号派发子任务。

- Log：复用 parser；只有无法解析的输入才按需调用模型，结果标为推理。
- Code：定位、源码、调用关系及历史；对已有假设按需理解，输出必须引用证据
  并声明反驳条件。调用图候选不等于运行时事实。
- Thread：先 build 实际线程模型，消费 synchronizations 字典和 task_flow；
  static-candidates 不证明真实竞争，possible 是未核实而不是 contradiction。
- Verify（兼容旧名称）：EvidenceReview。按需 LLM 挑战输出 contradictions、
  missing_context 和 refutation_tasks；验证引用和假设 ID，禁止新增 fact。
  无效输出不能解除门禁。确定性证据覆盖、反驳条件、阻塞缺口和 build/test
  结果检查仍决定最终 status/confidence；主循环最终门禁拥有修复准入裁决权。
- RepairAgent：适配已有 CodeFixer completion/repair_edit_loop 的 agent 循环。
  run() 只返回待审核 proposal；runtime 的 execute() 委托同一个
  ProgrammingExecutor，不先重复生成 proposal，不注册自动执行路由。
  worktree、source identity、diff review、approval、verify、rollback、
  sync 继续走既有 repair pipeline，LLM 不能授予执行权限。
  此适配不强化或替换旧策略：既有 repair-gate bypass、source-identity warning、
  worktree 失败后的原地降级仍按原配置处理；不要将“复用门禁”解释为一律禁止原地改码。

## 事实、推理与引用

源码/日志的可追溯观测才是 fact；历史修复、模型解释、挑战、proposal、
  静态线程候选均是 inference 或 unverified。模型不能新增源码位置、日志、
构建成功和授权。挑战必须引用已提供的 ref；contradiction 至少引用两条不同
证据。引用校验只证明引用存在，不能证明模型解释必然正确。
refutation_tasks 保留在报告 metrics 与 ledger，作为下一轮主模型的调查建议；
不自动执行模型给出的命令，仍需主循环提出受控 context 请求或走既有验证审批。

子报告先进入统一 evidence/observation ledger，带 source、hypothesis、
revision，再渲染给后续轮；末轮也消费完成报告。报告缓存包含 actual agent、
模型和 working revision。ctags 不再以 HEAD 将不同源码子目录混为一份索引，
查询不能回退到根外或已删除文件。

## 唯一 LLM 预算边界

WorkflowContext 是运行的调用边界，BudgetedLLMAdapter 是兼容 chat/stream/
invoke/callable 的视图，不创建执行器或重新解析密钥。analyze、摘要、专业调查、
挑战、定向挖掘、repair completion、修订、approval resume 和 failover
均使用该视图/上下文。嵌套包装幂等，failover 继承原 trace。
独立旧 API 未提供 trace 时保留兼容，创建独立无限额上下文；嵌入方必须显式
传运行 trace/包装 adapter 才能共享运行上限。

调度和缓存命中不是 LLM 调用。每次实际 adapter 调用（包括失败/重试）计一次，
调用准入加锁，usage 以 call_id 去重。为主循环终局审核保留调用额度；
预算拒绝不得当作 provider 错误继续 failover。Direct OpenAI SDK 隐藏重试关闭，
Direct adapter 内部兼容性重发移除，重试在外层可审计。内置 LangChain/
LangGraph 的 ChatOpenAI 初始化也设置 max_retries=0，stream usage callback
由适配器消费，不传给 provider。自定义/替换的第三方模型内部重试仍不受保证。

chat/stream 服务端 usage 不可得时使用字符估计；stream 延迟到消费时计调用，
完成或提前关闭均计用量。服务端 usage 可得时采用
reported/reported_partial；不可得时按输入/输出字符估算并标明 estimated/estimated_partial。
这是预算估计，不是账单精确值；未报告的思考 token/成本不能精确计量，
阻塞期间无法实时阻止已经生成的 token 超限。

## 异步知识与取消

memory_pattern 区分 hit/miss/unavailable；仅真实 miss 调度同一知识实例定向挖掘。
后台 Git 历史读取 → 受预算 LLM → 候选推理 → 实际 pending → hook.drain →
ledger → 下一轮/末轮。次数与符号冷却限制继续有效。
知识 home 和取消上下文为线程局部，不能修改进程环境污染并发任务。

定向 deadline 传给只读 Git 的 subprocess timeout 和 WorkflowContext 的 HTTP
timeout。Git timeout 会终止等待的进程；预取消阻止下一次 Git/LLM 请求。
运行剩余时间也限制 HTTP timeout；返回后再次检查取消且保留已发生用量。
HTTP/socket timeout 是连接/读取等待界限，不是线程硬终止；取消不会立即关闭
正在阻塞的第三方 SDK、Git 子进程树或所有 provider transport。
自定义 invoke/callable 不支持 timeout 时只能在调用前后协作检查。

## 启用与兼容

默认 full/context_loop 在有假设时按需进行专业调查和 EvidenceReview。
Python problem 支持 `evidence_review_llm: false` 关闭模型挑战但保留确定性门禁；
`input_understanding: true` 开启输入理解前置（复用 parse_result 不重复 LLM）。
这些为 Python API 配置，不冒充未实现的 CLI 参数。
已有 CLI `--apply-ai-fixes` 继续通过 runtime/RepairAgent/ProgrammingExecutor；
真实 build/test 仍需要既有 verification 配置与授权，compile_commands 存在不代表通过。

缺 adapter、依赖、证据或预算时显式 degraded/unavailable，不伪造成功。
没有新增 provider、密钥读取或线上测试；round_0 提示词骨架保持不变。

## 沙箱与隔离

`core/services/sandbox.py` 提供 `SandboxProvider` 抽象，`resolve_provider()` 按
`STABILITY_AGENT_SANDBOX`（或配置 `mode`）选择：

- `worktree`（默认）：写隔离，能力如实标注 `os_level_isolation=false`；
- `container`：需要 docker/podman，缺失或镜像策略未接入时**显式不可用**；
- `in_place`：不是沙箱，直接拒绝，必须走审批。

改码阶段（`repair_pipeline._prepare_repair_workspace`）隔离失败不再静默原地改码：
没有 `unisolated_workspace` 审批时返回 `status=pending` 并要求授权，
`worktree_isolation_fallback.mode=pending_approval`；持有审批才降级为 `in_place`
并记录 `approval_id`。`BD_SA_APPLY_IN_PLACE` 仍是逃生阀。

验证阶段（`CommandVerificationProvider`）接受可选 `sandbox` 句柄，命令经
`wrap_command()` 包装（容器模式下加 `--network` 与挂载），环境经 `command_env()` 覆盖。

路径边界默认严格：`PolicyEngine()` 的 `require_allowed_roots` 默认为真，
`paths_within_allowed_roots(..., strict=True)` 同义；未配置 `allowed_roots` 时
携带路径的调用一律拒绝，避免「沙箱内没有边界等于没有沙箱」。
需要放开的显式出口有两个：构造时传 `require_allowed_roots=False`，
或设置 `STABILITY_AGENT_ALLOW_UNBOUNDED_ROOTS=1`。
`code_fixer` 的工具网关改为传入本次 `code_roots` 作为边界。

## 离线验证

`test/core/test_real_architecture_boundaries.py` 覆盖真实 facade、CLI、SDK 请求
边界、Git deadline、pending 回流、模型挑战引用、repair budget 和 stream。
同时运行 core/harness/cli、repair 权限与兼容测试、compileall、git diff --check。
AI regression fixture 保持原样，其既有 patch/提取器失败单独报告，不改 fixture
掩盖。真实网络模型质量和第三方 provider 的账单精度不在离线测试保证范围内。
