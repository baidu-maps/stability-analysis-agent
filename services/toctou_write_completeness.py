#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.toctou_write_completeness -> core.evaluation.toctou_write_completeness."""

from __future__ import annotations

from core.evaluation.toctou_write_completeness import *  # noqa: F401,F403

_impl = __import__("core.evaluation.toctou_write_completeness", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
