#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.fix_format_completeness -> core.evaluation.fix_format_completeness."""

from __future__ import annotations

from core.evaluation.fix_format_completeness import *  # noqa: F401,F403

_impl = __import__("core.evaluation.fix_format_completeness", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
