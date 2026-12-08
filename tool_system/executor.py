#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: tool_system.executor -> core.orchestration.executor (P2 core/adapters migration)."""

from __future__ import annotations

from core.orchestration.executor import *  # noqa: F401,F403

_impl = __import__("core.orchestration.executor", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
