#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.conclusion_readiness -> core.reasoning.conclusion_readiness."""

from __future__ import annotations

from core.reasoning.conclusion_readiness import *  # noqa: F401,F403

_impl = __import__("core.reasoning.conclusion_readiness", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
