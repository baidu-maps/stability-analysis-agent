#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.stage_artifacts -> core.output.stage_artifacts."""

from __future__ import annotations

from core.output.stage_artifacts import *  # noqa: F401,F403

_impl = __import__("core.output.stage_artifacts", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
