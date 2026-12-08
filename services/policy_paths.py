#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.policy_paths -> core.actions.policy_paths."""

from __future__ import annotations

from core.actions.policy_paths import *  # noqa: F401,F403

_impl = __import__("core.actions.policy_paths", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
