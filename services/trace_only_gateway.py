#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.trace_only_gateway -> core.actions.trace_only_gateway."""

from __future__ import annotations

from core.actions.trace_only_gateway import *  # noqa: F401,F403

_impl = __import__("core.actions.trace_only_gateway", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
