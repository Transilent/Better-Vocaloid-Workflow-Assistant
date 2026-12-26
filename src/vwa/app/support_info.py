"""Public community links and privacy-safe online feedback URL builder."""
from __future__ import annotations

import re
from urllib.parse import urlencode

QQ_GROUP = '490619616'
WEBSITE_URL = 'https://vwa.transilent.dev'
FEEDBACK_BASE_URL = 'https://vwa.transilent.dev/feedback'
FEEDBACK_URL = FEEDBACK_BASE_URL
GITHUB_FEEDBACK_URL = 'https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose'

FEEDBACK_CATEGORIES = frozenset(('bug', 'feature', 'compat', 'perf'))
_MAX_VERSION_LEN = 32
_MAX_HOST_LEN = 64
_MAX_TITLE_LEN = 140

_WINDOWS_PATH_RE = re.compile(r'[A-Za-z]:\\[^\s"\'<>|]+')
_UNC_PATH_RE = re.compile(r'\\\\[^\s"\'<>|]+')
_UNIX_HOME_RE = re.compile(r'/(?:Users|home)/[^\s"\'<>|]+')
_EMAIL_RE = re.compile(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b')
_TOKEN_RE = re.compile(
    r'\b(?:gh[pousr]_[A-Za-z0-9_]{10,}|github_pat_[A-Za-z0-9_]{10,}|sk-[A-Za-z0-9_-]{10,}|Bearer\s+\S+)\b',
    re.IGNORECASE,
)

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
    title: str = '',
    extra_terms=(),
) -> str:
    """Construct a pre-filled, UTF-8 encoded, privacy-safe online feedback URL."""
    params: dict[str, str] = {}
    cat = str(category or '').strip().lower()
    params['category'] = cat if cat in FEEDBACK_CATEGORIES else 'bug'
    ver = str(version or '').strip()
    if ver:
        ver = ver if ver.startswith(('v', 'V')) else f'v{ver}'
        params['version'] = ver[:_MAX_VERSION_LEN]
    norm_backend = normalize_feedback_backend(backend)
    if norm_backend:
        params['backend'] = norm_backend
    clean_host = sanitize_feedback_title(host, extra_terms=extra_terms)[:_MAX_HOST_LEN].strip()
    if clean_host:
        params['host'] = clean_host
    clean_title = sanitize_feedback_title(title, extra_terms=extra_terms)
    if clean_title:
        params['title'] = clean_title
    return f'{FEEDBACK_BASE_URL}?{urlencode(params)}'
