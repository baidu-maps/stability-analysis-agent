#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: rag.__init__ -> core.rag.__init__ (P2 core/adapters migration)."""

from __future__ import annotations

from core.rag.__init__ import *  # noqa: F401,F403

_impl = __import__("core.rag.__init__", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
