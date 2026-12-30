# -*- coding: utf-8 -*-
"""测试进程默认 gRPC 端口注入（pytest 主进程与 xdist worker 共用）。

背景：``shared.infrastructure.config.BaseConfig`` 的 gRPC 端口类属性在首次导入时
冻结，未显式配置时取 ``shared/config/service_ports.py`` 的注册值——那里是
「服务自身监听/容器内」口径：``AUDIO_SERVICE_GRPC_PORT=50052``（宿主机上该口是
audio_agent 硬件面，数据面 RPC 会报 Method not implemented）、
``TASK_SERVICE_GRPC_PORT=51061``（宿主机发布口是 53061）。宿主 pytest 进程
若默认使用这组端口，就会在全量回归时把 ListAudios / StreamAudioByPath 等数据面
调用打到 audio_agent，刷出大量 NotImplementedError。

本模块在 conftest 顶层（先于 shared 配置首次导入）为测试进程补默认端口：
1. 进程环境显式值（shell/CI 注入）优先，不覆盖；
2. ``logs/host_services/remote.env`` 显式值（执行机 / 本机主栈口径）次之；
3. 复用 ``scripts.host_services.control.published_ports()`` 探测 docker compose
   宿主发布口（开发栈口径）；探测失败（无 docker / 无 docker/.env）不阻断；
4. 常量兜底：audio 数据面 50054、task 53061。

探测值守卫：audio 探测口绝不写回 50052（宿主 audio_agent 硬件面端口），task 探测口
若仍是容器内口 51061（或 51xxx 段）同样丢弃并回落 53061。

执行机口径：远程/隧道的 gRPC 端口必须通过进程环境或 ``logs/host_services/remote.env``
显式给出；若 ``remote.env`` 未显式给出这两个端口且探测不到本机 compose 发布口，会落到
本机开发栈常量 50054/53061（不是执行机隧道口），执行机需在 ``remote.env`` 显式给这两口。
"""
from __future__ import annotations

import os

AUDIO_SERVICE_GRPC_PORT = 'AUDIO_SERVICE_GRPC_PORT'
TASK_SERVICE_GRPC_PORT = 'TASK_SERVICE_GRPC_PORT'

# compose 容器内端口（published_ports() 的 key）
AUDIO_SERVICE_CONTAINER_PORT = 50052
TASK_SERVICE_CONTAINER_PORT = 51061
# 宿主 audio_agent 硬件面端口：数据面默认值不得落到该口
AUDIO_AGENT_PORT = 50052
# 容器内 gRPC 端口段（51000-51999）：task 探测值落在此段说明未映射到宿主发布口
CONTAINER_GRPC_PORT_MIN = 51000
CONTAINER_GRPC_PORT_MAX = 51999

DEFAULT_TEST_AUDIO_GRPC_PORT = '50054'
DEFAULT_TEST_TASK_GRPC_PORT = '53061'

_PORT_SPECS = (
    (AUDIO_SERVICE_GRPC_PORT, AUDIO_SERVICE_CONTAINER_PORT,
     DEFAULT_TEST_AUDIO_GRPC_PORT),
    (TASK_SERVICE_GRPC_PORT, TASK_SERVICE_CONTAINER_PORT,
     DEFAULT_TEST_TASK_GRPC_PORT),
)


def _clean(value) -> str:
    return '' if value is None else str(value).strip()


def _load_control():
    """惰性导入宿主服务控制模块；导入失败按探测不可用处理。"""
    try:
        from scripts.host_services import control
        return control
    except Exception:
        return None


def _probe_published_ports(control) -> dict:
    """探测 compose 宿主发布口；任何失败（无 docker / compose 配置不可解析）返回 {}。"""
    if control is None:
        return {}
    try:
        return dict(control.published_ports() or {})
    except Exception:
        return {}


def resolve_test_default_ports(*, environ=None, remote_values=None,
                               published_ports=None) -> dict:
    """计算需要注入的默认端口映射（纯函数，不修改入参、不做 I/O 副作用）。

    优先级：进程环境显式值（已存在则不进入结果）> remote.env 显式值 >
    compose 发布口探测 > 常量兜底。``remote_values`` / ``published_ports``
    仅在未传入时触碰 control 模块，便于单测完全隔离本机 docker 与 remote.env。
    """
    env = os.environ if environ is None else environ
    unresolved = [
        spec for spec in _PORT_SPECS if not _clean(env.get(spec[0]))
    ]
    if not unresolved:
        return {}

    control = None
    if remote_values is None or published_ports is None:
        control = _load_control()
    if remote_values is None:
        remote_values = (
            getattr(control, 'REMOTE_VALUES', {}) if control is not None else {})

    resolved: dict = {}
    for key, _container_port, _fallback in unresolved:
        remote_val = _clean((remote_values or {}).get(key))
        if remote_val:
            resolved[key] = remote_val

    missing_probe = [spec for spec in unresolved if spec[0] not in resolved]
    if missing_probe:
        if published_ports is None:
            if control is None:
                control = _load_control()
            published = _probe_published_ports(control)
        else:
            published = published_ports or {}
        for key, container_port, fallback in missing_probe:
            probed = ''
            if isinstance(published, dict):
                probed = _clean(published.get(container_port))
            if probed:
                try:
                    probed_port = int(probed)
                except ValueError:
                    probed = ''
                else:
                    # 数据面默认口绝不落到宿主 audio_agent 的 50052；
                    # task 探测值仍为容器内口 51061 / 51xxx 段时视为未发布，回落 53061
                    if (key == AUDIO_SERVICE_GRPC_PORT
                            and probed_port == AUDIO_AGENT_PORT):
                        probed = ''
                    elif (key == TASK_SERVICE_GRPC_PORT
                          and (probed_port == TASK_SERVICE_CONTAINER_PORT
                               or CONTAINER_GRPC_PORT_MIN <= probed_port
                               <= CONTAINER_GRPC_PORT_MAX)):
                        probed = ''
                    else:
                        probed = str(probed_port)
            resolved[key] = probed or fallback
    return resolved


def apply_test_default_ports(environ=None, *, remote_values=None,
                             published_ports=None) -> dict:
    """把解析出的默认端口写入测试进程环境（仅补缺省位，不覆盖显式值）。"""
    env = os.environ if environ is None else environ
    resolved = resolve_test_default_ports(
        environ=env,
        remote_values=remote_values,
        published_ports=published_ports,
    )
    for key, value in resolved.items():
        env[key] = value
    return resolved
