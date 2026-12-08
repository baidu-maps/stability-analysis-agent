"""Repair facade adapting the existing proposal/diagnosis loop, not a new executor."""
from core.agents.contract import AgentReport, MissingContext, Task
from core.orchestration.llm_gateway import budgeted_adapter


class RepairAgent:
    name = "repair_agent"
    capabilities = ["repair-proposal"]

    def __init__(self, programming_executor=None, llm_adapter=None, trace=None):
        self.executor = programming_executor
        self.trace = trace
        self.llm = budgeted_adapter(llm_adapter, trace=trace)

    def run(self, task: Task):
        """Proposal/diagnosis only; dispatch cannot execute patches or commands."""
        from core.services.repair_edit_loop import revise_fix_plan_with_llm
        report = AgentReport(agent=self.name, task_id=task.task_id, confidence="low")
        plan, error = revise_fix_plan_with_llm(
            llm_adapter=self.llm, overlay=str(task.context.get("feedback") or task.goal),
            analysis_text=str(task.context.get("analysis") or ""))
        report.status = "degraded" if error else "ok"
        report.summary = "修复proposal待既有权限和静态门禁审核"
        report.metrics.update(proposal=plan, layer="inference", execution="not_executed")
        if error:
            report.missing_context.append(MissingContext(kind="repair_proposal", detail=error, blocking=True))
        return report

    def execute(self, **kwargs):
        """Runtime entry retaining ProgrammingExecutor's policy/worktree gates.

        Existing CodeFixer completion and repair_edit_loop already are the repair
        agent loop. Do not call run() first and duplicate the model proposal.
        """
        if self.executor is None:
            raise RuntimeError("ProgrammingExecutor unavailable")
        kwargs["llm_adapter"] = budgeted_adapter(
            kwargs.get("llm_adapter") or self.llm, trace=self.trace)
        return self.executor.execute(**kwargs)
