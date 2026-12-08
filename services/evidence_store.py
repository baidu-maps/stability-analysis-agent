#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.evidence_store -> core.context.evidence_store."""

from __future__ import annotations

from core.context.evidence_store import *  # noqa: F401,F403

_impl = __import__("core.context.evidence_store", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
