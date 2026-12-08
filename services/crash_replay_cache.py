#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.crash_replay_cache -> core.memory.crash_replay_cache."""

from __future__ import annotations

from core.memory.crash_replay_cache import *  # noqa: F401,F403

_impl = __import__("core.memory.crash_replay_cache", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
