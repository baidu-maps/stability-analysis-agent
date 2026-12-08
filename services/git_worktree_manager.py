#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.git_worktree_manager -> core.services.git_worktree_manager (P2 core/adapters migration)."""

from __future__ import annotations

from core.services.git_worktree_manager import *  # noqa: F401,F403

_impl = __import__("core.services.git_worktree_manager", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
