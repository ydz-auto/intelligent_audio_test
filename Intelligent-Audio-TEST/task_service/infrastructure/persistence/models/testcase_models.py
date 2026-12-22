# -*- coding: utf-8 -*-
"""task_service 标签与测试用例 PO 定义

归属：task_service（测试用例上下文，Tag 隶属 TestCase）
表：tag_categories / tags / test_case_groups / test_cases / test_case_tags

P5 改造：从 shared/models/models/testcase_models.py 真正下沉到本服务。
shared/models/models/testcase_models.py 改为从这里 re-export。
"""
from shared.models.database import Base, utc8now, utcnow
from sqlalchemy import (
    func, Column, Integer, BigInteger, String, Text, DateTime, Boolean,
    JSON, ForeignKey, Float, UniqueConstraint,
)
from sqlalchemy.orm import relationship


class TagCategory(Base):
    """标签分类模型 (Tag Category Model)
    用于对标签进行分类管理，如人数、场景、语种等。
    """
    __tablename__ = 'tag_categories'
    id = Column(Integer, primary_key=True, autoincrement=True, comment='分类唯一ID')
    name = Column(String(100), nullable=False, comment='分类名称')
    description = Column(Text, comment='分类描述')
    color = Column(String(20), comment='分类颜色标识 (Hex或名称)')
    sort_order = Column(Integer, default=0, comment='排序顺序 (数值越小越靠前)')
    created_by_user_id = Column(BigInteger, nullable=True, index=True, comment='创建者用户ID')
    visibility = Column(String(20), nullable=False, default='shared', server_default='shared', comment='数据可见性 (shared/private，INT-423)')
    updated_by_user_id = Column(BigInteger, nullable=True, comment='最后更新者用户ID')
    created_at = Column(DateTime, default=utc8now, server_default=func.now(), nullable=False, comment='创建时间')
    updated_at = Column(DateTime, default=utc8now, server_default=func.now(), onupdate=utc8now, nullable=False, comment='更新时间')
    deleted = Column(Boolean, nullable=False, default=False, comment='逻辑删除标志')
    deleted_at = Column(DateTime, nullable=True, comment='逻辑删除时间（60天后硬删除）')
    deleted_by_user_id = Column(BigInteger, nullable=True, comment='执行删除操作的用户ID（JWT，INT-141）')

    tags = relationship('Tag', foreign_keys='Tag.category_id', backref='category', lazy=True)


class Tag(Base):
    """通用标签模型 (Tag Model)
    可被应用于测试用例、设备、音频、任务等实体的通用标签。
    """
    __tablename__ = 'tags'
    id = Column(Integer, primary_key=True, autoincrement=True, comment='标签唯一ID')
    name = Column(String(100), nullable=False, comment='标签名称')
    description = Column(Text, comment='标签描述')
    color = Column(String(20), comment='标签颜色标识 (Hex或名称)')
    category_id = Column(Integer, ForeignKey('tag_categories.id'), comment='所属分类ID')
    created_by_user_id = Column(BigInteger, nullable=True, index=True, comment='创建者用户ID')
    visibility = Column(String(20), nullable=False, default='shared', server_default='shared', comment='数据可见性 (shared/private，INT-423)')
    updated_by_user_id = Column(BigInteger, nullable=True, comment='最后更新者用户ID')
    created_at = Column(DateTime, default=utc8now, server_default=func.now(), nullable=False, comment='创建时间')
    updated_at = Column(DateTime, default=utc8now, server_default=func.now(), onupdate=utc8now, nullable=False, comment='更新时间')
    deleted = Column(Boolean, nullable=False, default=False, comment='逻辑删除标志')
    deleted_at = Column(DateTime, nullable=True, comment='逻辑删除时间（60天后硬删除）')
    deleted_by_user_id = Column(BigInteger, nullable=True, comment='执行删除操作的用户ID（JWT，INT-141）')


class TestCaseGroup(Base):
    """测试用例分组模型 (Test Case Group Model)
    用于对测试用例进行逻辑分类管理。
    """
    __tablename__ = 'test_case_groups'
    id = Column(String(50), primary_key=True, comment='分组唯一标识符')
    name = Column(String(100), nullable=False, comment='分组显示名称')
    description = Column(Text, comment='分组详细描述')
    algorithm_type = Column(String(50), comment='关联算法类型 (如: translation, asr, speaker_recognition, tts)')
    created_by_user_id = Column(BigInteger, nullable=True, index=True, comment='创建者用户ID')
    visibility = Column(String(20), nullable=False, default='shared', server_default='shared', comment='数据可见性 (shared/private，INT-423)')
    updated_by_user_id = Column(BigInteger, nullable=True, comment='最后更新者用户ID')
    created_at = Column(DateTime, default=utc8now, server_default=func.now(), nullable=False, comment='创建时间')
    updated_at = Column(DateTime, default=utc8now, server_default=func.now(), onupdate=utc8now, nullable=False, comment='更新时间')
    deleted = Column(Boolean, nullable=False, default=False, comment='逻辑删除标志')
    deleted_at = Column(DateTime, nullable=True, comment='逻辑删除时间（60天后硬删除）')
    deleted_by_user_id = Column(BigInteger, nullable=True, comment='执行删除操作的用户ID（JWT，INT-141）')
    test_cases = relationship('TestCase', foreign_keys='TestCase.group_id', backref='group', lazy=True)


class TestCaseGroupStats(Base):
    """分组统计读模型（CQRS 读侧物化，避免分组列表每次全量遍历用例聚合）。

    分组列表直接读本表（Redis 做读缓存），用例/分组写路径失效后按 TTL 惰性
    重算并回写；口径 = 分组下未删除且可见用例的音频时长之和（秒）。
    """
    __tablename__ = 'test_case_group_stats'
    group_id = Column(String(50), primary_key=True, comment='分组ID（test_case_groups.id）')
    total_duration = Column(Float, nullable=False, default=0.0, server_default='0',
                            comment='分组全部用例音频时长之和（秒）')
    stats_updated_at = Column(DateTime, default=utcnow, server_default=func.now(),
                              nullable=False, comment='统计刷新时间（超过 TTL 惰性重算）')


class TestCase(Base):
    """测试用例模型 (Test Case Model)
    存储测试用例的核心配置信息，包括音频关联、背景噪音设置、算法配置等。
    """
    __tablename__ = 'test_cases'
    id = Column(String(50), primary_key=True, comment='用例唯一标识符')
    name = Column(String(150), nullable=False, comment='用例显示名称')
    description = Column(Text, comment='用例详细描述')
    config = Column(JSON, nullable=False, comment='用例结构性配置 (JSON)，含 rounds/dimensions/background_noise 等，不含算法参数和参考参数')
    algorithm_params = Column(JSON, comment='算法参数（按轮分组 [{round_number, params:[{field_code, field_value}]}]）')
    reference_params = Column(JSON, comment='参考参数路径（按轮分组 [{round_number, reference_params_path}]，内容存文件）')
    group_id = Column(String(50), ForeignKey('test_case_groups.id'), comment='所属分组ID')
    algorithm_type = Column(String(50), comment='关联算法类型 (如: translation, asr, speaker_recognition, tts)')
    # INT-590：评估策略引用 + 覆盖（写时物化——保存用例时按维度 id 逐字段覆盖，
    # 解析结果落库 config.dimensions / config.background_noise，本列另存引用与覆盖源）
    strategy_id = Column(String(50), ForeignKey('evaluation_strategies.id'), nullable=True, index=True, comment='评估策略ID（引用可复用策略，P1 不回灌）')
    strategy_overrides = Column(JSON, nullable=True, comment='评估策略覆盖 JSON（{dimensions, background_noise}，用例级覆盖语义）')
    # INT-1784：(created_by_user_id, visibility) 复合索引覆盖该列，单列索引下线
    created_by_user_id = Column(BigInteger, nullable=True, comment='创建者用户ID')
    # INT-464 跟随用例同步的最小列（与迁移 add_visibility_columns_int423 对齐）：
    # 用例建/改后 task_service 需按本列做「取最宽松」聚合，把引用音频可见性经 gRPC 同步
    visibility = Column(String(20), nullable=False, default='shared', server_default='shared',
                        comment='数据可见性（shared/private，INT-423）')
    # 用例版本化：当前工作副本对应的隐性审计修订号 / 最近一次显性版本
    current_revision_no = Column(Integer, nullable=True, default=0, server_default='0',
                                 comment='当前工作副本对应的最新隐性修订号（每次写入+1）')
    current_version_id = Column(String(50), nullable=True, comment='最近一次显式版本的 ID')
    current_version_name = Column(String(64), nullable=True, comment='最近一次显式版本名称（精确到分钟的日期时间）')
    current_version_revision_no = Column(Integer, nullable=True, comment='最近一次显式版本对应的修订号（判断是否存在未打版本修改）')
    updated_by_user_id = Column(BigInteger, nullable=True, comment='最后更新者用户ID')
    created_at = Column(DateTime, default=utc8now, server_default=func.now(), nullable=False, comment='创建时间')
    updated_at = Column(DateTime, default=utc8now, server_default=func.now(), onupdate=utc8now, nullable=False, comment='更新时间')
    deleted = Column(Boolean, nullable=False, default=False, comment='逻辑删除标志')
    deleted_at = Column(DateTime, nullable=True, comment='逻辑删除时间（60天后硬删除）')
    deleted_by_user_id = Column(BigInteger, nullable=True, comment='执行删除操作的用户ID（JWT，INT-141）')

    tags = relationship('Tag', secondary='test_case_tags',
        primaryjoin='TestCase.id == TestCaseTag.test_case_id',
        secondaryjoin='Tag.id == TestCaseTag.tag_id',
        backref='test_cases')


class TestCaseTag(Base):
    """测试用例标签关联模型 (Test Case-Tag Relation)
    维护测试用例与标签之间的多对多映射关系。
    """
    # sqlite 变体（对齐 favorite_models/INT-299 口径；PG DDL 仍 BIGINT 不变）：
    # BigInteger 主键在 sqlite 测试库不可自增，影子用例标签回填（INT-303）需插入本表
    _PK_BIGINT = BigInteger().with_variant(Integer, 'sqlite')
    __tablename__ = 'test_case_tags'
    id = Column(_PK_BIGINT, primary_key=True, autoincrement=True, comment='主键ID')
    test_case_id = Column(String(50), comment='关联测试用例ID')
    tag_id = Column(BigInteger, comment='关联标签ID')
    created_by_user_id = Column(BigInteger, nullable=True, index=True, comment='创建者用户ID')
    updated_by_user_id = Column(BigInteger, nullable=True, comment='最后更新者用户ID')
    created_at = Column(DateTime, default=utc8now, server_default=func.now(), nullable=False, comment='创建时间')


class TestCaseRevision(Base):
    """测试用例隐性审计修订（每次写入自动追加，永不原地修改）。

    快照保存该次写入后的完整用例内容（含标签名），用于审计追溯、任意修订
    对比与从历史修订恢复。用户不可见，仅审计入口与版本创建引用。
    """
    _PK_BIGINT = BigInteger().with_variant(Integer, 'sqlite')
    __tablename__ = 'test_case_revisions'
    __table_args__ = (
        UniqueConstraint('test_case_id', 'revision_no', name='uq_test_case_revision_no'),
    )
    id = Column(_PK_BIGINT, primary_key=True, autoincrement=True, comment='修订唯一ID')
    test_case_id = Column(String(50), nullable=False, index=True, comment='关联测试用例ID')
    revision_no = Column(Integer, nullable=False, comment='用例内递增修订号（从 1 开始）')
    snapshot = Column(JSON, nullable=False, comment='该修订的完整用例快照')
    change_type = Column(String(30), nullable=False, default='update', comment='变更类型：create/update/batch_update/import/copy/rollback/refresh/...')
    change_source = Column(String(50), nullable=True, comment='具体写入来源（update/batch_action/import/...）')
    change_note = Column(Text, nullable=True, comment='修改说明')
    batch_id = Column(String(50), nullable=True, index=True, comment='批量操作批次号')
    created_by_user_id = Column(BigInteger, nullable=True, comment='操作人用户ID')
    created_at = Column(DateTime, default=utc8now, server_default=func.now(), nullable=False, comment='创建时间')


class TestCaseVersion(Base):
    """测试用例显式版本（用户主动创建，按日期时间命名精确到分钟）。

    版本内容为创建时刻的完整快照副本，创建后不可修改；任务创建时锁定
    当前工作副本（含对应修订），版本仅用于查看/对比/回滚/选择执行。
    """
    __tablename__ = 'test_case_versions'
    __table_args__ = (
        UniqueConstraint('test_case_id', 'version_name', name='uq_test_case_version_name'),
    )
    id = Column(String(50), primary_key=True, comment='版本唯一ID')
    test_case_id = Column(String(50), nullable=False, index=True, comment='关联测试用例ID')
    version_name = Column(String(64), nullable=False, comment='版本名称：YYYY-MM-DD HH:MM（东八区）')
    revision_no = Column(Integer, nullable=False, comment='创建版本时对应的隐性修订号')
    snapshot = Column(JSON, nullable=False, comment='版本完整快照（不可变）')
    note = Column(Text, nullable=True, comment='版本说明')
    created_by_user_id = Column(BigInteger, nullable=True, comment='创建人用户ID')
    created_at = Column(DateTime, default=utc8now, server_default=func.now(), nullable=False, comment='创建时间')
