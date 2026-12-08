#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: rag.vector_store_config -> core.rag.vector_store_config (P2 core/adapters migration)."""

from __future__ import annotations

from core.rag.vector_store_config import *  # noqa: F401,F403

_impl = __import__("core.rag.vector_store_config", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
