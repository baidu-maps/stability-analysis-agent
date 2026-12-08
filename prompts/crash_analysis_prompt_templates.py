#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: prompts.crash_analysis_prompt_templates -> core.prompts.crash_analysis_prompt_templates (P2 core/adapters migration)."""

from __future__ import annotations

from core.prompts.crash_analysis_prompt_templates import *  # noqa: F401,F403

_impl = __import__("core.prompts.crash_analysis_prompt_templates", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
