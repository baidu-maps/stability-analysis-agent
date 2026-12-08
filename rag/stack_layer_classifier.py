#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: rag.stack_layer_classifier -> core.rag.stack_layer_classifier (P2 core/adapters migration)."""

from __future__ import annotations

from core.rag.stack_layer_classifier import *  # noqa: F401,F403

_impl = __import__("core.rag.stack_layer_classifier", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
