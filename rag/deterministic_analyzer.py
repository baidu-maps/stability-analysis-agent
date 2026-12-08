#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: rag.deterministic_analyzer -> core.rag.deterministic_analyzer (P2 core/adapters migration)."""

from __future__ import annotations

from core.rag.deterministic_analyzer import *  # noqa: F401,F403

_impl = __import__("core.rag.deterministic_analyzer", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
