# -*- coding: utf-8 -*-
"""MCP 工具构造与参数 → REST 解析纯函数（从 mcp_registry.py 拆出，行为不变）。"""
from __future__ import annotations

from typing import List


def _tool(name: str, description: str, input_schema: dict, permissions: List[str],
          method: str, path: str, path_params: List[str] = None,
          query_params: List[str] = None) -> dict:
    """构造一个工具注册项并做字段校验。"""
    schema = {
        'type': 'object',
        'properties': dict(input_schema),
        'additionalProperties': True,
    }
    if input_schema:
        required = [k for k, v in input_schema.items()
                    if isinstance(v, dict) and v.get('required')]
        if required:
            schema['required'] = required
    return {
        'name': name,
        'description': description,
        'inputSchema': schema,
        'permissions': list(permissions or []),
        'method': method.upper(),
        'path': path,
        'path_params': list(path_params or []),
        'query_params': list(query_params or []),
    }


def _str(desc: str, required: bool = False, enum: List[str] = None) -> dict:
    return {'type': 'string', 'description': desc, 'required': required,
            'enum': enum}


def _int(desc: str, required: bool = False) -> dict:
    return {'type': 'integer', 'description': desc, 'required': required}


def _bool(desc: str, required: bool = False) -> dict:
    return {'type': 'boolean', 'description': desc, 'required': required}


def build_path(tool: dict, args: dict) -> str:
    """按工具定义拼目标路径：路径占位符替换 + 查询串（不含网关基址）。

    GET/DELETE：剩余参数全部进查询串；
    其他方法：仅 ``query_params`` 声明进查询串，其余进 body（见 build_body）。
    """
    path = tool['path']
    path_params = set(tool['path_params'])
    for name in path_params:
        if name in args and args[name] is not None:
            path = path.replace('{%s}' % name, str(args[name]))
    query_args = {}
    if tool['method'] == 'GET':
        for name, value in args.items():
            if name not in path_params and value is not None:
                query_args[name] = value
    else:
        for name in tool['query_params']:
            if name in args and args[name] is not None:
                query_args[name] = args[name]
    if query_args:
        import urllib.parse
        qs = urllib.parse.urlencode(
            {k: (str(v) if not isinstance(v, (list, tuple)) else v)
             for k, v in query_args.items()}, doseq=True)
        path = f'{path}?{qs}'
    return path


def build_body(tool: dict, args: dict) -> dict | None:
    """POST/PUT/PATCH body：剩余参数（非路径、非显式查询）进 JSON body。

    arguments 里显式 ``body`` 字段直接作为整个 body（覆盖其余参数），
    便于透传复杂嵌套结构。GET/DELETE 返回 None。
    """
    if tool['method'] == 'GET':
        return None
    if 'body' in args and isinstance(args['body'], dict):
        return args['body']
    path_params = set(tool['path_params'])
    query_params = set(tool['query_params'])
    body = {k: v for k, v in args.items()
            if k not in path_params and k not in query_params and v is not None}
    return body or None
