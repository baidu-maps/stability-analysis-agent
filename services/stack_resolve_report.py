#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.stack_resolve_report -> core.output.stack_resolve_report."""

from __future__ import annotations

from core.output.stack_resolve_report import *  # noqa: F401,F403

_impl = __import__("core.output.stack_resolve_report", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
