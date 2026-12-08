#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: tool_system.llm.endpoint_pool -> core.orchestration.llm.endpoint_pool (P2 core/adapters migration)."""

from __future__ import annotations

from core.orchestration.llm.endpoint_pool import *  # noqa: F401,F403

_impl = __import__("core.orchestration.llm.endpoint_pool", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
