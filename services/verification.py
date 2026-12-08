#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.verification -> core.evaluation.verification."""

from __future__ import annotations

from core.evaluation.verification import *  # noqa: F401,F403

_impl = __import__("core.evaluation.verification", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
