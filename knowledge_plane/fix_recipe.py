#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: knowledge_plane.fix_recipe -> core.knowledge_plane.fix_recipe (P2 core/adapters migration)."""

from __future__ import annotations

from core.knowledge_plane.fix_recipe import *  # noqa: F401,F403

_impl = __import__("core.knowledge_plane.fix_recipe", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
