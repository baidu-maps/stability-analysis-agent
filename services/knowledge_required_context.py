#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.knowledge_required_context -> core.context.knowledge_required_context."""

from __future__ import annotations

from core.context.knowledge_required_context import *  # noqa: F401,F403

_impl = __import__("core.context.knowledge_required_context", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
