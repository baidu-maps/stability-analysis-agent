#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.agent_output_parser -> core.reasoning.agent_output_parser."""

from __future__ import annotations

from core.reasoning.agent_output_parser import *  # noqa: F401,F403

_impl = __import__("core.reasoning.agent_output_parser", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
