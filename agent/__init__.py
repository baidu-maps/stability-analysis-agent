#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: agent.__init__ -> core.agent.__init__ (P2 core/adapters migration)."""

from __future__ import annotations

from core.agent.__init__ import *  # noqa: F401,F403

_impl = __import__("core.agent.__init__", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
