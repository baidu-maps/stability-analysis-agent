#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.decide_scorer -> core.evaluation.decide_scorer."""

from __future__ import annotations

from core.evaluation.decide_scorer import *  # noqa: F401,F403

_impl = __import__("core.evaluation.decide_scorer", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
