#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.analyze_llm -> core.reasoning.analyze_llm."""

from __future__ import annotations

from core.reasoning.analyze_llm import *  # noqa: F401,F403

_impl = __import__("core.reasoning.analyze_llm", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
