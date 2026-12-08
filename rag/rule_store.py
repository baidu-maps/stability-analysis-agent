#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: rag.rule_store -> core.rag.rule_store (P2 core/adapters migration)."""

from __future__ import annotations

from core.rag.rule_store import *  # noqa: F401,F403

_impl = __import__("core.rag.rule_store", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
