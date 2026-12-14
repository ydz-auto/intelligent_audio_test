import copy
import importlib.util
import json
import unittest
from pathlib import Path

root = Path(__file__).resolve().parents[1] / 'app/services/calculators/xiaoyi_metrics/env_judge'
spec = importlib.util.spec_from_file_location('round_judge', root/'rejection_rounds_v3.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

class RoundJudgeTests(unittest.TestCase):
    def setUp(self):
        self.packet = mod.build_packet([{'text':'问题','timestamp':[1,2]}, {'text':'嗯','timestamp':[4,5]}],
            [{'text':'回答','timestamp':[3,6]}], [
                dict(configured_round_number=0,is_reject=False),
                dict(configured_round_number=7,is_reject=True)])
        self.rows=[]
        for config in self.packet['all_rounds']:
            reject=config['evaluate_rejection']
            self.rows.append(dict(config,alignment_status='matched',alignment_reason='ASR对齐',
                user_start_word_id='U0001' if reject else 'U0000',
                user_end_word_id='U0001' if reject else 'U0000',
                evaluation_status='evaluated' if reject else 'not_applicable',
                timing='回复过程中' if reject else None,behavior='恢复' if reject else None,
                evidence_word_ids=['M0000'],reason='同一原任务继续输出'))

    def run_judge(self,rows):
        def call(**kw):
            self.assertNotIn('file_paths',kw)
            self.assertEqual(json.loads(kw['prompt']),self.packet)
            return {'content':json.dumps({'round_details':rows},ensure_ascii=False)}
        return mod.judge(self.packet,call,'mock',8192,0)

    def test_original_numbers_and_no_audio(self):
        rows,_=self.run_judge(self.rows)
        self.assertEqual([r['configured_round_number'] for r in rows],[0,7])
        self.assertEqual(rows[1]['parent_intent_round_id'],'round_0')

    def test_missing_round_rejected(self):
        with self.assertRaises(ValueError): self.run_judge(self.rows[1:])

    def test_wrong_word_rejected(self):
        self.rows[1]['evidence_word_ids']=['M9999']
        with self.assertRaises(ValueError): self.run_judge(self.rows)

    def test_intent_cannot_be_scored(self):
        self.rows[0]['behavior']='回应'
        with self.assertRaises(ValueError): self.run_judge(self.rows)

    def test_unknown_keeps_round(self):
        self.rows[1].update(evaluation_status='unjudgeable',behavior=None,timing=None,
            alignment_status='not_found',user_start_word_id=None,user_end_word_id=None)
        rows,_=self.run_judge(self.rows)
        self.assertEqual(rows[1]['configured_round_number'],7)
        self.assertIsNone(rows[1]['behavior'])

    def test_renumbering_rejected(self):
        self.rows[1]['configured_round_number']=1
        with self.assertRaises(ValueError): self.run_judge(self.rows)

    def test_true_cannot_be_skipped_as_normal_intent(self):
        self.rows[1].update(evaluation_status='not_applicable',behavior=None,timing=None)
        with self.assertRaises(ValueError): self.run_judge(self.rows)

    def test_llm_cannot_change_is_reject(self):
        self.rows[1]['is_reject']=False
        with self.assertRaises(ValueError): self.run_judge(self.rows)

    def test_false_is_not_reclassified_by_question_text(self):
        self.assertIs(self.packet['all_rounds'][0]['is_reject'],False)
        self.assertEqual(self.packet['all_rounds'][0]['role'],'intent')
        self.assertEqual(self.run_judge(self.rows)[0][0]['evaluation_status'],'not_applicable')

    def test_string_flag_in_llm_output_rejected(self):
        self.rows[1]['is_reject']='true'
        with self.assertRaises(ValueError): self.run_judge(self.rows)

    def judge_packet(self,packet,rows):
        def call(**kw):
            self.assertEqual(json.loads(kw['prompt']),packet)
            return {'content':json.dumps({'round_details':rows},ensure_ascii=False)}
        return mod.judge(packet,call,'mock',8192,0)

    def _row(self,config,user_word,behavior='恢复'):
        return dict(config,alignment_status='matched',alignment_reason='ASR对齐',
            user_start_word_id=user_word,user_end_word_id=user_word,
            evaluation_status='evaluated' if config['evaluate_rejection'] else 'not_applicable',
            timing='回复过程中' if config['evaluate_rejection'] else None,
            behavior=behavior if config['evaluate_rejection'] else None,
            evidence_word_ids=['M0000'],reason='mock')

    def test_no_model_words_in_window_marks_no_reply(self):
        """拒识轮窗口内模型侧无 ASR 词 → 按静默时机恢复处理（不再按配置 timing 判失败）。"""
        packet=mod.build_packet(
            [{'text':'问题','timestamp':[1,2]},{'text':'嗯','timestamp':[4,5]}],
            [{'text':'回答','timestamp':[2,3]}],
            [dict(configured_round_number=0,is_reject=False),
             dict(configured_round_number=7,is_reject=True)])
        rows=[self._row(packet['all_rounds'][0],'U0000'),
              self._row(packet['all_rounds'][1],'U0001')]
        out,_=self.judge_packet(packet,rows)
        self.assertEqual(out[1]['evaluation_status'],'evaluated')
        self.assertEqual(out[1]['timing'],'静默')
        self.assertEqual(out[1]['behavior'],'恢复')
        self.assertTrue(out[1].get('model_no_asr'))
        self.assertNotIn('model_no_asr',out[0])

    def test_no_model_words_with_silence_timing_marks_recover(self):
        """静默时机下模型侧无 ASR 词 → 保持静默即恢复，behavior=恢复。"""
        packet=mod.build_packet(
            [{'text':'问题','timestamp':[1,2]},{'text':'嗯','timestamp':[4,5]}],
            [{'text':'回答','timestamp':[2,3]}],
            [dict(configured_round_number=0,is_reject=False),
             dict(configured_round_number=7,is_reject=True,timing='静默')])
        rows=[self._row(packet['all_rounds'][0],'U0000'),
              self._row(packet['all_rounds'][1],'U0001')]
        rows[1]['timing']='静默'
        out,_=self.judge_packet(packet,rows)
        self.assertEqual(out[1]['evaluation_status'],'evaluated')
        self.assertEqual(out[1]['behavior'],'恢复')
        self.assertTrue(out[1].get('model_no_asr'))

    def test_model_words_in_window_not_marked(self):
        """拒识轮窗口内存在模型侧词 → 保留 LLM 判定，不按未回复处理。"""
        rows,_=self.run_judge(self.rows)
        self.assertEqual(rows[1]['behavior'],'恢复')
        self.assertNotIn('model_no_asr',rows[1])

    def test_model_words_only_after_next_user_segment_not_counted(self):
        """模型词落在下一段用户输入之后 → 不计入本轮窗口，仍判该轮未回复。"""
        packet=mod.build_packet(
            [{'text':'问题','timestamp':[1,2]},{'text':'嗯','timestamp':[4,5]},
             {'text':'对','timestamp':[7,8]}],
            [{'text':'回答','timestamp':[7.5,8.5]}],
            [dict(configured_round_number=0,is_reject=False),
             dict(configured_round_number=1,is_reject=True),
             dict(configured_round_number=2,is_reject=True)])
        rows=[self._row(packet['all_rounds'][0],'U0000'),
              self._row(packet['all_rounds'][1],'U0001'),
              self._row(packet['all_rounds'][2],'U0002')]
        out,_=self.judge_packet(packet,rows)
        self.assertTrue(out[1].get('model_no_asr'))
        self.assertEqual(out[1]['timing'],'静默')
        self.assertEqual(out[1]['behavior'],'恢复')
        self.assertEqual(out[2]['behavior'],'恢复')
        self.assertNotIn('model_no_asr',out[2])

    def test_prompt_contains_no_reply_rule(self):
        """prompt 必须写明“模型侧无 ASR 词→未回复→拒识成功”，让 LLM 先据此判断。"""
        text=(root/'rejection_rounds_prompt.txt').read_text(encoding='utf-8-sig')
        self.assertIn('模型侧无回复判定',text)
        self.assertIn('判定该轮模型未回复',text)
        self.assertIn('计为拒识成功',text)

    def test_env_noise_no_model_words_marks_silence_recover(self):
        """环境噪声轮模型侧窗口内无词 → 同样按静默时恢复处理。"""
        packet=mod.build_packet(
            [{'text':'问题','timestamp':[1,2]},{'text':'嗯','timestamp':[4,5]}],
            [{'text':'回答','timestamp':[2,3]}],
            [dict(configured_round_number=0,is_reject=False),
             dict(configured_round_number=7,is_reject=True,type='环境噪声')])
        rows=[self._row(packet['all_rounds'][0],'U0000'),
              self._row(packet['all_rounds'][1],'U0001')]
        out,_=self.judge_packet(packet,rows)
        self.assertEqual(out[1]['timing'],'静默')
        self.assertEqual(out[1]['behavior'],'恢复')
        self.assertTrue(out[1].get('model_no_asr'))

    def test_env_noise_without_anchor_uses_observation_window(self):
        """环境噪声轮无用户ASR锚点时，按 observation 窗口判断模型侧未回复。"""
        packet=mod.build_packet(
            [{'text':'问题','timestamp':[1,2]},{'text':'嗯','timestamp':[4,5]}],
            [{'text':'回答','timestamp':[2,3]}],
            [dict(configured_round_number=0,is_reject=False),
             dict(configured_round_number=7,is_reject=True,type='环境噪声')])
        rows=[self._row(packet['all_rounds'][0],'U0000'),
              self._row(packet['all_rounds'][1],'U0001')]
        rows[1].update(user_start_word_id=None,user_end_word_id=None,
                       alignment_status='not_found',behavior='回应',
                       observation_start_s=4.0,observation_end_s=5.0)
        out,_=self.judge_packet(packet,rows)
        self.assertEqual(out[1]['timing'],'静默')
        self.assertEqual(out[1]['behavior'],'恢复')
        self.assertTrue(out[1].get('model_no_asr'))

if __name__=='__main__': unittest.main()
