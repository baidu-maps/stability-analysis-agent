#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.crash_repo_map -> core.context.crash_repo_map."""

from __future__ import annotations

from core.context.crash_repo_map import *  # noqa: F401,F403

_impl = __import__("core.context.crash_repo_map", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
