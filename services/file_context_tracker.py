#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.file_context_tracker -> core.memory.file_context_tracker."""

from __future__ import annotations

from core.memory.file_context_tracker import *  # noqa: F401,F403

_impl = __import__("core.memory.file_context_tracker", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
