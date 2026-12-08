#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.post_fix_diagnosis -> core.evaluation.post_fix_diagnosis."""

from __future__ import annotations

from core.evaluation.post_fix_diagnosis import *  # noqa: F401,F403

_impl = __import__("core.evaluation.post_fix_diagnosis", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
