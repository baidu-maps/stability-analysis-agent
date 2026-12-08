"""Language Server Protocol adapter interface."""
from core.intelligence.lsp.lsp_adapter import (
    LspAdapter,
    LspNotConfiguredAdapter,
    LspServerSpec,
)

__all__ = ["LspAdapter", "LspNotConfiguredAdapter", "LspServerSpec"]