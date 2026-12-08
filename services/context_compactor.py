#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.context_compactor -> core.context.context_compactor."""

from __future__ import annotations

from core.context.context_compactor import *  # noqa: F401,F403

_impl = __import__("core.context.context_compactor", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
