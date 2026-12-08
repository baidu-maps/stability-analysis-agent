#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: rag.sqlite_compat -> core.rag.sqlite_compat (P2 core/adapters migration)."""

from __future__ import annotations

from core.rag.sqlite_compat import *  # noqa: F401,F403

_impl = __import__("core.rag.sqlite_compat", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
