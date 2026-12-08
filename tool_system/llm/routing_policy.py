#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: tool_system.llm.routing_policy -> core.orchestration.llm.routing_policy (P2 core/adapters migration)."""

from __future__ import annotations

from core.orchestration.llm.routing_policy import *  # noqa: F401,F403

_impl = __import__("core.orchestration.llm.routing_policy", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
