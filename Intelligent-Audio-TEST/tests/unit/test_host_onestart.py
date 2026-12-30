# -*- coding: utf-8 -*-
"""host_onestart.py（宿主执行器三件套一键启动 + 隧道分组）纯逻辑与编排单测。

覆盖：
- remote.env / 进程环境解析与方案（alpha/beta）判定；
- 方案甲/乙隧道脚本只读解析、反向转发解析、端口隔离校验（不混用、不互相占端口）；
- 隧道分组：甲 4 组（infra/grpc/media/reverse）、乙 3 组（reverse/eval/download），
  每组独立 ssh 进程参数/标识/日志/探测判据，方案甲/乙脚本资产不被修改；
- 直连探测（直连优先：直连全通不起任何隧道分组、缺主机/非法配置/自环负向、
  --mode direct 不回退）；
- 回退隧道（直连失败才起分组隧道，direct 端口 → 127.0.0.1 隧道口换算）；
- 健康检查输出（宿主三件套 + 数据面端点 + 各隧道分组独立判据）；
- 启动/重启/停止编排（直连成功不起隧道、分组独立失败互不短路、媒体/下载失败不拖累
  其他组与数据面判定、停启顺序）；
- 分组进程管理（start 幂等、stop 按标识精确停止、status 独立、watchdog 只探本组端口）；
- INT-453 共享库守卫（start/restart 前校验 plan.runtime_values DATABASE_URL，
  --allow-shared-db / IAT_ALLOW_SHARED_DB / --test-db / IAT_TEST_DB 放行口径）；
- CLI 贯通（--help、plan/tunnel 子命令）。
"""
import hashlib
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

ALPHA_SCRIPT_SHA256 = (
    '8ecff2b0deab57fc25fdfb922f13b6b55a9e0b3bc734f4645547c39ab973459a')
BETA_SCRIPT_SHA256 = (
    'd1e21525b8aa8b0efe9df25dea45d17fe0f1349fd45037012e726a695eb533b3')
ALPHA_ROLES = h.TUNNEL_GROUP_ROLES['alpha']
BETA_ROLES = h.TUNNEL_GROUP_ROLES['beta']


# ---------------------------------------------------------------- 测试夹具

def _direct_values(**overrides):
    values = {
        'IAT_CONNECT_MODE': 'direct',
        'IAT_SERVER_HOST': '10.0.0.9',
        'IAT_DEPLOY_SCHEME': 'alpha',
        'DATABASE_URL': 'postgresql://u:p@127.0.0.1:5432/intelligent_audio_test_test',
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


def _beta_tunnel_values(**overrides):
    values = {
        'IAT_CONNECT_MODE': 'tunnel',
        'IAT_DEPLOY_SCHEME': 'beta',
        'DATABASE_URL': 'postgresql://u:p@127.0.0.1:5433/db',
        'REDIS_URL': 'redis://127.0.0.1:6379/0',
        'STORAGE_SERVER_FETCH_URL': 'http://127.0.0.1:5700',
        'TASK_SERVICE_GRPC_PORT': '53061',
        'AUDIO_SERVICE_HOST': '127.0.0.1',
        'AUDIO_SERVICE_GRPC_PORT': '53052',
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


def _fake_process_lister(scheme='alpha', roles=None, extra=()):
    roles = tuple(h.TUNNEL_GROUP_ROLES[scheme] if roles is None else roles)
    items = [
        h.TunnelProcess(
            1000 + index,
            f'ssh -N -o SendEnv={h.tunnel_marker(scheme, role)} '
            'ubuntu@106.54.49.79')
        for index, role in enumerate(roles)
    ]
    items.extend(extra)
    return lambda: list(items)


def _cmd_L(cmd):
    args = list(cmd)
    specs = []
    for index, token in enumerate(args):
        if token == '-L' and index + 1 < len(args):
            specs.append(args[index + 1])
    return specs


def _cmd_R(cmd):
    args = list(cmd)
    specs = []
    for index, token in enumerate(args):
        if token == '-R' and index + 1 < len(args):
            specs.append(args[index + 1])
    return specs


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
    def __init__(self, ready=True, missing=None, open_ports=None,
                 role_ready=None, missing_process=False):
        self.ready = ready
        self.missing = missing or []
        self.open_ports = open_ports or [5433, 6379, 53061, 53052, 53000]
        self.role_ready = role_ready or {}
        self.missing_process = missing_process
        self.calls = []

    def __call__(self, profile, role='all'):
        self.calls.append((profile, role))
        ready = self.role_ready.get(role, self.ready)
        if ready:
            ports = list(self.open_ports)
            if role != 'all' and profile.group_spec(role).probe_ports:
                ports = list(profile.group_spec(role).probe_ports)
            return h.TunnelWaitResult(True, ports, [])
        spec = profile.group_spec(role) if role != 'all' else None
        if spec is not None and not spec.probe_ports:
            return h.TunnelWaitResult(False, [], [], missing_process=True)
        return h.TunnelWaitResult(False, [], self.missing,
                                  missing_process=self.missing_process)


class _TunnelRecorder:
    def __init__(self, rc_map=None, role_rc=None):
        self.calls = []
        self.rc_map = rc_map or {}
        self.role_rc = role_rc or {}

    def __call__(self, profile, action, role='all'):
        self.calls.append((profile.scheme, profile.script.name, action, role))
        if role in self.role_rc:
            value = self.role_rc[role]
            if isinstance(value, dict):
                return value.get(action, 0)
            return value
        return self.rc_map.get((action, role), self.rc_map.get(action, 0))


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


# ---------------------------------------------------------------- 隧道脚本与分组

class TestTunnelProfiles:
    def test_real_alpha_profile_ports_and_groups(self):
        profile = h.load_tunnel_profile('alpha')
        assert profile.script.name == 'ssh_tunnels.ps1'
        assert profile.local_ports == h.ALPHA_TUNNEL_LOCAL_PORTS
        assert set(profile.probe_ports) == {5433, 6379, 53061, 53052, 53000}
        assert profile.reverse_port_map[5432] == 5433
        assert profile.reverse_port_map[50052] == 53052
        assert profile.reverse_port_map[15000] == 53000
        assert profile.ssh_user == 'ubuntu'
        assert profile.ssh_host == '106.54.49.79'
        assert profile.role_names() == ('infra', 'grpc', 'media', 'reverse')

        assert profile.local_ports_for_role('infra') == {5433, 6379}
        assert profile.probe_ports_for_role('infra') == (5433,)
        infra_targets = {f.local_port: f.target_port
                         for f in profile.forwards_for_role('infra')}
        assert infra_targets == {5433: 5432, 6379: 6379}

        assert profile.local_ports_for_role('grpc') == {
            53061, 53067, 53068, 53069, 53091}
        assert profile.probe_ports_for_role('grpc') == (53061,)

        assert profile.local_ports_for_role('media') == {53000, 53052}
        assert profile.probe_ports_for_role('media') == (53000, 53052)
        media_targets = {f.local_port: f.target_port
                         for f in profile.forwards_for_role('media')}
        assert media_targets == {53000: 15000, 53052: 50052}

        assert profile.forwards_for_role('reverse') == ()
        assert profile.probe_ports_for_role('reverse') == ()
        reverses = profile.reverses_for_role('reverse')
        assert [(r.bind_host, r.bind_port, r.target_host, r.target_port)
                for r in reverses] == [
            ('10.0.0.9', 50051, '127.0.0.1', 50051),
            ('10.0.0.9', 50052, '127.0.0.1', 50052),
            ('10.0.0.9', 50053, '127.0.0.1', 50053),
            ('10.0.0.9', 51071, '127.0.0.1', 51071),
        ]
        assert profile.isolated_ports == {53000, 53052}

    def test_real_beta_profile_ports_and_groups(self):
        profile = h.load_tunnel_profile('beta')
        assert profile.script.name == 'ssh_tunnels_local.ps1'
        assert profile.local_ports == {18888, 18889}
        assert profile.probe_ports == (18888,)
        assert profile.ssh_user == 'ubuntu'
        assert profile.ssh_host == '106.54.49.79'
        assert profile.role_names() == ('reverse', 'eval', 'download')

        assert profile.forwards_for_role('reverse') == ()
        assert profile.probe_ports_for_role('reverse') == ()
        reverses = profile.reverses_for_role('reverse')
        assert [(r.bind_host, r.bind_port, r.target_host, r.target_port)
                for r in reverses] == [
            ('172.18.0.1', 5700, '127.0.0.1', 5700),
            ('172.18.0.1', 6379, '127.0.0.1', 6379),
            ('127.0.0.1', 15000, '127.0.0.1', 5700),
        ]

        assert profile.local_ports_for_role('eval') == {18888}
        assert profile.probe_ports_for_role('eval') == (18888,)
        eval_forwards = profile.forwards_for_role('eval')
        assert [(f.local_port, f.target_port) for f in eval_forwards] == [
            (18888, 8888)]

        assert profile.local_ports_for_role('download') == {18889}
        assert profile.probe_ports_for_role('download') == (18889,)
        download_forwards = profile.forwards_for_role('download')
        assert [(f.local_port, f.target_host, f.target_port)
                for f in download_forwards] == [
            (18889, '127.0.0.1', 18889)]
        assert profile.isolated_ports == {18889}

    def test_alpha_beta_local_ports_disjoint(self):
        assert h.ALPHA_TUNNEL_LOCAL_PORTS.isdisjoint(h.BETA_TUNNEL_LOCAL_PORTS)

    def test_groups_partition_scheme_ports_and_download_ports_never_mixed(self):
        alpha = h.load_tunnel_profile('alpha')
        beta = h.load_tunnel_profile('beta')
        alpha_group_ports = set().union(
            *(spec.local_ports for spec in h.ALPHA_TUNNEL_GROUPS))
        beta_group_ports = set().union(
            *(spec.local_ports for spec in h.BETA_TUNNEL_GROUPS))
        assert alpha_group_ports == set(h.ALPHA_TUNNEL_LOCAL_PORTS)
        assert beta_group_ports == set(h.BETA_TUNNEL_LOCAL_PORTS)
        # 甲媒体/下载组（53000/53052）与乙下载组（18889）互不混用
        assert alpha.local_ports_for_role('media').isdisjoint(
            beta.local_ports_for_role('download'))
        assert alpha.local_ports_for_role('media').isdisjoint(
            beta.local_ports_for_role('eval'))
        assert beta.local_ports_for_role('download') == {18889}

    def test_parse_four_part_forward_bind(self):
        text = "$Forwards = @('-L', '127.0.0.1:18888:127.0.0.1:8888')"
        forwards = h.parse_tunnel_forwards(text)
        assert forwards == [h.Forward('127.0.0.1', 18888, '127.0.0.1', 8888)]

    def test_parse_ignores_commented_forward(self):
        text = "# '-L', '18888:127.0.0.1:8888'\n$Forwards = @('-L', '18889:127.0.0.1:18889')"
        assert [f.local_port for f in h.parse_tunnel_forwards(text)] == [18889]

    def test_parse_invalid_forward_raises(self):
        with pytest.raises(h.OnestartError):
            h.parse_tunnel_forwards("'-L', 'bad-spec'")

    def test_parse_reverses_expands_script_variables(self):
        text = (
            "$SshHost = '106.54.49.79'\n"
            "$SshUser = 'ubuntu'\n"
            "$ReverseBind = '172.18.0.1'\n"
            "$Reverses = @(\n"
            "  '-R', \"${ReverseBind}:5700:127.0.0.1:5700\",\n"
            "  '-R', '127.0.0.1:15000:127.0.0.1:5700'\n"
            ")\n")
        reverses = h.parse_tunnel_reverses(text)
        assert [(r.bind_host, r.bind_port, r.target_host, r.target_port)
                for r in reverses] == [
            ('172.18.0.1', 5700, '127.0.0.1', 5700),
            ('127.0.0.1', 15000, '127.0.0.1', 5700),
        ]

    def test_parse_reverses_undefined_variable_raises(self):
        text = "$Reverses = @('-R', \"${MissingBind}:5700:127.0.0.1:5700\")"
        with pytest.raises(h.OnestartError) as exc:
            h.parse_tunnel_reverses(text)
        assert 'MissingBind' in str(exc.value)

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

    def test_validate_rejects_ungrouped_forward_port(self):
        forwards = list(h.load_tunnel_profile('alpha').forwards)
        forwards.append(h.Forward('127.0.0.1', 59999, '127.0.0.1', 59999))
        with pytest.raises(h.OnestartError) as exc:
            h.validate_tunnel_profile('alpha', forwards)
        assert '59999' in str(exc.value)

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

    def test_tunnel_scripts_retained_unmodified(self):
        """方案甲/乙隧道脚本仅作解析模板，本轮不修改（甲为红线资产）。"""
        alpha_text = (h.REPO / 'ssh_tunnels.ps1').read_text(
            encoding='utf-8').replace('\r\n', '\n')
        beta_text = (h.REPO / 'ssh_tunnels_local.ps1').read_text(
            encoding='utf-8').replace('\r\n', '\n')
        assert hashlib.sha256(alpha_text.encode()).hexdigest() == ALPHA_SCRIPT_SHA256
        assert hashlib.sha256(beta_text.encode()).hexdigest() == BETA_SCRIPT_SHA256


# ---------------------------------------------------------------- 分组 ssh 启动参数

class TestTunnelLaunchSpecs:
    @pytest.mark.parametrize('scheme,role,expect_ports,expect_reverses', [
        ('alpha', 'infra', {'5433:127.0.0.1:5432', '6379:127.0.0.1:6379'}, set()),
        ('alpha', 'grpc', {
            '53061:127.0.0.1:53061', '53067:127.0.0.1:53067',
            '53068:127.0.0.1:53068', '53069:127.0.0.1:53069',
            '53091:127.0.0.1:53091'}, set()),
        ('alpha', 'media', {
            '53000:127.0.0.1:15000', '53052:127.0.0.1:50052'}, set()),
        ('alpha', 'reverse', set(), {
            '10.0.0.9:50051:127.0.0.1:50051',
            '10.0.0.9:50052:127.0.0.1:50052',
            '10.0.0.9:50053:127.0.0.1:50053',
            '10.0.0.9:51071:127.0.0.1:51071'}),
        ('beta', 'reverse', set(), {
            '172.18.0.1:5700:127.0.0.1:5700',
            '172.18.0.1:6379:127.0.0.1:6379',
            '127.0.0.1:15000:127.0.0.1:5700'}),
        ('beta', 'eval', {'18888:127.0.0.1:8888'}, set()),
        ('beta', 'download', {'18889:127.0.0.1:18889'}, set()),
    ])
    def test_group_ssh_command_contains_only_own_forwards(
            self, scheme, role, expect_ports, expect_reverses):
        profile = h.load_tunnel_profile(scheme)
        cmd = h.build_ssh_command(profile, role)
        assert set(_cmd_L(cmd)) == expect_ports
        assert set(_cmd_R(cmd)) == expect_reverses
        assert cmd[0] == 'ssh'
        assert f'SendEnv={h.tunnel_marker(scheme, role)}' in cmd
        assert 'ExitOnForwardFailure=yes' in cmd
        assert 'ubuntu@106.54.49.79' in cmd

    def test_alpha_groups_never_carry_beta_ports(self):
        profile = h.load_tunnel_profile('alpha')
        for role in ALPHA_ROLES:
            cmd = h.build_ssh_command(profile, role)
            joined = ' '.join(cmd)
            for forbidden in ('18888', '18889'):
                assert forbidden not in joined
        media_cmd = ' '.join(h.build_ssh_command(profile, 'media'))
        assert '5433' not in media_cmd and '6379' not in media_cmd
        assert '53061' not in media_cmd
        reverse_cmd = ' '.join(h.build_ssh_command(profile, 'reverse'))
        assert '-L' not in reverse_cmd
        assert '-R' in reverse_cmd

    def test_beta_groups_never_carry_alpha_ports(self):
        profile = h.load_tunnel_profile('beta')
        alpha_ports = {str(port) for port in h.ALPHA_TUNNEL_LOCAL_PORTS}
        for role in BETA_ROLES:
            cmd = h.build_ssh_command(profile, role)
            # 只校验本地 -L 转发口不混入方案甲端口（乙反向绑定 172.18.0.1:6379
            # 是服务器端监听口，按原脚本保留）
            for port in _cmd_L(cmd):
                local_port = port.split(':')[0]
                assert local_port not in alpha_ports
        download_cmd = ' '.join(h.build_ssh_command(profile, 'download'))
        assert '18889:127.0.0.1:18889' in download_cmd
        assert '18888' not in download_cmd
        assert '-R' not in download_cmd
        eval_cmd = ' '.join(h.build_ssh_command(profile, 'eval'))
        assert '18888:127.0.0.1:8888' in eval_cmd
        assert '18889' not in eval_cmd
        assert '-R' not in eval_cmd

    def test_markers_and_logs_are_independent_per_group(self):
        markers = []
        log_names = []
        for scheme, roles in (('alpha', ALPHA_ROLES), ('beta', BETA_ROLES)):
            profile = h.load_tunnel_profile(scheme)
            for role in roles:
                launch = h.build_tunnel_launch_spec(profile, role)
                assert launch.marker == h.tunnel_marker(scheme, role)
                assert launch.scheme == scheme and launch.role == role
                assert launch.log_path != launch.err_log_path
                assert launch.log_path.name.endswith(f'_{role}.log')
                assert launch.err_log_path.name.endswith(f'_{role}.err.log')
                markers.append(launch.marker)
                log_names.append(launch.log_path.name)
                if scheme == 'alpha':
                    assert launch.log_path.name.startswith('ssh_tunnels_')
                else:
                    assert launch.log_path.name.startswith('ssh_tunnels_local_')
        assert len(markers) == len(set(markers))
        assert len(log_names) == len(set(log_names))

    def test_remote_cleanup_script_and_command_cover_only_reverse_binds(self):
        alpha = h.load_tunnel_profile('alpha')
        script = h.build_remote_cleanup_script(alpha.reverses)
        for bind in ('10.0.0.9:50051', '10.0.0.9:50052',
                     '10.0.0.9:50053', '10.0.0.9:51071'):
            assert bind in script
        assert '127.0.0.1:5433' not in script
        cmd = h.build_remote_cleanup_command(alpha, script)
        assert cmd[0] == 'ssh' and 'BatchMode=yes' in cmd
        assert 'ubuntu@106.54.49.79' in cmd
        assert '-o' in cmd

        beta = h.load_tunnel_profile('beta')
        beta_script = h.build_remote_cleanup_script(beta.reverses)
        assert '172.18.0.1:5700' in beta_script
        assert '172.18.0.1:6379' in beta_script
        assert '127.0.0.1:15000' in beta_script
        assert '18889' not in beta_script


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
        assert plan.tunnel_profile.role_names() == ALPHA_ROLES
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
        assert plan.tunnel_profile.role_names() == BETA_ROLES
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

    def test_collect_data_plane_checks_excludes_isolated_media_ports(self):
        alpha_profile = h.load_tunnel_profile('alpha')
        alpha_plan = h.ConnectPlan(
            scheme='alpha', mode='tunnel', reason='x', server_host='',
            endpoints=[
                h.Endpoint('postgres', '127.0.0.1', 5433),
                h.Endpoint('gateway', '127.0.0.1', 53000),
                h.Endpoint('audio_service(数据面) gRPC', '127.0.0.1', 53052),
                h.Endpoint('task_service gRPC', '127.0.0.1', 53061),
            ],
            runtime_values={}, tunnel_profile=alpha_profile)
        names = [c.name for c in h.collect_data_plane_checks(alpha_plan, _all_open)]
        assert names == ['postgres', 'task_service gRPC']

        beta_profile = h.load_tunnel_profile('beta')
        beta_plan = h.ConnectPlan(
            scheme='beta', mode='tunnel', reason='x', server_host='',
            endpoints=[
                h.Endpoint('postgres', '127.0.0.1', 5433),
                h.Endpoint('oss-download', '127.0.0.1', 18889),
            ],
            runtime_values={}, tunnel_profile=beta_profile)
        names = [c.name for c in h.collect_data_plane_checks(beta_plan, _all_open)]
        assert names == ['postgres']

    def test_collect_tunnel_checks_groups_are_independent(self):
        alpha_profile = h.load_tunnel_profile('alpha')
        plan = h.ConnectPlan(
            scheme='alpha', mode='tunnel', reason='x', server_host='',
            endpoints=[], runtime_values={}, tunnel_profile=alpha_profile)
        # 只有 media 组 53000 失败：其他组判据仍分别 PASS
        checks = h.collect_tunnel_checks(
            plan, lambda host, port: port != 53000, 'all',
            process_lister=_fake_process_lister('alpha'))
        by_group = {}
        for check in checks:
            by_group.setdefault(check.group, []).append(check)
        media_group = '媒体/大流量隧道（独立进程）'
        assert [c.ok for c in by_group[media_group]] == [False, True]
        assert {c.name for c in by_group[media_group]} == {
            '本组端口 53000', '本组端口 53052'}
        for group in ('基础设施隧道（独立进程）', '业务gRPC隧道（独立进程）',
                      '硬件面反向隧道（独立进程）'):
            assert by_group[group] and all(c.ok for c in by_group[group])

        # 反向组只看独立进程，不看本机探测端口
        missing_reverse = h.collect_tunnel_checks(
            plan, _all_open, 'reverse',
            process_lister=_fake_process_lister('alpha', roles=('infra',)))
        assert len(missing_reverse) == 1
        assert missing_reverse[0].ok is False
        assert '未发现独立 ssh 进程' in missing_reverse[0].detail

    def test_collect_download_checks_alpha_media_and_beta_download(self):
        alpha_profile = h.load_tunnel_profile('alpha')
        alpha_plan = h.ConnectPlan(
            scheme='alpha', mode='tunnel', reason='x', server_host='',
            endpoints=[], runtime_values={}, tunnel_profile=alpha_profile)
        alpha_checks = h.collect_download_tunnel_checks(
            alpha_plan, lambda host, port: port == 53000)
        assert [(c.name, c.ok) for c in alpha_checks] == [
            ('本组端口 53000', True), ('本组端口 53052', False)]

        beta_profile = h.load_tunnel_profile('beta')
        beta_plan = h.ConnectPlan(
            scheme='beta', mode='tunnel', reason='x', server_host='',
            endpoints=[], runtime_values={}, tunnel_profile=beta_profile)
        beta_checks = h.collect_download_tunnel_checks(
            beta_plan, lambda host, port: False)
        assert [(c.group, c.name, c.ok) for c in beta_checks] == [
            ('音频/COS下载隧道（独立进程）', '本组端口 18889', False)]

    def test_probe_endpoints_marks_unreachable(self):
        endpoints = [h.Endpoint('a', '127.0.0.1', 1),
                     h.Endpoint('b', '127.0.0.1', 2)]
        result = h.probe_endpoints(endpoints, probe=lambda host, port: port == 1)
        assert result.available is False
        assert [e.label for e in result.unreachable] == ['b']


# ---------------------------------------------------------------- INT-453 共享库守卫

class TestSharedDbGuard:
    _SHARED_URL = 'postgresql://u:p@127.0.0.1:5432/intelligent_audio_test'
    _ISOLATED_URL = 'postgresql://u:p@127.0.0.1:5432/intelligent_audio_test_test'

    @pytest.fixture(autouse=True)
    def _clean_guard_env(self, monkeypatch):
        for key in ('POSTGRES_DB', 'DATABASE_URL',
                    'IAT_TEST_DB', 'IAT_ALLOW_SHARED_DB'):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setattr(h.control, '_dotenv', lambda: {})

    def _remote(self, tmp_path, **overrides):
        values = _direct_values(DATABASE_URL=self._SHARED_URL, **overrides)
        return _write_remote_env(tmp_path / 'remote.env', values)

    def test_start_with_shared_db_rejected_before_tunnel_or_host(self, tmp_path):
        remote = self._remote(tmp_path)
        args = _parse('start', '--remote-env', str(remote))
        fake = _FakeControl()
        tunnel = _TunnelRecorder()
        output = []
        rc = h.cmd_start(
            args, probe=_all_open, tunnel_action=tunnel,
            control_module=fake, printer=output.append, docker_available=False)
        assert rc == 1
        assert fake.events == [] and tunnel.calls == []
        text = '\n'.join(output)
        assert '[abort] INT-453 启动守卫' in text
        assert '--test-db' in text and 'intelligent_audio_test_test' in text

    def test_start_with_allow_shared_flag_allowed(self, tmp_path):
        remote = self._remote(tmp_path)
        args = _parse('start', '--allow-shared-db', '--remote-env', str(remote))
        fake = _FakeControl()
        output = []
        rc = h.cmd_start(
            args, probe=_all_open, control_module=fake,
            printer=output.append, docker_available=False)
        assert rc == 0
        assert fake.events == ['start:device', 'start:audio', 'start:e2e']
        assert any('[GUARD]' in line for line in output)

    def test_start_with_allow_shared_env_allowed(self, tmp_path, monkeypatch):
        monkeypatch.setenv('IAT_ALLOW_SHARED_DB', '1')
        remote = self._remote(tmp_path)
        args = _parse('start', '--remote-env', str(remote))
        fake = _FakeControl()
        output = []
        rc = h.cmd_start(
            args, probe=_all_open, control_module=fake,
            printer=output.append, docker_available=False)
        assert rc == 0
        assert any('[GUARD]' in line for line in output)

    def test_start_with_test_db_flag_switches_plan_database_url(self, tmp_path):
        remote = self._remote(tmp_path)
        args = _parse('start', '--test-db', '--remote-env', str(remote))
        fake = _FakeControl()
        output = []
        rc = h.cmd_start(
            args, probe=_all_open, control_module=fake,
            printer=output.append, docker_available=False)
        assert rc == 0
        assert fake.REMOTE_VALUES['DATABASE_URL'] == self._ISOLATED_URL
        assert any('[TEST-DB]' in line for line in output)

    def test_start_with_test_db_env_switches_plan_database_url(self, tmp_path, monkeypatch):
        monkeypatch.setenv('IAT_TEST_DB', '1')
        remote = self._remote(tmp_path)
        args = _parse('start', '--remote-env', str(remote))
        fake = _FakeControl()
        rc = h.cmd_start(
            args, probe=_all_open, control_module=fake,
            printer=lambda _m: None, docker_available=False)
        assert rc == 0
        assert fake.REMOTE_VALUES['DATABASE_URL'] == self._ISOLATED_URL

    def test_start_test_db_falls_back_to_repo_dotenv_url(self, tmp_path, monkeypatch):
        monkeypatch.setattr(h, '_repo_dotenv',
                            lambda: {'DATABASE_URL': self._SHARED_URL})
        values = _direct_values()
        values.pop('DATABASE_URL')
        remote = _write_remote_env(tmp_path / 'remote.env', values)
        args = _parse('start', '--test-db', '--remote-env', str(remote))
        fake = _FakeControl()
        rc = h.cmd_start(
            args, probe=_all_open, control_module=fake,
            printer=lambda _m: None, docker_available=False)
        assert rc == 0
        assert fake.REMOTE_VALUES['DATABASE_URL'] == self._ISOLATED_URL

    def test_restart_host_with_shared_db_rejected_before_stop(self, tmp_path):
        remote = self._remote(tmp_path)
        args = _parse('restart', 'host', '--remote-env', str(remote))
        fake = _FakeControl()
        tunnel = _TunnelRecorder()
        output = []
        rc = h.cmd_restart(
            args, probe=_all_open, tunnel_action=tunnel,
            control_module=fake, printer=output.append, docker_available=False)
        assert rc == 1
        assert fake.events == [] and tunnel.calls == []
        assert any('INT-453 启动守卫' in line for line in output)

    def test_restart_host_with_test_db_allowed(self, tmp_path):
        remote = self._remote(tmp_path)
        args = _parse('restart', 'host', '--test-db', '--remote-env', str(remote))
        fake = _FakeControl()
        rc = h.cmd_restart(
            args, probe=_all_open, control_module=fake,
            printer=lambda _m: None, docker_available=False)
        assert rc == 0
        assert fake.REMOTE_VALUES['DATABASE_URL'] == self._ISOLATED_URL
        assert fake.events == [
            'stop:e2e', 'stop:audio', 'stop:device',
            'start:device', 'start:audio', 'start:e2e',
        ]

    def test_remote_env_allow_shared_value_allows(self, tmp_path):
        remote = self._remote(tmp_path, IAT_ALLOW_SHARED_DB='1')
        args = _parse('start', '--remote-env', str(remote))
        fake = _FakeControl()
        output = []
        rc = h.cmd_start(
            args, probe=_all_open, control_module=fake,
            printer=output.append, docker_available=False)
        assert rc == 0
        assert fake.events == ['start:device', 'start:audio', 'start:e2e']
        assert any('[GUARD]' in line for line in output)

    def test_process_env_false_overrides_remote_env_allow(self, tmp_path, monkeypatch):
        monkeypatch.setenv('IAT_ALLOW_SHARED_DB', '0')
        remote = self._remote(tmp_path, IAT_ALLOW_SHARED_DB='1')
        args = _parse('start', '--remote-env', str(remote))
        fake = _FakeControl()
        output = []
        rc = h.cmd_start(
            args, probe=_all_open, control_module=fake,
            printer=output.append, docker_available=False)
        assert rc == 1
        assert fake.events == []
        assert any('INT-453 启动守卫' in line for line in output)

    def test_test_db_falls_back_to_control_host_env_url(self, tmp_path, monkeypatch):
        """runtime_values 无 DATABASE_URL 时，用 apply_plan 后 control.host_env() 的 URL
        （与宿主实际数据面同源）仅换库名，不采用根 .env 里可能错位的 host/port。"""
        monkeypatch.setattr(
            h, '_repo_dotenv',
            lambda: {'DATABASE_URL': 'postgresql://u:p@localhost:9999/intelligent_audio_test'})

        class _HostEnvControl(_FakeControl):
            def __init__(self):
                super().__init__()
                self.host_env_calls = []

            def host_env(self):
                self.host_env_calls.append(
                    (self.CONNECT_MODE, self.SERVER_HOST,
                     dict(getattr(self, 'REMOTE_VALUES', {}))))
                host = (self.SERVER_HOST
                        if self.CONNECT_MODE == 'direct' and self.SERVER_HOST
                        else '127.0.0.1')
                return {'DATABASE_URL':
                        f'postgresql://u:p@{host}:5433/intelligent_audio_test'}

        values = _direct_values()
        values.pop('DATABASE_URL')
        remote = _write_remote_env(tmp_path / 'remote.env', values)
        args = _parse('start', '--test-db', '--remote-env', str(remote))
        fake = _HostEnvControl()
        rc = h.cmd_start(
            args, probe=_all_open, control_module=fake,
            printer=lambda _m: None, docker_available=False)
        assert rc == 0
        assert fake.host_env_calls
        applied_mode, applied_host, _runtime = fake.host_env_calls[0]
        assert applied_mode == 'direct' and applied_host == '10.0.0.9'
        assert fake.REMOTE_VALUES['DATABASE_URL'] == (
            'postgresql://u:p@10.0.0.9:5433/intelligent_audio_test_test')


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

    def test_start_auto_direct_ok_never_starts_group_processes(self, tmp_path):
        values = _direct_values()
        values.pop('IAT_CONNECT_MODE')
        remote = _write_remote_env(tmp_path / 'remote.env', values)
        args = _parse('start', '--remote-env', str(remote))

        def process_lister():
            raise AssertionError('直连可用时不应查询/启动任何隧道分组进程')

        fake = _FakeControl()
        rc = h.cmd_start(
            args, probe=_all_open, control_module=fake,
            printer=lambda _m: None, docker_available=False,
            process_lister=process_lister)
        assert rc == 0
        assert fake.events == ['start:device', 'start:audio', 'start:e2e']
        assert fake.CONNECT_MODE == 'direct'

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
            control_module=fake, printer=output.append, docker_available=False,
            process_lister=_fake_process_lister('alpha'))
        assert rc == 0
        assert tunnel.calls == [
            ('alpha', 'ssh_tunnels.ps1', 'start', role)
            for role in ALPHA_ROLES
        ]
        assert [role for _profile, role in wait.calls] == list(ALPHA_ROLES)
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
            control_module=fake, printer=lambda _m: None, docker_available=True,
            process_lister=_fake_process_lister('beta'))
        assert rc == 0
        assert tunnel.calls == [
            ('beta', 'ssh_tunnels_local.ps1', 'start', role)
            for role in BETA_ROLES
        ]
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
        # 每个分组都独立尝试启动，互不短路
        assert tunnel.calls == [
            ('alpha', 'ssh_tunnels.ps1', 'start', role)
            for role in ALPHA_ROLES
        ]
        assert any('启动失败' in line for line in output)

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
        assert any('端口未就绪' in line and '5433' in line for line in output)

    def test_start_alpha_media_failure_does_not_block_other_groups(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('start', '--remote-env', str(remote))
        tunnel = _TunnelRecorder(role_rc={'media': 1})
        wait = _WaitReady()
        fake = _FakeControl()
        output = []
        rc = h.cmd_start(
            args, probe=_all_closed, tunnel_action=tunnel, wait_ready=wait,
            control_module=fake, printer=output.append, docker_available=False)
        assert rc == 1
        # 4 组都尝试启动；其余 3 组仍被等待并报告就绪；宿主三件套因必需组缺失不启动
        assert tunnel.calls == [
            ('alpha', 'ssh_tunnels.ps1', 'start', role)
            for role in ALPHA_ROLES
        ]
        assert [role for _profile, role in wait.calls] == [
            'infra', 'grpc', 'reverse']
        assert fake.events == []
        text = '\n'.join(output)
        assert '媒体/大流量隧道启动失败' in text
        assert '基础设施隧道 已就绪' in text
        assert '必需隧道分组未就绪: media' in text

    def test_start_alpha_reverse_failure_does_not_block_host(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('start', '--remote-env', str(remote))
        tunnel = _TunnelRecorder(role_rc={'reverse': 1})
        wait = _WaitReady()
        fake = _FakeControl()
        output = []
        rc = h.cmd_start(
            args, probe=_all_open, tunnel_action=tunnel, wait_ready=wait,
            control_module=fake, printer=output.append, docker_available=False,
            process_lister=_fake_process_lister(
                'alpha', roles=('infra', 'grpc', 'media')))
        # 反向组独立失败：其他组已就绪，宿主三件套照常启动；总体 rc 标失败
        assert rc == 1
        assert [role for _profile, role in wait.calls] == [
            'infra', 'grpc', 'media']
        assert fake.events == ['start:device', 'start:audio', 'start:e2e']
        text = '\n'.join(output)
        assert '硬件面反向隧道启动失败' in text
        assert '硬件面反向隧道（独立进程）' in text
        assert '[FAIL] 独立 ssh 进程' in text
        # 数据面与其他分组判定不受反向组失败污染
        assert '[PASS] 本组端口 5433' in text
        assert '[PASS] 本组端口 53000' in text

    def test_start_beta_download_failure_does_not_block_host(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env', _beta_tunnel_values())
        args = _parse('start', '--remote-env', str(remote))
        tunnel = _TunnelRecorder(role_rc={'download': 1})
        wait = _WaitReady()
        fake = _FakeControl()
        output = []
        rc = h.cmd_start(
            args, probe=lambda host, port: port != 18889,
            tunnel_action=tunnel, wait_ready=wait,
            control_module=fake, printer=output.append, docker_available=True,
            process_lister=_fake_process_lister(
                'beta', roles=('reverse', 'eval')))
        assert rc == 1
        assert tunnel.calls == [
            ('beta', 'ssh_tunnels_local.ps1', 'start', role)
            for role in BETA_ROLES
        ]
        assert [role for _profile, role in wait.calls] == ['reverse', 'eval']
        assert fake.events == ['start:device', 'start:audio', 'start:e2e']
        text = '\n'.join(output)
        assert '音频/COS下载隧道启动失败' in text
        assert '音频/COS下载隧道（独立进程）' in text
        assert '[FAIL] 本组端口 18889' in text
        # 数据面/其他分组照常通过
        assert '[PASS] 本组端口 18888' in text
        assert '[PASS] 独立 ssh 进程' in text

    def test_start_accepts_single_group_role(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('start', '--remote-env', str(remote),
                      '--tunnel-role', 'media')
        tunnel = _TunnelRecorder()
        wait = _WaitReady()
        fake = _FakeControl()
        rc = h.cmd_start(
            args, probe=_all_open, tunnel_action=tunnel, wait_ready=wait,
            control_module=fake, printer=lambda _m: None, docker_available=False,
            process_lister=_fake_process_lister('alpha'))
        assert rc == 0
        assert tunnel.calls == [
            ('alpha', 'ssh_tunnels.ps1', 'start', 'media')]
        assert [role for _profile, role in wait.calls] == ['media']
        assert fake.events == ['start:device', 'start:audio', 'start:e2e']

    def test_start_rejects_role_not_in_scheme(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('start', '--remote-env', str(remote),
                      '--tunnel-role', 'download')
        output = []
        fake = _FakeControl()
        rc = h.cmd_start(
            args, probe=_all_open, tunnel_action=_TunnelRecorder(),
            wait_ready=_WaitReady(), control_module=fake,
            printer=output.append, docker_available=False)
        assert rc == 1
        assert fake.events == []
        assert any('无隧道分组' in line for line in output)

    def test_start_non_required_role_still_requires_all_required_groups(
            self, tmp_path):
        """P3：start --tunnel-role 选了非必需子集，也不得在必需组未就绪时起三件套。"""
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('start', '--remote-env', str(remote),
                      '--tunnel-role', 'reverse')
        tunnel = _TunnelRecorder()
        wait = _WaitReady()
        fake = _FakeControl()
        output = []
        rc = h.cmd_start(
            args, probe=_all_closed, tunnel_action=tunnel, wait_ready=wait,
            control_module=fake, printer=output.append, docker_available=False)
        assert rc == 1
        assert tunnel.calls == [
            ('alpha', 'ssh_tunnels.ps1', 'start', 'reverse')]
        assert [role for _profile, role in wait.calls] == ['reverse']
        assert fake.events == []
        text = '\n'.join(output)
        assert '必需隧道分组未就绪: infra, grpc, media' in text
        assert '跳过宿主三件套' in text

    def test_start_non_required_role_proceeds_when_required_groups_ready(
            self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('start', '--remote-env', str(remote),
                      '--tunnel-role', 'reverse')
        tunnel = _TunnelRecorder()
        wait = _WaitReady()
        fake = _FakeControl()
        output = []
        # 必需组探测口（infra 5433 / grpc 53061 / media 53000+53052）与宿主三件套端口可达
        ready_ports = {5433, 53061, 53000, 53052, 5002, 50051, 50052, 50053}
        rc = h.cmd_start(
            args,
            probe=lambda host, port: port in ready_ports,
            tunnel_action=tunnel, wait_ready=wait, control_module=fake,
            printer=output.append, docker_available=False,
            process_lister=_fake_process_lister('alpha'))
        assert rc == 0
        assert tunnel.calls == [
            ('alpha', 'ssh_tunnels.ps1', 'start', 'reverse')]
        assert fake.events == ['start:device', 'start:audio', 'start:e2e']

    def test_start_beta_download_only_still_requires_eval_group(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env', _beta_tunnel_values())
        args = _parse('start', '--remote-env', str(remote),
                      '--tunnel-role', 'download')
        tunnel = _TunnelRecorder()
        wait = _WaitReady()
        fake = _FakeControl()
        output = []
        rc = h.cmd_start(
            args, probe=_all_closed, tunnel_action=tunnel, wait_ready=wait,
            control_module=fake, printer=output.append, docker_available=True)
        assert rc == 1
        assert tunnel.calls == [
            ('beta', 'ssh_tunnels_local.ps1', 'start', 'download')]
        assert fake.events == []
        assert '必需隧道分组未就绪: eval' in '\n'.join(output)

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
        assert '分组 infra' in text and '分组 media' in text
        assert '分组 reverse' in text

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

    def test_health_tunnel_groups_report_independently(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('health', '--remote-env', str(remote))
        output = []
        # 仅媒体组 53000 失败；数据面（排除 53000/53052）与其他分组仍 PASS
        rc = h.cmd_health(
            args, probe=lambda host, port: port != 53000,
            control_module=_FakeControl(), printer=output.append,
            docker_available=False,
            process_lister=_fake_process_lister('alpha'))
        assert rc == 1
        text = '\n'.join(output)
        lines = text.splitlines()
        # 数据面端点组不再包含 gateway/audio_service（媒体分组独立判据）
        assert 'gateway' not in text
        assert 'audio_service(数据面)' not in text
        media_index = next(i for i, line in enumerate(lines)
                           if '媒体/大流量隧道（独立进程）' in line)
        media_log = '\n'.join(lines[media_index:media_index + 4])
        assert '[FAIL] 本组端口 53000' in media_log
        assert '[PASS] 本组端口 53052' in media_log
        infra_index = next(i for i, line in enumerate(lines)
                           if '基础设施隧道（独立进程）' in line)
        infra_log = '\n'.join(lines[infra_index:infra_index + 3])
        assert '[FAIL]' not in infra_log
        assert '[PASS] 本组端口 5433' in infra_log
        # 反向组进程存活判据 PASS
        assert '硬件面反向隧道（独立进程）' in text
        assert '[PASS] 独立 ssh 进程' in text

    def test_health_reverse_failure_does_not_affect_other_groups(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('health', '--remote-env', str(remote))
        output = []
        rc = h.cmd_health(
            args, probe=_all_open, control_module=_FakeControl(),
            printer=output.append, docker_available=False,
            process_lister=_fake_process_lister(
                'alpha', roles=('infra', 'grpc', 'media')))
        assert rc == 1
        text = '\n'.join(output)
        assert '[FAIL] 独立 ssh 进程' in text
        lines = text.splitlines()
        infra_index = next(i for i, line in enumerate(lines)
                           if '基础设施隧道（独立进程）' in line)
        assert '[PASS] 本组端口 5433' in '\n'.join(
            lines[infra_index:infra_index + 3])
        media_index = next(i for i, line in enumerate(lines)
                           if '媒体/大流量隧道（独立进程）' in line)
        media_log = '\n'.join(lines[media_index:media_index + 4])
        assert '[FAIL]' not in media_log
        assert '[PASS] 本组端口 53000' in media_log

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

    def test_start_direct_inapplicable_tunnel_role_prints_hint_not_error(
            self, tmp_path):
        """P3：direct 模式下传入不适用当前方案的 --tunnel-role 只提示不报错。"""
        remote = _write_remote_env(tmp_path / 'remote.env', _direct_values())
        args = _parse('start', '--remote-env', str(remote),
                      '--tunnel-role', 'download')  # download 属于方案乙
        tunnel = _TunnelRecorder()
        fake = _FakeControl()
        output = []
        rc = h.cmd_start(
            args, probe=_all_open, tunnel_action=tunnel,
            wait_ready=_WaitReady(), control_module=fake,
            printer=output.append, docker_available=False)
        assert rc == 0
        assert tunnel.calls == []
        assert fake.events == ['start:device', 'start:audio', 'start:e2e']
        text = '\n'.join(output)
        assert '[warn]' in text
        assert 'download' in text and '不适用于方案 alpha' in text
        assert '[fail]' not in text
        assert '直连可用：不启动 SSH 隧道' in text

    def test_direct_valid_role_prints_skip_hint_without_error(self, tmp_path):
        remote = _write_remote_env(tmp_path / 'remote.env', _direct_values())
        args = _parse('health', '--remote-env', str(remote),
                      '--tunnel-role', 'media')
        output = []
        rc = h.cmd_health(
            args, probe=_all_open, control_module=_FakeControl(),
            printer=output.append, docker_available=False)
        assert rc == 0
        text = '\n'.join(output)
        assert '无需操作隧道分组 media' in text
        assert '[fail]' not in text

    def test_health_direct_inapplicable_role_prints_hint(self, tmp_path):
        remote = _write_remote_env(tmp_path / 'remote.env', _direct_values())
        args = _parse('health', '--remote-env', str(remote),
                      '--tunnel-role', 'eval')  # eval 属于方案乙
        output = []
        rc = h.cmd_health(
            args, probe=_all_open, control_module=_FakeControl(),
            printer=output.append, docker_available=False)
        assert rc == 0
        text = '\n'.join(output)
        assert '[warn]' in text and '不适用于方案 alpha' in text
        assert '[fail]' not in text

    def test_status_and_tunnel_direct_inapplicable_role_prints_hint(
            self, tmp_path):
        remote = _write_remote_env(tmp_path / 'remote.env', _direct_values())
        status_args = _parse('status', '--remote-env', str(remote),
                             '--tunnel-role', 'reverse')
        status_output = []
        rc = h.cmd_status(
            status_args, probe=_all_open, tunnel_action=_TunnelRecorder(),
            control_module=_FakeControl(), printer=status_output.append,
            docker_available=False)
        assert rc == 0
        assert '无需操作隧道分组 reverse' in '\n'.join(status_output)

        tunnel_args = _parse('tunnel', 'start', '--remote-env', str(remote),
                             '--tunnel-role', 'download')
        tunnel_output = []
        recorder = _TunnelRecorder()
        rc2 = h.cmd_tunnel(
            tunnel_args, probe=_all_open, tunnel_action=recorder,
            printer=tunnel_output.append, docker_available=False)
        assert rc2 == 0
        assert recorder.calls == []
        text = '\n'.join(tunnel_output)
        assert '[warn]' in text and '不适用于方案 alpha' in text
        assert '[fail]' not in text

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
        assert tunnel.calls == [
            ('alpha', 'ssh_tunnels.ps1', 'status', role)
            for role in ALPHA_ROLES
        ]
        assert '隧道分组（独立进程）' in '\n'.join(output)

    def test_status_single_role_only_reports_selected_group(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env', _beta_tunnel_values())
        args = _parse('status', '--remote-env', str(remote),
                      '--tunnel-role', 'download')
        tunnel = _TunnelRecorder()
        output = []
        rc = h.cmd_status(
            args, probe=_all_open, tunnel_action=tunnel,
            control_module=_FakeControl(), printer=output.append,
            docker_available=True)
        assert rc == 0
        assert tunnel.calls == [
            ('beta', 'ssh_tunnels_local.ps1', 'status', 'download')]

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

    def test_stop_with_tunnel_stops_scheme_groups_after_hosts(self, tmp_path):
        values = _direct_values(IAT_DEPLOY_SCHEME='beta')
        remote = _write_remote_env(tmp_path / 'remote.env', values)
        args = _parse('stop', '--tunnel', '--remote-env', str(remote))
        fake = _FakeControl()
        tunnel = _TunnelRecorder()
        rc = h.cmd_stop(args, tunnel_action=tunnel, control_module=fake,
                        printer=lambda _m: None, docker_available=True)
        assert rc == 0
        assert fake.events == ['stop:e2e', 'stop:audio', 'stop:device']
        assert tunnel.calls == [
            ('beta', 'ssh_tunnels_local.ps1', 'stop', role)
            for role in BETA_ROLES
        ]

    def test_stop_with_tunnel_role_only_stops_that_group(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env', _beta_tunnel_values())
        args = _parse('stop', '--tunnel', '--remote-env', str(remote),
                      '--tunnel-role', 'download')
        fake = _FakeControl()
        tunnel = _TunnelRecorder()
        rc = h.cmd_stop(args, tunnel_action=tunnel, control_module=fake,
                        printer=lambda _m: None, docker_available=True)
        assert rc == 0
        assert tunnel.calls == [
            ('beta', 'ssh_tunnels_local.ps1', 'stop', 'download')]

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

    def test_restart_tunnel_in_tunnel_mode_stop_start_each_group(self, tmp_path):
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
        expected = []
        for role in ALPHA_ROLES:
            expected.append(('alpha', 'ssh_tunnels.ps1', 'stop', role))
            expected.append(('alpha', 'ssh_tunnels.ps1', 'start', role))
        assert tunnel.calls == expected
        assert [role for _profile, role in wait.calls] == list(ALPHA_ROLES)

    def test_restart_single_group_failure_does_not_skip_others(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('restart', 'tunnel', '--remote-env', str(remote))
        tunnel = _TunnelRecorder(role_rc={'media': {'start': 1}})
        wait = _WaitReady()
        output = []
        rc = h.cmd_restart(
            args, probe=_all_open, tunnel_action=tunnel, wait_ready=wait,
            control_module=_FakeControl(), printer=output.append,
            docker_available=False)
        assert rc == 1
        assert tunnel.calls == [
            (('alpha', 'ssh_tunnels.ps1', 'stop', role)
             if action == 'stop' else
             ('alpha', 'ssh_tunnels.ps1', 'start', role))
            for role in ALPHA_ROLES for action in ('stop', 'start')
        ]
        assert [role for _profile, role in wait.calls] == [
            'infra', 'grpc', 'reverse']
        assert any('媒体/大流量隧道重启失败' in line for line in output)

    def test_restart_tunnel_single_role(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('restart', 'tunnel', '--remote-env', str(remote),
                      '--tunnel-role', 'grpc')
        tunnel = _TunnelRecorder()
        wait = _WaitReady()
        rc = h.cmd_restart(
            args, probe=_all_open, tunnel_action=tunnel, wait_ready=wait,
            control_module=_FakeControl(), printer=lambda _m: None,
            docker_available=False)
        assert rc == 0
        assert tunnel.calls == [
            ('alpha', 'ssh_tunnels.ps1', 'stop', 'grpc'),
            ('alpha', 'ssh_tunnels.ps1', 'start', 'grpc'),
        ]
        assert [role for _profile, role in wait.calls] == ['grpc']

    def test_restart_all_tunnel_restarts_tunnel_first(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('restart', 'all', '--remote-env', str(remote))
        fake = _FakeControl()
        tunnel = _TunnelRecorder()
        rc = h.cmd_restart(
            args, probe=_all_open, tunnel_action=tunnel, wait_ready=_WaitReady(),
            control_module=fake, printer=lambda _m: None, docker_available=False,
            process_lister=_fake_process_lister('alpha'))
        assert rc == 0
        expected = []
        for role in ALPHA_ROLES:
            expected.append(('alpha', 'ssh_tunnels.ps1', 'stop', role))
        for role in ALPHA_ROLES:
            expected.append(('alpha', 'ssh_tunnels.ps1', 'start', role))
        assert tunnel.calls == expected
        assert fake.events == [
            'stop:e2e', 'stop:audio', 'stop:device',
            'start:device', 'start:audio', 'start:e2e',
        ]


# ---------------------------------------------------------------- 等待与独立判据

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

    def test_wait_role_only_probes_own_group_ports(self):
        alpha = h.load_tunnel_profile('alpha')
        seen = []

        def probe(host, port):
            seen.append((host, port))
            return True

        result = h.wait_tunnel_ready(
            alpha, probe=probe, timeout=5, interval=0, role='infra',
            clock=lambda: 0, sleep=lambda _s: None)
        assert result.ready is True
        assert result.open_ports == [5433]
        assert seen == [('127.0.0.1', 5433)]  # 不探 6379，也不探其他组端口

        seen.clear()
        result = h.wait_tunnel_ready(
            alpha, probe=probe, timeout=5, interval=0, role='media',
            clock=lambda: 0, sleep=lambda _s: None)
        assert result.ready is True
        assert result.open_ports == [53000, 53052]
        assert [port for _host, port in seen] == [53000, 53052]

    def test_wait_media_ignores_and_is_not_affected_by_other_groups(self):
        alpha = h.load_tunnel_profile('alpha')
        result = h.wait_tunnel_ready(
            alpha, probe=lambda host, port: port in (53000, 53052),
            timeout=5, interval=0, role='media',
            clock=lambda: 0, sleep=lambda _s: None)
        assert result.ready is True
        # 5433/53061 等端口都关也不影响 media 组判定
        ticks = iter([0, 1])
        result2 = h.wait_tunnel_ready(
            alpha, probe=lambda host, port: port == 53000,
            timeout=1, interval=0, role='media',
            clock=lambda: next(ticks), sleep=lambda _s: None)
        assert result2.ready is False
        assert result2.missing_ports == [53052]

    def test_wait_beta_download_only_probes_18889(self):
        beta = h.load_tunnel_profile('beta')
        seen = []

        def probe(host, port):
            seen.append(port)
            return port == 18889

        result = h.wait_tunnel_ready(
            beta, probe=probe, timeout=5, interval=0, role='download',
            clock=lambda: 0, sleep=lambda _s: None)
        assert result.ready is True
        assert result.open_ports == [18889]
        assert seen == [18889]

    def test_wait_reverse_uses_process_alive_criterion(self):
        alpha = h.load_tunnel_profile('alpha')

        def probe(host, port):
            raise AssertionError('反向组无本机探测端口，不应 TCP 探测')

        lister = _fake_process_lister('alpha', roles=('reverse',))
        result = h.wait_tunnel_ready(
            alpha, probe=probe, timeout=5, interval=0, role='reverse',
            clock=lambda: 0, sleep=lambda _s: None, process_lister=lister)
        assert result.ready is True
        assert result.open_ports == []
        assert result.missing_ports == []

        ticks = iter([0, 0, 10])
        result2 = h.wait_tunnel_ready(
            alpha, probe=probe, timeout=5, interval=0, role='reverse',
            clock=lambda: next(ticks), sleep=lambda _s: None,
            process_lister=lambda: [])
        assert result2.ready is False
        assert result2.missing_process is True


# ---------------------------------------------------------------- 分组进程管理

class TestTunnelProcessManagement:
    def test_start_role_launches_independent_ssh_process(self, tmp_path):
        profile = h.load_tunnel_profile('alpha')
        launched = []
        output = []

        def launcher(command, log_path, err_log_path):
            launched.append((command, log_path, err_log_path))
            return 4321

        def cleanup_runner(profile_, script):
            raise AssertionError('媒体组无反向转发，不应执行服务器清理')

        rc = h.start_tunnel_role(
            profile, 'media', probe=_all_closed, launcher=launcher,
            process_lister=lambda: [], cleanup_runner=cleanup_runner,
            printer=output.append, repo=tmp_path)
        assert rc == 0
        assert len(launched) == 1
        command, log_path, err_log_path = launched[0]
        assert set(_cmd_L(command)) == {
            '53000:127.0.0.1:15000', '53052:127.0.0.1:50052'}
        assert _cmd_R(command) == []
        assert 'SendEnv=IAT_TUNNEL_ALPHA_MEDIA' in command
        assert log_path.name == 'ssh_tunnels_media.log'
        assert err_log_path.name == 'ssh_tunnels_media.err.log'
        assert any('started pid=4321' in line for line in output)

    def test_start_role_idempotent_when_ports_ready(self):
        profile = h.load_tunnel_profile('alpha')
        output = []

        def launcher(*_args):
            raise AssertionError('端口已就绪不应重复启动 ssh')

        rc = h.start_tunnel_role(
            profile, 'media', probe=_all_open, launcher=launcher,
            process_lister=lambda: [], printer=output.append)
        assert rc == 0
        assert any('已运行' in line for line in output)

    def test_start_role_idempotent_when_process_alive(self):
        profile = h.load_tunnel_profile('alpha')
        output = []

        def launcher(*_args):
            raise AssertionError('本组独立进程已存在不应重复启动')

        rc = h.start_tunnel_role(
            profile, 'media', probe=_all_closed,
            launcher=launcher,
            process_lister=_fake_process_lister('alpha', roles=('media',)),
            printer=output.append)
        assert rc == 0
        assert any('独立进程已存在' in line for line in output)

    def test_start_reverse_runs_cleanup_and_only_reverse_forwards(self):
        profile = h.load_tunnel_profile('alpha')
        cleanup_scripts = []
        launched = []
        output = []

        def cleanup_runner(profile_, script):
            cleanup_scripts.append(script)
            return 'killed stale pid=99 (10.0.0.9:50051)'

        def launcher(command, log_path, err_log_path):
            launched.append(command)
            return 5555

        rc = h.start_tunnel_role(
            profile, 'reverse', probe=_all_closed, launcher=launcher,
            process_lister=lambda: [], cleanup_runner=cleanup_runner,
            printer=output.append)
        assert rc == 0
        assert len(cleanup_scripts) == 1
        assert '10.0.0.9:50051' in cleanup_scripts[0]
        assert len(launched) == 1
        assert _cmd_L(launched[0]) == []
        assert set(_cmd_R(launched[0])) == {
            '10.0.0.9:50051:127.0.0.1:50051',
            '10.0.0.9:50052:127.0.0.1:50052',
            '10.0.0.9:50053:127.0.0.1:50053',
            '10.0.0.9:51071:127.0.0.1:51071',
        }
        text = '\n'.join(output)
        assert 'killed stale pid=99' in text
        assert '就绪判据=独立进程存活' in text

    def test_start_role_launch_failure_returns_error(self):
        profile = h.load_tunnel_profile('beta')
        output = []

        def launcher(*_args):
            raise OSError('ssh executable not found')

        rc = h.start_tunnel_role(
            profile, 'download', probe=_all_closed, launcher=launcher,
            process_lister=lambda: [], printer=output.append)
        assert rc == 1
        assert any('启动失败' in line and 'ssh executable' in line
                   for line in output)

    def test_stop_role_kills_only_matching_group_marker(self):
        profile = h.load_tunnel_profile('alpha')
        extra = [
            h.TunnelProcess(2001, 'ssh -N -o SendEnv=IAT_TUNNEL_BETA_DOWNLOAD ubuntu@106.54.49.79'),
            h.TunnelProcess(2002, 'ssh -N -L 18888:127.0.0.1:8888 ubuntu@106.54.49.79'),
        ]
        lister = _fake_process_lister('alpha', extra=extra)
        killed = []
        output = []
        rc = h.stop_tunnel_role(
            profile, 'media', process_lister=lister,
            killer=killed.append, printer=output.append)
        assert rc == 0
        expected_pid = next(
            item.pid for item in lister()
            if 'IAT_TUNNEL_ALPHA_MEDIA' in item.command_line)
        assert killed == [expected_pid]
        assert any('媒体/大流量隧道 stopped' in line for line in output)

    def test_stop_role_not_running_is_noop(self):
        profile = h.load_tunnel_profile('beta')
        output = []
        rc = h.stop_tunnel_role(
            profile, 'download', process_lister=lambda: [],
            killer=lambda _pid: (_ for _ in ()).throw(
                AssertionError('不应杀进程')),
            printer=output.append)
        assert rc == 0
        assert any('未运行' in line for line in output)

    def test_stop_role_killer_failure_reports_nonzero(self):
        profile = h.load_tunnel_profile('beta')

        def killer(_pid):
            raise PermissionError('denied')

        rc = h.stop_tunnel_role(
            profile, 'download',
            process_lister=_fake_process_lister('beta', roles=('download',)),
            killer=killer, printer=lambda _m: None)
        assert rc == 1

    def test_status_role_independent_probe_and_process(self):
        profile = h.load_tunnel_profile('alpha')
        output = []
        rc = h.status_tunnel_role(
            profile, 'media', process_lister=_fake_process_lister('alpha'),
            probe=lambda host, port: port == 53000, printer=output.append)
        assert rc == 1  # 53052 closed
        text = '\n'.join(output)
        assert 'UP' in text and '127.0.0.1:53000 OPEN' in text
        assert '127.0.0.1:53052 closed' in text

        output2 = []
        rc2 = h.status_tunnel_role(
            profile, 'media', process_lister=_fake_process_lister('alpha'),
            probe=_all_open, printer=output2.append)
        assert rc2 == 0

        output3 = []
        rc3 = h.status_tunnel_role(
            profile, 'reverse',
            process_lister=_fake_process_lister('alpha', roles=('reverse',)),
            probe=_all_closed, printer=output3.append)
        assert rc3 == 0
        assert '进程存活判据' in '\n'.join(output3)

        output4 = []
        rc4 = h.status_tunnel_role(
            profile, 'reverse', process_lister=lambda: [],
            probe=_all_closed, printer=output4.append)
        assert rc4 == 1
        assert 'DOWN' in '\n'.join(output4)

    def test_run_tunnel_action_all_runs_each_group_independently(self):
        profile = h.load_tunnel_profile('beta')
        launched = []
        output = []

        def launcher(command, log_path, err_log_path):
            launched.append(command)
            return 700 + len(launched)

        # 三个组都按各自判据启动；reverse 组装载清理
        rc = h.run_tunnel_action(
            profile, 'start', 'all', probe=_all_closed,
            process_lister=lambda: [], launcher=launcher,
            cleanup_runner=lambda profile_, script: '', printer=output.append)
        assert rc == 0
        assert len(launched) == 3
        markers = [next(t for t in cmd if t.startswith('SendEnv='))
                   for cmd in launched]
        assert markers == [
            'SendEnv=IAT_TUNNEL_BETA_REVERSE',
            'SendEnv=IAT_TUNNEL_BETA_EVAL',
            'SendEnv=IAT_TUNNEL_BETA_DOWNLOAD',
        ]

    def test_watchdog_tick_only_probes_and_restarts_own_group(self):
        profile = h.load_tunnel_profile('alpha')
        recorder = _TunnelRecorder()
        wait = _WaitReady()
        output = []

        # 5433（infra）与 53000（media）都不可达；watchdog 只应重启 media 且只探 53000/53052
        rc = h.watchdog_tick(
            profile, 'media',
            probe=lambda host, port: port in (5433,),
            tunnel_action=recorder, wait_ready=wait,
            process_lister=_fake_process_lister('alpha'),
            printer=output.append)
        assert rc == 0
        assert recorder.calls == [
            ('alpha', 'ssh_tunnels.ps1', 'stop', 'media'),
            ('alpha', 'ssh_tunnels.ps1', 'start', 'media'),
        ]
        assert [role for _profile, role in wait.calls] == ['media']
        assert any('本组端口 [53000, 53052]' in line for line in output)

    def test_watchdog_tick_reverse_uses_process_alive(self):
        profile = h.load_tunnel_profile('alpha')
        recorder = _TunnelRecorder()
        # 反向进程存活时不做任何重启，即使其他端口全关
        rc = h.watchdog_tick(
            profile, 'reverse',
            probe=lambda host, port: False,
            tunnel_action=recorder, wait_ready=_WaitReady(),
            process_lister=_fake_process_lister('alpha', roles=('reverse',)),
            printer=lambda _m: None)
        assert rc == 0
        assert recorder.calls == []

    def test_run_remote_cleanup_routes_runner_output(self):
        profile = h.load_tunnel_profile('alpha')
        seen = []
        output = []

        def runner(profile_, script):
            seen.append(script)
            return 'skip pid=1 (has child)\nkilled stale pid=2'

        h.run_remote_cleanup(
            profile, reverses=profile.reverses, runner=runner,
            printer=output.append)
        assert len(seen) == 1
        assert '10.0.0.9:50051' in seen[0]
        assert any('[clean] killed stale pid=2' in line for line in output)


# ---------------------------------------------------------------- tunnel 子命令

class TestTunnelCommand:
    def test_tunnel_start_single_role(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('tunnel', 'start', '--remote-env', str(remote),
                      '--tunnel-role', 'media')
        recorder = _TunnelRecorder()
        wait = _WaitReady()
        output = []
        rc = h.cmd_tunnel(
            args, probe=_all_closed, tunnel_action=recorder, wait_ready=wait,
            printer=output.append, docker_available=False)
        assert rc == 0
        assert recorder.calls == [
            ('alpha', 'ssh_tunnels.ps1', 'start', 'media')]
        assert [role for _profile, role in wait.calls] == ['media']
        assert '媒体/大流量隧道 已就绪' in '\n'.join(output)

    def test_tunnel_stop_single_role(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env', _beta_tunnel_values())
        args = _parse('tunnel', 'stop', '--remote-env', str(remote),
                      '--tunnel-role', 'download')
        recorder = _TunnelRecorder()
        rc = h.cmd_tunnel(
            args, probe=_all_closed, tunnel_action=recorder,
            printer=lambda _m: None, docker_available=True)
        assert rc == 0
        assert recorder.calls == [
            ('beta', 'ssh_tunnels_local.ps1', 'stop', 'download')]

    def test_tunnel_restart_independent_on_failure(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('tunnel', 'restart', '--remote-env', str(remote),
                      '--tunnel-role', 'reverse')
        recorder = _TunnelRecorder()
        wait = _WaitReady()
        rc = h.cmd_tunnel(
            args, probe=_all_closed, tunnel_action=recorder, wait_ready=wait,
            printer=lambda _m: None, docker_available=False)
        assert rc == 0
        assert recorder.calls == [
            ('alpha', 'ssh_tunnels.ps1', 'stop', 'reverse'),
            ('alpha', 'ssh_tunnels.ps1', 'start', 'reverse'),
        ]
        assert [role for _profile, role in wait.calls] == ['reverse']

    def test_tunnel_status_single_role(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env', _beta_tunnel_values())
        args = _parse('tunnel', 'status', '--remote-env', str(remote),
                      '--tunnel-role', 'eval')
        recorder = _TunnelRecorder()
        output = []
        rc = h.cmd_tunnel(
            args, probe=_all_closed, tunnel_action=recorder,
            printer=output.append, docker_available=True)
        assert rc == 0
        assert recorder.calls == [
            ('beta', 'ssh_tunnels_local.ps1', 'status', 'eval')]
        assert '隧道分组（独立进程）' in '\n'.join(output)

    def test_tunnel_health_only_reports_selected_group_without_host(self,
                                                                   tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env', _beta_tunnel_values())
        args = _parse('tunnel', 'health', '--remote-env', str(remote),
                      '--tunnel-role', 'download')
        output = []
        rc = h.cmd_tunnel(
            args, probe=lambda host, port: port != 18889,
            printer=output.append, docker_available=True,
            process_lister=_fake_process_lister('beta'))
        assert rc == 1
        text = '\n'.join(output)
        assert '宿主三件套' not in text
        assert '音频/COS下载隧道（独立进程）' in text
        assert '[FAIL] 本组端口 18889' in text
        assert '云端评估隧道' not in text

    def test_tunnel_rejects_role_not_in_scheme(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('tunnel', 'start', '--remote-env', str(remote),
                      '--tunnel-role', 'download')
        output = []
        rc = h.cmd_tunnel(
            args, probe=_all_closed, tunnel_action=_TunnelRecorder(),
            printer=output.append, docker_available=False)
        assert rc == 1
        assert any('无隧道分组' in line for line in output)

    def test_tunnel_direct_mode_skips(self, tmp_path):
        remote = _write_remote_env(tmp_path / 'remote.env', _direct_values())
        args = _parse('tunnel', 'start', '--remote-env', str(remote))
        recorder = _TunnelRecorder()
        output = []
        rc = h.cmd_tunnel(
            args, probe=_all_open, tunnel_action=recorder,
            printer=output.append, docker_available=False)
        assert rc == 0
        assert recorder.calls == []
        assert any('直连可用' in line for line in output)

    def test_tunnel_watchdog_once_only_touches_selected_group(self, tmp_path):
        remote = _write_remote_env(
            tmp_path / 'remote.env',
            _direct_values(IAT_CONNECT_MODE='tunnel'))
        args = _parse('tunnel', 'watchdog', '--once', '--remote-env', str(remote),
                      '--tunnel-role', 'media')
        recorder = _TunnelRecorder()
        wait = _WaitReady()
        output = []
        # 只让 media 的 53000 关闭；其他组端口（5433）虽然也关闭，但 watchdog 只盯 media
        rc = h.cmd_tunnel(
            args, probe=lambda host, port: port == 53052,
            tunnel_action=recorder, wait_ready=wait, printer=output.append,
            docker_available=False,
            process_lister=_fake_process_lister('alpha'))
        assert rc == 0
        assert recorder.calls == [
            ('alpha', 'ssh_tunnels.ps1', 'stop', 'media'),
            ('alpha', 'ssh_tunnels.ps1', 'start', 'media'),
        ]
        assert [role for _profile, role in wait.calls] == ['media']


# ---------------------------------------------------------------- CLI 贯通

class TestCliWiring:
    def test_help_exits_zero(self):
        result = subprocess.run(
            [sys.executable, 'host_onestart.py', '--help'],
            cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stderr
        for word in ('start', 'stop', 'restart', 'status', 'health', 'plan',
                     'tunnel'):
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
        assert '分组 media' in result.stdout

    def test_tunnel_help_lists_group_actions(self):
        result = subprocess.run(
            [sys.executable, 'host_onestart.py', 'tunnel', '--help'],
            cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stderr
        for word in ('start', 'stop', 'restart', 'status', 'health',
                     'watchdog', '--tunnel-role'):
            assert word in result.stdout
