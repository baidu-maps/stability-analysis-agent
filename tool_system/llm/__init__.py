#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: tool_system.llm -> core.orchestration.llm (P2 migration)."""

from __future__ import annotations

from core.orchestration.llm import *  # noqa: F401,F403

_impl = __import__("core.orchestration.llm", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute to the real module."""
    return getattr(_impl, name)
