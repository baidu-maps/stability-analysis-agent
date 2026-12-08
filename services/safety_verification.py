#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.safety_verification -> core.evaluation.safety_verification."""

from __future__ import annotations

from core.evaluation.safety_verification import *  # noqa: F401,F403

_impl = __import__("core.evaluation.safety_verification", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
