#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: tool_system.tool -> core.actions.tool."""

from __future__ import annotations

from core.actions.tool import *  # noqa: F401,F403

_impl = __import__("core.actions.tool", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
