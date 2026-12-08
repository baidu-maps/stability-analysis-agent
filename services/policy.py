#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.policy -> core.actions.policy."""

from __future__ import annotations

from core.actions.policy import *  # noqa: F401,F403

_impl = __import__("core.actions.policy", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
