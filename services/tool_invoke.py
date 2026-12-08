#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.tool_invoke -> core.actions.tool_invoke."""

from __future__ import annotations

from core.actions.tool_invoke import *  # noqa: F401,F403

_impl = __import__("core.actions.tool_invoke", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
