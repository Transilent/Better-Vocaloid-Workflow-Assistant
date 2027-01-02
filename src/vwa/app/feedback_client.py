"""Pure-Python V2 feedback client: PoW challenge, direct upload, local ticket store, and status sync.

Zero Qt imports (enforced by architecture guards). Designed to degrade cleanly to the
browser-based Turnstile page whenever direct upload is disabled, rate-limited, or offline.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import secrets
import ssl
import time
from http.client import IncompleteRead
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

from vwa.app import vwa_net
from vwa.app.support_info import (
    FEEDBACK_BASE_URL,
    FEEDBACK_CATEGORIES,
    FEEDBACK_SCHEMA_VERSION,
)
from vwa.app.vwa_io import atomic_json

FEEDBACK_API_BASE = 'https://transilent.dev'
FEEDBACK_TRACK_BASE_URL = 'https://vwa.transilent.dev/feedback/track'
TICKET_STORE_FILENAME = 'feedback-tickets.json'
MAX_STORED_TICKETS = 50
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
MAX_POW_DIFFICULTY = 24

OPEN_TICKET_STATUSES = frozenset(('open', 'in_progress', 'need_info'))
ALLOWED_TICKET_STATUSES = frozenset(('open', 'in_progress', 'need_info', 'resolved', 'wontfix'))
ALLOWED_ACTION_HINTS = frozenset((
    'check_update',
    'open_components',
    'open_storage',
    'open_audio_settings',
    'open_diagnostics',
))


def _mark_tr(source: str) -> str:
    """Mark a source key for extraction. The UI translates it in the current language."""
    return source


STATUS_LABELS = {
    'open': _mark_tr('已收到'),
    'in_progress': _mark_tr('排查中'),
    'need_info': _mark_tr('待补充信息'),
    'resolved': _mark_tr('已解决'),
    'wontfix': _mark_tr('非问题 / 已引导'),
}
ACTION_HINT_LABELS = {
    'check_update': _mark_tr('前往检查更新'),
    'open_components': _mark_tr('前往模型与组件修复'),
    'open_storage': _mark_tr('前往下载与存储设置'),
    'open_audio_settings': _mark_tr('检查音频输出设置'),
    'open_diagnostics': _mark_tr('打开本机诊断'),
}
_SEMVER_RE = re.compile(r'^[vV]?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$')
_FALLBACK_ERROR_CODES = frozenset((
    'direct_submit_disabled',
    'challenge_expired',
    'storage_quota_exceeded',
    'rate_limited',
    'network_error',
    'http_502',
    'http_503',
    'http_504',
))


class FeedbackSubmitError(RuntimeError):
    """Structured error raised during challenge, PoW, upload, or status polling."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = 'unexpected',
        status_code: int = 0,
        fallback_url: str = '',
        retry_after: int = 0,
    ):
        super().__init__(message)
        self.error_code = str(error_code or 'unexpected')
        self.status_code = int(status_code or 0)
        self.fallback_url = str(fallback_url or '')
        self.retry_after = int(retry_after or 0)

    @property
    def should_fallback(self) -> bool:
        return bool(
            self.fallback_url
            or self.error_code in _FALLBACK_ERROR_CODES
            or self.status_code in (403, 429, 502, 503, 504)
        )


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def parse_semver(version: str) -> tuple[int, int, int, int, tuple[tuple[int, int | str], ...]] | None:
    """Parse SemVer into a sortable tuple where stable > prerelease for the same major.minor.patch."""
    m = _SEMVER_RE.match(str(version or '').strip())
    if not m:
        return None
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
    pre_raw = m.group(4) or ''
    if not pre_raw:
        return (major, minor, patch, 1, ())
    parts: list[tuple[int, int | str]] = []
    for token in pre_raw.split('.'):
        if token.isdigit():
            parts.append((0, int(token)))
        else:
            parts.append((1, token.lower()))
    return (major, minor, patch, 0, tuple(parts))


def is_newer_version(target_version: str, current_version: str) -> bool:
    """Return True iff both strings are valid SemVer and target_version > current_version."""
    t = parse_semver(target_version)
    c = parse_semver(current_version)
    if t is None or c is None:
        return False
    return t > c


def build_track_url(ticket_id: str, status_token: str) -> str:
    """Build fragment-based tracking URL so status_token never appears in query logs."""
    tid = str(ticket_id or '').strip()
    tok = str(status_token or '').strip()
    if not tid or not tok:
        return ''
    return f'{FEEDBACK_TRACK_BASE_URL}?ticket={urllib.parse.quote(tid, safe="")}#{urllib.parse.quote(tok, safe="")}'


def solve_pow_challenge(
    salt: str,
    difficulty: int,
    *,
    cancel_check=None,
    max_iterations: int = 20_000_000,
) -> str:
    """Solve SHA256(f'{salt}:{nonce}') with >= difficulty leading zero bits."""
    salt_str = str(salt or '').strip()
    if not salt_str:
        raise FeedbackSubmitError('安全校验参数无效。', error_code='invalid_challenge')
    diff = int(difficulty)
    if diff < 1 or diff > MAX_POW_DIFFICULTY:
        raise FeedbackSubmitError('服务端安全校验难度超出客户端支持范围。', error_code='invalid_challenge', fallback_url=FEEDBACK_BASE_URL)
    shift = 256 - diff
    prefix = (salt_str + ':').encode('utf-8')
    sha256 = hashlib.sha256
    from_bytes = int.from_bytes
    for nonce in range(max_iterations):
        if cancel_check is not None and (nonce & 4095) == 0 and cancel_check():
            raise InterruptedError('已取消提交。')
        digest = sha256(prefix + str(nonce).encode('ascii')).digest()
        if (from_bytes(digest, 'big') >> shift) == 0:
            return str(nonce)
    raise FeedbackSubmitError('安全校验超时，请改用网页提交。', error_code='pow_timeout', fallback_url=FEEDBACK_BASE_URL)


def _detect_image_mime(raw: bytes, suffix: str) -> str:
    if raw[:8] == b'\x89PNG\r\n\x1a\n':
        return 'image/png'
    if raw[:3] == b'\xff\xd8\xff':
        return 'image/jpeg'
    if raw[:4] == b'RIFF' and raw[8:12] == b'WEBP':
        return 'image/webp'
    raise FeedbackSubmitError(
        f'不支持的截图格式（{suffix or "未知"}），仅支持 PNG / JPG / WebP。',
        error_code='invalid_input',
    )


def _load_attachment(path: Path, *, kind: str, max_bytes: int = MAX_ATTACHMENT_BYTES) -> tuple[str, str, bytes]:
    p = Path(path)
    if not p.is_file():
        raise FeedbackSubmitError('所选附件文件不存在。', error_code='invalid_input')
    size = p.stat().st_size
    if size <= 0:
        raise FeedbackSubmitError('所选附件为空文件。', error_code='invalid_input')
    if size > max_bytes:
        mb = max_bytes / (1024 * 1024)
        raise FeedbackSubmitError(f'附件大小超过 {mb:.0f} MB 上限。', error_code='payload_too_large')
    raw = p.read_bytes()
    if kind == 'bundle':
        if raw[:4] != b'PK\x03\x04':
            raise FeedbackSubmitError('诊断包不是有效的 ZIP 文件。', error_code='invalid_input')
        return (p.name or 'vwa-diagnostics.zip', 'application/zip', raw)
    mime = _detect_image_mime(raw, p.suffix.lower())
    return (p.name or 'screenshot.png', mime, raw)


def build_multipart_body(
    fields: dict[str, str],
    files: list[tuple[str, str, str, bytes]] | tuple[tuple[str, str, str, bytes], ...] = (),
) -> tuple[bytes, str]:
    """Encode RFC 7578 multipart/form-data payload using only stdlib."""
    boundary = '----VWAFb' + secrets.token_hex(12)
    chunks: list[bytes] = []
    b_bound = boundary.encode('ascii')
    for key, val in fields.items():
        if val is None:
            continue
        safe_key = str(key).replace('"', '')
        chunks.append(b'--' + b_bound + b'\r\n')
        chunks.append(f'Content-Disposition: form-data; name="{safe_key}"\r\n\r\n'.encode('utf-8'))
        chunks.append(str(val).encode('utf-8') + b'\r\n')
    for field_name, filename, content_type, data in files:
        safe_field = str(field_name).replace('"', '')
        safe_name = Path(str(filename or 'file.bin')).name.replace('"', '').replace('\r', '').replace('\n', '')
        chunks.append(b'--' + b_bound + b'\r\n')
        chunks.append(
            f'Content-Disposition: form-data; name="{safe_field}"; filename="{safe_name}"\r\n'.encode('utf-8')
        )
        chunks.append(f'Content-Type: {content_type}\r\n\r\n'.encode('ascii'))
        chunks.append(data + b'\r\n')
    chunks.append(b'--' + b_bound + b'--\r\n')
    return b''.join(chunks), f'multipart/form-data; boundary={boundary}'


def _parse_http_error(exc: urllib.error.HTTPError, default_fallback: str = FEEDBACK_BASE_URL) -> FeedbackSubmitError:
    raw = ''
    try:
        raw = exc.read().decode('utf-8', 'replace')
    except (OSError, IncompleteRead):
        raw = ''
    try:
        doc = json.loads(raw) if raw.strip() else {}
    except ValueError:
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    code = str(doc.get('error_code') or f'http_{exc.code}')
    message = str(doc.get('message') or f'反馈服务返回异常（HTTP {exc.code}）。')
    fallback = str(doc.get('fallback_url') or (default_fallback if exc.code in (403, 502, 503, 504) else ''))
    retry_after = 0
    try:
        retry_after = int(doc.get('retry_after') or exc.headers.get('Retry-After') or 0)
    except (TypeError, ValueError, AttributeError):
        retry_after = 0
    return FeedbackSubmitError(
        message,
        error_code=code,
        status_code=exc.code,
        fallback_url=fallback,
        retry_after=retry_after,
    )


def _request_json(req, timeout, message, cancel_check, progress, *, fallback=FEEDBACK_BASE_URL):
    """Retry the same serialized request, including the upload idempotency key."""
    # Poll cancellation every 100 ms during the 0.6 s and 1.5 s backoffs.
    for wait_steps in (0, 6, 15):
        if wait_steps and progress:
            progress(_mark_tr('反馈服务连接中断，正在重试…'))
        for _ in range(wait_steps):
            if cancel_check and cancel_check():
                raise InterruptedError('已取消提交。')
            time.sleep(0.1)
        if cancel_check and cancel_check():
            raise InterruptedError('已取消提交。')
        try:
            with vwa_net.direct_urlopen(req, timeout=timeout) as resp:
                doc = json.loads(resp.read().decode('utf-8', 'replace'))
                return doc if isinstance(doc, dict) else {}
        except urllib.error.HTTPError as exc:
            with exc:
                error = _parse_http_error(exc, default_fallback=fallback)
            if exc.code not in (502, 503, 504):
                raise error from None
        except InterruptedError:
            raise
        except ValueError as exc:
            # Invalid custom proxy config or non-JSON payload: fail fast without retry.
            is_proxy_cfg = (vwa_net.network_proxy_mode() == 'custom' and not isinstance(exc, json.JSONDecodeError))
            raise FeedbackSubmitError(
                f'{message}：{exc}',
                error_code='proxy_config_error' if is_proxy_cfg else 'network_error',
                fallback_url='' if is_proxy_cfg else fallback,
            ) from None
        except (OSError, IncompleteRead) as exc:
            # URLError, TLS failures and socket timeouts are OSError subclasses.
            reason = getattr(exc, 'reason', exc)
            if isinstance(reason, ssl.SSLCertVerificationError):
                raise FeedbackSubmitError(
                    f'{message}：SSL 证书验证失败（可能是系统时间偏差、Windows 根证书陈旧，或代理/安全软件拦截了 HTTPS）。'
                    f'请检查系统时间与网络代理，或点击「在浏览器提交」。',
                    error_code='tls_error',
                    fallback_url=fallback,
                ) from None
            error = FeedbackSubmitError(f'{message}：{exc}', error_code='network_error', fallback_url=fallback)
            if isinstance(reason, ValueError):
                raise error from None
    raise error


def request_challenge(*, api_base: str = FEEDBACK_API_BASE, timeout: float = 20.0,
                      cancel_check=None, progress=None) -> dict:
    url = api_base.rstrip('/') + '/api/vwa/feedback/challenge'
    req = urllib.request.Request(
        url,
        headers={
            'Accept': 'application/json',
            'Cache-Control': 'no-store',
            'User-Agent': 'VWA-Desktop/2.0',
        },
    )
    doc = _request_json(req, timeout, '无法连接反馈服务', cancel_check, progress)
    if not isinstance(doc, dict) or not doc.get('ok'):
        raise FeedbackSubmitError(
            str((doc or {}).get('message') or '获取反馈校验参数失败。'),
            error_code=str((doc or {}).get('error_code') or 'invalid_challenge'),
            fallback_url=str((doc or {}).get('fallback_url') or FEEDBACK_BASE_URL),
        )
    return doc


def submit_app_feedback(
    fields: dict[str, str],
    *,
    bundle_path: Path | None = None,
    screenshot_path: Path | None = None,
    api_base: str = FEEDBACK_API_BASE,
    cancel_check=None,
    progress=None,
    timeout: float = 45.0,
    idempotency_key: str = '',
) -> dict:
    """Complete the full V2 direct feedback submission flow (challenge -> PoW -> multipart POST)."""
    report = progress if callable(progress) else (lambda _msg: None)
    if cancel_check is not None and cancel_check():
        raise InterruptedError('已取消提交。')

    title = str(fields.get('title') or '').strip()[:140]
    description = str(fields.get('description') or '').strip()[:4000]
    if not description:
        raise FeedbackSubmitError('请简要描述遇到的问题或建议。', error_code='invalid_input')
    category = str(fields.get('category') or 'bug').strip().lower()
    if category not in FEEDBACK_CATEGORIES:
        category = 'bug'

    report(_mark_tr('正在连接反馈服务…'))
    challenge = request_challenge(api_base=api_base, timeout=min(20.0, timeout), cancel_check=cancel_check, progress=report)
    limits = challenge.get('limits') if isinstance(challenge.get('limits'), dict) else {}
    max_bundle = int(limits.get('max_bundle_bytes') or MAX_ATTACHMENT_BYTES)
    max_shot = int(limits.get('max_screenshot_bytes') or MAX_ATTACHMENT_BYTES)

    files: list[tuple[str, str, str, bytes]] = []
    if bundle_path is not None:
        fname, mime, data = _load_attachment(bundle_path, kind='bundle', max_bytes=max_bundle)
        files.append(('bundle', fname, mime, data))
    if screenshot_path is not None:
        fname, mime, data = _load_attachment(screenshot_path, kind='screenshot', max_bytes=max_shot)
        files.append(('screenshot', fname, mime, data))

    report(_mark_tr('正在完成安全校验…'))
    nonce = solve_pow_challenge(
        str(challenge.get('salt') or ''),
        int(challenge.get('difficulty') or 18),
        cancel_check=cancel_check,
    )
    if cancel_check is not None and cancel_check():
        raise InterruptedError('已取消提交。')

    form_fields: dict[str, str] = {
        'challenge_id': str(challenge.get('challenge_id') or ''),
        'salt': str(challenge.get('salt') or ''),
        'difficulty': str(challenge.get('difficulty') or 18),
        'expires_at': str(challenge.get('expires_at') or ''),
        'signature': str(challenge.get('signature') or ''),
        'nonce': nonce,
        'schema': str(fields.get('schema') or FEEDBACK_SCHEMA_VERSION),
        'source': str(fields.get('source') or 'app_settings'),
        'category': category,
        'version': str(fields.get('version') or ''),
        'install': str(fields.get('install') or ''),
        'os': str(fields.get('os') or ''),
        'backend': str(fields.get('backend') or ''),
        'host': str(fields.get('host') or ''),
        'area': str(fields.get('area') or ''),
        'code': str(fields.get('code') or ''),
        'op': str(fields.get('op') or ''),
        'lang': str(fields.get('lang') or ''),
        'title': title or f'[{fields.get("area") or category}] {description[:48]}',
        'description': description,
        'contact': str(fields.get('contact') or '').strip()[:160],
    }

    report(_mark_tr('正在安全上传脱敏诊断包与反馈…'))
    body, content_type = build_multipart_body(form_fields, files)
    idem = str(idempotency_key or uuid.uuid4())
    url = api_base.rstrip('/') + '/api/vwa/feedback/app'
    req = urllib.request.Request(
        url,
        data=body,
        method='POST',
        headers={
            'Content-Type': content_type,
            'Accept': 'application/json',
            'Cache-Control': 'no-store',
            'Idempotency-Key': idem,
            'User-Agent': 'VWA-Desktop/2.0',
        },
    )
    doc = _request_json(req, timeout, '上传反馈失败', cancel_check, report)
    if not isinstance(doc, dict) or not doc.get('ok') or not doc.get('ticket_id'):
        raise FeedbackSubmitError(
            str((doc or {}).get('message') or '反馈提交未返回有效工单号。'),
            error_code=str((doc or {}).get('error_code') or 'unexpected'),
            fallback_url=str((doc or {}).get('fallback_url') or FEEDBACK_BASE_URL),
        )
    return doc


def fetch_ticket_statuses(
    tickets: list[dict] | tuple[dict, ...],
    *,
    api_base: str = FEEDBACK_API_BASE,
    timeout: float = 15.0,
    cancel_check=None,
    progress=None,
) -> list[dict]:
    """Batch-fetch public ticket progress via POST /api/vwa/feedback/status (chunks of 20)."""
    pairs = [
        {'ticket_id': str(t.get('ticket_id') or '').strip(), 'status_token': str(t.get('status_token') or '').strip()}
        for t in tickets
        if str(t.get('ticket_id') or '').strip() and str(t.get('status_token') or '').strip()
    ]
    if not pairs:
        return []
    url = api_base.rstrip('/') + '/api/vwa/feedback/status'
    results: list[dict] = []
    for start in range(0, len(pairs), 20):
        batch = pairs[start:start + 20]
        body = json.dumps({'tickets': batch}, ensure_ascii=False).encode('utf-8')
        req = urllib.request.Request(
            url,
            data=body,
            method='POST',
            headers={
                'Content-Type': 'application/json; charset=utf-8',
                'Accept': 'application/json',
                'Cache-Control': 'no-store',
                'User-Agent': 'VWA-Desktop/2.0',
            },
        )
        doc = _request_json(req, timeout, '刷新反馈进度失败', cancel_check, progress, fallback='')
        if not isinstance(doc, dict) or doc.get('ok') is False or not isinstance(doc.get('items'), list):
            raise FeedbackSubmitError(
                str((doc or {}).get('message') or '刷新反馈进度失败：服务端返回异常。'),
                error_code=str((doc or {}).get('error_code') or 'unexpected'),
            )
        results.extend(item for item in doc['items'] if isinstance(item, dict))
    return results


def inspect_bundle_preview(bundle_path: Path) -> dict:
    """Return a user-friendly preview of what a redacted diagnostic ZIP contains before sending."""
    p = Path(bundle_path)
    if not p.is_file():
        return {'ready': False, 'path': '', 'size_bytes': 0, 'file_count': 0, 'files': [], 'summary_excerpt': ''}
    files: list[dict] = []
    summary_excerpt = ''
    with zipfile.ZipFile(p, 'r') as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            files.append({'name': info.filename, 'size': int(info.file_size)})
            if info.filename == 'summary.txt':
                summary_excerpt = zf.read(info).decode('utf-8', 'replace')[:1800].strip()
    return {
        'ready': True,
        'path': str(p),
        'size_bytes': int(p.stat().st_size),
        'file_count': len(files),
        'files': files,
        'summary_excerpt': summary_excerpt,
    }


class LocalTicketStore:
    """Persistent store of tickets submitted from this VWA installation (data_root/feedback-tickets.json)."""

    def __init__(self, data_root: Path):
        self.path = Path(data_root) / TICKET_STORE_FILENAME

    def _load_raw(self) -> list[dict]:
        if not self.path.is_file():
            return []
        try:
            doc = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return []
        items = doc.get('tickets') if isinstance(doc, dict) else None
        if not isinstance(items, list):
            return []
        return [dict(item) for item in items if isinstance(item, dict) and item.get('ticket_id')]

    def _save_raw(self, items: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        trimmed = items[:MAX_STORED_TICKETS]
        atomic_json(self.path, {'schema': 1, 'tickets': trimmed})

    def all_raw(self) -> list[dict]:
        return self._load_raw()

    def queryable_tickets(self, *, only_open: bool = False) -> list[dict]:
        rows = self._load_raw()
        out = []
        for row in rows:
            if not row.get('status_token'):
                continue
            if only_open and str(row.get('status') or 'open') not in OPEN_TICKET_STATUSES:
                continue
            out.append({'ticket_id': row['ticket_id'], 'status_token': row['status_token']})
        return out

    def track_url_for(self, ticket_id: str) -> str:
        tid = str(ticket_id or '').strip()
        for row in self._load_raw():
            if row.get('ticket_id') == tid:
                url = str(row.get('track_url') or '').strip()
                if url:
                    return url
                return build_track_url(tid, str(row.get('status_token') or ''))
        return ''

    def add_ticket(
        self,
        *,
        ticket_id: str,
        status_token: str,
        title: str,
        category: str = 'bug',
        area: str = '',
        created_at: str = '',
        track_url: str = '',
    ) -> dict:
        now = str(created_at or _utc_now_iso())
        tid = str(ticket_id).strip()
        tok = str(status_token or '').strip()
        record = {
            'ticket_id': tid,
            'status_token': tok,
            'track_url': str(track_url or build_track_url(tid, tok)),
            'title': str(title or '').strip()[:140],
            'category': str(category or 'bug').strip(),
            'area': str(area or '').strip(),
            'status': 'open',
            'created_at': now,
            'updated_at': now,
            'public_reply': '',
            'resolved_version': '',
            'action_hint': '',
            'github_issue_url': '',
            'timeline': [{'type': 'submitted', 'at': now, 'summary': '已收到反馈'}],
            'last_seen_updated_at': now,
            'has_unread': False,
        }
        existing = [row for row in self._load_raw() if row.get('ticket_id') != tid]
        self._save_raw([record, *existing])
        return record

    def merge_remote_statuses(self, remote_items: list[dict]) -> int:
        """Merge remote status payload into local store; return count of tickets with fresh updates."""
        by_id = {str(item.get('ticket_id') or '').strip(): item for item in remote_items if item.get('found')}
        if not by_id:
            return 0
        rows = self._load_raw()
        changed = 0
        for row in rows:
            remote = by_id.get(row.get('ticket_id', ''))
            if not remote:
                continue
            status = str(remote.get('status') or row.get('status') or 'open')
            if status not in ALLOWED_TICKET_STATUSES:
                status = str(row.get('status') or 'open')
            hint = str(remote.get('action_hint') or '').strip()
            if hint not in ALLOWED_ACTION_HINTS:
                hint = ''
            prev_updated = str(row.get('updated_at') or '')
            prev_reply = str(row.get('public_reply') or '')
            prev_status = str(row.get('status') or 'open')
            new_updated = str(remote.get('updated_at') or prev_updated)
            new_reply = str(remote.get('public_reply') or '')
            row['status'] = status
            if remote.get('title'):
                row['title'] = str(remote['title'])[:140]
            if remote.get('category'):
                row['category'] = str(remote['category'])
            if remote.get('area') is not None:
                row['area'] = str(remote['area'])
            row['updated_at'] = new_updated
            row['public_reply'] = new_reply
            row['resolved_version'] = str(remote.get('resolved_version') or '')
            row['action_hint'] = hint
            row['github_issue_url'] = str(remote.get('github_issue_url') or '')
            if isinstance(remote.get('timeline'), list):
                row['timeline'] = [
                    {
                        'type': str(ev.get('type') or ''),
                        'at': str(ev.get('at') or ''),
                        'summary': str(ev.get('summary') or ''),
                    }
                    for ev in remote['timeline']
                    if isinstance(ev, dict)
                ]
            seen_at = str(row.get('last_seen_updated_at') or '')
            if (new_updated and new_updated != seen_at) or new_reply != prev_reply or status != prev_status:
                if new_reply or status != 'open':
                    row['has_unread'] = True
                    changed += 1
        self._save_raw(rows)
        return changed

    def mark_all_seen(self) -> None:
        rows = self._load_raw()
        dirty = False
        for row in rows:
            if row.get('has_unread') or row.get('last_seen_updated_at') != row.get('updated_at'):
                row['has_unread'] = False
                row['last_seen_updated_at'] = str(row.get('updated_at') or '')
                dirty = True
        if dirty:
            self._save_raw(rows)

    def remove_ticket(self, ticket_id: str) -> bool:
        tid = str(ticket_id or '').strip()
        rows = self._load_raw()
        kept = [row for row in rows if row.get('ticket_id') != tid]
        if len(kept) == len(rows):
            return False
        self._save_raw(kept)
        return True

    def public_rows(self, current_version: str = '') -> list[dict]:
        """Return QML-safe ticket projections (explicitly omits status_token)."""
        out: list[dict] = []
        for row in self._load_raw():
            status = str(row.get('status') or 'open')
            resolved_ver = str(row.get('resolved_version') or '').strip()
            hint = str(row.get('action_hint') or '').strip()
            if hint not in ALLOWED_ACTION_HINTS:
                hint = ''
            can_upgrade = bool(resolved_ver and is_newer_version(resolved_ver, current_version))
            effective_action = 'check_update' if can_upgrade else hint
            out.append({
                'ticket_id': str(row.get('ticket_id') or ''),
                'title': str(row.get('title') or ''),
                'category': str(row.get('category') or 'bug'),
                'area': str(row.get('area') or ''),
                'status': status,
                'status_label': STATUS_LABELS.get(status, status),
                'is_open': status in OPEN_TICKET_STATUSES,
                'created_at': str(row.get('created_at') or ''),
                'updated_at': str(row.get('updated_at') or ''),
                'public_reply': str(row.get('public_reply') or ''),
                'resolved_version': resolved_ver,
                'can_upgrade': can_upgrade,
                'action_hint': effective_action,
                'action_label': (
                    f'升级到 {resolved_ver}' if can_upgrade else ACTION_HINT_LABELS.get(effective_action, '')
                ),
                'github_issue_url': str(row.get('github_issue_url') or ''),
                'has_track_url': bool(row.get('status_token') or row.get('track_url')),
                'has_unread': bool(row.get('has_unread')),
                'timeline': list(row.get('timeline') or ()),
            })
        return out
