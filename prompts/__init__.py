#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: prompts.__init__ -> core.prompts.__init__ (P2 core/adapters migration)."""

from __future__ import annotations

from core.prompts.__init__ import *  # noqa: F401,F403

_impl = __import__("core.prompts.__init__", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
