# -*- coding: utf-8 -*-
"""host_onestart.py（宿主执行器三件套一键启动）纯逻辑与编排单测。

覆盖：
- remote.env / 进程环境解析与方案（alpha/beta）判定；
- 方案甲/乙隧道脚本解析、端口隔离校验（不混用、不互相占端口）；
- 直连探测（直连优先：端点构造、可达全通过才算可用、缺主机/非法配置/自环负向）；
- 回退隧道（直连失败才起本方案隧道，direct 端口 → 127.0.0.1 隧道口换算）；
- 健康检查输出（宿主三件套 + 数据面端点，PASS/FAIL 与计数）；
- 启动/重启/停止编排（直连成功不起隧道、隧道失败不拉三件套、停启顺序）；
- CLI 贯通（--help、plan 子命令）。
"""
import os
import subprocess
import sys

import pytest

os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')
os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import host_onestart as h

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))


# ---------------------------------------------------------------- 测试夹具

def _direct_values(**overrides):
    values = {
        'IAT_CONNECT_MODE': 'direct',
        'IAT_SERVER_HOST': '10.0.0.9',
        'IAT_DEPLOY_SCHEME': 'alpha',
        'DATABASE_URL': 'postgresql://u:p@127.0.0.1:5432/intelligent_audio_test',
        'REDIS_URL': 'redis://127.0.0.1:6379/0',
        'STORAGE_SERVER_FETCH_URL': 'http://127.0.0.1:15000',
        'TASK_SERVICE_GRPC_PORT': '53061',
        'ALGORITHM_SERVICE_GRPC_PORT': '53067',
        'REPORT_SERVICE_GRPC_PORT': '53068',
        'AUTH_SERVICE_GRPC_PORT': '53069',
        'EVALUATION_SERVICE_GRPC_PORT': '53091',
        'AUDIO_SERVICE_HOST': '10.0.0.9',
        'AUDIO_SERVICE_GRPC_PORT': '50052',
        'AUDIO_AGENT_GRPC_PORT': '50052',
    }
    values.update(overrides)
    return values


def _write_remote_env(path, values):
    lines = ['# test remote.env']
    for key, value in values.items():
        lines.append(f'{key}={value}')
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return path


def _parse(*argv):
    return h.build_parser().parse_args(list(argv))


def _all_open(host, port):
    return True


def _all_closed(host, port):
    return False


class _FakeControl:
    """替代 scripts.host_services.control 的可观测假实现。"""

    E2E_GRPC_PORT = 50051

    def __init__(self, fail_on=None):
        self.calls = []
        self.events = []
        self.fail_on = fail_on

    def _ok(self, name):
        return name != self.fail_on

    def start_device(self):
        self.calls.append('device')
        self.events.append('start:device')
        if not self._ok('device'):
            return False, '[fail] device'
        return True, '[ok] device'

    def start_audio(self, mode='real', check_timeout=60.0):
        self.calls.append(('audio', mode))
        self.events.append('start:audio')
        if not self._ok('audio'):
            return False, '[fail] audio'
        return True, '[ok] audio'

    def start_e2e(self):
        self.calls.append('e2e')
        self.events.append('start:e2e')
        if not self._ok('e2e'):
            return False, '[fail] e2e'
        return True, '[ok] e2e'

    def stop_e2e(self):
        self.calls.append('stop:e2e')
        self.events.append('stop:e2e')
        return True, '[ok] stop e2e'

    def stop_audio(self):
        self.calls.append('stop:audio')
        self.events.append('stop:audio')
        return True, '[ok] stop audio'

    def stop_device(self):
        self.calls.append('stop:device')
        self.events.append('stop:device')
        return True, '[ok] stop device'

    def status(self):
        return [
            ('e2e_test_service', 5002, 111),
            ('audio_agent', 50052, 222),
            ('device_service', 50053, 333),
        ]


class _RaisingControl(_FakeControl):
    """模拟新版 control.host_env() 校验失败（自环等）抛 RuntimeError。"""

    def __init__(self, raise_on='device', message='audio_service 数据面端点自环'):
        super().__init__()
        self.raise_on = raise_on
        self.message = message

    def _maybe_raise(self, name):
        if name == self.raise_on:
            raise RuntimeError(self.message)

    def start_device(self):
        self.calls.append('device')
        self.events.append('start:device')
        self._maybe_raise('device')
        return True, '[ok] device'

    def start_audio(self, mode='real', check_timeout=60.0):
        self.calls.append(('audio', mode))
        self.events.append('start:audio')
        self._maybe_raise('audio')
        return True, '[ok] audio'

    def start_e2e(self):
        self.calls.append('e2e')
        self.events.append('start:e2e')
        self._maybe_raise('e2e')
        return True, '[ok] e2e'


class TestControlImportGuard:
    def test_control_import_valueerror_prints_fail_and_exits(self, monkeypatch,
                                                             capsys):
        import builtins
        real_import = builtins.__import__

        def fake_import(name, *args, **kwargs):
            if name == 'scripts.host_services':
                raise ValueError('IAT_EXECUTOR_MODE 取值非法')
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, '__import__', fake_import)
        with pytest.raises(SystemExit) as exc:
            h._import_control()
        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert '[fail]' in out
        assert 'IAT_EXECUTOR_MODE' in out


class _WaitReady:
    def __init__(self, ready=True, missing=None, open_ports=None):
        self.ready = ready
        self.missing = missing or []
        self.open_ports = open_ports or [5433, 6379, 53061, 53052, 53000]
        self.calls = []

    def __call__(self, profile):
        self.calls.append(profile)
        return h.TunnelWaitResult(self.ready, self.open_ports, self.missing)


class _TunnelRecorder:
    def __init__(self, rc_map=None):
        self.calls = []
        self.rc_map = rc_map or {}

    def __call__(self, profile, action):
        self.calls.append((profile.scheme, profile.script.name, action))
        return self.rc_map.get(action, 0)


# ---------------------------------------------------------------- remote.env 解析

class TestEnvParsing:
    def test_parse_env_file_skips_comments_and_blank(self, tmp_path):
        path = tmp_path / 'remote.env'
        path.write_text(
            '# comment\n\nDATABASE_URL=postgresql://u:p@127.0.0.1:5432/db\n'
            'IAT_CONNECT_MODE=direct\n', encoding='utf-8')
        values = h.parse_env_file(path)
        assert values == {
            'DATABASE_URL': 'postgresql://u:p@127.0.0.1:5432/db',
            'IAT_CONNECT_MODE': 'direct',
        }

    def test_parse_missing_file_returns_empty(self, tmp_path):
        assert h.parse_env_file(tmp_path / 'missing.env') == {}

    def test_load_values_process_env_overrides_remote_env(self, tmp_path):
        path = _write_remote_env(tmp_path / 'remote.env', {
            'IAT_CONNECT_MODE': 'direct',
            'IAT_SERVER_HOST': '10.0.0.9',
            'TASK_SERVICE_GRPC_PORT': '53061',
        })
        values = h.load_values(path, environ={
            'IAT_SERVER_HOST': '10.0.0.8',
            'IAT_CONNECT_MODE': '',
            'UNRELATED_KEY': 'x',
        })
        assert values['IAT_SERVER_HOST'] == '10.0.0.8'
        # 空串不覆盖 remote.env
        assert values['IAT_CONNECT_MODE'] == 'direct'
        assert 'UNRELATED_KEY' not in values


# ---------------------------------------------------------------- 方案判定

class TestSchemeDetection:
    @pytest.mark.parametrize('raw,expected', [
        ('alpha', 'alpha'), ('A', 'alpha'), ('甲', 'alpha'), ('cloud', 'alpha'),
        ('beta', 'beta'), ('B', 'beta'), ('乙', 'beta'), ('local', 'beta'),
    ])
    def test_normalize_scheme_aliases(self, raw, expected):
        assert h.normalize_scheme(raw) == expected

    @pytest.mark.parametrize('raw', ['', '  ', None, 'gamma', '丙'])
    def test_normalize_scheme_invalid_raises(self, raw):
        with pytest.raises(h.OnestartError):
            h.normalize_scheme(raw)

    def test_explicit_scheme_wins(self):
        values = {'IAT_DEPLOY_SCHEME': 'beta', 'IAT_SERVER_HOST': '10.0.0.9'}
        assert h.detect_scheme(values, docker_available=False) == 'beta'

    def test_non_loopback_server_infers_alpha(self):
        assert h.detect_scheme(
            {'IAT_SERVER_HOST': '106.54.49.79'}, docker_available=True) == 'alpha'

    def test_docker_available_infers_beta(self):
        assert h.detect_scheme({}, docker_available=True) == 'beta'

    def test_loopback_local_infers_beta(self):
        assert h.detect_scheme(
            {'IAT_SERVER_HOST': '127.0.0.1'}, docker_available=False) == 'beta'

    def test_no_docker_executor_defaults_alpha(self):
        assert h.detect_scheme(
            {'IAT_CONNECT_MODE': 'tunnel'}, docker_available=False) == 'alpha'

    def test_invalid_explicit_scheme_raises(self):
        with pytest.raises(h.OnestartError):
            h.detect_scheme({'IAT_DEPLOY_SCHEME': 'nope'}, docker_available=False)


# ---------------------------------------------------------------- 隧道脚本

class TestTunnelProfiles:
    def test_real_alpha_profile_ports(self):
        profile = h.load_tunnel_profile('alpha')
        assert profile.script.name == 'ssh_tunnels.ps1'
        assert profile.local_ports == h.ALPHA_TUNNEL_LOCAL_PORTS
        assert set(profile.probe_ports) == {5433, 6379, 53061, 53052, 53000}
        assert profile.reverse_port_map[5432] == 5433
        assert profile.reverse_port_map[50052] == 53052
        assert profile.reverse_port_map[15000] == 53000

    def test_real_beta_profile_ports(self):
        profile = h.load_tunnel_profile('beta')
        assert profile.script.name == 'ssh_tunnels_local.ps1'
        assert profile.local_ports == {18888, 18889}
        assert profile.probe_ports == (18888,)

    def test_alpha_beta_local_ports_disjoint(self):
        assert h.ALPHA_TUNNEL_LOCAL_PORTS.isdisjoint(h.BETA_TUNNEL_LOCAL_PORTS)

    def test_parse_four_part_forward_bind(self):
        text = "$Forwards = @('-L', '127.0.0.1:18888:127.0.0.1:8888')"
        forwards = h.parse_tunnel_forwards(text)
        assert forwards == [h.Forward('127.0.0.1', 18888, '127.0.0.1', 8888)]

    def test_parse_ignores_commented_forward(self):
        text = "# '-L', '18888:127.0.0.1:8888'\n$Forwards = @('-L', '18889:127.0.0.1:8889')"
        assert [f.local_port for f in h.parse_tunnel_forwards(text)] == [18889]

    def test_parse_invalid_forward_raises(self):
        with pytest.raises(h.OnestartError):
            h.parse_tunnel_forwards("'-L', 'bad-spec'")

    def test_alpha_profile_rejects_beta_port_mix(self):
        forwards = list(h.load_tunnel_profile('alpha').forwards)
        forwards.append(h.Forward('127.0.0.1', 18888, '127.0.0.1', 8888))
        with pytest.raises(h.OnestartError) as exc:
            h.validate_tunnel_profile('alpha', forwards)
        assert '18888' in str(exc.value)

    def test_beta_profile_rejects_alpha_port_mix(self):
        forwards = list(h.load_tunnel_profile('beta').forwards)
        forwards.append(h.Forward('127.0.0.1', 5433, '127.0.0.1', 5432))
        with pytest.raises(h.OnestartError) as exc:
            h.validate_tunnel_profile('beta', forwards)
        assert '5433' in str(exc.value)

    def test_alpha_profile_rejects_missing_required_port(self):
        forwards = [f for f in h.load_tunnel_profile('alpha').forwards
                    if f.local_port != 53052]
        with pytest.raises(h.OnestartError) as exc:
            h.validate_tunnel_profile('alpha', forwards)
        assert '53052' in str(exc.value)

    def test_missing_script_raises(self, tmp_path):
        with pytest.raises(h.OnestartError):
            h.load_tunnel_profile('alpha', repo=tmp_path)

    def test_duplicate_local_port_to_different_targets_raises(self):
        forwards = [
            h.Forward('127.0.0.1', 18888, '127.0.0.1', 8888),
            h.Forward('127.0.0.1', 18888, '127.0.0.1', 8889),
            h.Forward('127.0.0.1', 18889, '127.0.0.1', 18889),
        ]
        with pytest.raises(h.OnestartError):
            h.validate_tunnel_profile('beta', forwards)


# ---------------------------------------------------------------- 直连探测

class TestDirectProbe:
    def test_endpoints_rewrite_loopback_to_server_host(self):
        endpoints, invalid = h.build_data_plane_endpoints(
            _direct_values(), mode='direct', server_host='10.0.0.9')
        assert not invalid
        by_label = {e.label: e for e in endpoints}
        assert by_label['postgres'].host == '10.0.0.9'
        assert by_label['postgres'].port == 5432
        assert by_label['redis'].port == 6379
        assert by_label['gateway'].port == 15000
        assert by_label['task_service gRPC'].host == '10.0.0.9'
        assert by_label['task_service gRPC'].port == 53061
        assert by_label['audio_service(数据面) gRPC'].host == '10.0.0.9'
        assert by_label['audio_service(数据面) gRPC'].port == 50052

    def test_audio_host_not_rewritten_when_loopback(self):
        values = _direct_values(AUDIO_SERVICE_HOST='127.0.0.1',
                                AUDIO_SERVICE_GRPC_PORT='53052')
        endpoints, _ = h.build_data_plane_endpoints(
            values, mode='direct', server_host='10.0.0.9')
        audio = next(e for e in endpoints
                     if e.label == 'audio_service(数据面) gRPC')
        assert audio.host == '127.0.0.1'
        assert audio.port == 53052

    def test_probe_direct_all_reachable(self):
        calls = []

        def probe(host, port):
            calls.append((host, port))
            return True

        result = h.probe_direct(_direct_values(), probe=probe)
        assert result.available is True
        assert result.reason == ''
        assert result.unreachable == []
        assert ('10.0.0.9', 5432) in calls
        assert ('10.0.0.9', 53061) in calls

    def test_probe_direct_one_unreachable_marks_unavailable(self):
        result = h.probe_direct(
            _direct_values(),
            probe=lambda host, port: not (host == '10.0.0.9' and port == 6379))
        assert result.available is False
        assert [e.label for e in result.unreachable] == ['redis']
        assert 'redis=10.0.0.9:6379' in result.reason

    def test_probe_direct_missing_server_host(self):
        values = _direct_values(IAT_SERVER_HOST='')
        result = h.probe_direct(values, probe=_all_closed)
        assert result.available is False
        assert 'IAT_SERVER_HOST' in result.reason

    def test_probe_direct_invalid_url_unavailable(self):
        values = _direct_values(DATABASE_URL='postgresql://u:p@:bad/db')
        result = h.probe_direct(values, probe=_all_open)
        assert result.available is False
        assert result.invalid

    def test_probe_direct_invalid_port_unavailable(self):
        values = _direct_values(TASK_SERVICE_GRPC_PORT='not-a-port')
        result = h.probe_direct(values, probe=_all_open)
        assert result.available is False
        assert any('TASK_SERVICE_GRPC_PORT' in item for item in result.invalid)

    @pytest.mark.parametrize('overrides,missing_name', [
        ({'AUDIO_SERVICE_HOST': '', 'AUDIO_SERVICE_GRPC_PORT': ''},
         'AUDIO_SERVICE_HOST'),
        ({'AUDIO_SERVICE_HOST': ''}, 'AUDIO_SERVICE_HOST'),
        ({'AUDIO_SERVICE_GRPC_PORT': ''}, 'AUDIO_SERVICE_GRPC_PORT'),
        ({'AUDIO_SERVICE_HOST': '127.0.0.1',
          'AUDIO_SERVICE_GRPC_PORT': ''}, 'AUDIO_SERVICE_GRPC_PORT'),
    ])
    def test_probe_direct_requires_audio_service_pair(self, overrides,
                                                      missing_name):
        """direct 模式缺 AUDIO_SERVICE_HOST/PORT 任一项都不算直连可用（不得静默跳过）。"""
        values = _direct_values(**overrides)
        calls = []

        def probe(host, port):
            calls.append((host, port))
            return True

        result = h.probe_direct(values, probe=probe)
        assert result.available is False
        assert '直连缺少 AUDIO_SERVICE_* 配置' in result.reason
        assert missing_name in result.reason
        assert calls == []

    def test_probe_direct_audio_self_loop_50052_unavailable(self):
        values = _direct_values(AUDIO_SERVICE_HOST='127.0.0.1',
                                AUDIO_SERVICE_GRPC_PORT='50052')
        result = h.probe_direct(values, probe=_all_open)
        assert result.available is False
        assert '自环' in result.reason

    def test_probe_direct_audio_local_53052_allowed(self):
        values = _direct_values(AUDIO_SERVICE_HOST='127.0.0.1',
                                AUDIO_SERVICE_GRPC_PORT='53052')
        result = h.probe_direct(values, probe=_all_open)
        assert result.available is True


# ---------------------------------------------------------------- 方案选择

class TestResolvePlan:
    def test_direct_ok_skips_tunnel(self):
        plan = h.resolve_plan(
            _direct_values(), probe=_all_open, docker_available=False)
        assert plan.mode == 'direct'
        assert plan.scheme == 'alpha'
        assert plan.tunnel_profile is None
        assert plan.server_host == '10.0.0.9'
        assert plan.runtime_values['IAT_CONNECT_MODE'] == 'direct'
        assert {e.address for e in plan.endpoints} >= {'10.0.0.9:5432'}

    def test_direct_fail_falls_back_alpha_tunnel(self):
        plan = h.resolve_plan(
            _direct_values(), probe=_all_closed, docker_available=False)
        assert plan.mode == 'tunnel'
        assert plan.tunnel_profile.scheme == 'alpha'
        assert plan.tunnel_profile.script.name == 'ssh_tunnels.ps1'
        assert plan.runtime_values['IAT_CONNECT_MODE'] == 'tunnel'
        assert plan.server_host == ''
        addresses = {e.address for e in plan.endpoints}
        assert '127.0.0.1:5433' in addresses
        assert '127.0.0.1:53052' in addresses
        assert '127.0.0.1:53000' in addresses
        assert 'fallback' not in plan.reason  # 中文原因
        assert '回退隧道' in plan.reason

    def test_direct_missing_audio_config_falls_back_to_tunnel(self):
        values = _direct_values()
        values.pop('AUDIO_SERVICE_HOST')
        values.pop('AUDIO_SERVICE_GRPC_PORT')
        # 其余端点全部可达也不能忽略缺失的音频数据面配置
        plan = h.resolve_plan(values, probe=_all_open, docker_available=False)
        assert plan.mode == 'tunnel'
        assert plan.direct_result is not None
        assert '直连缺少 AUDIO_SERVICE_* 配置' in plan.direct_result.reason
        assert '回退隧道' in plan.reason

    def test_direct_fail_falls_back_beta_tunnel(self):
        values = {
            'IAT_CONNECT_MODE': 'direct',
            'IAT_SERVER_HOST': '10.0.0.9',
            'IAT_DEPLOY_SCHEME': 'beta',
            'DATABASE_URL': 'postgresql://u:p@127.0.0.1:5433/db',
            'REDIS_URL': 'redis://127.0.0.1:6379/0',
            'TASK_SERVICE_GRPC_PORT': '53061',
            'AUDIO_SERVICE_HOST': '10.0.0.9',
            'AUDIO_SERVICE_GRPC_PORT': '53052',
        }
        plan = h.resolve_plan(values, probe=_all_closed, docker_available=True)
        assert plan.mode == 'tunnel'
        assert plan.tunnel_profile.scheme == 'beta'
        assert plan.tunnel_profile.script.name == 'ssh_tunnels_local.ps1'
        assert plan.direct_result is not None
        assert '直连不可达' in plan.direct_result.reason
        addresses = {e.address for e in plan.endpoints}
        assert '127.0.0.1:5433' in addresses
        assert '127.0.0.1:53061' in addresses
        # 方案乙隧道脚本本身不占方案甲隧道口
        assert plan.tunnel_profile.local_ports.isdisjoint(
            h.ALPHA_TUNNEL_LOCAL_PORTS)

    def test_explicit_tunnel_mode_does_not_probe(self):
        def probe(host, port):
            raise AssertionError('显式 tunnel 模式不应探测直连')

        values = _direct_values(IAT_CONNECT_MODE='tunnel')
        plan = h.resolve_plan(values, probe=probe, docker_available=False)
        assert plan.mode == 'tunnel'
        assert plan.scheme == 'alpha'

    def test_omitted_mode_with_server_host_prefers_direct(self):
        values = _direct_values()
        values.pop('IAT_CONNECT_MODE')
        plan = h.resolve_plan(values, probe=_all_open, docker_available=False)
        assert plan.mode == 'direct'

    def test_omitted_mode_without_server_host_uses_tunnel(self):
        values = {'DATABASE_URL': 'postgresql://u:p@127.0.0.1:5433/db'}
        plan = h.resolve_plan(values, probe=_all_open, docker_available=False)
        assert plan.mode == 'tunnel'
        assert plan.scheme == 'alpha'

    def test_cli_direct_failure_raises_without_fallback(self):
        with pytest.raises(h.OnestartError) as exc:
            h.resolve_plan(_direct_values(), cli_mode='direct',
                           probe=_all_closed, docker_available=False)
        assert '不回退隧道' in str(exc.value)

    def test_cli_tunnel_forces_tunnel_even_if_direct_ok(self):
        plan = h.resolve_plan(_direct_values(), cli_mode='tunnel',
                              probe=_all_open, docker_available=False)
        assert plan.mode == 'tunnel'

    def test_invalid_config_mode_raises(self):
        values = _direct_values(IAT_CONNECT_MODE='hybrid')
        with pytest.raises(h.OnestartError):
            h.resolve_plan(values, probe=_all_open, docker_available=False)

    def test_invalid_scheme_override_raises(self):
        with pytest.raises(h.OnestartError):
            h.resolve_plan(_direct_values(), probe=_all_open,
                           scheme_override='gamma', docker_available=False)


# ---------------------------------------------------------------- 隧道口径换算

class TestTunnelValues:
    def test_alpha_direct_ports_mapped_to_tunnel_ports(self):
        profile = h.load_tunnel_profile('alpha')
        values, warnings = h.build_tunnel_values(_direct_values(), profile)
        assert warnings == []
        assert values['DATABASE_URL'].startswith(
            'postgresql://u:p@127.0.0.1:5433/')
        assert values['REDIS_URL'] == 'redis://127.0.0.1:6379/0'
        assert values['STORAGE_SERVER_FETCH_URL'] == 'http://127.0.0.1:53000'
        assert values['TASK_SERVICE_GRPC_PORT'] == '53061'
        assert values['ALGORITHM_SERVICE_GRPC_PORT'] == '53067'
        assert values['REPORT_SERVICE_GRPC_PORT'] == '53068'
        assert values['AUTH_SERVICE_GRPC_PORT'] == '53069'
        assert values['EVALUATION_SERVICE_GRPC_PORT'] == '53091'
        assert values['AUDIO_SERVICE_GRPC_PORT'] == '53052'
        assert values['AUDIO_SERVICE_HOST'] == '127.0.0.1'
        # 本机硬件面端口不参与改写
        assert values['AUDIO_AGENT_GRPC_PORT'] == '50052'
        assert values['IAT_CONNECT_MODE'] == 'tunnel'

    def test_alpha_tunnel_values_idempotent(self):
        profile = h.load_tunnel_profile('alpha')
        values, _ = h.build_tunnel_values(_direct_values(), profile)
        again, warnings = h.build_tunnel_values(values, profile)
        assert warnings == []
        for key in ('DATABASE_URL', 'REDIS_URL', 'STORAGE_SERVER_FETCH_URL',
                    'TASK_SERVICE_GRPC_PORT', 'AUDIO_SERVICE_GRPC_PORT',
                    'AUDIO_SERVICE_HOST', 'IAT_CONNECT_MODE'):
            assert again[key] == values[key]

    def test_alpha_unknown_port_kept_with_warning(self):
        profile = h.load_tunnel_profile('alpha')
        values, warnings = h.build_tunnel_values(
            _direct_values(TASK_SERVICE_GRPC_PORT='59999'), profile)
        assert values['TASK_SERVICE_GRPC_PORT'] == '59999'
        assert any('59999' in item for item in warnings)

    def test_beta_keeps_local_main_stack_ports(self):
        profile = h.load_tunnel_profile('beta')
        values = {
            'IAT_CONNECT_MODE': 'direct',
            'IAT_SERVER_HOST': '127.0.0.1',
            'DATABASE_URL': 'postgresql://u:p@127.0.0.1:5433/db',
            'REDIS_URL': 'redis://127.0.0.1:6379/0',
            'STORAGE_SERVER_FETCH_URL': 'http://127.0.0.1:5700',
            'TASK_SERVICE_GRPC_PORT': '53061',
            'AUDIO_SERVICE_HOST': '127.0.0.1',
            'AUDIO_SERVICE_GRPC_PORT': '53052',
        }
        result, warnings = h.build_tunnel_values(values, profile)
        assert warnings == []
        assert result['DATABASE_URL'].endswith('127.0.0.1:5433/db')
        assert result['REDIS_URL'] == 'redis://127.0.0.1:6379/0'
        assert result['STORAGE_SERVER_FETCH_URL'] == 'http://127.0.0.1:5700'
        assert result['TASK_SERVICE_GRPC_PORT'] == '53061'
        assert result['AUDIO_SERVICE_GRPC_PORT'] == '53052'
        assert result['IAT_CONNECT_MODE'] == 'tunnel'
        # 方案乙隧道脚本只转发 18888/18889，不占方案甲隧道口
        assert profile.local_ports == {18888, 18889}
        assert profile.local_ports.isdisjoint(h.ALPHA_TUNNEL_LOCAL_PORTS)

    def test_invalid_url_raises(self):
        profile = h.load_tunnel_profile('alpha')
        with pytest.raises(h.OnestartError):
            h.build_tunnel_values(_direct_values(DATABASE_URL='not-a-url'), profile)

    def test_invalid_port_raises(self):
        profile = h.load_tunnel_profile('alpha')
        with pytest.raises(h.OnestartError):
            h.build_tunnel_values(
                _direct_values(TASK_SERVICE_GRPC_PORT='abc'), profile)


# ---------------------------------------------------------------- 健康输出

class TestHealthOutput:
    def test_format_health_all_pass(self):
        checks = [
            h.HealthCheck('宿主三件套', 'e2e_test_service', '127.0.0.1:5002', True,
                          'pid=1'),
            h.HealthCheck('宿主三件套', 'audio_agent', '127.0.0.1:50052', True),
        ]
        text = h.format_health(checks)
        assert '[PASS]' in text
        assert 'FAIL' not in text
        assert '2/2 PASS' in text

    def test_format_health_reports_fail_and_count(self):
        checks = [
            h.HealthCheck('宿主三件套', 'device_service', '127.0.0.1:50053', True),
            h.HealthCheck('数据面（隧道 127.0.0.1）', 'redis',
                          '127.0.0.1:6379', False),
        ]
        text = h.format_health(checks)
        assert '[FAIL]' in text
        assert '1/2 PASS' in text
        assert 'FAIL: redis' in text

    def test_collect_host_checks_probes_three_ports_and_e2e_grpc(self):
        seen = []

        def probe(host, port):
            seen.append((host, port))
            return port != 50053

        checks = h.collect_host_checks(_FakeControl(), probe)
        assert [(c.name, c.target, c.ok) for c in checks] == [
            ('e2e_test_service', '127.0.0.1:5002', True),
            ('audio_agent', '127.0.0.1:50052', True),
            ('device_service', '127.0.0.1:50053', False),
            ('e2e_test_service gRPC', '127.0.0.1:50051', True),
        ]
        assert ('127.0.0.1', 50051) in seen

    def test_collect_data_plane_checks_direct_vs_tunnel(self):
        direct = h.ConnectPlan(
            scheme='alpha', mode='direct', reason='ok', server_host='10.0.0.9',
            endpoints=[h.Endpoint('postgres', '10.0.0.9', 5432)],
            runtime_values={})
        tunnel = h.ConnectPlan(
            scheme='alpha', mode='tunnel', reason='fallback', server_host='',
            endpoints=[h.Endpoint('postgres', '127.0.0.1', 5433)],
            runtime_values={})
        d_checks = h.collect_data_plane_checks(direct, _all_open)
        t_checks = h.collect_data_plane_checks(tunnel, _all_open)
        assert d_checks[0].group == '数据面（直连 10.0.0.9）'
        assert d_checks[0].target == '10.0.0.9:5432'
        assert t_checks[0].group == '数据面（隧道 127.0.0.1）'
        assert t_checks[0].target == '127.0.0.1:5433'

    def test_probe_endpoints_marks_unreachable(self):
        endpoints = [h.Endpoint('a', '127.0.0.1', 1),
                     h.Endpoint('b', '127.0.0.1', 2)]
        result = h.probe_endpoints(endpoints, probe=lambda host, port: port == 1)
        assert result.available is False
        assert [e.label for e in result.unreachable] == ['b']


# ---------------------------------------------------------------- 编排

class TestStartOrchestration:
    def test_start_direct_success_does_not_start_tunnel(self, tmp_path):
        remote = _write_remote_env(tmp_path / 'remote.env', _direct_values())
        args = _parse('start', '--remote-env', str(remote))
        tunnel = _TunnelRecorder()
        wait = _WaitReady()
        fake = _FakeControl()
        output = []
        rc = h.cmd_start(
            args, probe=lambda h_, p: True, tunnel_action=tunnel,
            wait_ready=wait, control_module=fake, printer=output.append,
            docker_available=False)
        assert rc == 0
        assert tunnel.calls == []
        assert wait.calls == []
        assert fake.events == ['start:device', 'start:audio', 'start:e2e']
        assert fake.CONNECT_MODE == 'direct'
        assert fake.SERVER_HOST == '10.0.0.9'
        assert any('跳过 SSH 隧道' in line for line in output)
        assert any('PASS' in line for line in output)

    def test_start_direct_fail_falls_back_to_alpha_tunnel(self, tmp_path):
        remote = _write_remote_env(tmp_path / 'remote.env', _direct_values())
        args = _parse('start', '--remote-env', str(remote))

        def probe(host, port):
            return host == '127.0.0.1'

        tunnel = _TunnelRecorder()
        wait = _WaitReady(ready=True)
        fake = _FakeControl()
        output = []
        rc = h.cmd_start(
            args, probe=probe, tunnel_action=tunnel, wait_ready=wait,
            control_module=fake, printer=output.append, docker_available=False)
        assert rc == 0
        assert tunnel.calls == [('alpha', 'ssh_tunnels.ps1', 'start')]
        assert len(wait.calls) == 1
        assert wait.calls[0].scheme == 'alpha'
        assert fake.CONNECT_MODE == 'tunnel'
        assert fake.SERVER_HOST == ''
        assert fake.REMOTE_VALUES['AUDIO_SERVICE_GRPC_PORT'] == '53052'
        assert fake.REMOTE_VALUES['REDIS_URL'] == 'redis://127.0.0.1:6379/0'
        assert fake.events[:3] == ['start:device', 'start:audio', 'start:e2e']
        assert any('回退隧道' in line for line in output)

    def test_start_fallback_beta_uses_local_tunnel_script(self, tmp_path):
        values = {
            'IAT_CONNECT_MODE': 'direct',
            'IAT_SERVER_HOST': '10.0.0.9',
            'IAT_DEPLOY_SCHEME': 'beta',
            'DATABASE_URL': 'postgresql://u:p@127.0.0.1:5433/db',
            'TASK_SERVICE_GRPC_PORT': '53061',
        }
        remote = _write_remote_env(tmp_path / 'remote.env', values)
        args = _parse('start', '--remote-env', str(remote))
        tunnel = _TunnelRecorder()
        fake = _FakeControl()
        rc = h.cmd_start(
            args, probe=lambda host, port: host == '127.0.0.1',
            tunnel_action=tunnel,
            wait_ready=_WaitReady(ready=True, open_ports=[18888]),
            control_module=fake, printer=lambda _m: None, docker_available=True)
        assert rc == 0
        assert tunnel.calls == [('beta', 'ssh_tunnels_local.ps1', 'start')]
        # 方案乙隧道不占用方案甲端口
        assert fake.REMOTE_VALUES['TASK_SERVICE_GRPC_PORT'] == '53061'

    def test_start_tunnel_failure_aborts_before_host_services(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('start', '--remote-env', str(remote))
        tunnel = _TunnelRecorder(rc_map={'start': 1})
        fake = _FakeControl()
        wait = _WaitReady()
        output = []
        rc = h.cmd_start(
            args, probe=_all_closed, tunnel_action=tunnel, wait_ready=wait,
            control_module=fake, printer=output.append, docker_available=False)
        assert rc == 1
        assert fake.events == []
        assert wait.calls == []
        assert any('隧道启动失败' in line for line in output)

    def test_start_tunnel_not_ready_aborts_before_host_services(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('start', '--remote-env', str(remote))
        tunnel = _TunnelRecorder()
        fake = _FakeControl()
        wait = _WaitReady(ready=False, missing=[5433])
        output = []
        rc = h.cmd_start(
            args, probe=_all_closed, tunnel_action=tunnel, wait_ready=wait,
            control_module=fake, printer=output.append, docker_available=False)
        assert rc == 1
        assert fake.events == []
        assert any('隧道端口未就绪' in line and '5433' in line for line in output)

    def test_start_audio_failure_stops_before_e2e(self, tmp_path):
        remote = _write_remote_env(tmp_path / 'remote.env', _direct_values())
        args = _parse('start', '--remote-env', str(remote), '--audio-mode', 'shim')
        fake = _FakeControl(fail_on='audio')
        rc = h.cmd_start(
            args, probe=_all_open, tunnel_action=_TunnelRecorder(),
            wait_ready=_WaitReady(), control_module=fake,
            printer=lambda _m: None, docker_available=False)
        assert rc == 1
        assert fake.events == ['start:device', 'start:audio']
        assert fake.calls[1] == ('audio', 'shim')

    def test_start_health_failure_returns_nonzero(self, tmp_path):
        remote = _write_remote_env(tmp_path / 'remote.env', _direct_values())
        args = _parse('start', '--remote-env', str(remote))

        def probe(host, port):
            # 直连探测全部可达，但健康检查时 device 端口不可达
            return port != 50053

        # 直连探测阶段 device 端口不在数据面端点里；直接让 host 端口失败
        output = []
        rc = h.cmd_start(
            args, probe=probe, tunnel_action=_TunnelRecorder(),
            wait_ready=_WaitReady(), control_module=_FakeControl(),
            printer=output.append, docker_available=False)
        assert rc == 1
        assert any('[FAIL]' in line for line in output)

    def test_start_direct_cli_failure_returns_error(self, tmp_path):
        remote = _write_remote_env(tmp_path / 'remote.env', _direct_values())
        args = _parse('start', '--mode', 'direct', '--remote-env', str(remote))
        output = []
        rc = h.cmd_start(
            args, probe=_all_closed, tunnel_action=_TunnelRecorder(),
            wait_ready=_WaitReady(), control_module=_FakeControl(),
            printer=output.append, docker_available=False)
        assert rc == 1
        assert any('[fail]' in line and '不回退隧道' in line for line in output)


class TestControlRuntimeErrors:
    def test_start_catches_control_runtime_error(self, tmp_path):
        remote = _write_remote_env(tmp_path / 'remote.env', _direct_values())
        args = _parse('start', '--remote-env', str(remote))
        fake = _RaisingControl('audio', 'audio_service 数据面端点 127.0.0.1:50052 自环')
        output = []
        rc = h.cmd_start(
            args, probe=_all_open, tunnel_action=_TunnelRecorder(),
            wait_ready=_WaitReady(), control_module=fake,
            printer=output.append, docker_available=False)
        assert rc == 1
        text = '\n'.join(output)
        assert '[fail]' in text
        assert 'audio_agent 启动失败' in text
        assert '自环' in text
        assert 'Traceback' not in text
        assert fake.events == ['start:device', 'start:audio']

    def test_restart_host_catches_control_runtime_error(self, tmp_path):
        remote = _write_remote_env(tmp_path / 'remote.env', _direct_values())
        args = _parse('restart', 'host', '--remote-env', str(remote))
        fake = _RaisingControl('device', 'audio_service 数据面端点自环')
        output = []
        rc = h.cmd_restart(
            args, probe=_all_open, tunnel_action=_TunnelRecorder(),
            wait_ready=_WaitReady(), control_module=fake,
            printer=output.append, docker_available=False)
        assert rc == 1
        text = '\n'.join(output)
        assert '[fail]' in text
        assert 'device_service 启动失败' in text
        assert 'Traceback' not in text
        assert fake.events == [
            'stop:e2e', 'stop:audio', 'stop:device', 'start:device',
        ]


class TestStatusHealthStopRestart:
    def test_plan_prints_tunnel_plan_without_starting(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('plan', '--remote-env', str(remote))
        output = []
        rc = h.cmd_plan(args, probe=_all_closed, printer=output.append,
                        docker_available=False)
        assert rc == 0
        text = '\n'.join(output)
        assert 'scheme=alpha mode=tunnel' in text
        assert 'ssh_tunnels.ps1' in text
        assert '127.0.0.1:5433' in text

    def test_health_all_pass_and_fail(self, tmp_path):
        remote = _write_remote_env(tmp_path / 'remote.env', _direct_values())
        args = _parse('health', '--remote-env', str(remote))
        output = []
        rc = h.cmd_health(
            args, probe=_all_open, control_module=_FakeControl(),
            printer=output.append, docker_available=False)
        assert rc == 0
        assert 'PASS' in '\n'.join(output)

        output2 = []
        rc2 = h.cmd_health(
            args, probe=lambda host, port: port != 53053,
            control_module=_FakeControl(), printer=output2.append,
            docker_available=False)
        assert rc2 == 0  # 53053 不是任何端点

        output3 = []
        rc3 = h.cmd_health(
            args, probe=lambda host, port: port not in (50053, 6379),
            control_module=_FakeControl(), printer=output3.append,
            docker_available=False)
        assert rc3 == 1
        text3 = '\n'.join(output3)
        assert '[FAIL]' in text3
        assert 'device_service' in text3

    def test_status_direct_shows_host_and_data_plane(self, tmp_path):
        remote = _write_remote_env(tmp_path / 'remote.env', _direct_values())
        args = _parse('status', '--remote-env', str(remote))
        tunnel = _TunnelRecorder()
        output = []
        rc = h.cmd_status(
            args, probe=_all_open, tunnel_action=tunnel,
            control_module=_FakeControl(), printer=output.append,
            docker_available=False)
        assert rc == 0
        assert tunnel.calls == []
        text = '\n'.join(output)
        assert '直连 10.0.0.9' in text
        assert 'e2e_test_service' in text and 'UP' in text
        assert '[PASS]' in text

    def test_status_tunnel_runs_tunnel_status(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('status', '--remote-env', str(remote))
        tunnel = _TunnelRecorder()
        output = []
        rc = h.cmd_status(
            args, probe=_all_open, tunnel_action=tunnel,
            control_module=_FakeControl(), printer=output.append,
            docker_available=False)
        assert rc == 0
        assert tunnel.calls == [('alpha', 'ssh_tunnels.ps1', 'status')]

    def test_stop_host_only_by_default(self, tmp_path):
        remote = _write_remote_env(tmp_path / 'remote.env', _direct_values())
        args = _parse('stop', '--remote-env', str(remote))
        fake = _FakeControl()
        tunnel = _TunnelRecorder()
        rc = h.cmd_stop(args, tunnel_action=tunnel, control_module=fake,
                        printer=lambda _m: None, docker_available=False)
        assert rc == 0
        assert fake.events == ['stop:e2e', 'stop:audio', 'stop:device']
        assert tunnel.calls == []

    def test_stop_with_tunnel_uses_scheme_script_after_hosts(self, tmp_path):
        values = _direct_values(IAT_DEPLOY_SCHEME='beta')
        remote = _write_remote_env(tmp_path / 'remote.env', values)
        args = _parse('stop', '--tunnel', '--remote-env', str(remote))
        fake = _FakeControl()
        tunnel = _TunnelRecorder()
        rc = h.cmd_stop(args, tunnel_action=tunnel, control_module=fake,
                        printer=lambda _m: None, docker_available=True)
        assert rc == 0
        assert fake.events == ['stop:e2e', 'stop:audio', 'stop:device']
        assert tunnel.calls == [('beta', 'ssh_tunnels_local.ps1', 'stop')]

    def test_restart_host_stops_then_starts_and_health(self, tmp_path):
        remote = _write_remote_env(tmp_path / 'remote.env', _direct_values())
        args = _parse('restart', 'host', '--remote-env', str(remote))
        fake = _FakeControl()
        tunnel = _TunnelRecorder()
        rc = h.cmd_restart(
            args, probe=_all_open, tunnel_action=tunnel, wait_ready=_WaitReady(),
            control_module=fake, printer=lambda _m: None, docker_available=False)
        assert rc == 0
        assert fake.events == [
            'stop:e2e', 'stop:audio', 'stop:device',
            'start:device', 'start:audio', 'start:e2e',
        ]
        assert tunnel.calls == []

    def test_restart_tunnel_in_direct_mode_skips(self, tmp_path):
        remote = _write_remote_env(tmp_path / 'remote.env', _direct_values())
        args = _parse('restart', 'tunnel', '--remote-env', str(remote))
        tunnel = _TunnelRecorder()
        output = []
        rc = h.cmd_restart(
            args, probe=_all_open, tunnel_action=tunnel, wait_ready=_WaitReady(),
            control_module=_FakeControl(), printer=output.append,
            docker_available=False)
        assert rc == 0
        assert tunnel.calls == []
        assert any('无需重启 SSH 隧道' in line for line in output)

    def test_restart_tunnel_in_tunnel_mode_stop_start(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('restart', 'tunnel', '--remote-env', str(remote))
        tunnel = _TunnelRecorder()
        wait = _WaitReady()
        rc = h.cmd_restart(
            args, probe=_all_open, tunnel_action=tunnel, wait_ready=wait,
            control_module=_FakeControl(), printer=lambda _m: None,
            docker_available=False)
        assert rc == 0
        assert tunnel.calls == [
            ('alpha', 'ssh_tunnels.ps1', 'stop'),
            ('alpha', 'ssh_tunnels.ps1', 'start'),
        ]
        assert len(wait.calls) == 1

    def test_restart_all_tunnel_restarts_tunnel_first(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('restart', 'all', '--remote-env', str(remote))
        fake = _FakeControl()
        tunnel = _TunnelRecorder()
        rc = h.cmd_restart(
            args, probe=_all_open, tunnel_action=tunnel, wait_ready=_WaitReady(),
            control_module=fake, printer=lambda _m: None, docker_available=False)
        assert rc == 0
        assert tunnel.calls == [
            ('alpha', 'ssh_tunnels.ps1', 'stop'),
            ('alpha', 'ssh_tunnels.ps1', 'start'),
        ]
        assert fake.events == [
            'stop:e2e', 'stop:audio', 'stop:device',
            'start:device', 'start:audio', 'start:e2e',
        ]


class TestTunnelWait:
    def test_wait_until_all_ports_open(self):
        state = {'calls': 0}

        def probe(host, port):
            state['calls'] += 1
            return state['calls'] >= 2

        profile = h.load_tunnel_profile('beta')
        result = h.wait_tunnel_ready(
            profile, probe=probe, timeout=5, interval=0,
            clock=lambda: 0, sleep=lambda _s: None)
        assert result.ready is True
        assert result.open_ports == [18888]
        assert result.missing_ports == []

    def test_wait_timeout_reports_missing(self):
        profile = h.load_tunnel_profile('beta')
        ticks = iter([0, 0, 10])
        result = h.wait_tunnel_ready(
            profile, probe=lambda host, port: False, timeout=5, interval=0,
            clock=lambda: next(ticks), sleep=lambda _s: None)
        assert result.ready is False
        assert result.missing_ports == [18888]


# ---------------------------------------------------------------- CLI 贯通

class TestCliWiring:
    def test_help_exits_zero(self):
        result = subprocess.run(
            [sys.executable, 'host_onestart.py', '--help'],
            cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stderr
        for word in ('start', 'stop', 'restart', 'status', 'health', 'plan'):
            assert word in result.stdout

    def test_plan_cli_runs_without_network(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            {'IAT_CONNECT_MODE': 'tunnel', 'IAT_DEPLOY_SCHEME': 'alpha'})
        result = subprocess.run(
            [sys.executable, 'host_onestart.py', 'plan',
             '--remote-env', str(remote)],
            cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stderr
        assert 'scheme=alpha mode=tunnel' in result.stdout
        assert 'ssh_tunnels.ps1' in result.stdout
