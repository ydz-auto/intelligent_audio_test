# -*- coding: utf-8 -*-
"""浏览器护栏：P0–P3 事件采集 + 页面 DOM 审计 + 失败取证（脱敏）。

P0 零容忍：未捕获 pageerror、白屏、ErrorBoundary、HTTP 5xx
P1 零容忍：非预期 4xx、请求失败、RBAC 数据泄漏
P2 门禁：console.error、破图、脏文本、未翻译硬编码英文、嵌套 <main>、严重对比度
P3 记录不阻塞：横向滚动溢出、弹窗裁切、移动端点击热区 < 44px

所有写入日志/产物的文本都会先做凭据脱敏（密码、Bearer Token、access_token）。
"""
from __future__ import annotations

import json
import os
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse, parse_qsl, urlunparse, urlencode

from .config import _sec_guard
from .known_issues import classify_known

# ── 页面 DOM 审计 JS ────────────────────────────────────────
DIRTY_TEXT_JS = r"""
() => {
  const pats = [
    ['NaN', /\bNaN\b/],
    ['undefined', /\bundefined\b/],
    ['Invalid Date', /\bInvalid\s+Date\b/],
    ['[object Object]', /\[object Object\]/],
    ['???', /\?\?\?/],
    ['用户#id', /用户#\d+/],
  ];
  const out = [];
  const text = (document.body && document.body.innerText) || '';
  for (const line of text.split(/\n+/)) {
    const t = line.trim();
    if (!t) continue;
    for (const [name, re] of pats) {
      if (re.test(t) && out.length < 12) out.push({pattern: name, sample: t.slice(0, 100)});
    }
  }
  return out;
}
"""

BROKEN_IMAGES_JS = r"""
() => {
  const out = [];
  for (const img of document.querySelectorAll('img')) {
    const src = img.getAttribute('src') || '';
    if (!src) continue;
    const r = img.getBoundingClientRect();
    const s = getComputedStyle(img);
    if (s.display === 'none' || s.visibility === 'hidden' || r.width === 0 || r.height === 0) continue;
    if (img.complete && img.naturalWidth === 0) {
      out.push({src: src.split('?')[0].slice(0, 160), alt: (img.getAttribute('alt') || '').slice(0, 40)});
    }
  }
  return out.slice(0, 10);
}
"""

UNTRANSLATED_JS = r"""
() => {
  // 全中文平台：只扫描通用 UI 词（产品专有名词如 API/Agent/Benchmark/SPL/JSON 不在列表内）
  const words = ['Toggle Sidebar','Close','Cancel','Submit','Save','Delete','Edit','Search',
    'Settings','Loading','Sign in','Sign out','Log in','Log out','Welcome','Username',
    'Password','Menu','Open','Back','Next','Previous','Refresh','Confirm','Reset','Apply',
    'Export','Import','Upload','Download','Details','View','Create','Add','Remove',
    'Actions','Status','Name','Description','Type','All','None','More','Home','Profile',
    'Logout','Login','Required','Optional','Total'];
  const re = new RegExp('\\b(' + words.map(w => w.replace(/ /g, '\\s+')).join('|') + ')\\b');
  const out = [];
  const seen = new Set();
  function check(txt, where) {
    const t = (txt || '').trim();
    if (!t) return;
    const m = t.match(re);
    if (!m) return;
    const key = where + '|' + m[0];
    if (seen.has(key)) return;
    seen.add(key);
    out.push({where, word: m[0], sample: t.slice(0, 80)});
  }
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let n;
  while ((n = walker.nextNode())) {
    const el = n.parentElement;
    if (!el || ['SCRIPT', 'STYLE', 'NOSCRIPT'].includes(el.tagName)) continue;
    const s = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    if (s.display === 'none' || s.visibility === 'hidden' || r.width === 0 || r.height === 0) continue;
    check(n.nodeValue, 'text');
  }
  for (const el of document.querySelectorAll('[aria-label],[title],[placeholder]')) {
    for (const a of ['aria-label', 'title', 'placeholder']) check(el.getAttribute(a), a);
  }
  return out;
}
"""

NESTED_MAIN_JS = r"""
() => {
  const mains = [...document.querySelectorAll('main')];
  const describe = (m) => ({
    slot: m.getAttribute('data-slot') || '',
    cls: (m.className || '').toString().slice(0, 80),
    nested: !!m.parentElement && !!m.parentElement.closest('main'),
  });
  return {count: mains.length, nested: !!document.querySelector('main main'), items: mains.map(describe)};
}
"""

OVERFLOW_JS = r"""
() => {
  const de = document.documentElement;
  const body = document.body;
  const inner = window.innerWidth;
  const docScroll = Math.max(de.scrollWidth, body ? body.scrollWidth : 0);
  const bodyScroll = body ? body.scrollWidth : 0;
  const bodyClient = body ? body.clientWidth : 0;
  return {
    innerWidth: inner,
    docScrollWidth: de.scrollWidth,
    bodyScrollWidth: bodyScroll,
    bodyClientWidth: bodyClient,
    overflowing: docScroll > inner + 4,
  };
}
"""

TOUCH_TARGETS_JS = r"""
() => {
  const out = [];
  for (const el of document.querySelectorAll('header button, header a, main button, main a, [role=button]')) {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    if (r.width === 0 || r.height === 0 || s.visibility === 'hidden' || s.display === 'none') continue;
    if (el.closest('[aria-hidden="true"]')) continue;
    if (r.width < 44 || r.height < 44) {
      out.push({
        label: ((el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || '').trim() || el.tagName).slice(0, 24),
        w: Math.round(r.width), h: Math.round(r.height),
      });
    }
  }
  return {count: out.length, samples: out.slice(0, 12)};
}
"""

DIALOG_AUDIT_JS = r"""
() => {
  const vw = window.innerWidth, vh = window.innerHeight;
  const out = [];
  for (const el of document.querySelectorAll('[role=dialog], [role=alertdialog]')) {
    const s = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    if (s.display === 'none' || s.visibility === 'hidden' || r.width === 0 || r.height === 0) continue;
    const clipped = r.left < -1 || r.right > vw + 1 || r.top < -1 || r.bottom > vh + 1;
    const sw = el.scrollWidth, cw = el.clientWidth;
    out.push({
      slot: el.getAttribute('data-slot') || '', role: el.getAttribute('role'),
      left: Math.round(r.left), top: Math.round(r.top),
      width: Math.round(r.width), height: Math.round(r.height),
      right: Math.round(r.right), bottom: Math.round(r.bottom),
      vw, vh, clipped, scrollWidth: sw, clientWidth: cw,
      horizontalOverflow: sw > cw + 2,
      textHead: (el.innerText || '').replace(/\s+/g, ' ').slice(0, 80),
    });
  }
  return out;
}
"""

CONTRAST_AUDIT_JS = r"""
() => {
  function parse(c) {
    const m = (c || '').match(/rgba?\(([\d.]+),\s*([\d.]+),\s*([\d.]+)(?:,\s*([\d.]+))?\)/);
    return m ? [+m[1], +m[2], +m[3], m[4] === undefined ? 1 : +m[4]] : null;
  }
  function lum(rgb) {
    const a = rgb.slice(0, 3).map(v => {
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * a[0] + 0.7152 * a[1] + 0.0722 * a[2];
  }
  function ratio(f, b) {
    const l1 = lum(f), l2 = lum(b);
    const hi = Math.max(l1, l2), lo = Math.min(l1, l2);
    return (hi + 0.05) / (lo + 0.05);
  }
  function bgOf(el) {
    let e = el, h = 0;
    while (e && h < 15) {
      const s = getComputedStyle(e);
      if (s.backgroundImage && s.backgroundImage !== 'none') return null;
      const c = parse(s.backgroundColor);
      if (c && c[3] >= 0.9) return c;
      e = e.parentElement;
      h++;
    }
    const html = parse(getComputedStyle(document.documentElement).backgroundColor);
    if (html && html[3] >= 0.9) return html;
    const body = parse(getComputedStyle(document.body).backgroundColor);
    if (body && body[3] >= 0.9) return body;
    return [255, 255, 255, 1];
  }
  function visible(el) {
    const s = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && +s.opacity > 0.05
      && r.width > 0 && r.height > 0 && !el.closest('[aria-hidden="true"]');
  }
  const out = [];
  const uniq = new Set();
  const seen = new Set();
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let n;
  while ((n = walker.nextNode())) {
    const t = (n.nodeValue || '').trim();
    if (t.length < 2) continue;
    const el = n.parentElement;
    if (!el || seen.has(el)) continue;
    seen.add(el);
    if (['SCRIPT', 'STYLE', 'NOSCRIPT', 'OPTION'].includes(el.tagName)) continue;
    if (!visible(el)) continue;
    if (el.closest('button[disabled], [aria-disabled="true"], .sr-only, [class*="sr-only"]')) continue;
    let grad = false, e = el, h = 0;
    while (e && h < 5) {
      const s = getComputedStyle(e);
      if (s.backgroundImage && s.backgroundImage !== 'none') { grad = true; break; }
      if (['BUTTON', 'A'].includes(e.tagName)) {
        const bc = parse(s.backgroundColor);
        if (bc && bc[3] > 0.1 && bc[3] < 0.9) { grad = true; break; }
      }
      e = e.parentElement;
      h++;
    }
    if (grad) continue;
    const s = getComputedStyle(el);
    const fg = parse(s.color);
    if (!fg || fg[3] < 0.8) continue;
    const bg = bgOf(el);
    if (!bg) continue;
    const cr = ratio(fg, bg);
    const fs = parseFloat(s.fontSize);
    const bold = parseInt(s.fontWeight, 10) >= 700;
    const large = fs >= 24 || (fs >= 18.66 && bold);
    const need = large ? 3 : 4.5;
    if (cr < need - 0.05) {
      const key = t.slice(40) + '|' + s.color + '|' + bg.slice(0, 3).join(',');
      if (uniq.has(key)) continue;
      uniq.add(key);
      out.push({
        text: t.slice(0, 40), cr: +cr.toFixed(2), need, fontSize: fs,
        fg: s.color, bg: 'rgb(' + bg.slice(0, 3).join(', ') + ')',
      });
    }
    if (out.length >= 30) break;
  }
  return out;
}
"""

ERROR_BOUNDARY_PATTERNS = (
    '糟糕！出错了',
    '页面资源加载失败，请刷新页面重试',
    '系统维护中',
)

# 后端契约 4xx（前端已优雅降级，不视为缺陷）：
# - 任务无报告时按设计返回 404，前端静默不渲染报告区；
# - 历史任务引用已不存在用户时 GET /auth/users/{id} 返回 404，前端归约为「未知用户」
#   （E2E-KNOWN-004 修复口径）；若页面外露「用户#N」由 DIRTY_TEXT_JS 正向拦截。
CONTRACT_4XX = (
    (re.compile(r'/api/v1/reports/by_task/\d+$'), 404),
    (re.compile(r'/api/v1/auth/users/\d+$'), 404),
)


@dataclass
class Finding:
    severity: str           # P0 / P1 / P2 / P3
    kind: str
    message: str
    detail: dict = field(default_factory=dict)
    context: str = ''
    known_id: str | None = None

    def to_dict(self):
        return {
            'severity': self.severity,
            'kind': self.kind,
            'message': self.message,
            'context': self.context,
            'detail': self.detail,
            'known_id': self.known_id,
        }


def _redact_url(url: str) -> str:
    try:
        p = urlparse(url)
        q = parse_qsl(p.query, keep_blank_values=True)
        safe = []
        for k, v in q:
            if re.search(r'token|password|secret|cookie|key|auth', k, re.I):
                safe.append((k, '[REDACTED]'))
            else:
                safe.append((k, v))
        return urlunparse(p._replace(query=urlencode(safe), fragment=''))
    except Exception:
        return url[:200]


class Guard:
    def __init__(self, page, settings, secrets=None):
        self.page = page
        self.settings = settings
        self.context_label = ''
        # 脱敏集合包含所有非空 secret（不按长度过滤）
        self._secrets = [str(s) for s in (secrets or []) if s is not None and str(s) != '']
        # 被监控的目标 host：回环地址 + 配置的 base/api host（SEC_ALLOW_NON_LOCAL_HOST
        # 显式放宽 host 时仍持续启用 HTTP 护栏，不静默关闭）。
        self._target_hosts = set()
        for u in (getattr(settings, 'base_url', '') or '', getattr(settings, 'api_url', '') or ''):
            try:
                h = (urlparse(u).hostname or '').lower()
                if h:
                    self._target_hosts.add(h)
            except Exception:
                pass
        self._allowed_http = []    # [(compiled pattern, status)]
        self._findings: list[Finding] = []
        self._dedupe = set()
        self._known_cache = set()
        self.events_log = []

        page.on('pageerror', self._on_pageerror)
        page.on('console', self._on_console)
        page.on('response', self._on_response)
        page.on('requestfailed', self._on_requestfailed)

    # ── 凭据脱敏 ──────────────────────────────────────────
    def redact(self, text: str) -> str:
        if text is None:
            return ''
        out = str(text)
        for s in self._secrets:
            out = out.replace(s, '[REDACTED]')
        out = re.sub(r'(Bearer\s+)[A-Za-z0-9._\-+/=]{8,}', r'\1[REDACTED]', out)
        out = re.sub(r'("(?:access_token|refresh_token|token)"\s*:\s*")[^"]{6,}(")',
                     r'\1[REDACTED]\2', out)
        out = re.sub(r'("password(?:_encrypted)?"\s*:\s*")[^"]{4,}(")',
                     r'\1[REDACTED]\2', out)
        return out

    def _local_url(self, url: str) -> bool:
        """URL 是否属于被监控的本栈目标。

        回环判定复用 tests/security/stack_guard.py::is_loopback_url（localhost、
        localhost.localdomain、127.0.0.0/8、::1 等）；同时接受 settings 中配置的目标 host，确保在
        SEC_ALLOW_NON_LOCAL_HOST 放宽 host 的模式下 HTTP 护栏仍生效而非静默关闭。
        """
        try:
            if _sec_guard.is_loopback_url(url):
                return True
            h = (urlparse(url).hostname or '').lower()
            return bool(h) and h in self._target_hosts
        except Exception:
            return False

    # ── 事件处理 ──────────────────────────────────────────
    def _add(self, finding: Finding) -> Finding:
        finding.message = self.redact(finding.message)
        key = (finding.severity, finding.kind, finding.message, finding.context,
               json.dumps(finding.detail, sort_keys=True, ensure_ascii=False, default=str))
        if key in self._dedupe:
            return finding
        self._dedupe.add(key)
        self._findings.append(finding)
        return finding

    def _on_pageerror(self, err):
        msg = str(getattr(err, 'message', err))[:600]
        stack = str(getattr(err, 'stack', '') or '')[:1200]
        self._add(Finding(
            'P0', 'pageerror', f'未捕获异常: {msg}',
            detail={'stack': self.redact(stack)}, context=self.context_label))

    def _on_console(self, msg):
        try:
            if msg.type != 'error':
                return
            text = msg.text or ''
        except Exception:
            return
        if 'Failed to load resource' in text:
            # 浏览器针对 4xx/5xx 资源自动产生，response 处理器已按状态精确归类
            return
        if 'Download the React DevTools' in text:
            return
        if 'ChunkLoadError' in text and '/static/' in text:
            # 本机 Docker 端口转发偶发 reset 静态 chunk（页面重试/渲染由其他断言把关）
            self._add(Finding('P3', 'chunk_load_error', self.redact(text)[:300],
                              detail={'location': self.redact(str(getattr(msg, 'location', ''))[:200])},
                              context=self.context_label))
            return
        self._add(Finding(
            'P2', 'console_error', self.redact(text)[:600],
            detail={'location': self.redact(str(getattr(msg, 'location', ''))[:200])},
            context=self.context_label))

    def _is_allowed_http(self, path: str, status: int) -> bool:
        for pattern, st in self._allowed_http:
            if pattern.search(path) and (st is None or st == status):
                return True
        return False

    def _on_response(self, resp):
        try:
            url = resp.url
            status = resp.status
        except Exception:
            return
        if not self._local_url(url):
            return
        path = urlparse(url).path
        if path.endswith('/favicon.ico'):
            return
        if self._is_allowed_http(path, status):
            return
        if status >= 500:
            self._add(Finding(
                'P0', 'http_5xx', f'HTTP {status} {path}',
                detail={'method': resp.request.method, 'url': _redact_url(url),
                        'status': status},
                context=self.context_label))
            return
        if 400 <= status < 500:
            for pat, st in CONTRACT_4XX:
                if pat.search(path) and status == st:
                    return
            self._add(Finding(
                'P1', 'http_4xx', f'{resp.request.method} {path} -> {status}',
                detail={'method': resp.request.method, 'url': _redact_url(url),
                        'status': status},
                context=self.context_label))

    def _on_requestfailed(self, req):
        try:
            url = req.url
            failure = req.failure or ''
        except Exception:
            return
        if 'ERR_ABORTED' in failure:
            return
        if '/sse/' in url or '/events' in url:
            return
        if not self._local_url(url):
            return
        path = urlparse(url).path
        transient_reset = any(k in failure for k in (
            'ERR_CONNECTION_RESET', 'ERR_NO_BUFFER_SPACE',
            'ERR_CONNECTION_CLOSED', 'ERR_EMPTY_RESPONSE'))
        if transient_reset and (path.startswith('/static/') or path == '/api/v1/home/site'):
            # 本机 Docker Desktop 端口转发偶发传输层 reset（静态 chunk / 站点元信息）；
            # 记为 P3 不阻塞，页面渲染异常/5xx/其他请求失败仍由 P0/P1/P2 捕获。
            self._add(Finding(
                'P3', 'transport_reset', f'{req.method} {path} 传输层重置: {failure}',
                detail={'url': _redact_url(url), 'failure': failure},
                context=self.context_label))
            return
        self._add(Finding(
            'P1', 'request_failed', f'{req.method} {path} 请求失败: {failure}',
            detail={'url': _redact_url(url), 'failure': failure},
            context=self.context_label))

    # ── 测试可用开关 ──────────────────────────────────────
    def allow_http(self, pattern, status=None):
        """登记预期 HTTP 响应（负向用例：401 登录 / 注入 503 等）。"""
        self._allowed_http.append((re.compile(pattern), status))


    def drop_transient_asset_errors(self):
        """导航重试时清除本机 Docker 端口转发偶发 reset 导致的静态 chunk 事件。

        仅清理 `/static/` 的 ERR_CONNECTION_RESET / ChunkLoadError；真实 404/5xx/其他
        请求失败或业务 console 错误不受影响。仅在 goto_page 重新加载前调用。
        """
        kept = []
        for f in self._findings:
            msg = f.message or ''
            static_asset = '/static/' in msg
            transient = (
                f.kind in ('request_failed', 'console_error',
                           'chunk_load_error', 'transport_reset')
                and static_asset
                and ('ERR_CONNECTION_RESET' in msg or 'ChunkLoadError' in msg)
            )
            if not transient:
                kept.append(f)
        self._findings = kept
        self._dedupe.clear()

    def set_context(self, label: str):
        self.context_label = label

    # ── 页面级 DOM 审计 ───────────────────────────────────
    def audit(self, page=None, label: str | None = None, *, contrast=True,
              untranslated=True, touch=True) -> list[Finding]:
        page = page or self.page
        if label:
            self.set_context(label)
        ctx = self.context_label
        before = len(self._findings)

        # P0 白屏 / ErrorBoundary
        try:
            body_text = page.locator('body').inner_text(timeout=8000) or ''
        except Exception:
            body_text = ''
        if len(body_text.strip()) < 12:
            self._add(Finding('P0', 'blank_page', '页面可见文本不足 12 字符（疑似白屏）',
                              detail={'text_len': len(body_text.strip())}, context=ctx))
        for pat in ERROR_BOUNDARY_PATTERNS:
            if pat in body_text:
                self._add(Finding('P0', 'error_boundary', f'命中错误页文案：{pat}',
                                  detail={'pattern': pat}, context=ctx))
                break

        # P2 脏文本
        try:
            dirty = page.evaluate(DIRTY_TEXT_JS) or []
        except Exception:
            dirty = []
        for item in dirty:
            self._add(Finding('P2', 'dirty_text',
                              f'脏文本 {item.get("pattern")}: {item.get("sample")}',
                              detail=item, context=ctx))

        # P2 破图
        try:
            broken = page.evaluate(BROKEN_IMAGES_JS) or []
        except Exception:
            broken = []
        for item in broken:
            self._add(Finding('P2', 'broken_image',
                              f'破图: {item.get("src")} (alt={item.get("alt")})',
                              detail=item, context=ctx))

        # P2 未翻译硬编码英文
        if untranslated:
            try:
                untrans = page.evaluate(UNTRANSLATED_JS) or []
            except Exception:
                untrans = []
            for item in untrans:
                self._add(Finding(
                    'P2', 'untranslated',
                    f'未翻译英文 "{item.get("word")}" ({item.get("where")}): {item.get("sample")}',
                    detail=item, context=ctx))

        # P2 嵌套/重复 main
        try:
            main_info = page.evaluate(NESTED_MAIN_JS) or {}
        except Exception:
            main_info = {}
        if int(main_info.get('count') or 0) > 1 or main_info.get('nested'):
            self._add(Finding(
                'P2', 'nested_main',
                f'页面存在 {main_info.get("count")} 个 <main> 地标'
                + ('（存在嵌套）' if main_info.get('nested') else '（重复主地标）'),
                detail=main_info, context=ctx))

        # P2 严重对比度
        if contrast:
            try:
                low = page.evaluate(CONTRAST_AUDIT_JS) or []
            except Exception:
                low = []
            for item in low:
                self._add(Finding(
                    'P2', 'contrast',
                    f'对比度 {item.get("cr")}:1 < {item.get("need")}:1 '
                    f'「{item.get("text")}」 fg={item.get("fg")} bg={item.get("bg")} {item.get("fontSize")}px',
                    detail=item, context=ctx))

        # P3 横向滚动
        try:
            ov = page.evaluate(OVERFLOW_JS) or {}
        except Exception:
            ov = {}
        if ov.get('overflowing'):
            self._add(Finding(
                'P3', 'horizontal_overflow',
                f'页面横向溢出: scrollWidth={ov.get("docScrollWidth")} > innerWidth={ov.get("innerWidth")}',
                detail=ov, context=ctx))

        # P3 移动端点击热区
        if touch and int(ov.get('innerWidth') or 0) and int(ov.get('innerWidth')) <= 500:
            try:
                tt = page.evaluate(TOUCH_TARGETS_JS) or {}
            except Exception:
                tt = {}
            if int(tt.get('count') or 0) > 0:
                self._add(Finding(
                    'P3', 'touch_target',
                    f'移动端 {tt.get("count")} 个可交互元素热区 < 44×44px',
                    detail=tt, context=ctx))

        return self._findings[before:]

    def audit_dialogs(self, label: str | None = None) -> list[dict]:
        """弹窗契约 P3 检查：视口裁切 / 内部横向溢出。"""
        if label:
            self.set_context(label)
        try:
            dialogs = self.page.evaluate(DIALOG_AUDIT_JS) or []
        except Exception:
            dialogs = []
        for d in dialogs:
            if d.get('clipped'):
                self._add(Finding(
                    'P3', 'dialog_clipped',
                    f'弹窗被视口裁切: {d.get("textHead")}',
                    detail=d, context=self.context_label))
            if d.get('horizontalOverflow'):
                self._add(Finding(
                    'P3', 'dialog_overflow',
                    f'弹窗内部横向溢出: scrollWidth={d.get("scrollWidth")} > clientWidth={d.get("clientWidth")}',
                    detail=d, context=self.context_label))
        return dialogs

    # ── 结果分类与断言 ────────────────────────────────────
    def classify(self):
        blocking, known, p3 = [], [], []
        for f in self._findings:
            if f.known_id is None:
                f.known_id = classify_known(f)
            if f.severity == 'P3':
                p3.append(f)
            elif f.known_id:
                known.append(f)
            else:
                blocking.append(f)
        return blocking, known, p3

    def assert_clean(self, extra: str = ''):
        blocking, known, _ = self.classify()
        for f in known:
            self._known_cache.add((f.known_id, f.kind, f.message, f.context))
        if blocking:
            lines = [f'[浏览器护栏失败] {len(blocking)} 条未登记 P0-P2 问题'
                     + (f'（{extra}）' if extra else '')]
            for f in blocking:
                lines.append(f'  - [{f.severity}] {f.kind} @ {f.context or "?"}: {f.message}')
            raise AssertionError('\n'.join(lines))

    def all_findings(self):
        return [f.to_dict() for f in self._findings]

    def known_summary(self):
        _, known, _ = self.classify()
        counts = {}
        for f in known:
            counts[f.known_id] = counts.get(f.known_id, 0) + 1
        return counts

    def write_findings(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        blocking, known, p3 = self.classify()
        payload = {
            'context': self.context_label,
            'blocking': [f.to_dict() for f in blocking],
            'known': [f.to_dict() for f in known],
            'p3': [f.to_dict() for f in p3],
            'all': self.all_findings(),
            'known_ids': sorted({f.known_id for f in known if f.known_id}),
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')


# ── Trace 脱敏 ──────────────────────────────────────────────
def sanitize_trace_zip(path: Path, secrets):
    """把 trace.zip 中可能出现的密码/Token/Authorization 替换为 [REDACTED]。"""
    if not path.exists():
        return
    secrets = [str(s) for s in (secrets or []) if s is not None and str(s) != '']
    tmp = str(path) + '.tmp'
    try:
        with zipfile.ZipFile(path, 'r') as zin, \
                zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                try:
                    text = data.decode('utf-8')
                except UnicodeDecodeError:
                    zout.writestr(item, data)
                    continue
                for secret in secrets:
                    if secret in text:
                        text = text.replace(secret, '[REDACTED]')
                text = re.sub(r'(Bearer\s+)[A-Za-z0-9._\-+/=]{8,}', r'\1[REDACTED]', text)
                text = re.sub(r'("(?:access_token|refresh_token|token)"\s*:\s*")[^"]{6,}(")',
                              r'\1[REDACTED]\2', text)
                text = re.sub(r'("password(?:_encrypted)?"\s*:\s*")[^"]{4,}(")',
                              r'\1[REDACTED]\2', text)
                zout.writestr(item, text.encode('utf-8'))
        os.replace(tmp, str(path))
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def write_run_summary(artifact_root: Path, settings, records):
    """汇总所有用例记录到 summary.json / summary.md。"""
    artifact_root.mkdir(parents=True, exist_ok=True)
    passed = [r for r in records if r.get('outcome') == 'passed']
    failed = [r for r in records if r.get('outcome') == 'failed']
    skipped = [r for r in records if r.get('outcome') == 'skipped']
    known_ids = sorted({kid for r in records for kid in (r.get('known_ids') or [])})
    p3_total = sum(len(r.get('p3') or []) for r in records)
    summary = {
        'generated_at': datetime.now().isoformat(timespec='seconds'),
        'base_url': settings.base_url,
        'api_url': settings.api_url,
        'run_id': settings.run_id,
        'total': len(records),
        'passed': len(passed),
        'failed': len(failed),
        'skipped': len(skipped),
        'duration_s': round(sum(float(r.get('duration_s') or 0) for r in records), 2),
        'known_issue_hits': known_ids,
        'p3_findings_total': p3_total,
        'tests': records,
    }
    (artifact_root / 'summary.json').write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')

    def fmt_finding(f):
        return f"[{f.get('severity')}] {f.get('kind')} @ {f.get('context')}: {f.get('message')}"

    lines = [
        '# Playwright E2E 运行汇总',
        '',
        f"- 时间: {summary['generated_at']}",
        f"- 目标: {settings.base_url}（网关 {settings.api_url}）",
        f"- 总计: {summary['total']} | 通过: {summary['passed']} | 失败: {summary['failed']} | 跳过: {summary['skipped']}",
        f"- 用例耗时合计: {summary['duration_s']}s",
        f"- 命中已知基线: {', '.join(known_ids) if known_ids else '无'}",
        f"- P3 记录: {p3_total} 条（不阻塞）",
        '',
        '## 失败用例',
        '',
    ]
    if not failed:
        lines.append('（无）')
    for r in failed:
        lines.append(f"### {r['nodeid']}")
        lines.append(f"- 耗时: {r.get('duration_s')}s")
        if r.get('error'):
            lines.append('```')
            lines.append(str(r['error'])[:2000])
            lines.append('```')
        if r.get('artifact_dir'):
            lines.append(f"- 取证目录: {r['artifact_dir']}")
        for f in (r.get('blocking') or [])[:20]:
            lines.append(f"- {fmt_finding(f)}")
        lines.append('')
    lines.append('## 用例明细')
    lines.append('')
    for r in records:
        lines.append(f"- [{r.get('outcome')}] {r['nodeid']} ({r.get('duration_s')}s)"
                     + (f" known={r.get('known_ids')}" if r.get('known_ids') else ''))
    lines.append('')
    (artifact_root / 'summary.md').write_text('\n'.join(lines), encoding='utf-8')
    return summary
