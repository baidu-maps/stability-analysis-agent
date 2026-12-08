#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: protocol.version -> core.protocol.version (P2 core/adapters migration)."""

from __future__ import annotations

from core.protocol.version import *  # noqa: F401,F403

_impl = __import__("core.protocol.version", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
