# -*- coding: utf-8 -*-
"""宿主服务控制脚本 control.py 的形态判定与端口回退回归。

锁定本次缺陷（宿主数据面 audio_service 地址被解析到本机 audio_agent 50052）：
- remote.env 存在但本机有 Docker 时不再误判为执行机形态（仍解析 compose 发布口）；
- 无 Docker 的真执行机保持原行为，兼容既有 remote.env 的 tunnel / direct 两种形态；
- 显式开关 IAT_EXECUTOR_MODE（进程环境或 remote.env 内）优先；
- AUDIO_SERVICE_GRPC_PORT 回退到数据面默认口 50054，绝不回落到 agent 50052；
- 同函数内 TASK_SERVICE_GRPC_PORT 等不再泄漏仓库 .env 的容器内口 51061；
- 数据面端点自环到本机 agent 时明确报错。
"""
import os

import pytest

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

from scripts.host_services import control

_RELEVANT_KEYS = (
    'AUDIO_SERVICE_HOST', 'AUDIO_SERVICE_GRPC_PORT',
    'AUDIO_AGENT_HOST', 'AUDIO_AGENT_GRPC_PORT',
    'DEVICE_SERVICE_HOST', 'DEVICE_SERVICE_GRPC_PORT',
    'E2E_TEST_SERVICE_GRPC_PORT',
    'TASK_SERVICE_GRPC_PORT', 'ALGORITHM_SERVICE_GRPC_PORT',
    'REPORT_SERVICE_GRPC_PORT', 'AUTH_SERVICE_GRPC_PORT',
    'EVALUATION_SERVICE_GRPC_PORT', 'API_TEST_SERVICE_GRPC_PORT',
    'API_ADAPTER_SERVICE_GRPC_PORT', 'TRANSFER_AGENT_GRPC_PORT',
    'DATABASE_URL', 'REDIS_URL', 'STORAGE_SERVER_FETCH_URL',
)


@pytest.fixture
def isolated_host_env(monkeypatch):
    """隔离 host_env 的进程环境/.env/remote.env/compose 解析，单测不依赖本机 docker。"""
    for key in _RELEVANT_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(control, '_dotenv', lambda: {})
    monkeypatch.setattr(control, 'REMOTE_VALUES', {})
    monkeypatch.setattr(control, 'CONNECT_MODE', 'tunnel')
    monkeypatch.setattr(control, 'SERVER_HOST', '')
    monkeypatch.setattr(control, 'published_ports',
                        lambda: {50052: 50054, 51061: 53061})
    return monkeypatch


# ------------------------------------------------------------ 执行机形态判定

def test_executor_mode_false_when_stale_remote_env_but_docker_available():
    """缺陷场景：方案乙本机 Docker 主栈残留 remote.env → 不应判执行机。"""
    assert control.resolve_executor_mode(
        environ={}, remote_values={}, remote_env_exists=True,
        docker_available=True) is False


def test_executor_mode_true_on_real_executor_without_docker():
    """兼容既有真执行机：无 Docker + 存在 remote.env，无需新增标记。"""
    assert control.resolve_executor_mode(
        environ={}, remote_values={}, remote_env_exists=True,
        docker_available=False) is True


def test_executor_mode_false_without_remote_env_or_docker():
    assert control.resolve_executor_mode(
        environ={}, remote_values={}, remote_env_exists=False,
        docker_available=False) is False
    assert control.resolve_executor_mode(
        environ={}, remote_values={}, remote_env_exists=False,
        docker_available=True) is False


def test_executor_mode_process_env_switch_takes_precedence():
    assert control.resolve_executor_mode(
        environ={'IAT_EXECUTOR_MODE': 'true'}, remote_values={},
        remote_env_exists=False, docker_available=True) is True
    assert control.resolve_executor_mode(
        environ={'IAT_EXECUTOR_MODE': '0'}, remote_values={},
        remote_env_exists=True, docker_available=False) is False


def test_executor_mode_remote_env_marker_overrides_docker_presence():
    assert control.resolve_executor_mode(
        environ={}, remote_values={'IAT_EXECUTOR_MODE': '1'},
        remote_env_exists=True, docker_available=True) is True
    assert control.resolve_executor_mode(
        environ={}, remote_values={'IAT_EXECUTOR_MODE': 'off'},
        remote_env_exists=True, docker_available=False) is False


def test_executor_mode_process_env_precedes_remote_env_marker():
    assert control.resolve_executor_mode(
        environ={'IAT_EXECUTOR_MODE': 'false'},
        remote_values={'IAT_EXECUTOR_MODE': 'true'},
        remote_env_exists=True, docker_available=True) is False


def test_executor_mode_invalid_switch_raises():
    with pytest.raises(ValueError):
        control.resolve_executor_mode(
            environ={'IAT_EXECUTOR_MODE': 'maybe'},
            remote_values={}, remote_env_exists=False, docker_available=True)


# ------------------------------------------------------------ gRPC 端口解析

def test_resolve_grpc_env_ports_prefers_compose_published_ports():
    resolved = control.resolve_grpc_env_ports({51061: 53061, 51067: 53067})
    assert resolved['TASK_SERVICE_GRPC_PORT'] == '53061'
    assert resolved['ALGORITHM_SERVICE_GRPC_PORT'] == '53067'


def test_resolve_grpc_env_ports_fallback_uses_host_ports_not_container_ports():
    resolved = control.resolve_grpc_env_ports({})
    # 同函数内其他服务：不再泄漏容器内口 51061/51067
    assert resolved['TASK_SERVICE_GRPC_PORT'] == '53061'
    assert resolved['ALGORITHM_SERVICE_GRPC_PORT'] == '53067'


def test_resolve_audio_service_port_prefers_compose_and_falls_back():
    assert control.resolve_audio_service_port({50052: 50054}) == 50054
    assert control.resolve_audio_service_port({50052: 53052}) == 53052
    # 解析不到：独立数据面默认口 50054，绝不回退 agent 口 50052
    assert control.resolve_audio_service_port({}) == control.AUDIO_DATA_PLANE_PORT
    assert control.resolve_audio_service_port({}) == 50054
    assert control.resolve_audio_service_port({}) != control.AUDIO_PORT


# ------------------------------------------------------------ host_env 集成

def test_host_env_uses_compose_published_data_plane_port(isolated_host_env):
    env = control.host_env()
    assert env['AUDIO_SERVICE_HOST'] == '127.0.0.1'
    assert env['AUDIO_SERVICE_GRPC_PORT'] == '50054'
    assert env['AUDIO_AGENT_HOST'] == '127.0.0.1'
    assert env['AUDIO_AGENT_GRPC_PORT'] == '50052'
    assert env['TASK_SERVICE_GRPC_PORT'] == '53061'
    assert env['AUDIO_SERVICE_GRPC_PORT'] != env['AUDIO_AGENT_GRPC_PORT']


def test_host_env_follows_compose_override_audio_port(isolated_host_env):
    """开发栈 docker/.env 可覆盖 AUDIO_SERVICE_PUBLISHED_PORT（如 53052）。"""
    isolated_host_env.setattr(control, 'published_ports', lambda: {50052: 53052})
    env = control.host_env()
    assert env['AUDIO_SERVICE_GRPC_PORT'] == '53052'
    assert env['AUDIO_AGENT_GRPC_PORT'] == '50052'


def test_host_env_fallback_ignores_dotenv_container_ports(isolated_host_env):
    """compose 解析不到时：回退独立数据面口 50054，且不让 root .env 的 51061 泄漏。"""
    isolated_host_env.setattr(control, 'published_ports', lambda: {})
    isolated_host_env.setattr(control, '_dotenv', lambda: {
        'AUDIO_SERVICE_GRPC_PORT': '50052',
        'TASK_SERVICE_GRPC_PORT': '51061',
        'ALGORITHM_SERVICE_GRPC_PORT': '51067',
    })
    env = control.host_env()
    assert env['AUDIO_SERVICE_GRPC_PORT'] == '50054'
    assert env['AUDIO_AGENT_GRPC_PORT'] == '50052'
    assert env['AUDIO_SERVICE_GRPC_PORT'] != env['AUDIO_AGENT_GRPC_PORT']
    assert not (env['AUDIO_SERVICE_HOST'] in ('127.0.0.1', '0.0.0.0')
                and env['AUDIO_SERVICE_GRPC_PORT'] == '50052')
    assert env['TASK_SERVICE_GRPC_PORT'] == '53061'
    assert env['ALGORITHM_SERVICE_GRPC_PORT'] == '53067'


def test_host_env_rejects_self_loop_when_compose_maps_audio_to_agent_port(
        isolated_host_env):
    isolated_host_env.setattr(control, 'published_ports', lambda: {50052: 50052})
    with pytest.raises(RuntimeError, match='audio_agent'):
        control.host_env()


def test_host_env_rejects_self_loop_from_remote_env(isolated_host_env):
    isolated_host_env.setattr(control, 'published_ports', lambda: {})
    isolated_host_env.setattr(control, 'REMOTE_VALUES', {
        'AUDIO_SERVICE_HOST': '127.0.0.1',
        'AUDIO_SERVICE_GRPC_PORT': '50052',
    })
    with pytest.raises(RuntimeError, match='自环'):
        control.host_env()


# ------------------------------------------------ 执行机 tunnel / direct 兼容

def test_executor_tunnel_remote_env_profile_preserved(isolated_host_env):
    isolated_host_env.setattr(control, 'published_ports', lambda: {})
    isolated_host_env.setattr(control, 'CONNECT_MODE', 'tunnel')
    isolated_host_env.setattr(control, 'REMOTE_VALUES', {
        'DATABASE_URL': 'postgresql://u:p@127.0.0.1:5433/intelligent_audio_test',
        'REDIS_URL': 'redis://127.0.0.1:6379',
        'TASK_SERVICE_HOST': '127.0.0.1',
        'TASK_SERVICE_GRPC_PORT': '15361',
        'AUDIO_SERVICE_HOST': '127.0.0.1',
        'AUDIO_SERVICE_GRPC_PORT': '15052',
        'STORAGE_SERVER_FETCH_URL': 'http://127.0.0.1:15443',
    })
    env = control.host_env()
    # 隧道形态不改写主机，remote.env 显式端口覆盖回退默认
    assert env['DATABASE_URL'] == (
        'postgresql://u:p@127.0.0.1:5433/intelligent_audio_test')
    assert env['TASK_SERVICE_HOST'] == '127.0.0.1'
    assert env['TASK_SERVICE_GRPC_PORT'] == '15361'
    assert env['AUDIO_SERVICE_HOST'] == '127.0.0.1'
    assert env['AUDIO_SERVICE_GRPC_PORT'] == '15052'
    assert env['AUDIO_AGENT_GRPC_PORT'] == '50052'
    assert env['STORAGE_SERVER_FETCH_URL'] == 'http://127.0.0.1:15443'


def test_executor_direct_remote_env_rewrites_data_plane_only(isolated_host_env):
    isolated_host_env.setattr(control, 'published_ports', lambda: {})
    isolated_host_env.setattr(control, 'CONNECT_MODE', 'direct')
    isolated_host_env.setattr(control, 'SERVER_HOST', '106.54.49.79')
    isolated_host_env.setattr(control, 'REMOTE_VALUES', {
        'DATABASE_URL': 'postgresql://u:p@127.0.0.1:5433/intelligent_audio_test',
        'REDIS_URL': 'redis://127.0.0.1:6379',
        'TASK_SERVICE_HOST': '127.0.0.1',
        'TASK_SERVICE_GRPC_PORT': '53061',
        'AUDIO_SERVICE_HOST': '106.54.49.79',
        'AUDIO_SERVICE_GRPC_PORT': '50052',
    })
    env = control.host_env()
    # 数据面端点改写为服务器地址，端口不做换算
    assert env['DATABASE_URL'] == (
        'postgresql://u:p@106.54.49.79:5433/intelligent_audio_test')
    assert env['TASK_SERVICE_HOST'] == '106.54.49.79'
    assert env['TASK_SERVICE_GRPC_PORT'] == '53061'
    # audio_service 发布口不参与直连改写；远端主机 + 50052 属合法配置，不判自环
    assert env['AUDIO_SERVICE_HOST'] == '106.54.49.79'
    assert env['AUDIO_SERVICE_GRPC_PORT'] == '50052'
    assert env['AUDIO_AGENT_HOST'] == '127.0.0.1'
    assert env['AUDIO_AGENT_GRPC_PORT'] == '50052'


def test_executor_direct_rejects_loopback_audio_agent_self_loop(isolated_host_env):
    """直连执行机若把数据面留在本机回环 50052，仍应明确报错（本机 agent 占该口）。"""
    isolated_host_env.setattr(control, 'published_ports', lambda: {})
    isolated_host_env.setattr(control, 'CONNECT_MODE', 'direct')
    isolated_host_env.setattr(control, 'SERVER_HOST', '106.54.49.79')
    isolated_host_env.setattr(control, 'REMOTE_VALUES', {
        'AUDIO_SERVICE_HOST': '127.0.0.1',
        'AUDIO_SERVICE_GRPC_PORT': '50052',
    })
    with pytest.raises(RuntimeError, match='自环'):
        control.host_env()
