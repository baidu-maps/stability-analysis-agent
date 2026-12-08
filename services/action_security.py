#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.action_security -> core.actions.action_security."""

from __future__ import annotations

from core.actions.action_security import *  # noqa: F401,F403

_impl = __import__("core.actions.action_security", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
