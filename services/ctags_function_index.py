#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.ctags_function_index -> core.services.ctags_function_index (P2 core/adapters migration)."""

from __future__ import annotations

from core.services.ctags_function_index import *  # noqa: F401,F403

_impl = __import__("core.services.ctags_function_index", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
