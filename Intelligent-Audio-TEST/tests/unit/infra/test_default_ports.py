# -*- coding: utf-8 -*-
"""测试进程默认 gRPC 端口注入回归（tests/conftest.py → default_ports）。

背景：BaseConfig.AUDIO_SERVICE_GRPC_PORT / TASK_SERVICE_GRPC_PORT 默认取
service_ports 的容器口径 50052 / 51061；宿主机 pytest 进程（含 xdist worker）
若默认连 50052 会把音频数据面 ListAudios / StreamAudioByPath 打到宿主
audio_agent 刷出 Method not implemented。conftest 顶层在 shared 配置首次导入前
补默认端口：无显式 env 时 audio=50054 / task=53061，显式 env 不覆盖，xdist
worker 与子进程同样生效。
"""
import os
import subprocess
import sys

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import pytest  # noqa: F401  (保留 pytest 依赖风格)

from tests.support.default_ports import (
    AUDIO_SERVICE_GRPC_PORT,
    TASK_SERVICE_GRPC_PORT,
    apply_test_default_ports,
    resolve_test_default_ports,
)

PROJECT_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

_PROBE_ENV_MARKER = '_TEST_DEFAULT_PORTS_XDIST_PROBE'


def _clean_env(**overrides):
    """构造不携带显式 gRPC 端口 / xdist 状态的子进程环境。"""
    env = {
        k: v for k, v in os.environ.items()
        if k not in (
            AUDIO_SERVICE_GRPC_PORT, TASK_SERVICE_GRPC_PORT,
            'PYTEST_XDIST_WORKER', 'PYTEST_ADDOPTS', 'PYTEST_CURRENT_TEST',
            'DATABASE_URL',
        )
    }
    env.update({
        'PYTHONUTF8': '1',
        'PYTHONDONTWRITEBYTECODE': '1',
        'OSS_ACCESS_KEY': 'test',
        'OSS_SECRET_KEY': 'test',
    })
    env.update(overrides)
    return env


class TestResolveDefaults:
    """解析优先级：显式 env > remote.env > compose 发布口 > 常量兜底。"""

    def test_missing_env_uses_compose_published_ports(self):
        resolved = resolve_test_default_ports(
            environ={},
            remote_values={},
            published_ports={50052: 50054, 51061: 53061},
        )
        assert resolved == {
            AUDIO_SERVICE_GRPC_PORT: '50054',
            TASK_SERVICE_GRPC_PORT: '53061',
        }

    def test_missing_env_falls_back_to_host_constants(self):
        resolved = resolve_test_default_ports(
            environ={}, remote_values={}, published_ports={})
        assert resolved == {
            AUDIO_SERVICE_GRPC_PORT: '50054',
            TASK_SERVICE_GRPC_PORT: '53061',
        }

    def test_audio_probe_never_writes_agent_port_50052(self):
        """compose 把 50052 映射回 50052（自环）时回落数据面常量 50054。"""
        resolved = resolve_test_default_ports(
            environ={},
            remote_values={},
            published_ports={50052: 50052, 51061: 53061},
        )
        assert resolved[AUDIO_SERVICE_GRPC_PORT] == '50054'
        assert resolved[AUDIO_SERVICE_GRPC_PORT] != '50052'
        assert resolved[TASK_SERVICE_GRPC_PORT] == '53061'

    def test_task_probe_container_port_51061_falls_back_to_53061(self):
        """compose 把 task 发布口解析成容器内口 51061（或 51xxx 段）时回落 53061。"""
        for container_port in (51061, 51001, 51101):
            resolved = resolve_test_default_ports(
                environ={},
                remote_values={},
                published_ports={50052: 50054, 51061: container_port},
            )
            assert resolved[TASK_SERVICE_GRPC_PORT] == '53061'
            assert resolved[TASK_SERVICE_GRPC_PORT] != str(container_port)
            assert resolved[AUDIO_SERVICE_GRPC_PORT] == '50054'

    def test_probe_takes_priority_over_constants_but_not_remote_env(self):
        resolved = resolve_test_default_ports(
            environ={},
            remote_values={
                AUDIO_SERVICE_GRPC_PORT: '15052',
                TASK_SERVICE_GRPC_PORT: '15361',
            },
            published_ports={50052: 50054, 51061: 53061},
        )
        assert resolved == {
            AUDIO_SERVICE_GRPC_PORT: '15052',
            TASK_SERVICE_GRPC_PORT: '15361',
        }

    def test_explicit_process_env_is_not_overridden(self):
        env = {
            AUDIO_SERVICE_GRPC_PORT: '15054',
            TASK_SERVICE_GRPC_PORT: '16061',
        }
        before = dict(env)
        resolved = apply_test_default_ports(
            environ=env,
            remote_values={},
            published_ports={50052: 50054, 51061: 53061},
        )
        assert resolved == {}
        assert env == before

    def test_only_missing_key_is_injected(self):
        env = {AUDIO_SERVICE_GRPC_PORT: '15054'}
        resolved = apply_test_default_ports(
            environ=env,
            remote_values={},
            published_ports={50052: 50054, 51061: 53061},
        )
        assert resolved == {TASK_SERVICE_GRPC_PORT: '53061'}
        assert env[AUDIO_SERVICE_GRPC_PORT] == '15054'
        assert env[TASK_SERVICE_GRPC_PORT] == '53061'

    def test_blank_env_is_treated_as_missing(self):
        env = {AUDIO_SERVICE_GRPC_PORT: '  ', TASK_SERVICE_GRPC_PORT: ''}
        resolved = apply_test_default_ports(
            environ=env, remote_values={}, published_ports={})
        assert env[AUDIO_SERVICE_GRPC_PORT] == '50054'
        assert env[TASK_SERVICE_GRPC_PORT] == '53061'
        assert resolved == {
            AUDIO_SERVICE_GRPC_PORT: '50054',
            TASK_SERVICE_GRPC_PORT: '53061',
        }


_PROBE_SCRIPT = (
    "import json, os, sys\n"
    "import tests.conftest\n"
    "from shared.infrastructure.config import BaseConfig\n"
    "print(json.dumps({\n"
    "    'audio_env': os.environ.get('AUDIO_SERVICE_GRPC_PORT'),\n"
    "    'task_env': os.environ.get('TASK_SERVICE_GRPC_PORT'),\n"
    "    'audio_cfg': BaseConfig.AUDIO_SERVICE_GRPC_PORT,\n"
    "    'task_cfg': BaseConfig.TASK_SERVICE_GRPC_PORT,\n"
    "}))\n"
)


class TestConftestInjectionInSubprocess:
    """真实 conftest 顶层注入：子进程导入 conftest 后 BaseConfig 已冻结为测试口径。"""

    def _run_probe(self, **overrides):
        import json

        result = subprocess.run(
            [sys.executable, '-c', _PROBE_SCRIPT],
            cwd=PROJECT_ROOT,
            env=_clean_env(**overrides),
            capture_output=True, text=True, encoding='utf-8', errors='replace',
            timeout=60,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        lines = [line for line in result.stdout.strip().splitlines() if line.strip()]
        return json.loads(lines[-1])

    def test_no_explicit_env_injects_50054_and_53061(self):
        got = self._run_probe()
        assert got['audio_env'] == '50054'
        assert got['task_env'] == '53061'
        assert got['audio_cfg'] == 50054
        assert got['task_cfg'] == 53061

    def test_explicit_env_is_respected(self):
        got = self._run_probe(
            AUDIO_SERVICE_GRPC_PORT='15054',
            TASK_SERVICE_GRPC_PORT='16061',
        )
        assert got['audio_env'] == '15054'
        assert got['task_env'] == '16061'
        assert got['audio_cfg'] == 15054
        assert got['task_cfg'] == 16061


class TestXdistWorkerInjection:
    """xdist worker 进程同样拿到测试默认端口（覆盖 -n 并行回归）。"""

    def test_xdist_worker_gets_default_ports(self):
        if os.environ.get(_PROBE_ENV_MARKER) == '1':
            # 在子进程 pytest 的 xdist worker 内执行
            assert os.environ.get('PYTEST_XDIST_WORKER'), '应在 xdist worker 进程内'
            assert os.environ.get(AUDIO_SERVICE_GRPC_PORT) == '50054'
            assert os.environ.get(TASK_SERVICE_GRPC_PORT) == '53061'
            from shared.infrastructure.config import BaseConfig
            assert BaseConfig.AUDIO_SERVICE_GRPC_PORT == 50054
            assert BaseConfig.TASK_SERVICE_GRPC_PORT == 53061
            return

        env = _clean_env(**{_PROBE_ENV_MARKER: '1'})
        result = subprocess.run(
            [sys.executable, '-m', 'pytest',
             f'{__file__}::TestXdistWorkerInjection::test_xdist_worker_gets_default_ports',
             '-n', '2', '-q', '--strict-markers', '-p', 'no:cacheprovider'],
            cwd=PROJECT_ROOT,
            env=env,
            capture_output=True, text=True, encoding='utf-8', errors='replace',
            timeout=180,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert '1 passed' in result.stdout, result.stdout + result.stderr
