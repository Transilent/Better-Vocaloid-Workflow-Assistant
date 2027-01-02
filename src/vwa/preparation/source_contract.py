"""Shared source URL rules used by the GUI and preparation boundaries."""
from urllib.parse import parse_qsl, urlsplit
import re


BILIBILI_SUBPAGE_QUERY_KEYS = frozenset({'cid', 'p', 'page'})
UNSUPPORTED_BILIBILI_SUBPAGE = 'unsupported_bilibili_subpage'
_BVID_PREFIX = re.compile(r'^BV1[A-Za-z0-9]{9}(?:[/?#]|$)')
_URL = re.compile(r'https?://[^\s<>"\']+', re.IGNORECASE)


class SourceContractError(ValueError):
    """A source declaration rejected for a stable, caller-visible reason."""

    def __init__(self, message, *, code, details=None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def extract_bilibili_page(source) -> int:
    """Return the positive Bilibili multi-part page number (?p=N / ?page=N), defaulting to 1."""
    if not isinstance(source, str):
        return 1
    text = source.strip().strip('"')
    if not text:
        return 1
    candidates = _URL.findall(text)
    if not candidates and _BVID_PREFIX.match(text):
        candidates = [text]
    for candidate in candidates:
        parts = urlsplit(candidate)
        host = (parts.hostname or '').casefold().rstrip('.')
        is_bilibili_url = (parts.scheme.casefold() in ('http', 'https')
                           and (host == 'bilibili.com' or host.endswith('.bilibili.com')))
        is_bare_bv = not parts.scheme and bool(_BVID_PREFIX.match(candidate))
        if not (is_bilibili_url or is_bare_bv):
            continue
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            if key.casefold() in ('p', 'page'):
                try:
                    page = int(str(value).strip())
                except (TypeError, ValueError):
                    continue
                if page >= 1:
                    return page
    return 1


def bilibili_query_pairs(query):
    """Parse a Bilibili query, normalizing ?p=1/?page=1 and preserving ?p=N (N > 1)."""
    pairs = parse_qsl(query, keep_blank_values=True)
    normalized = []
    page_num = None
    for key, value in pairs:
        low = key.casefold()
        if low in ('p', 'page'):
            try:
                parsed = int(str(value).strip())
            except (TypeError, ValueError):
                continue
            if parsed >= 1:
                page_num = parsed
            continue
        if low == 'cid':
            continue
        normalized.append((key, value))
    if page_num is not None and page_num > 1:
        normalized.append(('p', str(page_num)))
    return normalized


def reject_unsupported_bilibili_subpage(source):
    """Accept Bilibili ?p=1 / ?p=N / ?page=N / ?cid=... links cleanly (normalized downstream)."""
    return None


def normalize_source_url(value):
    """Canonicalize a caller declaration without accessing the network."""
    if (not isinstance(value, str) or not value or len(value) > 2048
            or value != value.strip() or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValueError("source_url 必须是有效的 Bilibili HTTPS 视频链接。")
    parts = urlsplit(value)
    try:
        port = parts.port
    except ValueError as error:
        raise ValueError("source_url 端口无效。") from error
    if (parts.scheme.lower() != 'https' or (parts.hostname or '').lower() not in
            ('bilibili.com', 'www.bilibili.com') or parts.username is not None
            or parts.password is not None or port not in (None, 443) or parts.fragment):
        raise ValueError("source_url 仅支持 Bilibili HTTPS 视频链接。")
    pairs = bilibili_query_pairs(parts.query)
    match = re.fullmatch(r'/video/(BV1[A-Za-z0-9]{9})/?', parts.path)
    if not match:
        raise ValueError("source_url 必须指向 /video/BV… 视频。")
    base = 'https://www.bilibili.com/video/' + match.group(1) + '/'
    page_num = next((int(v) for k, v in pairs if k == 'p'), 1)
    return f'{base}?p={page_num}' if page_num > 1 else base
