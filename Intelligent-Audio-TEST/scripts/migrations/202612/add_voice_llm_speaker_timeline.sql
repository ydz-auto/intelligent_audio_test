-- VOICE_LLM 说话人时间轴字段注册（STM / RTTM）
--
-- 背景：VOICE_LLM 的对话是「user 一轨 + ai 一轨」，E2E（小艺 chat 驱动 v1/v2）与
--       API（实时会话）两条链路都在结果里产出 stm_hyp / rttm_hyp 文本：
--         E2E  → 设备输出字段，报告里展开为 {code}@round:N 轮次子键；
--         API  → API 输出字段，报告 algorithm_results 顶层直接取。
--       参考侧由音频标注 segments 整体生成（stm_ref：param_type=stm 且 field_path 留空）。
--
-- 用法（本地主栈 / 生产库均可重复执行）：
--   docker exec -i intelligent-audio-test-postgres-1 psql -U intelligent_audio_test \
--     -d intelligent_audio_test -v ON_ERROR_STOP=1 < scripts/migrations/202612/add_voice_llm_speaker_timeline.sql
--
-- 幂等：全部用 WHERE NOT EXISTS(生效行) 判定，重复执行不产生重复行。

BEGIN;

-- ---------------------------------------------------------------------------
-- 1) 设备输出字段（E2E 链路）：ui_order 从 16 起，避开既有 user_wav/ai_wav/record_file(13-15)
-- ---------------------------------------------------------------------------
INSERT INTO algorithm_device_params
  (algorithm_type, param_code, param_name, param_type, direction,
   required, default_value, ui_order, hidden, deleted, created_at, updated_at)
SELECT 'voice_llm', 'stm_hyp', '说话人时间轴(STM)', 'stm', 'output',
       FALSE, NULL, 16, FALSE, FALSE, NOW(), NOW()
WHERE NOT EXISTS (
  SELECT 1 FROM algorithm_device_params
  WHERE algorithm_type = 'voice_llm' AND param_code = 'stm_hyp'
    AND direction = 'output' AND device_id IS NULL AND deleted = FALSE
);

INSERT INTO algorithm_device_params
  (algorithm_type, param_code, param_name, param_type, direction,
   required, default_value, ui_order, hidden, deleted, created_at, updated_at)
SELECT 'voice_llm', 'rttm_hyp', '说话人时间轴(RTTM)', 'rttm', 'output',
       FALSE, NULL, 17, FALSE, FALSE, NOW(), NOW()
WHERE NOT EXISTS (
  SELECT 1 FROM algorithm_device_params
  WHERE algorithm_type = 'voice_llm' AND param_code = 'rttm_hyp'
    AND direction = 'output' AND device_id IS NULL AND deleted = FALSE
);

-- ---------------------------------------------------------------------------
-- 2) API 输出字段（实时会话链路）：ui_order 从 23 起，避开既有 answer(22)
-- ---------------------------------------------------------------------------
INSERT INTO algorithm_api_params
  (algorithm_type, param_code, param_name, param_type, direction,
   required, default_value, ui_order, hidden, deleted, created_at, updated_at)
SELECT 'voice_llm', 'stm_hyp', '说话人时间轴(STM)', 'stm', 'output',
       FALSE, NULL, 23, FALSE, FALSE, NOW(), NOW()
WHERE NOT EXISTS (
  SELECT 1 FROM algorithm_api_params
  WHERE algorithm_type = 'voice_llm' AND param_code = 'stm_hyp'
    AND direction = 'output' AND api_id IS NULL AND deleted = FALSE
);

INSERT INTO algorithm_api_params
  (algorithm_type, param_code, param_name, param_type, direction,
   required, default_value, ui_order, hidden, deleted, created_at, updated_at)
SELECT 'voice_llm', 'rttm_hyp', '说话人时间轴(RTTM)', 'rttm', 'output',
       FALSE, NULL, 24, FALSE, FALSE, NOW(), NOW()
WHERE NOT EXISTS (
  SELECT 1 FROM algorithm_api_params
  WHERE algorithm_type = 'voice_llm' AND param_code = 'rttm_hyp'
    AND direction = 'output' AND api_id IS NULL AND deleted = FALSE
);

-- ---------------------------------------------------------------------------
-- 3) 参考参数：stm_ref（时间轴参考轨）
--    field_path 留空 + param_type=stm → 由音频标注 segments 整体生成 STM
--    （ReferenceParamsQueryHandler._extract_annotation_with_overlap）
-- ---------------------------------------------------------------------------
INSERT INTO algorithm_reference_params
  (algorithm_type, code, name, param_type,
   annotation_code, annotation_format, field_path, merge_mode,
   help_text, deleted, created_at, updated_at)
SELECT 'voice_llm', 'stm_ref', '说话人时间轴参考(STM)', 'stm',
       'voice_llm', 'json', NULL, 'join',
       '从音频标注 segments 生成说话人时间轴参考（STM）', FALSE, NOW(), NOW()
WHERE NOT EXISTS (
  SELECT 1 FROM algorithm_reference_params
  WHERE algorithm_type = 'voice_llm' AND code = 'stm_ref' AND deleted = FALSE
);

COMMIT;
