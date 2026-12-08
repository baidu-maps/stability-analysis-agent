#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.run_snapshot -> core.memory.run_snapshot."""

from __future__ import annotations

from core.memory.run_snapshot import *  # noqa: F401,F403

_impl = __import__("core.memory.run_snapshot", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
