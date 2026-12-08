#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: knowledge_plane.chunk -> core.knowledge_plane.chunk (P2 core/adapters migration)."""

from __future__ import annotations

from core.knowledge_plane.chunk import *  # noqa: F401,F403

_impl = __import__("core.knowledge_plane.chunk", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
