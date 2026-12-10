# -*- coding: utf-8 -*-
"""analysis_service PO：analysis_records（LLM 分析结论与状态）。

归属：analysis_service。测试事实（test_results / test_result_dimensions）不在此表，
只通过 task_id / test_case_id / result_id 关联；分析属可重算的推断层。
"""
from sqlalchemy import (
    JSON, Column, DateTime, Index, Integer, BigInteger, String, Text,
    UniqueConstraint, func,
)

from shared.models.database import Base, utcnow


class AnalysisRecord(Base):
    """一条分析记录（按 scope 区分用例执行 / 用例评估 / 任务总结）。"""

    __tablename__ = 'analysis_records'
    __table_args__ = (
        UniqueConstraint('scope', 'task_id', 'test_case_id', 'prompt_version',
                         name='uq_analysis_records_key'),
        Index('ix_analysis_records_task_scope', 'task_id', 'scope'),
        Index('ix_analysis_records_task_case', 'task_id', 'test_case_id'),
        Index('ix_analysis_records_status', 'status'),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    scope = Column(String(32), nullable=False, comment='AnalysisScope')
    status = Column(String(20), nullable=False, default='pending',
                    comment='AnalysisStatus')
    task_id = Column(Integer, nullable=False, comment='关联任务ID')
    test_case_id = Column(String(64), nullable=False, default='',
                          comment='关联用例ID（任务级为空串）')
    # 用例级分析覆盖多条结果时为 0；单结果分析时可填具体 result_id
    result_id = Column(Integer, nullable=False, default=0,
                       comment='关联结果ID（0=覆盖该用例全部结果）')
    owner_id = Column(BigInteger, nullable=True,
                      comment='模型归属用户（任务创建人，费用归属）')
    algorithm_type = Column(String(50), nullable=False, default='',
                            comment='算法类型（选择 references profile）')

    # 分析口径追溯
    skill_name = Column(String(100), nullable=False, default='')
    skill_version = Column(String(32), nullable=False, default='')
    content_hash = Column(String(64), nullable=False, default='')
    profile_refs = Column(JSON, nullable=True, comment='使用的算法 profile 文件')
    prompt_version = Column(String(32), nullable=False, default='1',
                            comment='提示词契约版本（参与幂等键）')

    # 模型与用量
    model = Column(String(100), nullable=False, default='')
    provider_id = Column(String(64), nullable=False, default='')
    tokens_in = Column(Integer, nullable=False, default=0)
    tokens_out = Column(Integer, nullable=False, default=0)
    latency_ms = Column(Integer, nullable=False, default=0)
    attempts = Column(Integer, nullable=False, default=0)

    # 结论
    conclusion = Column(Text, nullable=True)
    findings = Column(JSON, nullable=True, comment='结构化结论 JSON')
    severity = Column(String(20), nullable=True, comment='AnalysisSeverity')
    verdict = Column(String(32), nullable=True, comment='AnalysisVerdict（任务级）')

    # 失败
    error_code = Column(String(64), nullable=True, comment='AnalysisErrorCode')
    error_message = Column(Text, nullable=True)

    # 大上下文/原始输出快照指针（按需）
    context_uri = Column(String(500), nullable=True)
    context_sha256 = Column(String(64), nullable=True)
    raw_output_uri = Column(String(500), nullable=True)
    raw_output_sha256 = Column(String(64), nullable=True)

    created_at = Column(DateTime, nullable=False, default=utcnow,
                        server_default=func.now())
    updated_at = Column(DateTime, nullable=False, default=utcnow,
                        server_default=func.now(), onupdate=utcnow)
    completed_at = Column(DateTime, nullable=True)
