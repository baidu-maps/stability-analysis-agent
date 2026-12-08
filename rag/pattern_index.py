#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: rag.pattern_index -> core.rag.pattern_index (P2 core/adapters migration)."""

from __future__ import annotations

from core.rag.pattern_index import *  # noqa: F401,F403

_impl = __import__("core.rag.pattern_index", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
