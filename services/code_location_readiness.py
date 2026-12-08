#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.code_location_readiness -> core.evaluation.code_location_readiness."""

from __future__ import annotations

from core.evaluation.code_location_readiness import *  # noqa: F401,F403

_impl = __import__("core.evaluation.code_location_readiness", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
