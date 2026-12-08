#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: rag.fault_mode_matcher -> core.rag.fault_mode_matcher (P2 core/adapters migration)."""

from __future__ import annotations

from core.rag.fault_mode_matcher import *  # noqa: F401,F403

_impl = __import__("core.rag.fault_mode_matcher", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
