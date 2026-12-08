#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: skill_system.skill_templates.memory_leak_analysis -> core.skill_system.skill_templates.memory_leak_analysis (P2 core/adapters migration)."""

from __future__ import annotations

from core.skill_system.skill_templates.memory_leak_analysis import *  # noqa: F401,F403

_impl = __import__("core.skill_system.skill_templates.memory_leak_analysis", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
