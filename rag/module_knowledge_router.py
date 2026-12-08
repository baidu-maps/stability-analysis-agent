#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: rag.module_knowledge_router -> core.rag.module_knowledge_router (P2 core/adapters migration)."""

from __future__ import annotations

from core.rag.module_knowledge_router import *  # noqa: F401,F403

_impl = __import__("core.rag.module_knowledge_router", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
