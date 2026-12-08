"""Adapter-compatible view of the run's sole audited LLM boundary."""
from types import SimpleNamespace
from core.orchestration.workflow import WorkflowContext


class BudgetedLLMAdapter:
    """No executor or secret resolution: retain the caller's actual adapter."""

    def __init__(self, adapter, trace=None, context=None):
        self._adapter = adapter
        self._context = context or WorkflowContext(adapter, None, {}, trace=trace)

    def __getattr__(self, name):
        return getattr(self._adapter, name)

    def chat(self, messages, **kwargs):
        return self._context.call_llm("", messages=messages, **kwargs)

    def stream(self, messages, **kwargs):
        return self._context.call_llm_stream("", messages=messages, **kwargs)

    def invoke(self, prompt, **kwargs):
        return self.chat([{"role": "user", "content": str(prompt)}], **kwargs)

    def __call__(self, prompt, **kwargs):
        return self.invoke(prompt, **kwargs).content

    def rebind(self, adapter):
        return BudgetedLLMAdapter(adapter, trace=self._context.trace)


class _LegacyChatAdapter:
    def __init__(self, adapter):
        self.adapter = adapter

    def __getattr__(self, name):
        return getattr(self.adapter, name)

    def chat(self, messages, **kwargs):
        prompt = "\n".join(str(m.get("content") or "") for m in messages)
        response = self.adapter.invoke(prompt) if hasattr(self.adapter, "invoke") else self.adapter(prompt)
        return response if hasattr(response, "content") else SimpleNamespace(
            content=str(response or ""), usage=None, metadata={})


def budgeted_adapter(adapter, *, trace=None, context=None):
    if adapter is None:
        return adapter
    if isinstance(adapter, BudgetedLLMAdapter):
        if context is not None and context is not adapter._context:
            return BudgetedLLMAdapter(adapter._adapter, context=context)
        if trace is not None and trace is not adapter._context.trace:
            return BudgetedLLMAdapter(adapter._adapter, trace=trace)
        return adapter
    actual = adapter if hasattr(adapter, "chat") else _LegacyChatAdapter(adapter)
    return BudgetedLLMAdapter(actual, trace=trace, context=context)
