#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.verification_baseline -> core.evaluation.verification_baseline."""

from __future__ import annotations

from core.evaluation.verification_baseline import *  # noqa: F401,F403

_impl = __import__("core.evaluation.verification_baseline", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
