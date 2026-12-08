#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.code_fixer -> core.services.code_fixer (P2 core/adapters migration)."""

from __future__ import annotations

from core.services.code_fixer import *  # noqa: F401,F403

_impl = __import__("core.services.code_fixer", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
