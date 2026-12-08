#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: skill_system.__init__ -> core.skill_system.__init__ (P2 core/adapters migration)."""

from __future__ import annotations

from core.skill_system.__init__ import *  # noqa: F401,F403

_impl = __import__("core.skill_system.__init__", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
