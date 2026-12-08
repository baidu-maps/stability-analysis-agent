#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: rag.vector_database_integration -> core.rag.vector_database_integration (P2 core/adapters migration)."""

from __future__ import annotations

from core.rag.vector_database_integration import *  # noqa: F401,F403

_impl = __import__("core.rag.vector_database_integration", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
