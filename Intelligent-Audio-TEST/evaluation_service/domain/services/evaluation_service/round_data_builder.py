"""多轮评估数据构建混入：从 algorithm_result.rounds 提取/构建单轮评估数据"""
import copy

from shared.utils.json_utils import deserialize_algorithm_result
from shared.utils.round_data_utils import normalize_round_index, normalize_round_output


class RoundDataBuilderMixin:
    """从多轮 algorithm_result 中提取单轮评估数据"""

    def _extract_round_eval_data(self, algorithm_result, round_number):
        """从多轮 algorithm_result 中提取单轮评估数据

        当 round_number 不为 None 时，从 rounds[round_number] 提取该轮的扁平字段
        （asr_text 等），供评估端点直接使用。

        Args:
            algorithm_result: 完整的 algorithm_result（含 rounds[] 结构）
            round_number: 0-indexed 轮次编号

        Returns:
            dict: 单轮扁平数据，若轮次不存在返回 None
        """
        # 反序列化，兼容双重序列化的历史数据
        algorithm_result = deserialize_algorithm_result(algorithm_result)

        if not algorithm_result:
            return None

        rounds = algorithm_result.get('rounds', [])
        if not rounds or round_number >= len(rounds):
            return None

        round_data = rounds[round_number]
        # INT-123：API 多轮链 output 为纯文本串，归一为 {'text': str} 后提升
        flat = dict(normalize_round_output(round_data.get('output')))
        if 'latency' in round_data:
            flat['latency'] = round_data['latency']

        return flat

    def _build_rounds_list(self, algorithm_result, reference_params_col,
                            field_mapper, algorithm_type, device_type, task_id, test_case_id,
                            algorithm_params_col=None, api_id=None,
                            adjusted_reference_params=None):
        """从 algo_result.rounds 构建 [{reference, hypothesis, ...}, ...] 列表

        遍历 param_mappings，按 source 类型从每轮的 output（device/api）、
        按轮加载的 reference_params（reference）和按轮加载的 case 参数（case）取值，
        用 target_param 作为 key。
        """
        from evaluation_service.infrastructure.acl import algorithm_acl_repository

        rounds = algorithm_result.get('rounds', [])
        # field_mapper 是通过 ACL 包装器包装的对象
        output_field_keys = field_mapper.get_mapped_device_output_field_keys(algorithm_type)
        # INT-1757（C6b）：评估入参映射按 API 实例作用域取（API 级覆盖算法级、
        # 未覆盖键回落），同 algorithm_type 下两家 API 的映射互不覆盖。
        mappings = algorithm_acl_repository.get_param_mapping(
            algorithm_type, 'evaluation', api_id=api_id)

        if not mappings:
            # INT-118 评估侧尾巴：无 evaluation param mappings = 该算法类型无法评估，
            # 显式告警 + 由调用方落入 skipped 终态（不再 WARNING 后整链静默跳过）
            self._log(
                level='ERROR',
                content=f"[_build_rounds_list] 算法类型 {algorithm_type} 未配置 evaluation param mappings，"
                        f"无法构建评估轮次数据，用例评估将标记为跳过(skipped)",
                task_id=task_id, test_case_id=test_case_id
            )
            return []

        # case_config 映射来源需要 test_case.config（rounds[].audios 等结构性配置），
        # 仅存在此类映射时按需加载（避免无谓的用例加载）
        case_config = None
        if any(m.get('source') == 'case_config' for m in mappings):
            case_config = self._load_case_config(test_case_id, task_id)

        # 对齐后的参考参数（result_data.adjusted_reference_params）：按 code 建索引，
        # 供 source='adjusted_reference' 的映射优先取值；缺省时回落按轮原始参考。
        adjusted_ref_by_code = {}
        for ref_item in adjusted_reference_params or []:
            if isinstance(ref_item, dict) and ref_item.get('code'):
                adjusted_ref_by_code[ref_item['code']] = ref_item

        rounds_list = []
        for rd in rounds:
            item = self._build_single_round(
                rd, reference_params_col, mappings,
                device_type, algorithm_type, task_id, test_case_id,
                algorithm_acl_repository.get_reference_params_list,
                algorithm_acl_repository.load_reference_params_file,
                algorithm_params_col=algorithm_params_col,
                case_config=case_config,
                adjusted_ref_by_code=adjusted_ref_by_code,
            )
            rounds_list.append(item)

        return rounds_list

    def _load_case_config(self, test_case_id, task_id):
        """加载 test_case.config 整份配置（供 source=case_config 映射取用例配置结构化字段）

        评估维度以 test_case.config 为统一评估上下文来源，
        rounds[].audios 等结构性字段与用例级 background_noise（rounds 外层的
        全局背景噪声）由此读取。
        加载失败返回空 dict（case_config 映射降级为不注入）。
        """
        try:
            test_case = self._task_acl_repo.get_test_case_detail(str(test_case_id))
            config = getattr(test_case, 'config', None) or {}
            return config if isinstance(config, dict) else {}
        except Exception as e:
            self._log(
                level='WARNING',
                content=f"[_load_case_config] 加载 test_case.config 失败: {e}",
                task_id=task_id, test_case_id=test_case_id
            )
            return {}

    @staticmethod
    def _gen_reference_value(ref_item, device_type, ref_type):
        """根据 ref_type 从参考参数项提取值（迁移自 reference_params_generator.get_reference_value）"""
        value = ref_item.get('value')
        if value is None:
            return ''
        if isinstance(value, list):
            if not value:
                return ''
            if ref_type == 'json':
                return value
            first_item = value[0]
            if isinstance(first_item, dict):
                return first_item.get('text', '')
            return str(first_item)
        if not ref_type or ref_type in ('text', 'audio'):
            if isinstance(value, dict):
                return {'text': value.get('text', ''), 'json': value.get('json', value.get('segments', []))}
            return {'text': str(value) if value else '', 'json': []}
        if ref_type in ('rttm_text', 'stm_text'):
            if isinstance(value, dict):
                return {'text': value.get('text', ''), 'json': value.get('json', value.get('segments', []))}
            return {'text': str(value) if value else '', 'json': []}
        if ref_type in ('rttm_json', 'stm_json', 'rttm', 'stm'):
            if isinstance(value, dict):
                return {'text': value.get('text', ''), 'segments': value.get('segments', [])}
            return {'text': '', 'segments': []}
        if isinstance(value, dict):
            return value.get('text', '')
        return value

    def _build_single_round(self, round_item, reference_params_col, mappings,
                            device_type, algorithm_type, task_id, test_case_id,
                            get_reference_params_fn, load_round_ref_file_fn,
                            algorithm_params_col=None, case_config=None,
                            adjusted_ref_by_code=None):
        """构建单轮评估数据 item

        按轮加载 reference_params，遍历 mappings 按 source 类型从 output / reference / case_config 取值。
        """
        # INT-123：output 双链口径归一（E2E 已映射 dict / API 多轮纯文本串），
        # 轮次编号统一归一为 0-indexed（API 链仅 1-indexed round_number）
        output = normalize_round_output(round_item.get('output'))
        round_number = normalize_round_index(round_item)

        item = {}

        # 按轮加载 reference_params
        # algo_result.rounds[].round 是 0-indexed，reference_params_col 用 1-indexed
        round_ref_data = {}
        if reference_params_col:
            round_ref_data = self._load_round_ref_file(
                reference_params_col, round_number + 1, load_round_ref_file_fn
            )
        for m in mappings:
            source = m.get('source', 'api')
            source_param = m.get('source_param', '')
            target_param = m.get('target_param', '')
            value = None

            if source in ('device', 'api'):
                # output 的 key 是 target_param 名（build_algorithm_result 已映射）
                # 用 None 而非 '' 作为默认值，避免空串覆盖维度级默认值
                value = output.get(target_param)
            elif source == 'reference':
                # 从按轮加载的 reference 取
                ref_item = round_ref_data.get(source_param)
                if ref_item and isinstance(ref_item, dict):
                    ref_type = None
                    for ref_def in get_reference_params_fn(algorithm_type):
                        if ref_def.get('code') == source_param:
                            ref_type = ref_def.get('type')
                            break
                    value = self._gen_reference_value(ref_item, device_type, ref_type)
            elif source == 'adjusted_reference':
                # 对齐后的参考（时间轴修正后用）：优先取 result_data 里的
                # adjusted_reference_params，缺失时回落按轮原始参考参数
                ref_item = (adjusted_ref_by_code or {}).get(source_param)
                if ref_item is None:
                    ref_item = round_ref_data.get(source_param)
                if ref_item and isinstance(ref_item, dict):
                    ref_type = None
                    for ref_def in get_reference_params_fn(algorithm_type):
                        if ref_def.get('code') == source_param:
                            ref_type = ref_def.get('type')
                            break
                    value = self._gen_reference_value(ref_item, device_type, ref_type)
            elif source == 'case':
                # 按轮从独立列加载 case 参数
                # algo_result.rounds[].round 是 0-indexed，algorithm_params_col 用 1-indexed
                if algorithm_params_col:
                    from algorithm_service.domain.services.param_normalizer import ParamNormalizerService
                    round_case_params = ParamNormalizerService.normalize_algorithm_params(
                        ParamNormalizerService.get_round_algo_params(algorithm_params_col, round_number + 1))
                    value = round_case_params.get(source_param)
            elif source == 'case_config':
                # 从用例配置(test_case.config.rounds)取结构性字段
                # （被播放音频 audios、背景噪声 background_noise、干扰人 interferers 等）
                # round_number 为 0-indexed，与 config.rounds[].round_number(1-indexed) 对齐
                if case_config:
                    cfg_round = self._resolve_config_round(case_config.get('rounds'), round_number)
                    if cfg_round:
                        # 深拷贝避免污染共享的 test_case.config（写入 audio_path 等运行时字段）
                        cfg_round = copy.deepcopy(cfg_round)
                        # 归一化结构化音频字段：background_noise（轮次/用例级）、
                        # interferers（algorithm_params 提升）、三类音频 audio_path 补全
                        self._normalize_round_eval_fields(cfg_round, case_config, task_id, test_case_id)
                        value = cfg_round.get(source_param)

            if value is not None:
                item[target_param] = value

        # 携带轮次号，供评估服务端 per_round 结果回填时按 round_number 字段定位
        item['round'] = round_number

        return item

    @staticmethod
    def _resolve_config_round(rounds, round_number):
        """从 test_case.config.rounds 按轮取对应配置（0-indexed 对齐）

        config.rounds[].round_number 为 1-indexed，优先按该字段对齐，
        字段缺失时按下标兜底。
        """
        if not rounds or not isinstance(rounds, list):
            return None
        expected_no = round_number + 1
        for rc in rounds:
            if isinstance(rc, dict) and rc.get('round_number') == expected_no:
                return rc
        if 0 <= round_number < len(rounds) and isinstance(rounds[round_number], dict):
            return rounds[round_number]
        return None

    def _fill_round_audio_paths(self, round_cfg, task_id, test_case_id):
        """为轮次内结构化音频字段（audios/background_noise/interferers）中的
        audio_id 运行时补全 audio_path（幂等：已填则跳过）

        背景噪声为单个配置块（dict），干扰人与被播放音频为音频列表（list of dict）。
        评估服务以二进制（multipart）接收音频文件，主服务需先把 audio_id 解析为
        服务器物理路径，后续由 api_request_handler 提取文件上传。

        INT-2235：音频元数据改经 audio_service 的 gRPC + ACL 批量取
        （AudioConfigService.GetAudiosByIds），不再跨服务裸 SQL 直连 audios 表；
        一轮内所有待补全 audio_id 合并为一次调用，deleted 过滤由 audio_service 侧保证。
        """
        targets = []
        audios = round_cfg.get('audios') if isinstance(round_cfg, dict) else None
        if isinstance(audios, list):
            targets.extend(audios)
        bg_noise = round_cfg.get('background_noise')
        if isinstance(bg_noise, dict):
            targets.append(bg_noise)
        interferers = round_cfg.get('interferers')
        if isinstance(interferers, list):
            targets.extend(interferers)
        if not targets:
            return

        # 收集待补全项（无 audio_id 或已带 audio_path 的跳过）
        pending = []
        audio_ids = []
        for item in targets:
            if not isinstance(item, dict) or item.get('audio_path'):
                continue
            audio_id = item.get('audio_id')
            if not audio_id:
                continue
            pending.append((item, audio_id))
            audio_ids.append(audio_id)
        if not pending:
            return

        try:
            from evaluation_service.infrastructure.acl import audio_acl_repository
            audio_map = audio_acl_repository.get_audios_by_ids(audio_ids)
        except Exception as e:  # noqa: BLE001 - ACL 异常不阻断评估链
            self._log(
                level='ERROR',
                content=f"[_fill_round_audio_paths] 查询音频失败: error={e}",
                task_id=task_id, test_case_id=test_case_id
            )
            return

        for item, audio_id in pending:
            try:
                audio_id_key = int(audio_id)
            except (TypeError, ValueError):
                audio_id_key = None
            audio = audio_map.get(audio_id_key) if audio_id_key is not None else None
            file_path = getattr(audio, 'file_path', None) if audio else None
            if file_path:
                item['audio_path'] = file_path
            else:
                self._log(
                    level='WARNING',
                    content=f"[_fill_round_audio_paths] 未找到音频记录或文件路径: audio_id={audio_id}",
                    task_id=task_id, test_case_id=test_case_id
                )

    def _normalize_round_eval_fields(self, round_cfg, case_config=None,
                                     task_id=None, test_case_id=None):
        """评估上下文轮次数归一化（原地修改，幂等）。

        将与播放链对齐的结构化音频字段统一到轮级 snake_case，供评估参数映射
        （source=case_config）经 cfg_round.get(source_param) 取值：

        - 背景噪声：轮次无 background_noise 且用例级存在全局背景噪声时注入副本
          （播放链中用例级全局噪声跨轮持续播放，需一并传递给评估服务）
        - 干扰人：从 algorithm_params（dict 或 [{field_code, field_value}]）提升为轮级 interferers
        - 为 audios/background_noise/interferers 中的 audio_id 补全 audio_path
        """
        if not isinstance(round_cfg, dict):
            return
        if round_cfg.get('background_noise') is None and isinstance(case_config, dict):
            case_bg = case_config.get('background_noise')
            if isinstance(case_bg, dict):
                round_cfg['background_noise'] = copy.deepcopy(case_bg)
        if round_cfg.get('interferers') is None:
            algo_params = round_cfg.get('algorithm_params')
            if algo_params is not None:
                from algorithm_service.domain.services.param_normalizer import ParamNormalizerService
                interferers = ParamNormalizerService.normalize_algorithm_params(algo_params).get('interferers')
                if interferers is not None:
                    round_cfg['interferers'] = interferers
        self._fill_round_audio_paths(round_cfg, task_id, test_case_id)

    @staticmethod
    def _load_round_ref_file(reference_params_col, round_number, load_fn):
        """从 reference_params 独立列按轮加载参考参数文件（迁移自 CaseParameterExtractor._load_round_ref_file）

        Args:
            reference_params_col: [{round_number, reference_params_path}]
            round_number: 轮次序号
            load_fn: gRPC 函数 algo_load_reference_params_file(filepath)
        Returns:
            解析后的参考参数 dict，找不到返回 {}
        """
        if not reference_params_col:
            return {}
        for item in reference_params_col:
            if item.get('round_number') == round_number:
                path = item.get('reference_params_path')
                if not path:
                    return {}
                data = load_fn(path)
                if isinstance(data, list):
                    result = {}
                    for d in data:
                        if isinstance(d, dict) and 'code' in d:
                            result[d['code']] = d
                    return result
                if isinstance(data, dict):
                    return data
                return {}
        return {}
