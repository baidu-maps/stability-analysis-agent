#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.repair_pipeline -> core.services.repair_pipeline (P2 core/adapters migration)."""

from __future__ import annotations

from core.services.repair_pipeline import *  # noqa: F401,F403

_impl = __import__("core.services.repair_pipeline", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
