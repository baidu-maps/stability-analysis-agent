#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.diff_review -> core.evaluation.diff_review."""

from __future__ import annotations

from core.evaluation.diff_review import *  # noqa: F401,F403

_impl = __import__("core.evaluation.diff_review", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
