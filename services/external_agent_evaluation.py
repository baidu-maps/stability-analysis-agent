#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: services.external_agent_evaluation -> core.evaluation.external_agent_evaluation."""

from __future__ import annotations

from core.evaluation.external_agent_evaluation import *  # noqa: F401,F403

_impl = __import__("core.evaluation.external_agent_evaluation", fromlist=["_"])


def __getattr__(name):
    """Forward any attribute (including underscore names) to the real module."""
    return getattr(_impl, name)
