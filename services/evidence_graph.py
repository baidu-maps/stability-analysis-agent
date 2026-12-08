#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.evidence_graph -> core.context.evidence_graph."""

from __future__ import annotations

from core.context.evidence_graph import *  # noqa: F401,F403

_impl = __import__("core.context.evidence_graph", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
