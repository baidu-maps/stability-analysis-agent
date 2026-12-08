#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.harness_judge -> core.evaluation.harness_judge."""

from __future__ import annotations

from core.evaluation.harness_judge import *  # noqa: F401,F403

_impl = __import__("core.evaluation.harness_judge", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
