#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: rag.case_writer -> core.rag.case_writer (P2 core/adapters migration)."""

from __future__ import annotations

from core.rag.case_writer import *  # noqa: F401,F403

_impl = __import__("core.rag.case_writer", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
