"""Public community links and unified privacy-safe online feedback URL contract."""
from __future__ import annotations

import platform
import re
import sys
from urllib.parse import urlencode

QQ_GROUP = '490619616'
WEBSITE_URL = 'https://vwa.transilent.dev'
FEEDBACK_BASE_URL = 'https://vwa.transilent.dev/feedback'
FEEDBACK_URL = FEEDBACK_BASE_URL
GITHUB_REPO_URL = 'https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant'
GITHUB_FEEDBACK_URL = f'{GITHUB_REPO_URL}/issues/new/choose'

FEEDBACK_SCHEMA_VERSION = 1
DIAGNOSTIC_BUNDLE_SCHEMA_VERSION = 2

FEEDBACK_CATEGORIES = frozenset(('bug', 'compat', 'perf', 'feature', 'help'))
FEEDBACK_AREAS = frozenset((
    'startup_update',
    'preparation',
    'tuning',
    'chorus',
    'mixdown',
    'delivery',
    'convert',
    'history',
    'mcp',
    'ui_settings',
))
FEEDBACK_SOURCES = frozenset((
    'app_settings',
    'app_diagnostics',
    'app_error_bar',
    'app_command',
    'github',
    'web',
))
FEEDBACK_INSTALL_MODES = frozenset(('velopack', 'portable', 'flat', 'source', 'mcp'))

_MAX_VERSION_LEN = 32
_MAX_OS_LEN = 32
_MAX_HOST_LEN = 64
_MAX_CODE_LEN = 32
_MAX_OP_LEN = 24
_MAX_TITLE_LEN = 140

_WINDOWS_PATH_RE = re.compile(r'[A-Za-z]:\\[^\s"\'<>|]+')
_UNC_PATH_RE = re.compile(r'\\\\[^\s"\'<>|]+')
_UNIX_HOME_RE = re.compile(r'/(?:Users|home)/[^\s"\'<>|]+')
_EMAIL_RE = re.compile(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b')
_TOKEN_RE = re.compile(
    r'\b(?:gh[pousr]_[A-Za-z0-9_]{10,}|github_pat_[A-Za-z0-9_]{10,}|sk-[A-Za-z0-9_-]{10,}|Bearer\s+\S+)\b',
    re.IGNORECASE,
)
_SAFE_TOKEN_RE = re.compile(r'[^A-Za-z0-9_.-]+')

_HOST_LABELS = {
    'svp': 'Synthesizer V',
    'acep': 'ACE Studio',
    'acep2': 'ACE Studio',
    'ustx': 'OpenUtau',
    'ust': 'OpenUtau',
    'tlpx': 'TuneLab',
    'tlp': 'TuneLab',
    'vpr': 'VOCALOID',
    'vprx': 'VOCALOID',
    'vsqx': 'VOCALOID',
    'svip': 'X Studio',
    'ccs': 'CeVIO',
    'ds': 'DiffSinger',
    'dspx': 'DiffSinger',
}

_ROUTE_TO_AREA = {
    'processing': 'preparation',
    'preparation': 'preparation',
    'tuning': 'tuning',
    'chorus': 'chorus',
    'audio_mixdown': 'mixdown',
    'mixdown': 'mixdown',
    'delivery': 'delivery',
    'publish': 'delivery',
    'convert': 'convert',
    'results': 'history',
    'history': 'history',
    'components': 'startup_update',
    'updates': 'startup_update',
    'settings': 'ui_settings',
}


def compact_os_tag() -> str:
    """Return a compact, zero-PII OS identifier such as Win11-26200."""
    if sys.platform == 'win32':
        try:
            ver = sys.getwindowsversion()
            major = 11 if ver.build >= 22000 else 10
            return f'Win{major}-{ver.build}'[:_MAX_OS_LEN]
        except OSError:
            return 'Windows'
    system = platform.system() or sys.platform
    rel = (platform.release() or '').split('-', 1)[0]
    raw = f'{system}-{rel}' if rel else system
    return _SAFE_TOKEN_RE.sub('-', raw).strip('-')[:_MAX_OS_LEN]


def normalize_feedback_backend(raw: str = '') -> str:
    """Normalize runtime accelerator labels to feedback-page backend tokens."""
    text = str(raw or '').strip().lower()
    if not text:
        return ''
    if 'mcp' in text:
        return 'mcp'
    if 'cuda' in text or 'nvidia' in text:
        return 'cuda'
    if any(token in text for token in ('directml', 'dml', 'amd', 'intel', 'radeon')):
        return 'directml'
    if 'webgpu' in text:
        return 'webgpu'
    if 'cpu' in text:
        return 'cpu'
    return ''


def infer_feedback_host(fmt: str = '', *, svp_version: str = '') -> str:
    """Map a VWA score format ID to a human-readable host editor name."""
    key = str(fmt or '').strip().lower().lstrip('.')
    if not key:
        return ''
    if key == 'svp' and str(svp_version or '').strip().lower() == 'sv2_native':
        return 'Synthesizer V 2'
    return _HOST_LABELS.get(key, '')


def infer_feedback_area(*, route: str = '', kind: str = '', phase: str = '') -> str:
    """Map an active VWA route or operation kind/phase to a canonical feedback area slug."""
    k = str(kind or '').strip().lower()
    p = str(phase or '').strip().lower()
    r = str(route or '').strip().lower()
    if any(tok in k for tok in ('update', 'startup', 'component', 'migration')):
        return 'startup_update'
    if any(tok in k for tok in ('preparation', 'injection', 'lyric', 'subtitle')) or p in ('separation', 'midi', 'exports', 'download', 'audio'):
        return 'preparation'
    if 'tuning' in k or 'style' in k or 'render-diff' in k:
        return 'tuning'
    if 'chorus' in k:
        return 'chorus'
    if 'mixdown' in k or 'audio-output' in k:
        return 'mixdown'
    if 'delivery' in k or 'video' in k or 'jizura' in k:
        return 'delivery'
    if 'convert' in k:
        return 'convert'
    if any(tok in k for tok in ('scan', 'detail', 'task-', 'storage', 'clean', 'delete')):
        return 'history'
    if 'mcp' in k:
        return 'mcp'
    return _ROUTE_TO_AREA.get(r, '')


def feedback_category_for_failure(kind: str = '', phase: str = '', code: str = '') -> str:
    """Classify a structured failure record into the feedback category enum."""
    k = str(kind or '').strip().lower()
    p = str(phase or '').strip().lower()
    c = str(code or '').strip().lower()
    if c in ('memory', 'device', 'asr_timeout'):
        return 'perf'
    if (
        'convert' in k
        or 'injection' in k
        or (p == 'exports' and c == 'invalid_input')
        or ('tuning' in k and c == 'invalid_input')
    ):
        return 'compat'
    return 'bug'


def sanitize_feedback_title(raw: str = '', *, extra_terms=()) -> str:
    """Strip local paths, usernames, emails and tokens before placing text in a URL."""
    text = ' '.join(str(raw or '').split())
    if not text:
        return ''
    text = _WINDOWS_PATH_RE.sub('<PATH>', text)
    text = _UNC_PATH_RE.sub('<PATH>', text)
    text = _UNIX_HOME_RE.sub('<PATH>', text)
    text = _EMAIL_RE.sub('<EMAIL>', text)
    text = _TOKEN_RE.sub('<REDACTED>', text)
    for term in extra_terms or ():
        token = str(term or '').strip()
        if len(token) < 2:
            continue
        text = re.sub(re.escape(token), '<USER>', text, flags=re.IGNORECASE)
    text = ' '.join(text.split())
    return text[:_MAX_TITLE_LEN].strip()


def build_structured_failure_title(issue: dict | None, *, extra_terms=()) -> str:
    """Build a concise, strictly structured, privacy-safe summary from an operation failure."""
    if not isinstance(issue, dict) or not issue:
        return ''
    kind = str(issue.get('kind') or '').strip()
    phase = str(issue.get('phase') or '').strip()
    code = str(issue.get('code') or '').strip()
    exc = str(issue.get('exception') or '').strip()
    exit_code = issue.get('exit_code')
    scope = f'{kind}/{phase}' if kind and phase else (kind or phase or 'VWA')
    parts = [f'[{scope}]']
    if code:
        parts.append(code)
    if isinstance(exit_code, int) and not isinstance(exit_code, bool):
        parts.append(f'(exit_code={exit_code})')
    elif exc:
        parts.append(f'({exc})')
    return sanitize_feedback_title(' '.join(parts), extra_terms=extra_terms)


def build_feedback_url(
    *,
    version: str = '',
    backend: str = '',
    host: str = '',
    category: str = 'bug',
    area: str = '',
    install: str = '',
    os_tag: str = '',
    lang: str = '',
    source: str = '',
    op_id: str = '',
    error_code: str = '',
    title: str = '',
    extra_terms=(),
) -> str:
    """Construct a pre-filled, UTF-8 encoded, privacy-safe online feedback URL."""
    params: dict[str, str] = {'schema': str(FEEDBACK_SCHEMA_VERSION)}
    src = str(source or '').strip().lower()
    if src in FEEDBACK_SOURCES:
        params['source'] = src
    cat = str(category or '').strip().lower()
    params['category'] = cat if cat in FEEDBACK_CATEGORIES else 'bug'
    norm_area = str(area or '').strip().lower()
    if norm_area in FEEDBACK_AREAS:
        params['area'] = norm_area
    ver = str(version or '').strip()
    if ver:
        ver = ver if ver.startswith(('v', 'V')) else f'v{ver}'
        params['version'] = ver[:_MAX_VERSION_LEN]
    inst = str(install or '').strip().lower()
    if inst in FEEDBACK_INSTALL_MODES:
        params['install'] = inst
    clean_os = _SAFE_TOKEN_RE.sub('-', str(os_tag or '').strip()).strip('-')[:_MAX_OS_LEN]
    if clean_os:
        params['os'] = clean_os
    norm_backend = normalize_feedback_backend(backend)
    if norm_backend:
        params['backend'] = norm_backend
    clean_host = sanitize_feedback_title(host, extra_terms=extra_terms)[:_MAX_HOST_LEN].strip()
    if clean_host:
        params['host'] = clean_host
    clean_lang = str(lang or '').strip()
    if clean_lang in ('zh-CN', 'en', 'ja'):
        params['lang'] = clean_lang
    clean_op = _SAFE_TOKEN_RE.sub('', str(op_id or '').strip())[:_MAX_OP_LEN]
    if clean_op:
        params['op'] = clean_op
    clean_code = _SAFE_TOKEN_RE.sub('_', str(error_code or '').strip().lower()).strip('_')[:_MAX_CODE_LEN]
    if clean_code:
        params['code'] = clean_code
    clean_title = sanitize_feedback_title(title, extra_terms=extra_terms)
    if clean_title:
        params['title'] = clean_title
    return f'{FEEDBACK_BASE_URL}?{urlencode(params)}'
