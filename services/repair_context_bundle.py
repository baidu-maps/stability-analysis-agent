#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.repair_context_bundle -> core.context.repair_context_bundle."""

from __future__ import annotations

from core.context.repair_context_bundle import *  # noqa: F401,F403

_impl = __import__("core.context.repair_context_bundle", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
