# -*- coding: utf-8 -*-
"""INT-453 启动守卫（stack.py 入口）单元防线。

旧 run_all.py 的 `_assert_not_shared_db()` 随启动入口迁移至 stack.py 时
漏移植：--test-db 只切 POSTGRES_DB、未显式 --test-db 仍会直连共享业务库。
本文件锁定等价语义：
- 目标库为共享业务库 intelligent_audio_test 且未显式 --test-db /
  --allow-shared-db 时启动入口拒绝（非 0，零进程零写入）；
- 显式 --test-db（或等价环境变量 IAT_TEST_DB=1 / 测试库名
  POSTGRES_DB=intelligent_audio_test_test）放行并切隔离库；
- --allow-shared-db / IAT_ALLOW_SHARED_DB=1 显式放行真实库栈（默认仍拒绝）；
- 守卫覆盖 up 与 restart 启动目标；down/status 等非启动命令不受影响；
- run_stack._load_env_file 不覆盖进程环境显式 POSTGRES_DB（--test-db 生效前提）；
- docker/run_stack.py up 直调同样受共享守卫保护（--test-db/--allow-shared-db/env）。
"""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

from shared.utils import db_guard

import pytest

os.environ.setdefault('OSS_ACCESS_KEY', 'test')
os.environ.setdefault('OSS_SECRET_KEY', 'test')

import stack  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SHARED = 'intelligent_audio_test'
ISOLATED = 'intelligent_audio_test_test'


_ENV_KEYS = ('POSTGRES_DB', 'DATABASE_URL', 'IAT_TEST_DB', 'IAT_ALLOW_SHARED_DB')


@pytest.fixture(autouse=True)
def _isolate_guard_env(monkeypatch):
    """隔离进程环境 / .env / remote.env / docker 探测，保证默认口径=共享库。"""
    originals = {key: os.environ.get(key) for key in _ENV_KEYS}
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(stack.control, '_dotenv', lambda: {})
    monkeypatch.setattr(stack.control, 'REMOTE_VALUES', {})
    monkeypatch.setattr(stack.control, 'DEFAULT_DB_NAME', SHARED)
    monkeypatch.setattr(stack.control, 'HAS_DOCKER', True)
    monkeypatch.setattr(stack, '_read_dotenv_values', lambda path: {})
    # 防止任何用例误触真实启停/隧道/docker
    monkeypatch.setattr(stack, '_docker', _boom('docker'))
    monkeypatch.setattr(stack, '_tunnel', _boom('tunnel'))
    yield
    # cmd_up/cmd_restart 会直接写 os.environ['POSTGRES_DB']：用例后恢复，
    # 避免污染同进程后续测试（尤其 conftest 的 DATABASE_URL 基线）。
    for key, value in originals.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _boom(name):
    def _fail(*args, **kwargs):
        raise AssertionError(f'守卫拒绝前不应调用 {name}: {args!r}')
    return _fail


class _FakeHostControl:
    """记录宿主服务启停调用，默认全部成功。"""

    def __init__(self):
        self.calls: list[tuple] = []

    def start_device(self):
        self.calls.append(('start_device',))
        return True, '[ok] device'

    def start_audio(self, mode='real', check_timeout=60.0):
        self.calls.append(('start_audio', mode, check_timeout))
        return True, '[ok] audio'

    def start_e2e(self):
        self.calls.append(('start_e2e',))
        return True, '[ok] e2e'

    def stop_device(self):
        self.calls.append(('stop_device',))
        return True, '[ok] stop device'

    def stop_audio(self, cooldown=8.0, timeout=90.0):
        self.calls.append(('stop_audio',))
        return True, '[ok] stop audio'

    def stop_e2e(self):
        self.calls.append(('stop_e2e',))
        return True, '[ok] stop e2e'


def _install_fake_host(monkeypatch):
    fake = _FakeHostControl()
    for name in ('start_device', 'start_audio', 'start_e2e',
                 'stop_device', 'stop_audio', 'stop_e2e'):
        monkeypatch.setattr(stack.control, name, getattr(fake, name))
    return fake


def _up_args(**overrides):
    values = dict(build=False, no_docker=True, no_host=False, audio_mode='real',
                  check_timeout=1.0, test_db=False, allow_shared_db=False,
                  tunnel=False)
    values.update(overrides)
    return type('Args', (), values)()


def _restart_args(target='host', **overrides):
    values = dict(target=target, audio_mode='real', check_timeout=1.0,
                  test_db=False, allow_shared_db=False)
    values.update(overrides)
    return type('Args', (), values)()


# ---------------------------------------------------------------- 守卫纯逻辑

class TestGuardAssert:
    def test_shared_business_db_rejected_without_test_db(self):
        with pytest.raises(RuntimeError, match='INT-453 启动守卫') as exc:
            stack._assert_not_shared_db()
        msg = str(exc.value)
        assert SHARED in msg and '--test-db' in msg and ISOLATED in msg
        assert '零进程零写入' in msg

    def test_explicit_shared_postgres_db_rejected(self, monkeypatch):
        monkeypatch.setenv('POSTGRES_DB', SHARED)
        with pytest.raises(RuntimeError, match='INT-453 启动守卫'):
            stack._assert_not_shared_db()

    def test_driver_modified_shared_url_rejected(self, monkeypatch):
        monkeypatch.setenv(
            'DATABASE_URL', f'postgresql+psycopg2://u:p@localhost:5432/{SHARED}')
        with pytest.raises(RuntimeError, match='INT-453 启动守卫'):
            stack._assert_not_shared_db()

    def test_isolated_test_db_name_allowed(self, monkeypatch):
        monkeypatch.setenv('POSTGRES_DB', ISOLATED)
        stack._assert_not_shared_db()  # 不抛即通过

    def test_isolated_test_db_url_env_allowed(self, monkeypatch):
        monkeypatch.setenv(
            'DATABASE_URL', f'postgresql://u:p@localhost:5432/{ISOLATED}')
        stack._assert_not_shared_db()

    def test_test_db_flag_resolves_isolated_even_if_env_shared(self, monkeypatch):
        monkeypatch.setenv('POSTGRES_DB', SHARED)
        names = stack._resolve_startup_db_names(test_db=True)
        assert names == [ISOLATED]
        stack._assert_not_shared_db(names)

    def test_others_non_shared_db_allowed(self, monkeypatch):
        monkeypatch.setenv('POSTGRES_DB', 'intelligent_audio_test_scratch')
        stack._assert_not_shared_db()

    def test_allow_shared_db_flag_allows_and_logs(self, capsys):
        stack._assert_not_shared_db([SHARED], allow_shared_db=True)
        out = capsys.readouterr().out
        assert '[GUARD]' in out and SHARED in out

    def test_allow_shared_db_env_flag_allows(self, monkeypatch, capsys):
        monkeypatch.setenv('IAT_ALLOW_SHARED_DB', '1')
        stack._assert_not_shared_db()
        assert '[GUARD]' in capsys.readouterr().out

    def test_remote_env_shared_url_overrides_host_target(self, monkeypatch):
        monkeypatch.setattr(stack.control, 'REMOTE_VALUES', {
            'DATABASE_URL': f'postgresql://u:p@127.0.0.1:5433/{SHARED}'})
        with pytest.raises(RuntimeError, match='INT-453 启动守卫'):
            stack._assert_not_shared_db(
                stack._resolve_startup_db_names(test_db=True, compose=False, host=True))

    def test_dotenv_test_db_name_allowed(self, monkeypatch):
        monkeypatch.setattr(stack.control, '_dotenv', lambda: {'POSTGRES_DB': ISOLATED})
        stack._assert_not_shared_db()


# ---------------------------------------------------------------- cmd_up

class TestCmdUpGuard:
    def test_shared_db_rejected_zero_process(self, monkeypatch, capsys):
        fake = _install_fake_host(monkeypatch)
        rc = stack.cmd_up(_up_args())
        assert rc == 1
        assert fake.calls == []
        out = capsys.readouterr().out
        assert '[abort] INT-453 启动守卫' in out
        assert '--test-db' in out and ISOLATED in out
        assert 'POSTGRES_DB' not in os.environ or os.environ['POSTGRES_DB'] != ISOLATED

    def test_explicit_test_db_allowed_and_switches_postgres_db(self, monkeypatch, capsys):
        fake = _install_fake_host(monkeypatch)
        rc = stack.cmd_up(_up_args(test_db=True))
        assert rc == 0
        assert os.environ['POSTGRES_DB'] == ISOLATED
        assert [c[0] for c in fake.calls] == ['start_device', 'start_audio', 'start_e2e']
        assert ISOLATED in capsys.readouterr().out

    def test_env_test_db_name_allowed(self, monkeypatch):
        monkeypatch.setenv('POSTGRES_DB', ISOLATED)
        fake = _install_fake_host(monkeypatch)
        assert stack.cmd_up(_up_args()) == 0
        assert os.environ['POSTGRES_DB'] == ISOLATED
        assert fake.calls

    def test_env_test_db_flag_allowed_and_switches(self, monkeypatch):
        monkeypatch.setenv('IAT_TEST_DB', '1')
        fake = _install_fake_host(monkeypatch)
        assert stack.cmd_up(_up_args()) == 0
        assert os.environ['POSTGRES_DB'] == ISOLATED
        assert fake.calls

    def test_env_database_url_isolated_syncs_postgres_db(self, monkeypatch):
        monkeypatch.setenv(
            'DATABASE_URL', f'postgresql://u:p@localhost:5432/{ISOLATED}')
        fake = _install_fake_host(monkeypatch)
        assert stack.cmd_up(_up_args()) == 0
        assert os.environ['POSTGRES_DB'] == ISOLATED
        assert fake.calls

    def test_allow_shared_db_flag_allowed(self, monkeypatch, capsys):
        fake = _install_fake_host(monkeypatch)
        assert stack.cmd_up(_up_args(allow_shared_db=True)) == 0
        assert fake.calls
        assert '[GUARD]' in capsys.readouterr().out

    def test_allow_shared_db_env_allowed(self, monkeypatch):
        monkeypatch.setenv('IAT_ALLOW_SHARED_DB', 'true')
        fake = _install_fake_host(monkeypatch)
        assert stack.cmd_up(_up_args()) == 0
        assert fake.calls

    def test_noop_up_flags_still_guarded(self):
        assert stack.main(['up', '--no-docker', '--no-host']) == 1
        assert stack.main(['up', '--no-docker', '--no-host', '--test-db']) == 0

    def test_remote_env_allow_shared_value_allows(self, monkeypatch, capsys):
        # 方案甲 autostart.ps1 红线资产保持原样：执行机经 remote.env 放行
        monkeypatch.setattr(stack.control, 'REMOTE_VALUES',
                            {'IAT_ALLOW_SHARED_DB': '1'})
        fake = _install_fake_host(monkeypatch)
        assert stack.cmd_up(_up_args()) == 0
        assert fake.calls
        assert '[GUARD]' in capsys.readouterr().out

    def test_process_env_false_overrides_remote_env_allow(self, monkeypatch, capsys):
        monkeypatch.setattr(stack.control, 'REMOTE_VALUES',
                            {'IAT_ALLOW_SHARED_DB': '1'})
        monkeypatch.setenv('IAT_ALLOW_SHARED_DB', '0')
        with pytest.raises(RuntimeError, match='INT-453 启动守卫'):
            stack._assert_not_shared_db()
        fake = _install_fake_host(monkeypatch)
        assert stack.cmd_up(_up_args()) == 1
        assert fake.calls == []
        assert '[abort] INT-453 启动守卫' in capsys.readouterr().out

    def test_remote_env_allow_shared_value_allows_restart(self, monkeypatch):
        monkeypatch.setattr(stack.control, 'REMOTE_VALUES',
                            {'IAT_ALLOW_SHARED_DB': '1'})
        fake = _install_fake_host(monkeypatch)
        assert stack.cmd_restart(_restart_args('host')) == 0
        assert 'start_device' in [c[0] for c in fake.calls]


# ---------------------------------------------------------------- cmd_restart

class TestCmdRestartGuard:
    def test_restart_host_shared_rejected_before_stop_or_start(self, monkeypatch, capsys):
        fake = _install_fake_host(monkeypatch)
        rc = stack.cmd_restart(_restart_args('host'))
        assert rc == 1
        assert fake.calls == []
        assert '[abort] INT-453 启动守卫' in capsys.readouterr().out

    def test_restart_all_shared_rejected_before_docker_down(self, monkeypatch):
        fake = _install_fake_host(monkeypatch)
        docker_calls = []
        monkeypatch.setattr(stack, '_docker', lambda args: docker_calls.append(args) or 0)
        rc = stack.cmd_restart(_restart_args('all'))
        assert rc == 1
        assert fake.calls == [] and docker_calls == []

    def test_restart_host_test_db_allowed_and_switches(self, monkeypatch):
        fake = _install_fake_host(monkeypatch)
        rc = stack.cmd_restart(_restart_args('host', test_db=True))
        assert rc == 0
        assert os.environ['POSTGRES_DB'] == ISOLATED
        assert 'start_device' in [c[0] for c in fake.calls]
        assert 'start_e2e' in [c[0] for c in fake.calls]

    def test_restart_tunnel_not_blocked(self, monkeypatch):
        monkeypatch.setattr(stack, 'cmd_tunnel', lambda args: 0)
        assert stack.cmd_restart(_restart_args('tunnel')) == 0

    def test_non_startup_commands_not_blocked(self, monkeypatch):
        # down 不连库、不启动服务：共享库配置下仍返回 0
        assert stack.main(['down', '--no-docker', '--no-host']) == 0


# ---------------------------------------------------------------- CLI 子进程

class TestCliSubprocess:
    def _run(self, extra_env, *argv):
        env = {k: v for k, v in os.environ.items()
               if k not in ('POSTGRES_DB', 'DATABASE_URL',
                            'IAT_TEST_DB', 'IAT_ALLOW_SHARED_DB')}
        env.update(extra_env)
        env['PYTHONUTF8'] = '1'
        return subprocess.run(
            [sys.executable, str(PROJECT_ROOT / 'stack.py'), *argv],
            cwd=str(PROJECT_ROOT), env=env, capture_output=True, text=True,
            encoding='utf-8', errors='replace', timeout=60)

    def test_cli_rejects_shared_with_nonzero_exit_and_hint(self):
        result = self._run({'POSTGRES_DB': SHARED},
                           'up', '--no-docker', '--no-host')
        output = (result.stdout or '') + (result.stderr or '')
        assert result.returncode != 0
        assert 'INT-453 启动守卫' in output
        assert '--test-db' in output and ISOLATED in output
        assert 'Traceback' not in output

    def test_cli_allows_test_db_env(self):
        result = self._run({'POSTGRES_DB': ISOLATED},
                           'up', '--no-docker', '--no-host')
        assert result.returncode == 0, result.stdout + result.stderr

    def test_cli_allows_allow_shared_db_flag(self):
        result = self._run({'POSTGRES_DB': SHARED},
                           'up', '--no-docker', '--no-host', '--allow-shared-db')
        assert result.returncode == 0
        assert '[GUARD]' in result.stdout


# ---------------------------------------------------------------- run_stack 优先级

class TestRunStackEnvPrecedence:
    def _load_module(self):
        path = PROJECT_ROOT / 'docker' / 'run_stack.py'
        spec = importlib.util.spec_from_file_location('_run_stack_int453', path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def _write_env(self, path: Path, value: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'POSTGRES_DB={value}\n', encoding='utf-8')

    def test_explicit_process_postgres_db_wins_over_docker_env(self, tmp_path, monkeypatch):
        mod = self._load_module()
        self._write_env(tmp_path / '.env', SHARED)
        self._write_env(tmp_path / 'docker' / '.env', SHARED)
        monkeypatch.setattr(mod, 'BASE_DIR', str(tmp_path))
        for key in ('POSTGRES_DB',):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv('POSTGRES_DB', ISOLATED)
        mod._load_env_file()
        assert os.environ['POSTGRES_DB'] == ISOLATED

    def test_docker_env_overrides_root_env_when_shell_absent(self, tmp_path, monkeypatch):
        mod = self._load_module()
        self._write_env(tmp_path / '.env', 'root_db')
        self._write_env(tmp_path / 'docker' / '.env', 'docker_db')
        monkeypatch.setattr(mod, 'BASE_DIR', str(tmp_path))
        monkeypatch.delenv('POSTGRES_DB', raising=False)
        try:
            mod._load_env_file()
            assert os.environ['POSTGRES_DB'] == 'docker_db'
        finally:
            os.environ.pop('POSTGRES_DB', None)


# ---------------------------------------------------------------- 共享模块与 run_stack 守卫

class TestSharedDbGuardModule:
    def test_module_rejects_shared_and_allows_isolated(self, monkeypatch):
        monkeypatch.delenv('IAT_ALLOW_SHARED_DB', raising=False)
        with pytest.raises(RuntimeError, match='INT-453 启动守卫'):
            db_guard.assert_not_shared_db([SHARED])
        db_guard.assert_not_shared_db([ISOLATED])
        db_guard.assert_not_shared_db(['another_dev_db'])

    def test_module_allow_flag_and_env(self, monkeypatch, capsys):
        db_guard.assert_not_shared_db([SHARED], allow_shared_db=True)
        assert '[GUARD]' in capsys.readouterr().out
        monkeypatch.setenv('IAT_ALLOW_SHARED_DB', '1')
        db_guard.assert_not_shared_db([SHARED])
        assert '[GUARD]' in capsys.readouterr().out

    def test_allow_shared_remote_values_and_process_env_precedence(self, monkeypatch, capsys):
        assert db_guard.allow_shared_requested(
            False, environ={},
            remote_values={'IAT_ALLOW_SHARED_DB': '1'}) is True
        # 进程环境显式 false 覆盖 remote.env 的 true
        assert db_guard.allow_shared_requested(
            False, environ={'IAT_ALLOW_SHARED_DB': '0'},
            remote_values={'IAT_ALLOW_SHARED_DB': '1'}) is False
        # 进程环境 true 优先于 remote.env false；CLI true 最高
        assert db_guard.allow_shared_requested(
            False, environ={'IAT_ALLOW_SHARED_DB': '1'},
            remote_values={'IAT_ALLOW_SHARED_DB': '0'}) is True
        assert db_guard.allow_shared_requested(
            True, environ={'IAT_ALLOW_SHARED_DB': '0'}, remote_values={}) is True
        # 空串/未设置回落 remote.env
        assert db_guard.allow_shared_requested(
            False, environ={'IAT_ALLOW_SHARED_DB': '  '},
            remote_values={'IAT_ALLOW_SHARED_DB': '1'}) is True
        # assert_not_shared_db 透传 remote_values
        db_guard.assert_not_shared_db(
            [SHARED], environ={},
            remote_values={'IAT_ALLOW_SHARED_DB': '1'})
        assert '[GUARD]' in capsys.readouterr().out

    def test_module_with_database_name_preserves_host_port_and_query(self):
        url = ('postgresql+psycopg2://u:p@106.54.49.79:5433/'
               'intelligent_audio_test?sslmode=require')
        new_url = db_guard.with_database_name(url, ISOLATED)
        assert new_url == ('postgresql+psycopg2://u:p@106.54.49.79:5433/'
                           f'{ISOLATED}?sslmode=require')
        with pytest.raises(ValueError, match='非 Postgres'):
            db_guard.with_database_name('sqlite:///tmp.db', ISOLATED)


class TestRunStackUpGuard:
    def _load(self, monkeypatch):
        path = PROJECT_ROOT / 'docker' / 'run_stack.py'
        spec = importlib.util.spec_from_file_location('_run_stack_guard_test', path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        calls = []
        monkeypatch.setattr(mod, '_compose', lambda *args: calls.append(args) or 0)
        monkeypatch.setattr(mod, '_read_env_file', lambda path: {})
        monkeypatch.setattr(mod, '_require_auth_mode', lambda: None)
        return mod, calls

    def _args(self, **overrides):
        values = dict(build=False, test_db=False, allow_shared_db=False)
        values.update(overrides)
        return type('Args', (), values)()

    def test_run_stack_up_shared_rejected_zero_compose(self, monkeypatch, capsys):
        mod, calls = self._load(monkeypatch)
        rc = mod.cmd_up(self._args())
        assert rc == 1
        assert calls == []
        out = capsys.readouterr().out
        assert '[abort] INT-453 启动守卫' in out and '--test-db' in out

    def test_run_stack_up_test_db_flag_allowed(self, monkeypatch):
        mod, calls = self._load(monkeypatch)
        assert mod.cmd_up(self._args(test_db=True)) == 0
        assert os.environ['POSTGRES_DB'] == ISOLATED
        assert calls and calls[0][0] == 'up'

    def test_run_stack_up_test_db_env_allowed(self, monkeypatch):
        monkeypatch.setenv('IAT_TEST_DB', '1')
        mod, calls = self._load(monkeypatch)
        assert mod.cmd_up(self._args()) == 0
        assert os.environ['POSTGRES_DB'] == ISOLATED
        assert calls

    def test_run_stack_up_isolated_postgres_db_env_allowed(self, monkeypatch):
        monkeypatch.setenv('POSTGRES_DB', ISOLATED)
        mod, calls = self._load(monkeypatch)
        assert mod.cmd_up(self._args()) == 0
        assert calls

    def test_run_stack_up_allow_shared_flag_and_env(self, monkeypatch, capsys):
        mod, calls = self._load(monkeypatch)
        assert mod.cmd_up(self._args(allow_shared_db=True)) == 0
        assert calls and '[GUARD]' in capsys.readouterr().out
        calls.clear()
        monkeypatch.setenv('IAT_ALLOW_SHARED_DB', '1')
        assert mod.cmd_up(self._args()) == 0
        assert calls and '[GUARD]' in capsys.readouterr().out

    def test_run_stack_cli_rejects_shared_before_auth(self):
        env = {k: v for k, v in os.environ.items()
               if k not in ('POSTGRES_DB', 'DATABASE_URL',
                            'IAT_TEST_DB', 'IAT_ALLOW_SHARED_DB', 'AUTH_MODE')}
        env['POSTGRES_DB'] = SHARED
        env['PYTHONUTF8'] = '1'
        result = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / 'docker' / 'run_stack.py'), 'up'],
            cwd=str(PROJECT_ROOT), env=env, capture_output=True, text=True,
            encoding='utf-8', errors='replace', timeout=60)
        output = (result.stdout or '') + (result.stderr or '')
        assert result.returncode == 1
        assert 'INT-453 启动守卫' in output and '--test-db' in output
        assert 'compose' not in output.lower()
