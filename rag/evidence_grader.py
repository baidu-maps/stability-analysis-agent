#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: rag.evidence_grader -> core.rag.evidence_grader (P2 core/adapters migration)."""

from __future__ import annotations

from core.rag.evidence_grader import *  # noqa: F401,F403

_impl = __import__("core.rag.evidence_grader", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
