#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.repository_evidence -> core.context.repository_evidence."""

from __future__ import annotations

from core.context.repository_evidence import *  # noqa: F401,F403

_impl = __import__("core.context.repository_evidence", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
