#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: rag.metadata_store -> core.rag.metadata_store (P2 core/adapters migration)."""

from __future__ import annotations

from core.rag.metadata_store import *  # noqa: F401,F403

_impl = __import__("core.rag.metadata_store", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
