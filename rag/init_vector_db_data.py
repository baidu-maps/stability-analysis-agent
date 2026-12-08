#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: rag.init_vector_db_data -> core.rag.init_vector_db_data (P2 core/adapters migration)."""

from __future__ import annotations

from core.rag.init_vector_db_data import *  # noqa: F401,F403

_impl = __import__("core.rag.init_vector_db_data", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
