"""RTTM/STM 解析与时间戳调整工具"""

import json
from shared.domain.ports.logging_port import log_not_emit


class RttmStmUtils:
    """RTTM/STM 格式解析与时间戳调整"""

    def __init__(self, field_query_service=None):
        """初始化

        Args:
            field_query_service: 字段查询服务（ACL repository），
                需提供 get_device_output_field_codes_by_type(algorithm_type, param_type)。
                None 时跳过基于数据库配置的字段查找，回退到后缀扫描。
        """
        self._field_query = field_query_service

    def _extract_first_timestamp_from_text(self, text_content, format_type):
        """从 RTTM/STM 文本中提取首个时间戳

        Args:
            text_content: RTTM 或 STM 格式的文本
            format_type: 'rttm' 或 'stm'

        Returns:
            float: 首个时间戳，如果无法提取则返回 None
        """
        if not text_content:
            return None

        lines = text_content.split('\n')
        for line in lines:
            parts = line.split()
            if not parts:
                continue

            try:
                if format_type == 'rttm' and parts[0] == 'SPEAKER' and len(parts) >= 4:
                    return float(parts[3])
                elif format_type == 'stm' and len(parts) >= 4 and parts[0] != 'SPEAKER' and not line.startswith('SPK-'):
                    return float(parts[3])
            except (ValueError, IndexError):
                continue

        return None

    def _extract_segments_from_text(self, text_content, format_type):
        """从 RTTM/STM 文本中提取所有片段列表

        Args:
            text_content: RTTM 或 STM 格式的文本
            format_type: 'rttm' 或 'stm'

        Returns:
            list: 片段列表，每个元素为 {'start': float, 'end': float, 'text': str, 'speaker': str}
        """
        if not text_content:
            return []

        segments = []
        lines = text_content.split('\n')

        for line in lines:
            parts = line.split()
            if not parts:
                continue

            try:
                if format_type == 'rttm' and parts[0] == 'SPEAKER' and len(parts) >= 8:
                    start = float(parts[3])
                    duration = float(parts[4])
                    end = start + duration
                    speaker = parts[7]
                    segments.append({
                        'start': start,
                        'end': end,
                        'speaker': speaker,
                        'text': ''
                    })
                elif format_type == 'stm' and len(parts) >= 6 and parts[0] != 'SPEAKER' and not line.startswith('SPK-'):
                    start = float(parts[3])
                    end = float(parts[4])
                    speaker = parts[2]
                    text = ' '.join(parts[5:])
                    segments.append({
                        'start': start,
                        'end': end,
                        'speaker': speaker,
                        'text': text
                    })
            except (ValueError, IndexError):
                continue

        segments.sort(key=lambda x: x['start'])
        return segments

    def _get_stm_rttm_content_from_result(self, result_dict, algorithm_type=None, device_id=None):
        """从结果字典中提取 STM/RTTM 内容

        优先使用数据库配置（algorithm_device_params 的 param_type）动态查找字段名，
        失败时按后缀（*_stm_content / *_rttm_content）扫描兜底。

        Args:
            result_dict: 设备结果字典
            algorithm_type: 算法类型（可选，用于从数据库配置动态查找字段名）
            device_id: 设备级作用域（可选，按该设备的参数覆盖取字段名）

        Returns:
            tuple: (stm_content, rttm_content)
        """
        if not result_dict:
            return '', ''

        stm_content = ''
        rttm_content = ''

        # 策略1: 通过字段查询服务动态查找字段名
        if algorithm_type and self._field_query:
            try:
                stm_codes = self._field_query.get_device_output_field_codes_by_type(
                    algorithm_type, 'stm', device_id)
                rttm_codes = self._field_query.get_device_output_field_codes_by_type(
                    algorithm_type, 'rttm', device_id)
                for code in stm_codes:
                    if result_dict.get(code):
                        stm_content = result_dict[code]
                        break
                for code in rttm_codes:
                    if result_dict.get(code):
                        rttm_content = result_dict[code]
                        break
            except Exception as e:
                log_not_emit('DEBUG', 'device_collector',
                             f'[_get_stm_rttm_content] FieldMapper lookup failed: {e}', category='engine')

        # 策略2: 后缀扫描兜底（匹配 *_stm_content / *_rttm_content）
        if not stm_content or not rttm_content:
            for key, value in result_dict.items():
                if not value:
                    continue
                if key.endswith('_stm_content') and not stm_content:
                    stm_content = value
                elif key.endswith('_rttm_content') and not rttm_content:
                    rttm_content = value

        return stm_content, rttm_content

    def _extract_segments_from_result(self, raw_results, algorithm_type=None, device_id=None):
        """从设备结果中提取片段列表

        Args:
            raw_results: 设备驱动提取的结果
            algorithm_type: 算法类型（可选，用于动态查找字段名）
            device_id: 设备级作用域（可选，按该设备参数覆盖取字段名）

        Returns:
            list: 片段列表
        """
        if not raw_results:
            return []

        stm_content, rttm_content = self._get_stm_rttm_content_from_result(
            raw_results, algorithm_type, device_id)

        # 优先使用 STM（包含文本内容，支持内容对齐）
        if stm_content:
            segments = self._extract_segments_from_text(stm_content, 'stm')
            if segments:
                return segments

        # 回退到 RTTM（无文本内容）
        if rttm_content:
            segments = self._extract_segments_from_text(rttm_content, 'rttm')
            if segments:
                return segments

        return []

    def _extract_segments_from_reference(self, reference_params):
        """从参考参数中提取片段列表

        Args:
            reference_params: 参考参数列表

        Returns:
            list: 片段列表
        """
        if not reference_params:
            return []

        for param in reference_params:
            if not isinstance(param, dict):
                continue

            param_type = param.get('type', '')
            if param_type not in ['rttm', 'stm']:
                continue

            value = param.get('value')
            if not value or not isinstance(value, dict):
                continue

            segments = value.get('segments') or value.get('json', [])
            if segments and isinstance(segments, list):
                valid_segments = []
                for seg in segments:
                    if isinstance(seg, dict) and 'start' in seg and 'end' in seg:
                        item = {
                            'start': float(seg['start']),
                            'end': float(seg['end']),
                            'speaker': seg.get('speaker', ''),
                            'text': seg.get('text', '')
                        }
                        # 保留 play_order：多音频渐进漂移按音频轨道分箱建模需要
                        if seg.get('play_order') is not None:
                            item['play_order'] = seg.get('play_order')
                        valid_segments.append(item)
                if valid_segments:
                    valid_segments.sort(key=lambda x: x['start'])
                    return valid_segments

            text = value.get('text', '')
            if text and param_type in ['rttm', 'stm']:
                segments = self._extract_segments_from_text(text, param_type)
                if segments:
                    return segments

        return []

    def _build_play_order_offsets(self, playback_time_offsets):
        """把 playback_time_offsets 归一化为 {play_order: offset}

        兼容 {key: {offset, play_order}} 与 {play_order: offset} 两种结构；
        仅在能解析出 play_order 时返回非空字典。
        """
        if not isinstance(playback_time_offsets, dict):
            return {}

        offset_dict = {}
        for key, value in playback_time_offsets.items():
            if isinstance(value, dict):
                play_order = value.get('play_order')
                offset = value.get('offset')
                if play_order is not None and isinstance(offset, (int, float)):
                    offset_dict[play_order] = float(offset)
            elif isinstance(value, (int, float)) and isinstance(key, int):
                offset_dict[key] = float(value)
        return offset_dict

    def _reference_play_orders(self, reference_params):
        """按顺序返回参考参数片段中出现的 play_order 列表"""
        orders = []
        for param in reference_params or []:
            if not isinstance(param, dict):
                continue
            value = param.get('value')
            if not isinstance(value, dict):
                continue
            segments = value.get('segments')
            if not (isinstance(segments, list) and segments):
                segments = value.get('json')
                if isinstance(segments, str):
                    try:
                        segments = json.loads(segments)
                    except Exception:
                        segments = None
            if not (isinstance(segments, list) and segments):
                continue
            for seg in segments:
                if isinstance(seg, dict) and seg.get('play_order') is not None:
                    orders.append(seg.get('play_order'))
            if orders:
                break
        return orders

    def _apply_effective_offset(self, reference_params, effective_offset, playback_time_offsets=None,
                                drift_curve=None):
        """应用对齐偏移：优先按 offset(t) 渐进漂移曲线，多音频再按轨道差异修正

        effective_offset 是“全局”对齐量（已包含首个参考音频的播放偏差），
        因此其它音频只需叠加其相对首个音频的偏差：
            seg_offset[po] = effective_offset + (offset[po] - offset[base_po])

        drift_curve 非空时改用按参考时间分箱的 offset(t) 曲线：每个片段按其
        自身参考时间插值取偏移，建模设备/播放时钟的渐进漂移，避免常量偏移
        在长音频上累积误差。
        """
        if not reference_params:
            return reference_params

        if drift_curve:
            adjusted = self._apply_drift_curve(
                reference_params, drift_curve, effective_offset, playback_time_offsets)
            if adjusted is not None:
                return adjusted

        offset_dict = self._build_play_order_offsets(playback_time_offsets)
        ref_orders = self._reference_play_orders(reference_params)
        matched = [po for po in ref_orders if po in offset_dict]

        if len(offset_dict) <= 1 or not matched:
            return self._apply_single_offset(reference_params, effective_offset)

        base_offset = offset_dict[matched[0]]
        delta_dict = {
            po: effective_offset + (off - base_offset)
            for po, off in offset_dict.items()
        }
        log_not_emit('INFO', 'device_collector',
                     f'[_apply_effective_offset] multi-audio offsets: base_po={matched[0]}, '
                     f'base_offset={base_offset:.3f}, delta={delta_dict}',
                     category='engine')
        return self._apply_play_order_offsets(
            reference_params, delta_dict, default_offset=effective_offset)

    @staticmethod
    def _interpolate_curve(curve, t):
        """在 offset(t) 曲线上按参考时间线性插值（端点裁剪）"""
        if not curve:
            return None
        if len(curve) == 1:
            return float(curve[0]['offset'])
        if t <= curve[0]['t']:
            return float(curve[0]['offset'])
        if t >= curve[-1]['t']:
            return float(curve[-1]['offset'])
        for i in range(1, len(curve)):
            if t <= curve[i]['t']:
                t0, o0 = float(curve[i - 1]['t']), float(curve[i - 1]['offset'])
                t1, o1 = float(curve[i]['t']), float(curve[i]['offset'])
                if t1 == t0:
                    return o1
                ratio = (t - t0) / (t1 - t0)
                return o0 + (o1 - o0) * ratio
        return float(curve[-1]['offset'])

    def _apply_drift_curve(self, reference_params, drift_curve, effective_offset,
                           playback_time_offsets=None):
        """按 offset(t) 曲线逐片段调整参考时间戳

        每个片段以自身参考起始时间在曲线上插值取偏移；多音频时优先用该
        play_order 的独立曲线，缺失时退回全局曲线并叠加轨道相对播放偏差。
        """
        global_curve = drift_curve.get('global') or []
        by_play_order = drift_curve.get('by_play_order') or {}
        if not global_curve and not by_play_order:
            return None

        offset_dict = self._build_play_order_offsets(playback_time_offsets)
        ref_orders = self._reference_play_orders(reference_params)
        matched = [po for po in ref_orders if po in offset_dict]
        base_po = matched[0] if matched else None
        base_offset = offset_dict.get(base_po, 0.0) if base_po is not None else 0.0
        multi_track = len(offset_dict) > 1

        def resolve_offset(t, play_order):
            curve = by_play_order.get(play_order) if play_order is not None else None
            if curve:
                return self._interpolate_curve(curve, t)
            if global_curve:
                off = self._interpolate_curve(global_curve, t)
                if (multi_track and play_order is not None and play_order != base_po
                        and play_order in offset_dict):
                    off += offset_dict[play_order] - base_offset
                return off
            return None

        adjusted_params = []
        for param in reference_params:
            if not isinstance(param, dict):
                adjusted_params.append(param)
                continue

            new_param = param.copy()
            value = param.get('value')
            if not isinstance(value, dict):
                adjusted_params.append(new_param)
                continue

            adjusted_value = value.copy()

            segments = value.get('segments')
            if not (isinstance(segments, list) and segments):
                segments = value.get('json')
                if isinstance(segments, str):
                    try:
                        segments = json.loads(segments)
                    except Exception:
                        segments = None

            original_segments = segments if isinstance(segments, list) else []

            if isinstance(segments, list) and segments:
                adjusted_segments = []
                for seg in segments:
                    if not isinstance(seg, dict):
                        adjusted_segments.append(seg)
                        continue
                    new_seg = seg.copy()
                    start_t = new_seg.get('start')
                    seg_offset = None
                    if start_t is not None:
                        try:
                            seg_offset = resolve_offset(
                                float(start_t), new_seg.get('play_order'))
                        except (TypeError, ValueError):
                            seg_offset = None
                    if seg_offset is None:
                        seg_offset = effective_offset
                    if 'start' in new_seg:
                        new_seg['start'] = new_seg['start'] + seg_offset
                    if 'end' in new_seg:
                        new_seg['end'] = new_seg['end'] + seg_offset
                    adjusted_segments.append(new_seg)
                if 'segments' in value:
                    adjusted_value['segments'] = adjusted_segments
                if 'json' in value:
                    adjusted_value['json'] = adjusted_segments

            format_type = param.get('type') or value.get('format')
            if value.get('text') and format_type in ('rttm', 'stm'):
                adjusted_value['text'] = self._adjust_rttm_stm_text_by_curve(
                    value['text'], original_segments, resolve_offset, effective_offset)

            new_param['value'] = adjusted_value
            adjusted_params.append(new_param)

        po_bins = {po: len(c) for po, c in by_play_order.items()}
        log_not_emit('INFO', 'device_collector',
                     f'[_apply_drift_curve] drift bins: global={len(global_curve)}, '
                     f'by_play_order={po_bins}',
                     category='engine')
        return adjusted_params

    def _adjust_rttm_stm_text_by_curve(self, text_content, original_segments,
                                       resolve_offset, default_offset=0.0):
        """按 offset(t) 曲线调整 RTTM/STM 文本时间戳

        通过原始片段 start → play_order 映射定位文本行所属音频，再按该行
        参考起始时间在曲线上插值取偏移，保证 text 与 segments 双表示一致。
        """
        if not text_content:
            return text_content

        order_points = []
        for seg in original_segments or []:
            if not isinstance(seg, dict) or 'start' not in seg:
                continue
            try:
                order_points.append((float(seg['start']), seg.get('play_order')))
            except (TypeError, ValueError):
                continue

        def get_offset(start_time):
            best_diff = None
            best_play_order = None
            for orig_start, play_order in order_points:
                diff = abs(orig_start - start_time)
                if best_diff is None or diff < best_diff:
                    best_diff = diff
                    best_play_order = play_order
            play_order = best_play_order if (best_diff is not None and best_diff <= 0.05) else None
            offset = resolve_offset(start_time, play_order)
            return default_offset if offset is None else offset

        lines = text_content.split('\n')
        adjusted_lines = []
        for line in lines:
            parts = line.split()
            if not parts:
                adjusted_lines.append(line)
                continue

            format_type = None
            if parts[0] == 'SPEAKER':
                format_type = 'rttm'
            elif len(parts) >= 5 and parts[0] != 'SPEAKER' and not line.startswith('SPK-'):
                format_type = 'stm'

            if format_type == 'rttm' and len(parts) >= 5:
                try:
                    start_time = float(parts[3])
                    parts[3] = f"{start_time + get_offset(start_time):.2f}"
                    adjusted_lines.append(' '.join(parts))
                except (ValueError, IndexError):
                    adjusted_lines.append(line)
            elif format_type == 'stm' and len(parts) >= 5:
                try:
                    start_time = float(parts[3])
                    end_time = float(parts[4])
                    seg_offset = get_offset(start_time)
                    parts[3] = f"{start_time + seg_offset:.2f}"
                    parts[4] = f"{end_time + seg_offset:.2f}"
                    adjusted_lines.append(' '.join(parts))
                except (ValueError, IndexError):
                    adjusted_lines.append(line)
            else:
                adjusted_lines.append(line)

        return '\n'.join(adjusted_lines)

    def _apply_fallback_offset(self, reference_params, playback_time_offsets):
        """当无法从设备结果提取时间戳时，回退使用 playback_time_offsets

        Args:
            reference_params: 参考参数列表
            playback_time_offsets: 系统测量的播放时间偏移

        Returns:
            调整后的参考参数列表
        """
        if not playback_time_offsets or not reference_params:
            return None

        offset_dict = self._build_play_order_offsets(playback_time_offsets)
        if offset_dict:
            if all(abs(v) < 0.001 for v in offset_dict.values()):
                return None
            log_not_emit('DEBUG', 'device_collector',
                         f'[_apply_fallback_offset] multi-audio offsets={offset_dict}',
                         category='engine')
            return self._apply_play_order_offsets(reference_params, offset_dict)

        if isinstance(playback_time_offsets, dict):
            first = next(iter(playback_time_offsets.values()), 0)
            offset_val = first.get('offset', 0) if isinstance(first, dict) else first
        else:
            offset_val = playback_time_offsets

        log_not_emit('DEBUG', 'device_collector',
                     f'[_apply_fallback_offset] Using playback_time_offsets: {offset_val}',
                     category='engine')

        if isinstance(offset_val, (int, float)) and abs(offset_val) >= 0.001:
            return self._apply_single_offset(reference_params, offset_val)

        return None

    def _apply_time_offset_to_reference_params(self, reference_params, offset):
        """根据实际播放时间偏移调整参考参数字段中的时间戳

        Args:
            reference_params: 参考参数列表
            offset: 时间偏移量（秒）或 {key: {offset, play_order}} 字典

        Returns:
            调整后的参考参数列表
        """
        if not reference_params:
            log_not_emit('DEBUG', 'device_collector',
                         '[_apply_time_offset_to_reference_params] reference_params is empty, returning as-is',
                         category='engine')
            return reference_params

        offset_dict = self._build_play_order_offsets(offset)
        if not offset_dict:
            if isinstance(offset, dict):
                first_val = next(iter(offset.values()), 0)
                first_val = first_val.get('offset', 0) if isinstance(first_val, dict) else first_val
            else:
                first_val = offset
            if not isinstance(first_val, (int, float)) or abs(first_val) < 0.001:
                return reference_params
            return self._apply_single_offset(reference_params, first_val)

        if all(abs(v) < 0.001 for v in offset_dict.values()):
            return reference_params

        return self._apply_play_order_offsets(reference_params, offset_dict)

    def _apply_play_order_offsets(self, reference_params, offset_dict, default_offset=None):
        """按 play_order 分别调整 segments/json/text 中的时间戳

        Args:
            reference_params: 参考参数列表
            offset_dict: {play_order: offset}
            default_offset: 片段缺少 play_order 或未命中时的偏移；默认取第一个偏移
        """
        if not reference_params or not offset_dict:
            return reference_params

        if default_offset is None:
            default_offset = next(iter(offset_dict.values()), 0.0)

        adjusted_params = []
        for param in reference_params:
            if not isinstance(param, dict):
                adjusted_params.append(param)
                continue

            new_param = param.copy()
            value = param.get('value')
            if not isinstance(value, dict):
                adjusted_params.append(new_param)
                continue

            adjusted_value = value.copy()

            segments = value.get('segments')
            if not (isinstance(segments, list) and segments):
                segments = value.get('json')
                if isinstance(segments, str):
                    try:
                        segments = json.loads(segments)
                    except Exception:
                        segments = None

            if isinstance(segments, list) and segments:
                adjusted_segments = []
                for seg in segments:
                    if not isinstance(seg, dict):
                        adjusted_segments.append(seg)
                        continue
                    new_seg = seg.copy()
                    seg_offset = offset_dict.get(new_seg.get('play_order'), default_offset)
                    if 'start' in new_seg:
                        new_seg['start'] = new_seg['start'] + seg_offset
                    if 'end' in new_seg:
                        new_seg['end'] = new_seg['end'] + seg_offset
                    adjusted_segments.append(new_seg)
                if 'segments' in value:
                    adjusted_value['segments'] = adjusted_segments
                if 'json' in value:
                    adjusted_value['json'] = adjusted_segments

            format_type = param.get('type') or value.get('format')
            if value.get('text') and format_type in ('rttm', 'stm'):
                adjusted_value['text'] = self._adjust_rttm_stm_text_by_play_order(
                    value['text'], offset_dict, segments, default_offset)

            new_param['value'] = adjusted_value
            adjusted_params.append(new_param)

        return adjusted_params

    def _apply_single_offset(self, reference_params, offset):
        """应用单一偏移量（兼容旧逻辑）"""
        log_not_emit('DEBUG', 'device_collector', f'[_apply_single_offset] START: offset={offset}', category='engine')

        if not reference_params:
            log_not_emit('WARNING', 'device_collector', '[_apply_single_offset] reference_params is empty',
                         category='engine')
            return None

        if not isinstance(reference_params, list):
            log_not_emit('WARNING', 'device_collector',
                         f'[_apply_single_offset] reference_params is not a list, type={type(reference_params)}',
                         category='engine')
            return None

        try:
            adjusted_params = []
            for param_idx, param in enumerate(reference_params):
                if not isinstance(param, dict):
                    adjusted_params.append(param)
                    continue

                new_param = param.copy()

                value = param.get('value')
                if value:
                    if isinstance(value, dict):
                        adjusted_value = value.copy()

                        if 'json' in value and value['json']:
                            adjusted_segments = []
                            json_data = value['json']
                            if isinstance(json_data, str):
                                try:
                                    json_data = json.loads(json_data)
                                except:
                                    json_data = None
                            if json_data and isinstance(json_data, list):
                                for seg in json_data:
                                    if isinstance(seg, dict):
                                        new_seg = seg.copy()
                                        if 'start' in new_seg:
                                            new_seg['start'] = new_seg['start'] + offset
                                        if 'end' in new_seg:
                                            new_seg['end'] = new_seg['end'] + offset
                                        adjusted_segments.append(new_seg)
                                    else:
                                        adjusted_segments.append(seg)
                            if adjusted_segments:
                                adjusted_value['json'] = adjusted_segments

                        if 'segments' in value and value['segments']:
                            adjusted_segments = []
                            for seg in value['segments']:
                                if isinstance(seg, dict):
                                    new_seg = seg.copy()
                                    if 'start' in new_seg:
                                        new_seg['start'] = new_seg['start'] + offset
                                    if 'end' in new_seg:
                                        new_seg['end'] = new_seg['end'] + offset
                                    adjusted_segments.append(new_seg)
                                else:
                                    adjusted_segments.append(seg)
                            adjusted_value['segments'] = adjusted_segments

                        format_type = param.get('type') or value.get('format')
                        if value.get('text') and format_type in ('rttm', 'stm'):
                            adjusted_value['text'] = self._adjust_rttm_stm_text(value['text'], offset)

                        new_param['value'] = adjusted_value
                    else:
                        new_param['value'] = value

                adjusted_params.append(new_param)

            log_not_emit('DEBUG', 'device_collector',
                         f'[_apply_single_offset] SUCCESS: adjusted {len(adjusted_params)} params', category='engine')
            return adjusted_params

        except Exception as e:
            import traceback
            log_not_emit('ERROR', 'device_collector',
                         f'[_apply_single_offset] FAILED: {str(e)}, traceback: {traceback.format_exc()}',
                         category='engine')
            return None

    def _adjust_rttm_stm_text(self, text_content, offset):
        """调整 RTTM/STM 文本中的时间戳
        
        Args:
            text_content: RTTM 或 STM 格式的文本
            offset: 时间偏移量（秒）
            
        Returns:
            调整后的文本
        """
        if not text_content or offset == 0:
            return text_content

        lines = text_content.split('\n')
        adjusted_lines = []

        for line in lines:
            parts = line.split()
            if not parts:
                adjusted_lines.append(line)
                continue

            format_type = None
            if parts[0] == 'SPEAKER':
                format_type = 'rttm'
            elif len(parts) >= 4 and parts[0] != 'SPEAKER' and not line.startswith('SPK-'):
                format_type = 'stm'

            if format_type == 'rttm' and len(parts) >= 5:
                try:
                    start_time = float(parts[3])
                    new_start_time = start_time + offset
                    parts[3] = f"{new_start_time:.2f}"
                    adjusted_lines.append(' '.join(parts))
                except (ValueError, IndexError):
                    adjusted_lines.append(line)
            elif format_type == 'stm' and len(parts) >= 5:
                try:
                    start_time = float(parts[3])
                    end_time = float(parts[4])
                    new_start_time = start_time + offset
                    new_end_time = end_time + offset
                    parts[3] = f"{new_start_time:.2f}"
                    parts[4] = f"{new_end_time:.2f}"
                    adjusted_lines.append(' '.join(parts))
                except (ValueError, IndexError):
                    adjusted_lines.append(line)
            else:
                adjusted_lines.append(line)

        return '\n'.join(adjusted_lines)

    def _adjust_rttm_stm_text_by_play_order(self, text_content, offset_dict, segments=None,
                                            default_offset=None):
        """根据 play_order 分别调整 RTTM/STM 文本中的时间戳

        通过原始 segments 的 start -> play_order 映射定位文本行所属音频，
        避免把 play_order 当作时间阈值使用导致文本与 segments 不一致。

        Args:
            text_content: RTTM 或 STM 格式的文本
            offset_dict: {play_order: offset} 字典
            segments: 原始（未偏移）片段列表，用于建立时间到 play_order 的映射
            default_offset: 无法匹配时使用的偏移；默认取第一个偏移

        Returns:
            调整后的文本
        """
        if not text_content or not offset_dict:
            return text_content

        if all(abs(v) < 0.001 for v in offset_dict.values()):
            return text_content

        if default_offset is None:
            default_offset = next(iter(offset_dict.values()), 0.0)

        order_points = []
        for seg in segments or []:
            if not isinstance(seg, dict):
                continue
            play_order = seg.get('play_order')
            if play_order is None or 'start' not in seg:
                continue
            try:
                order_points.append((float(seg['start']), play_order))
            except (TypeError, ValueError):
                continue

        def get_offset_for_time(start_time):
            best_diff = None
            best_play_order = None
            for orig_start, play_order in order_points:
                diff = abs(orig_start - start_time)
                if best_diff is None or diff < best_diff:
                    best_diff = diff
                    best_play_order = play_order
            if best_play_order is not None and best_diff is not None and best_diff <= 0.05:
                return offset_dict.get(best_play_order, default_offset)
            return default_offset

        lines = text_content.split('\n')
        adjusted_lines = []

        for line in lines:
            parts = line.split()
            if not parts:
                adjusted_lines.append(line)
                continue

            format_type = None
            if parts[0] == 'SPEAKER':
                format_type = 'rttm'
            elif len(parts) >= 5 and parts[0] != 'SPEAKER' and not line.startswith('SPK-'):
                format_type = 'stm'

            if format_type == 'rttm' and len(parts) >= 5:
                try:
                    start_time = float(parts[3])
                    seg_offset = get_offset_for_time(start_time)
                    parts[3] = f"{start_time + seg_offset:.2f}"
                    adjusted_lines.append(' '.join(parts))
                except (ValueError, IndexError):
                    adjusted_lines.append(line)
            elif format_type == 'stm' and len(parts) >= 5:
                try:
                    start_time = float(parts[3])
                    end_time = float(parts[4])
                    seg_offset = get_offset_for_time(start_time)
                    parts[3] = f"{start_time + seg_offset:.2f}"
                    parts[4] = f"{end_time + seg_offset:.2f}"
                    adjusted_lines.append(' '.join(parts))
                except (ValueError, IndexError):
                    adjusted_lines.append(line)
            else:
                adjusted_lines.append(line)

        return '\n'.join(adjusted_lines)

