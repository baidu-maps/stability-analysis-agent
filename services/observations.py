#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.observations -> core.memory.observations."""

from __future__ import annotations

from core.memory.observations import *  # noqa: F401,F403

_impl = __import__("core.memory.observations", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
