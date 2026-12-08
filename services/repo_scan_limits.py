#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.repo_scan_limits -> core.services.repo_scan_limits (P2 core/adapters migration)."""

from __future__ import annotations

from core.services.repo_scan_limits import *  # noqa: F401,F403

_impl = __import__("core.services.repo_scan_limits", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
