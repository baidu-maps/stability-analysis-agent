#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.memory_feedback -> core.memory.memory_feedback."""

from __future__ import annotations

from core.memory.memory_feedback import *  # noqa: F401,F403

_impl = __import__("core.memory.memory_feedback", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
