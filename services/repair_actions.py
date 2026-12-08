#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.repair_actions -> core.actions.repair_actions."""

from __future__ import annotations

from core.actions.repair_actions import *  # noqa: F401,F403

_impl = __import__("core.actions.repair_actions", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
