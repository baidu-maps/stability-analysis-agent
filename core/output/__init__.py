#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Output：统一报告模型（RunReport）与 Markdown / JSON 渲染，以及阶段产物读写。"""

from core.output.report import REPORT_FILE, RunReport, evaluation_section, render_json, render_markdown, write_report

__all__ = ["REPORT_FILE", "RunReport", "evaluation_section", "render_json", "render_markdown", "write_report"]
