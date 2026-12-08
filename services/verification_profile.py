#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.verification_profile -> core.evaluation.verification_profile."""

from __future__ import annotations

from core.evaluation.verification_profile import *  # noqa: F401,F403

_impl = __import__("core.evaluation.verification_profile", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
