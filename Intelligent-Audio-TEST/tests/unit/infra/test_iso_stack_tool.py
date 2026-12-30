# -*- coding: utf-8 -*-
"""隔离栈工具 docker/run_stack_iso.py + compose 叠加层端口参数化回归。

覆盖高级测试工程记录里的 5 项隔离栈问题中的 4 项（工具侧）：
1. docker compose v5 的 --profile 必须作为全局选项放在子命令（up）之前；
2. AUDIO_SERVICE_PUBLISHED_PORT 随 --offset 偏移（缺省 50054），避免撞现役栈；
3. dev 叠加层 eval_server 固定 8888 一并参数化，隔离栈按 offset 偏移；
5. --name 拒绝下划线（Docker Compose project 名规则）并给出明确提示。
"""
import importlib.util
import os
import subprocess
import sys

import pytest
import yaml

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')
os.environ.setdefault('DATABASE_URL', 'sqlite:///:memory:')

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
_ISO_SCRIPT = os.path.join(PROJECT_ROOT, 'docker', 'run_stack_iso.py')


def _load_iso_module():
    spec = importlib.util.spec_from_file_location('iso_stack_run_stack_iso', _ISO_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


iso = _load_iso_module()


# ---------------------------------------------------------------- 问题 1：--profile

class TestComposeProfilePlacement:
    def test_profile_is_global_option_before_subcommand(self):
        cmd = iso._compose_command(
            'iso-proj', ['up', '-d', '--build'], profiles=('container-e2e',))

        assert cmd[:3] == ['docker', 'compose', '-p']
        assert cmd[3] == 'iso-proj'
        profile_idx = cmd.index('--profile')
        subcommand_idx = cmd.index('up')
        assert cmd[profile_idx + 1] == 'container-e2e'
        assert profile_idx < subcommand_idx, (
            'docker compose v5 要求 --profile 在子命令之前，否则报 unknown flag')
        assert '--profile' not in cmd[subcommand_idx:]
        assert cmd[subcommand_idx:] == ['up', '-d', '--build']
        assert cmd.count('-f') == 3

    def test_no_profile_keeps_plain_compose_command(self):
        cmd = iso._compose_command('iso-proj', ['down', '-v'])
        assert '--profile' not in cmd
        assert cmd[:4] == ['docker', 'compose', '-p', 'iso-proj']
        assert cmd[-2:] == ['down', '-v']
        assert cmd.count('-f') == 3

    def test_compose_run_stub_executes_command(self, monkeypatch):
        captured = {}

        def _fake_run(cmd, env=None):
            captured['cmd'] = cmd
            captured['env'] = env
            return subprocess.CompletedProcess(cmd, 0)

        monkeypatch.setattr(iso.subprocess, 'run', _fake_run)
        rc = iso._compose('iso-proj', ['up', '-d'], {'A': '1'},
                          profiles=('container-e2e',))
        assert rc == 0
        assert captured['cmd'].index('--profile') < captured['cmd'].index('up')
        assert captured['env'] == {'A': '1'}


# ---------------------------------------------------------------- 问题 2/3：端口偏移

class TestIsolatedPortOffsets:
    @pytest.mark.parametrize('offset', (2000, 3500, 5000))
    def test_all_published_ports_follow_offset(self, offset):
        env = iso._stack_env('iso-test', offset, 'dev', iso.ISOLATED_TEST_DB_NAME)

        # 隔离栈数据面宿主发布口（dev 缺省 50054，绝不回落现役 50054）
        assert env['AUDIO_SERVICE_PUBLISHED_PORT'] == str(50054 + offset)
        # dev 叠加层 eval_server 宿主发布口（缺省 8888）
        assert env['EVAL_SERVER_PORT'] == str(8888 + offset)

        port_maps = (
            iso.HTTP_PORTS, iso.GRPC_PORTS,
            iso.PUBLISHED_TCP_PORTS, iso.PUBLISHED_HTTP_PORTS, iso.INFRA_PORTS,
        )
        for mapping in port_maps:
            for var, base in mapping.items():
                assert env[var] == str(base + offset), f'{var} 未按 offset 偏移'

    def test_required_host_ports_include_audio_and_eval_and_skip_active_ports(self):
        offset = 2000
        ports = iso._required_host_ports(offset)

        assert 50054 + offset in ports
        assert 8888 + offset in ports
        # 旧实现把容器内口 50052 错当宿主发布口探测
        assert 50052 + offset not in ports
        assert ports == sorted(set(ports))

        # 现役 dev 栈默认端口集合（offset 0 发布口）不得与隔离段重叠
        active_defaults = {
            5000, 5001, 5002, 5004, 5006, 5007, 5009, 8080,
            50051, 50053, 51061, 51067, 51068, 51069, 51091,
            50054, 8888, 5432, 6379, 9000, 9001,
        }
        assert active_defaults.isdisjoint(ports)

    def test_health_check_probes_published_audio_and_eval_ports(self, monkeypatch):
        offset = 2000
        env = iso._stack_env('iso-test', offset, 'dev', iso.ISOLATED_TEST_DB_NAME)
        tcp_ports = []
        http_health_ports = []
        http_ok_ports = []
        exec_calls = []

        monkeypatch.setattr(
            iso, '_tcp_open',
            lambda host, port, timeout=2.0: tcp_ports.append(port) or True)
        monkeypatch.setattr(
            iso, '_http_health',
            lambda port, timeout=3.0: http_health_ports.append(port) or True)
        monkeypatch.setattr(
            iso, '_http_ok',
            lambda port, path='/', timeout=3.0: http_ok_ports.append(port) or True)
        monkeypatch.setattr(
            iso, '_compose_exec_tcp',
            lambda project, service, port, env_, timeout=8.0: exec_calls.append(port) or True)

        assert iso._health_check('iso-test', env, quiet=True) is True
        assert 50054 + offset in tcp_ports
        assert 50052 + offset not in tcp_ports
        assert 8888 + offset in http_health_ports
        assert 8080 + offset in http_ok_ports


class TestComposeOverlayPorts:
    def _compose(self, filename):
        path = os.path.join(PROJECT_ROOT, 'docker', filename)
        with open(path, encoding='utf-8') as fh:
            return yaml.safe_load(fh)

    def test_dev_overlay_eval_server_port_is_offsetable(self):
        dev = self._compose('docker-compose.dev.yml')
        assert dev['services']['eval_server']['ports'] == [
            '${EVAL_SERVER_PORT:-8888}:8888']
        # dev 叠加层不再保留裸固定端口
        for service, cfg in dev['services'].items():
            for mapping in (cfg or {}).get('ports') or []:
                assert '$' in str(mapping), f'{service} 端口未参数化: {mapping!r}'

    def test_dev_overlay_audio_port_matches_iso_base(self):
        dev = self._compose('docker-compose.dev.yml')
        assert dev['services']['audio_service']['ports'] == [
            '127.0.0.1:${AUDIO_SERVICE_PUBLISHED_PORT:-50054}:50052']
        assert iso.PUBLISHED_TCP_PORTS['AUDIO_SERVICE_PUBLISHED_PORT'] == 50054
        assert iso.PUBLISHED_HTTP_PORTS['EVAL_SERVER_PORT'] == 8888

    def test_other_overlay_fixed_eval_ports_are_parameterized(self):
        for filename in ('docker-compose.prod.yml', 'docker-compose.local-ai.yml'):
            compose = self._compose(filename)
            ports = compose['services']['eval_server']['ports']
            assert ports, filename
            for mapping in ports:
                assert '$' in str(mapping), f'{filename} eval_server 固定端口: {mapping!r}'


# ---------------------------------------------------------------- 问题 5：--name

class TestProjectNameValidation:
    @pytest.mark.parametrize('name', ('iso_stack', 'bad_name', '_leading', 'trailing_'))
    def test_underscore_rejected_with_clear_hint(self, name):
        error = iso.project_name_error(name)
        assert '下划线' in error
        assert '^[a-z0-9][a-z0-9-]*$' in error
        assert name.replace('_', '-') in error

        with pytest.raises(SystemExit) as exc:
            iso._validate_project(name)
        assert '下划线' in str(exc.value)

    @pytest.mark.parametrize('name', ('', '-leading', 'UPPER', 'has space', 'a/b', 'a.b'))
    def test_other_invalid_names_rejected(self, name):
        assert iso.project_name_error(name)

    @pytest.mark.parametrize('name', ('iso', 'iso-stack', 'a1', 'a-b-c-1'))
    def test_valid_names_accepted(self, name):
        assert iso.project_name_error(name) is None
        iso._validate_project(name)  # 不抛 SystemExit

    def test_cli_rejects_underscore_for_all_subcommands(self):
        env = dict(os.environ)
        env['PYTHONUTF8'] = '1'
        for subcommand in ('up', 'health', 'env', 'ps', 'down', 'smoke'):
            proc = subprocess.run(
                [sys.executable, _ISO_SCRIPT, subcommand, '--name', 'iso_stack'],
                cwd=PROJECT_ROOT, env=env, capture_output=True,
                text=True, encoding='utf-8')
            assert proc.returncode != 0, subcommand
            output = proc.stdout + proc.stderr
            assert '下划线' in output, f'{subcommand}: {output}'
            assert "'iso-stack'" in output, f'{subcommand}: {output}'
