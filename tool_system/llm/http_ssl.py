#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: tool_system.llm.http_ssl -> core.orchestration.llm.http_ssl (P2 core/adapters migration)."""

from __future__ import annotations

from core.orchestration.llm.http_ssl import *  # noqa: F401,F403

_impl = __import__("core.orchestration.llm.http_ssl", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
