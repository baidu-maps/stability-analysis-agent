#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: tool_system.tool_gateway -> core.actions.tool_gateway."""

from __future__ import annotations

from core.actions.tool_gateway import *  # noqa: F401,F403

_impl = __import__("core.actions.tool_gateway", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
