#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.code_index_service -> core.services.code_index_service (P2 core/adapters migration)."""

from __future__ import annotations

from core.services.code_index_service import *  # noqa: F401,F403

_impl = __import__("core.services.code_index_service", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
