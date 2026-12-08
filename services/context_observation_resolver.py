#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.context_observation_resolver -> core.context.context_observation_resolver."""

from __future__ import annotations

from core.context.context_observation_resolver import *  # noqa: F401,F403

_impl = __import__("core.context.context_observation_resolver", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
