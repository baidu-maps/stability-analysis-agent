#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.patch_static_check -> core.evaluation.patch_static_check."""

from __future__ import annotations

from core.evaluation.patch_static_check import *  # noqa: F401,F403

_impl = __import__("core.evaluation.patch_static_check", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
