# -*- coding: utf-8 -*-
"""analysis_service PO 注册（导入即注册到 Base.metadata）。"""
from analysis_service.infrastructure.persistence.models.analysis_models import (  # noqa: F401
    AnalysisRecord,
)

__all__ = ['AnalysisRecord']
