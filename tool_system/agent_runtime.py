#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: tool_system.agent_runtime -> core.orchestration.agent_runtime (P2 core/adapters migration)."""

from __future__ import annotations

from core.orchestration.agent_runtime import *  # noqa: F401,F403

_impl = __import__("core.orchestration.agent_runtime", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
