# -*- coding: utf-8 -*-
"""测试数据 API 客户端（真实网关，RSA-OAEP 登录口径）。

只用于：
- 为 E2E 用例创建唯一前缀（qa_e2e_<run_id>_*）的测试数据并在结束时清理；
- 校验清理后的残留；
- 读取列表辅助断言。

不直接改数据库；不删除/修改任何非本 run 前缀的既有业务数据。
"""
from __future__ import annotations

import base64
import re
import time

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

_HTTP = dict(timeout=60, trust_env=False)


class ApiError(RuntimeError):
    def __init__(self, status, message):
        self.status = status
        self.message = str(message)[:300]
        super().__init__(f'HTTP {status}: {self.message}')


class ApiClient:
    def __init__(self, api_url: str):
        self.api_url = api_url.rstrip('/')
        self.token = ''
        self.user = {}

    # ── 认证 ──────────────────────────────────────────────
    def _encryption_key(self) -> dict:
        r = httpx.get(f'{self.api_url}/api/v1/auth/login/encryption-key', **_HTTP)
        r.raise_for_status()
        doc = r.json()
        # 契约：扁平 {enabled, kid, public_key, fallback}
        if 'public_key' not in doc:
            raise ApiError(200, 'encryption-key 响应缺少 public_key（扁平契约）')
        return doc

    @staticmethod
    def _encrypt(password: str, key_doc: dict) -> dict:
        key = serialization.load_pem_public_key(key_doc['public_key'].encode())
        ct = key.encrypt(
            password.encode(),
            padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),
                         algorithm=hashes.SHA256(), label=None),
        )
        return {
            'password_encrypted': base64.b64encode(ct).decode(),
            'encryption_key_id': key_doc['kid'],
        }

    def login(self, username: str, password: str) -> dict:
        body = {'username': username, **self._encrypt(password, self._encryption_key())}
        r = httpx.post(f'{self.api_url}/api/v1/auth/login', json=body, **_HTTP)
        if r.status_code != 200:
            raise ApiError(r.status_code, '登录失败（凭据错误或服务不可用）')
        data = r.json() or {}
        token = data.get('access_token') or ''
        if not token:
            raise ApiError(200, '登录响应缺少 access_token')
        self.token = token
        self.user = data.get('user') or {}
        return data

    def _headers(self):
        return {'Authorization': f'Bearer {self.token}'} if self.token else {}

    # ── 通用请求 ──────────────────────────────────────────
    def request(self, method: str, path: str, json_body=None, params=None):
        url = path if path.startswith('http') else f'{self.api_url}/api/v1{path}'
        idempotent_write = (method.upper() == 'DELETE' or '/favorite' in path
                            or '/purge' in path or '/restore' in path)
        attempts = 3 if (method.upper() == 'GET' or idempotent_write) else 1
        last_exc = None
        for _ in range(attempts):
            try:
                r = httpx.request(method, url, json=json_body, params=params,
                                  headers=self._headers(), **_HTTP)
                break
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                continue
        else:
            raise ApiError(0, f'网关请求超时/中断: {last_exc}')
        if r.status_code >= 400:
            raise ApiError(r.status_code, r.text)
        if not r.content:
            return {}
        try:
            return r.json()
        except ValueError:
            return {}

    # ── 任务 ──────────────────────────────────────────────
    def create_task(self, name: str, description: str = '',
                    case_ids=None, visibility: str = 'shared') -> dict:
        body = {
            'name': name,
            'description': description,
            'case_ids': list(case_ids or []),
            'visibility': visibility,
        }
        res = self.request('POST', '/tasks', json_body=body)
        data = res.get('data') if isinstance(res, dict) else None
        if not isinstance(data, dict) or not data.get('id'):
            raise ApiError(200, f'创建任务响应缺少 id: {str(res)[:200]}')
        return data

    def delete_task_hard(self, task_id) -> None:
        """软删 + 彻底删除（回收站清理）；对已删除任务容错。"""
        if task_id is None:
            return
        for method, path in (('DELETE', f'/tasks/{task_id}'),
                             ('DELETE', f'/tasks/{task_id}/purge')):
            try:
                self.request(method, path)
            except ApiError:
                pass

    def _get_retry(self, url: str, params=None, attempts: int = 3):
        last = None
        for _ in range(attempts):
            try:
                return httpx.get(url, params=params, headers=self._headers(), **_HTTP)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last = exc
                time.sleep(0.5)
        raise ApiError(0, f'网关 GET 超时/中断: {last}')

    def _collect_all(self, url: str, params: dict, label: str,
                     max_pages: int = 100) -> list[dict]:
        """翻页收集全部列表项（避免单页 100 上限漏检）；非 200 直接抛错。"""
        out, page = [], 1
        while True:
            q = dict(params)
            q['page'] = page
            r = self._get_retry(url, params=q)
            if r.status_code != 200:
                raise ApiError(r.status_code, f'查询{label}失败: {r.text[:200]}')
            data = (r.json() or {}).get('data') or {}
            out.extend(data.get('items') or [])
            pages = int(data.get('pages') or 1)
            if page >= pages or page >= max_pages:
                break
            page += 1
        return out

    def find_tasks(self, search: str, per_page: int = 100,
                   deleted: bool = False) -> list[dict]:
        """按名称搜索任务；deleted=True 查回收站软删行（GET /tasks?deleted=true）。"""
        url = f'{self.api_url}/api/v1/tasks'
        params = {'per_page': per_page, 'search': search}
        if deleted:
            params['deleted'] = 'true'
        items = self._collect_all(url, params, '任务列表')
        return [i for i in items if search in (i.get('name') or '')]

    # ── 用例 ──────────────────────────────────────────────
    def create_case(self, name: str, group_id: str, algorithm_type: str = 'voice_llm',
                    description: str = '', tags=None) -> dict:
        body = {
            'name': name,
            'description': description,
            'group_id': group_id,
            'algorithm_type': algorithm_type,
            'tags': list(tags or []),
            'config': {'rounds': []},
            'visibility': 'shared',
        }
        res = self.request('POST', '/testcases', json_body=body)
        data = res.get('data') if isinstance(res, dict) else None
        if not isinstance(data, dict) or not data.get('id'):
            raise ApiError(200, f'创建用例响应缺少 id: {str(res)[:200]}')
        return data

    def delete_case_hard(self, case_id) -> bool:
        """逻辑删除 → 彻底删除；对不存在的用例容错。"""
        if not case_id:
            return False
        ok = False
        try:
            self.request('DELETE', f'/testcases/{case_id}')
            ok = True
        except ApiError:
            pass
        try:
            self.request('DELETE', f'/testcases/{case_id}/purge')
            ok = True
        except ApiError:
            pass
        return ok

    def find_cases(self, keyword: str, per_page: int = 100,
                   deleted: bool = False) -> list[dict]:
        """按关键字搜索用例；deleted=True 查回收站软删行（only_deleted=true）。"""
        url = f'{self.api_url}/api/v1/testcases'
        params = {'per_page': per_page, 'keyword': keyword}
        if deleted:
            params['only_deleted'] = 'true'
        items = self._collect_all(url, params, '用例列表')
        return [i for i in items if keyword in (i.get('name') or '')]

    def favorite_case(self, case_id, on: bool = True) -> None:
        method = 'POST' if on else 'DELETE'
        self.request(method, f'/testcases/{case_id}/favorite')

    # ── 标签 ──────────────────────────────────────────────
    def create_tag(self, name: str, description: str = '', color: str | None = None) -> dict:
        body = {'name': name, 'description': description}
        if color:
            body['color'] = color
        res = self.request('POST', '/tags', json_body=body)
        data = res.get('data') if isinstance(res, dict) else None
        if not isinstance(data, dict) or not data.get('id'):
            raise ApiError(200, f'创建标签响应缺少 id: {str(res)[:200]}')
        return data

    def delete_tag(self, tag_id) -> bool:
        if not tag_id:
            return False
        try:
            self.request('DELETE', f'/tags/{tag_id}')
            return True
        except ApiError:
            return False

    def find_tags_with_prefix(self, prefix: str) -> list[dict]:
        out, page = [], 1
        while True:
            res = self.request('GET', '/tags?page=%d&per_page=100' % page)
            data = res.get('data') if isinstance(res, dict) else res
            out.extend((data or {}).get('items') or [])
            pages = int((data or {}).get('pages') or 1)
            if page >= pages or page >= 100:
                break
            page += 1
        return [t for t in out if (t.get('name') or '').startswith(prefix)]

    # ── 报告 ──────────────────────────────────────────────
    def find_reports(self, keyword: str, per_page: int = 100,
                     deleted: bool = False) -> list[dict]:
        """按关键字查报告；deleted=True 查回收站（GET /reports?deleted=true）。"""
        url = f'{self.api_url}/api/v1/reports'
        params = {'per_page': per_page, 'keyword': keyword}
        if deleted:
            params['deleted'] = 'true'
        items = self._collect_all(url, params, '报告列表')
        return [i for i in items if keyword in (i.get('name') or '')
                or keyword in (i.get('task_name') or '')]

    def generate_task_report(self, task_id, name: str | None = None,
                             description: str = '') -> dict:
        body = {'task_id': int(task_id), 'ai_analysis': False}
        if name:
            body['name'] = name
        if description:
            body['description'] = description
        return self.request('POST', '/reports/generate-task', json_body=body)

    def get_report_by_task(self, task_id):
        try:
            return self.request('GET', f'/reports/by_task/{task_id}')
        except ApiError as exc:
            if exc.status == 404:
                return None
            raise

    def get_report(self, report_id):
        try:
            return self.request('GET', f'/reports/{report_id}')
        except ApiError as exc:
            if exc.status == 404:
                return None
            raise

    def publish_report(self, report_id):
        return self.request('POST', f'/reports/{report_id}/publish')

    def delete_report_hard(self, report_id) -> bool:
        if not report_id:
            return False
        ok = False
        try:
            self.request('DELETE', f'/reports/{report_id}')
            ok = True
        except ApiError:
            pass
        try:
            self.request('DELETE', f'/reports/{report_id}/purge')
            ok = True
        except ApiError:
            pass
        return ok

    # ── 分组 ──────────────────────────────────────────────
    def create_group(self, name: str, description: str = '',
                     algorithm_type: str = 'voice_llm') -> dict:
        res = self.request('POST', '/groups', json_body={
            'name': name, 'description': description, 'algorithm_type': algorithm_type,
        })
        data = res.get('data') if isinstance(res, dict) else None
        if not isinstance(data, dict) or not data.get('id'):
            raise ApiError(200, f'创建分组响应缺少 id: {str(res)[:200]}')
        return data

    def list_groups(self) -> list[dict]:
        """全部分页的有效分组。

        注意：后端 GET /groups 恒过滤 deleted=false（only_deleted 仅影响用例计数
        统计），无法据此检出软删分组行；软删分组残留不能依靠本接口统计。
        """
        out, page = [], 1
        while True:
            res = self.request('GET', '/groups?page=%d&per_page=100' % page)
            data = res.get('data') if isinstance(res, dict) else res
            out.extend((data or {}).get('items') or [])
            pages = int((data or {}).get('pages') or 1)
            if page >= pages or page >= 100:
                break
            page += 1
        return out

    def delete_group(self, group_id) -> bool:
        try:
            self.request('DELETE', f'/groups/{group_id}')
            return True
        except ApiError:
            return False

    def find_groups_with_prefix(self, prefix: str) -> list[dict]:
        return [g for g in self.list_groups()
                if (g.get('name') or '').startswith(prefix)]

    # ── 本 run 数据清理 ───────────────────────────────────
    def cleanup_prefix(self, prefix: str, extra_task_ids=None, extra_case_ids=None) -> dict:
        """清理本 run 前缀的任务/用例/标签/分组/报告，并核对可检出的残留。

        - 任务/用例/报告同时清理 active 与 deleted=true（软删未 purge）行并复查残留；
        - groups/tags 的软删行**无法经 API 检出**（后端 DELETE 仅软删：GET /groups
          恒过滤 deleted=false、only_deleted 仅影响用例计数统计；GET /tags 无
          deleted/only_deleted 参数，且均无 purge 端点），因此不写假 0 字段，
          在 `soft_deleted_undetectable` 中如实说明；active 分组/标签残留仍断言为 0；
        - 查询失败直接抛错不静默归零。
        """
        report = {
            'tasks_deleted': 0, 'cases_deleted': 0, 'tags_deleted': 0,
            'groups_deleted': 0, 'warnings': [],
        }
        seen_tasks = set()
        for tid in (extra_task_ids or []):
            if tid and tid not in seen_tasks:
                seen_tasks.add(tid)
                self.delete_task_hard(tid)
                report['tasks_deleted'] += 1
        # active + 回收站（软删未 purge）都尝试彻底清理
        for deleted in (False, True):
            for t in self.find_tasks(prefix, deleted=deleted):
                tid = t.get('id')
                if tid and tid not in seen_tasks:
                    seen_tasks.add(tid)
                    self.delete_task_hard(tid)
                    report['tasks_deleted'] += 1
        seen_cases = set()
        for cid in (extra_case_ids or []):
            if cid and cid not in seen_cases:
                seen_cases.add(cid)
                self.delete_case_hard(cid)
                report['cases_deleted'] += 1
        for deleted in (False, True):
            for c in self.find_cases(prefix, deleted=deleted):
                cid = c.get('id')
                if cid and cid not in seen_cases:
                    seen_cases.add(cid)
                    self.delete_case_hard(cid)
                    report['cases_deleted'] += 1
        for tag in self.find_tags_with_prefix(prefix):
            if self.delete_tag(tag.get('id')):
                report['tags_deleted'] += 1
            else:
                report['warnings'].append(f"标签删除失败: {tag.get('id')}")
        for g in self.find_groups_with_prefix(prefix):
            if self.delete_group(g.get('id')):
                report['groups_deleted'] += 1
            else:
                report['warnings'].append(f"分组删除失败: {g.get('id')}")
        seen_reports = set()
        for deleted in (False, True):
            for rp in self.find_reports(prefix, deleted=deleted):
                rid = rp.get('id')
                if rid and rid not in seen_reports:
                    seen_reports.add(rid)
                    if self.delete_report_hard(rid):
                        report['reports_deleted'] = report.get('reports_deleted', 0) + 1
        report['residue'] = {
            'tasks_active': len(self.find_tasks(prefix)),
            'tasks_deleted': len(self.find_tasks(prefix, deleted=True)),
            'cases_active': len(self.find_cases(prefix)),
            'cases_deleted': len(self.find_cases(prefix, deleted=True)),
            'groups_active': len(self.find_groups_with_prefix(prefix)),
            'tags_active': len(self.find_tags_with_prefix(prefix)),
            'reports_active': len(self.find_reports(prefix)),
            'reports_deleted': len(self.find_reports(prefix, deleted=True)),
        }
        report['soft_deleted_undetectable'] = {
            'groups': (
                'API 不可检出：后端 DELETE /groups 仅软删，GET /groups 恒过滤 '
                'deleted=false（only_deleted 仅影响用例计数统计），无 purge/列表端点；'
                '软删行仍保留在 DB'
            ),
            'tags': (
                'API 不可检出：后端 DELETE /tags 为软删，GET /tags 无 '
                'deleted/only_deleted 参数；软删行仍保留在 DB'
            ),
        }
        return report

def extract_tokens_from_storage_state(state) -> list[str]:
    """从 Playwright storage_state 中提取 token 用于脱敏（不输出其值）。"""
    tokens = []
    try:
        for origin in (state or {}).get('origins') or []:
            for item in origin.get('localStorage') or []:
                name = item.get('name') or ''
                val = item.get('value') or ''
                if re.search(r'token', name, re.I) and str(val) != '':
                    tokens.append(str(val))
    except Exception:
        pass
    return tokens
