#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: rag.memory_retriever -> core.rag.memory_retriever (P2 core/adapters migration)."""

from __future__ import annotations

from core.rag.memory_retriever import *  # noqa: F401,F403

_impl = __import__("core.rag.memory_retriever", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
