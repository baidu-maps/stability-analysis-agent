#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.context_loop_contract -> core.context.context_loop_contract."""

from __future__ import annotations

from core.context.context_loop_contract import *  # noqa: F401,F403

_impl = __import__("core.context.context_loop_contract", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
