# -*- coding: utf-8 -*-
"""
voice_llm 算法种子数据

> 数据以数据库为金标对齐（2026-10-14，INT-364）：用例参数/设备字段/参考参数/映射/
> 关联均与智能语音测试库真实状态逐字段核对一致。

功能：
1. 注册 voice_llm 算法定义（algorithm_definitions）
2. 用例专属参数（case_algorithm_params）说明——INT-2095 起不再软删；定义由
   scripts/migrations/202610/seed_voice_llm_case_params_int2095.py 幂等维护
3. 注册 voice_llm 设备输出字段（algorithm_device_params）
4. 注册 voice_llm API 输入/输出字段（algorithm_api_params）
5. 注册 voice_llm 参考参数定义（algorithm_reference_params）
6. 注册 voice_llm 参数映射（param_mappings）
7. 注册 voice_llm 算法-维度关联（algorithm_dimension_relations）

使用方法：
    cd Intelligent-Audio-TEST
    python scripts/migrations/202609/seed_voice_llm.py

注意：此脚本可重复执行（幂等），使用 ON CONFLICT DO NOTHING
"""

import sys
import os
from sqlalchemy import create_engine, text

# INT-1652：幂等重跑可跳过的 DDL 错误一律按 SQLSTATE 判定，不按异常文本 ——
# SQLAlchemy 的异常串里带原 SQL，`ADD COLUMN IF NOT EXISTS ...` 让 'exists'
# 命中**所有**错误：lock_timeout（55P03）会被当成「列已存在」吞掉，随后事务
# 已中止，下一步才以 InFailedSqlTransaction 报出来（2026-10-23 事故现场）。
_IGNORABLE_DDL_STATES = {
    '42701',  # duplicate_column
    '42P07',  # duplicate_table / relation already exists
    '42710',  # duplicate_object
    '42P06',  # duplicate_schema
    '42703',  # undefined_column
    '42P01',  # undefined_table
    '42704',  # undefined_object
    '42883',  # undefined_function
    '3F000',  # invalid_schema_name
}


def _ddl_sqlstate(exc):
    """取 psycopg2 的 SQLSTATE（SQLAlchemy 把原始异常挂在 .orig 上）。"""
    orig = getattr(exc, 'orig', None)
    return getattr(orig, 'pgcode', None) or getattr(exc, 'pgcode', None)


def _is_ignorable_ddl_error(exc):
    """幂等重跑的「已就绪 / 不存在」类错误（锁超时等真实失败不算）。"""
    return _ddl_sqlstate(exc) in _IGNORABLE_DDL_STATES


POSTGRES_URI = os.environ.get(
    'DATABASE_URI',
    'postgresql://intelligent_audio_test:intelligent_audio_test666@localhost:5432/intelligent_audio_test'
)


def _upsert_relation(conn, dim_id):
    """注册 voice_llm → 维度关联（幂等），返回 'active' / 'revived' / 'inserted'。

    INT-2293（沿用 INT-2292 判据）：`uq_algorithm_dimension` 是
    `WHERE deleted = false` 的部分唯一索引，旧实现只
    `SELECT id ... WHERE algorithm_type=... AND dimension_id=...`、不看 deleted，
    关联一旦软删种子永远跳过、不复活。改为按唯一键全量判：
      1. 有生效行 → 直接复用（不复活任何软删行）；
      2. 无生效行 → 复活 id 最新的一条，复活前把同键其它行显式置软删；
      3. 无行 → INSERT。
    """
    active = conn.execute(text(
        "SELECT id FROM algorithm_dimension_relations "
        "WHERE algorithm_type = 'voice_llm' AND dimension_id = :did "
        "AND deleted = FALSE ORDER BY id DESC LIMIT 1"
    ), {'did': dim_id}).fetchone()
    if active:
        return 'active'

    revive = conn.execute(text(
        "SELECT id FROM algorithm_dimension_relations "
        "WHERE algorithm_type = 'voice_llm' AND dimension_id = :did "
        "AND deleted = TRUE ORDER BY id DESC LIMIT 1"
    ), {'did': dim_id}).fetchone()
    if revive:
        conn.execute(text(
            "UPDATE algorithm_dimension_relations SET deleted = TRUE, updated_at = NOW() "
            "WHERE algorithm_type = 'voice_llm' AND dimension_id = :did "
            "AND deleted = FALSE AND id <> :id"
        ), {'did': dim_id, 'id': revive[0]})
        conn.execute(text(
            "UPDATE algorithm_dimension_relations SET deleted = FALSE, updated_at = NOW() "
            "WHERE id = :id"
        ), {'id': revive[0]})
        return 'revived'

    conn.execute(text(
        "INSERT INTO algorithm_dimension_relations "
        "  (algorithm_type, dimension_id, is_default, weight, deleted, "
        "   created_at, updated_at) "
        "VALUES "
        "  ('voice_llm', :did, FALSE, 1.0, FALSE, NOW(), NOW())"
    ), {'did': dim_id})
    return 'inserted'


def seed_voice_llm():
    engine = create_engine(POSTGRES_URI)

    with engine.begin() as conn:
        # ============================================================
        # Step 1: 确保 scope 列存在
        # ============================================================
        print("=== Step 1: 确保 case_algorithm_params.scope 列存在 ===")
        try:
            conn.execute(text(
                "ALTER TABLE case_algorithm_params "
                "ADD COLUMN IF NOT EXISTS scope VARCHAR(20) NOT NULL DEFAULT 'common'"
            ))
            print("  + scope 列已就绪")
        except Exception as e:
            if _is_ignorable_ddl_error(e):
                print("  - scope 列已存在")
            else:
                raise RuntimeError(
                    f'case_algorithm_params.scope 列 DDL 失败'
                    f'（SQLSTATE={_ddl_sqlstate(e)}）: {e}') from e

        for col_name, col_type in [('min_value', 'FLOAT'), ('max_value', 'FLOAT'), ('step', 'FLOAT'), ('unit', 'VARCHAR(20)')]:
            try:
                conn.execute(text(
                    f"ALTER TABLE case_algorithm_params ADD COLUMN IF NOT EXISTS {col_name} {col_type}"
                ))
            except Exception as e:
                if _is_ignorable_ddl_error(e):
                    pass
                else:
                    raise RuntimeError(
                        f'case_algorithm_params.{col_name} 列 DDL 失败'
                        f'（SQLSTATE={_ddl_sqlstate(e)}）: {e}') from e
        print("  + min_value/max_value/step/unit 列已就绪")

        # ============================================================
        # Step 2: 注册 voice_llm 算法定义
        # ============================================================
        print("\n=== Step 2: 注册 voice_llm 算法定义 ===")
        existing = conn.execute(text(
            "SELECT id FROM algorithm_definitions WHERE type = 'voice_llm' AND deleted = false"
        )).fetchone()

        if existing:
            print("  - voice_llm 算法定义已存在，跳过")
        else:
            conn.execute(text(
                "INSERT INTO algorithm_definitions "
                "  (type, name, description, status, display_order, deleted, created_at, updated_at) "
                "VALUES "
                "  ('voice_llm', '小艺语音大模型', '语音大模型交互测试', 'online', 100, false, NOW(), NOW())"
            ))
            print("  + voice_llm 算法定义已插入")

        # ============================================================
        # Step 3: 用例专属参数（case_algorithm_params）——不再软删
        # ============================================================
        print("\n=== Step 3: voice_llm 用例参数 (case_algorithm_params) 说明 ===")

        # INT-2095 根因修复：此前本步把 voice_llm 的 case_algorithm_params 全部软删
        # （注释称「用例参数已迁移到其他表管理」，实际未迁移），而 form-schema 的
        # 数据源恒为 case_algorithm_params(deleted=false) 定义表 → 软删后批量设置
        # 算法参数弹窗恒空态。现改为不再软删；定义由
        # scripts/migrations/202610/seed_voice_llm_case_params_int2095.py 幂等维护。
        active_count = conn.execute(text(
            "SELECT count(*) FROM case_algorithm_params "
            "WHERE algorithm_type = 'voice_llm' AND deleted = false"
        )).fetchone()[0]
        print(f"  voice_llm 未删除用例参数 {active_count} 条"
              f"（定义由 seed_voice_llm_case_params_int2095.py 维护，本步不再软删）")

        # ============================================================
        # Step 4: 注册设备输出字段（algorithm_device_params）
        # ============================================================
        print("\n=== Step 4: 注册 voice_llm 设备输出字段 (algorithm_device_params) ===")

        # 清理旧的 asr_text/asr_rttm/asr_stm/record_path/device_status（voice_llm 不使用这些字段）
        obsolete_device_codes = ['asr_text', 'asr_rttm', 'asr_stm', 'record_path', 'device_status']
        deleted_dev = conn.execute(text(
            "DELETE FROM algorithm_device_params "
            "WHERE algorithm_type = 'voice_llm' AND param_code IN :codes"
        ), {'codes': tuple(obsolete_device_codes)}).rowcount
        if deleted_dev:
            print(f"  清理 {deleted_dev} 条旧设备输出字段（asr_text/asr_rttm/asr_stm/record_path/device_status）")

        device_params = [
            ('voice_llm', 'start_ms', '输入音频开始播放时间', 'timestamp', 'output', False, None, 0, False),
            ('voice_llm', 'end_ms', '输入音频停止播放时间', 'timestamp', 'output', False, None, 0, False),
            ('voice_llm', 'first_frame_ms', '录屏开始世界时间', 'timestamp', 'output', False, None, 0, False),
            ('voice_llm', 'wav_path', '录音文件', 'text', 'output', False, None, 0, False),
            ('voice_llm', 'input_text', '录屏文件', 'text', 'output', False, None, 10, False),
            ('voice_llm', 'question', '用户提问', 'text', 'output', False, None, 11, False),
            ('voice_llm', 'answer', '小艺回答', 'text', 'output', False, None, 12, False),
            # 说话人时间轴（多轨）：user 段 + ai 段 → STM/RTTM 文本，供前端时间轴对比
            ('voice_llm', 'stm_hyp', '说话人时间轴(STM)', 'stm', 'output', False, None, 16, False),
            ('voice_llm', 'rttm_hyp', '说话人时间轴(RTTM)', 'rttm', 'output', False, None, 17, False),
        ]

        dev_inserted = 0
        dev_skipped = 0
        for dp in device_params:
            (algo_type, param_code, param_name, param_type, direction,
             required, default_value, ui_order, hidden) = dp

            existing = conn.execute(text(
                "SELECT id FROM algorithm_device_params "
                "WHERE algorithm_type = :at AND param_code = :pc AND direction = :dir"
            ), {'at': algo_type, 'pc': param_code, 'dir': direction}).fetchone()

            if existing:
                print(f"  - {param_code} 已存在")
                dev_skipped += 1
            else:
                conn.execute(text(
                    "INSERT INTO algorithm_device_params "
                    "  (algorithm_type, param_code, param_name, param_type, direction, "
                    "   required, default_value, ui_order, hidden, deleted, created_at, updated_at) "
                    "VALUES "
                    "  (:at, :pc, :pn, :pt, :dir, :req, :dv, :uo, :hid, false, NOW(), NOW())"
                ), {
                    'at': algo_type, 'pc': param_code, 'pn': param_name,
                    'pt': param_type, 'dir': direction, 'req': required,
                    'dv': default_value, 'uo': ui_order, 'hid': hidden
                })
                print(f"  + {param_code} ({param_type}, {direction})")
                dev_inserted += 1

        print(f"  插入 {dev_inserted} 条，跳过 {dev_skipped} 条")

        # ============================================================
        # Step 5: 注册 API 输入/输出字段（algorithm_api_params）
        # ============================================================
        print("\n=== Step 5: 注册 voice_llm API 字段 (algorithm_api_params) ===")

        api_params = [
            # 输入字段（仅算法本身的输入，会话协议字段由执行引擎管理）
            ('voice_llm', 'input_text', '输入文本', 'text', 'input', False, None, 10, False),
            ('voice_llm', 'input_audio', '输入音频', 'audio_file', 'input', False, None, 11, False),
            # 输出字段（仅算法本身的输出，response_latency 等由执行引擎采集）
            ('voice_llm', 'response_audio', '回复音频', 'audio_file', 'output', False, None, 21, False),
            # 说话人时间轴（E2E / API 两链路同口径）：user/ai 双轨段 → STM/RTTM 文本
            ('voice_llm', 'stm_hyp', '说话人时间轴(STM)', 'stm', 'output', False, None, 23, False),
            ('voice_llm', 'rttm_hyp', '说话人时间轴(RTTM)', 'rttm', 'output', False, None, 24, False),
        ]

        # 清理旧的 llm_response 字段（voice_llm 不使用此 API 输出字段，由设备驱动 answer 提供）
        obsolete_api_codes = ['llm_response']
        deleted_api = conn.execute(text(
            "DELETE FROM algorithm_api_params "
            "WHERE algorithm_type = 'voice_llm' AND param_code IN :codes"
        ), {'codes': tuple(obsolete_api_codes)}).rowcount
        if deleted_api:
            print(f"  清理 {deleted_api} 条旧 API 输出字段（llm_response）")

        api_inserted = 0
        api_skipped = 0
        for ap in api_params:
            (algo_type, param_code, param_name, param_type, direction,
             required, default_value, ui_order, hidden) = ap

            existing = conn.execute(text(
                "SELECT id FROM algorithm_api_params "
                "WHERE algorithm_type = :at AND param_code = :pc AND direction = :dir"
            ), {'at': algo_type, 'pc': param_code, 'dir': direction}).fetchone()

            if existing:
                print(f"  - {param_code} 已存在")
                api_skipped += 1
            else:
                conn.execute(text(
                    "INSERT INTO algorithm_api_params "
                    "  (algorithm_type, param_code, param_name, param_type, direction, "
                    "   required, default_value, ui_order, hidden, deleted, created_at, updated_at) "
                    "VALUES "
                    "  (:at, :pc, :pn, :pt, :dir, :req, :dv, :uo, :hid, false, NOW(), NOW())"
                ), {
                    'at': algo_type, 'pc': param_code, 'pn': param_name,
                    'pt': param_type, 'dir': direction, 'req': required,
                    'dv': default_value, 'uo': ui_order, 'hid': hidden
                })
                print(f"  + {param_code} ({param_type}, {direction})")
                api_inserted += 1

        print(f"  插入 {api_inserted} 条，跳过 {api_skipped} 条")

        protocol_fields = ['session_id', 'context_history', 'round_number', 'response_latency', 'session_status']
        deleted = conn.execute(text(
            "DELETE FROM algorithm_api_params "
            "WHERE algorithm_type = 'voice_llm' AND param_code IN :codes"
        ), {'codes': tuple(protocol_fields)}).rowcount
        if deleted:
            print(f"  清理 {deleted} 条会话协议字段（由执行引擎管理，不属于算法字段）")

        # ============================================================
        # Step 6: 注册参考参数定义（algorithm_reference_params）
        # ============================================================
        print("\n=== Step 6: 注册 voice_llm 参考参数定义 (algorithm_reference_params) ===")

        # 口径（《参考参数生成器设计文档》AlgorithmReferenceParam 字段表，INT-2040）：
        # annotation_code = 标注整体 code → AudioAnnotation.code（主库 voice_llm）
        # annotation_format = 标注载荷格式 → AudioAnnotation.format（主库 json）
        # segment 内取哪个字段由 field_path（segments[].<字段>）承担，与 param_type 无关。
        ref_params = [
            ('voice_llm', 'query', '用户提问', 'text',
             'voice_llm', 'json', 'segments[].query', 'first',
             '用户提问文本，从音频标注 segments[].query 提取'),
            ('voice_llm', 'is_reject', '是否拒识', 'text',
             'voice_llm', 'json', 'segments[].is_reject', 'first',
             '该轮是否拒识，从音频标注 segments[].is_reject 提取'),
            ('voice_llm', 'env_type', '环境类型', 'text',
             'voice_llm', 'json', 'segments[].env_type', 'join',
             '环境类型，从音频标注 segments[].env_type 提取'),
            ('voice_llm', 'correct_answer', '参考答案', 'text',
             'voice_llm', 'json', 'segments[].correct_answer', 'join',
             'LLM Judge 评估的标准答案，从音频标注提取或手动填写'),
            ('voice_llm', 'pause', '停顿点', 'json',
             'voice_llm', 'json', 'segments[].pause', 'first',
             '停顿点'),
            ('voice_llm', 'input_lastword', '输入末尾词时间戳', 'json',
             'voice_llm', 'json', 'segments[].input_lastword', 'first',
             '输入末尾词时间戳'),
            # 说话人时间轴参考（STM）：field_path 留空 → 由标注 segments 整体生成 STM
            # （含 speaker/start/end），供前端时间轴对比画参考轨
            ('voice_llm', 'stm_ref', '说话人时间轴参考(STM)', 'stm',
             'voice_llm', 'json', None, 'join',
             '从音频标注 segments 生成说话人时间轴参考（STM）'),
            # 打断评估（interruption_metrics 维度）参考参数
            # is_return_to_topic: 每轮标注"是否回到原话题"，从音频标注 segments[].is_return_to_topic 派生
            # 经 source='reference' 映射按轮传给 eval（_build_rounds_list 读取）
            ('voice_llm', 'is_return_to_topic', '是否回到原话题', 'boolean',
             'voice_llm', 'json', 'segments[].is_return_to_topic', 'first',
             '标注该轮是否回到原话题（用户打断后模型是否拉回原话题），在音频标注编辑器按轮标记，供 interruption_metrics 评估'),
        ]

        ref_inserted = 0
        ref_skipped = 0
        for rp in ref_params:
            (algo_type, code, name, param_type,
             annotation_code, annotation_format, field_path, merge_mode,
             help_text) = rp

            existing = conn.execute(text(
                "SELECT id FROM algorithm_reference_params "
                "WHERE algorithm_type = :at AND code = :code"
            ), {'at': algo_type, 'code': code}).fetchone()

            if existing:
                print(f"  - {code} 已存在")
                ref_skipped += 1
            else:
                conn.execute(text(
                    "INSERT INTO algorithm_reference_params "
                    "  (algorithm_type, code, name, param_type, "
                    "   annotation_code, annotation_format, field_path, merge_mode, "
                    "   help_text, deleted, created_at, updated_at) "
                    "VALUES "
                    "  (:at, :code, :name, :pt, "
                    "   :ac, :af, :fp, :mm, "
                    "   :ht, false, NOW(), NOW())"
                ), {
                    'at': algo_type, 'code': code, 'name': name, 'pt': param_type,
                    'ac': annotation_code, 'af': annotation_format,
                    'fp': field_path, 'mm': merge_mode, 'ht': help_text
                })
                print(f"  + {code} ({param_type})")
                ref_inserted += 1

        print(f"  插入 {ref_inserted} 条，跳过 {ref_skipped} 条")

        # ============================================================
        # Step 7: 清理无维度参数映射（param_mappings where dimension_id IS NULL）
        # ============================================================
        print("\n=== Step 7: 清理 voice_llm 无维度参数映射 (param_mappings) ===")

        # 数据库中 dimension_id IS NULL 的 param_mappings 全部已软删除
        # 维度级映射由各维度种子脚本管理（seed_xiaoyi_dimensions / seed_llm_judge_dimension）
        deleted_maps = conn.execute(text(
            "UPDATE param_mappings SET deleted = true, updated_at = NOW() "
            "WHERE algorithm_type = 'voice_llm' AND dimension_id IS NULL AND deleted = false"
        )).rowcount
        if deleted_maps:
            print(f"  清理 {deleted_maps} 条无维度参数映射（已由维度级映射管理）")
        else:
            print("  无无维度参数映射需要清理")

        # ============================================================
        # Step 8: 注册算法-维度关联（algorithm_dimension_relations）
        # ============================================================
        print("\n=== Step 8: 注册 voice_llm 算法-维度关联 (algorithm_dimension_relations) ===")

        dim_rows = conn.execute(text(
            "SELECT id, name FROM dimensions "
            "WHERE deleted = FALSE ORDER BY id"
        )).fetchall()

        rel_inserted = 0
        rel_revived = 0
        rel_skipped = 0
        if not dim_rows:
            print("  未找到维度，跳过")
        else:
            for dim_id, dim_name in dim_rows:
                # INT-2293：软删关联要复活，不能只查「任意行存在」就跳过
                outcome = _upsert_relation(conn, dim_id)
                if outcome == 'active':
                    print(f"  - 维度 '{dim_name}' (id={dim_id}) 关联已存在")
                    rel_skipped += 1
                elif outcome == 'revived':
                    print(f"  ~ 维度 '{dim_name}' (id={dim_id}) 关联已软删，重新激活")
                    rel_revived += 1
                else:
                    print(f"  + 关联维度 '{dim_name}' (id={dim_id})")
                    rel_inserted += 1

        print(f"  插入 {rel_inserted} 条，复活 {rel_revived} 条，跳过 {rel_skipped} 条")

        print("\n=== voice_llm 种子数据注册完成 ===")


if __name__ == '__main__':
    print("=" * 60)
    print("voice_llm 算法种子数据注册")
    print("=" * 60)
    print()
    print(f"数据库: {POSTGRES_URI[:POSTGRES_URI.rindex('@')]}@localhost/...")
    print()
    print("此脚本将注册：")
    print("1. voice_llm 算法定义")
    print("2. 用例参数说明（case_algorithm_params 不再软删，定义由 INT-2095 种子维护）")
    print("3. 9 个设备输出字段（start_ms/end_ms/first_frame_ms/wav_path/input_text/question/answer/stm_hyp/rttm_hyp）")
    print("4. 5 个 API 输入/输出字段（会话协议字段由执行引擎管理；含 stm_hyp/rttm_hyp 时间轴）")
    print("5. 参考参数定义（correct_answer/query/pause/input_lastword/stm_ref 等，从音频标注提取）")
    print("6. 清理无维度参数映射（已由维度级映射管理）")
    print("7. 算法-维度关联（所有维度）")
    print()
    print("脚本可重复执行（幂等）")
    print()

    confirm = input("是否继续？(y/N): ").strip().lower()
    if confirm != 'y':
        print("已取消")
        sys.exit(0)

    try:
        seed_voice_llm()
    except Exception as e:
        print(f"\n迁移失败: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
