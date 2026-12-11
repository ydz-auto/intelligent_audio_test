-- VOICE_LLM 会话时间轴字段注册（timeline）
--
-- 背景：realtime_session_executor 把每轮「用户输入窗口 / AI 回复窗口 / 回复延迟 /
--       轮次类型（normal|interruption + is_reject 等用例参数）」连同会话双轨音频
--       （user_input_wav / ai_output_wav）写在 test_results.algorithm_result.timeline。
--       报告接口只下发 algorithm_api_params(direction=output) 里声明过的字段，
--       未注册时前端拿不到每轮窗口 → 画不了轮次底色 / 打断点 / 点击播放。
--
-- 用法：
--   docker cp scripts/migrations/202612/add_voice_llm_timeline_param.sql \
--     intelligent-audio-test-postgres-1:/tmp/voice_llm_timeline_param.sql
--   docker exec intelligent-audio-test-postgres-1 \
--     psql -U intelligent_audio_test -d intelligent_audio_test -v ON_ERROR_STOP=1 \
--     -f /tmp/voice_llm_timeline_param.sql
--
-- 幂等：WHERE NOT EXISTS(生效行) 判定，重复执行不产生重复行。

BEGIN;

INSERT INTO algorithm_api_params
  (algorithm_type, param_code, param_name, param_type, direction,
   required, default_value, ui_order, hidden, deleted, created_at, updated_at)
SELECT 'voice_llm', 'timeline', '会话时间轴（轮次窗口）', 'json', 'output',
       FALSE, NULL, 71, FALSE, FALSE, NOW(), NOW()
WHERE NOT EXISTS (
  SELECT 1 FROM algorithm_api_params
  WHERE algorithm_type = 'voice_llm' AND param_code = 'timeline'
    AND direction = 'output' AND api_id IS NULL AND deleted = FALSE
);

COMMIT;
