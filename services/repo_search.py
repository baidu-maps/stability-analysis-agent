#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.repo_search -> core.context.repo_search."""

from __future__ import annotations

from core.context.repo_search import *  # noqa: F401,F403

_impl = __import__("core.context.repo_search", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
