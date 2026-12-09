"""Unified secure XML parser/serializer preferring lxml (libxml2) with bounded ElementTree fallback.

Provides XXE/entity-expansion defense, lossless CDATA/comment/namespace preservation when
``lxml`` is provisioned in the runtime, and strict element/depth limits across both backends.
"""
from __future__ import annotations

from importlib import import_module
import re
from typing import Any, Callable
from xml.etree import ElementTree as _ET
from xml.parsers import expat as _expat

from vwa.app.runtime_deps import ensure_export_runtime_on_path

_DTD_OR_ENTITY_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_XML_DECL_RE = re.compile(r"^<\?xml\b[^?]*\?>", re.IGNORECASE | re.DOTALL)
_XML_ENC_RE = re.compile(r"\bencoding\s*=\s*['\"]([^'\"]+)['\"]", re.IGNORECASE)

DEFAULT_MAX_ELEMENTS = 1_000_000
DEFAULT_MAX_DEPTH = 128


def _load_lxml() -> Any | None:
    try:
        return import_module("lxml.etree")
    except ImportError:
        ensure_export_runtime_on_path()
        try:
            return import_module("lxml.etree")
        except ImportError:
            return None


def xml_backend() -> str:
    """Return active XML backend name: ``'lxml'`` or ``'elementtree'``."""
    return "lxml" if _load_lxml() is not None else "elementtree"


def has_lxml() -> bool:
    return _load_lxml() is not None


def reject_dtd_entity(text: str, *, label: str = "XML") -> None:
    """Reject DTD and ENTITY declarations before parsing."""
    if _DTD_OR_ENTITY_RE.search(text):
        raise ValueError(f"{label} 包含 DTD/ENTITY，拒绝解析。")


def validate_utf8_xml(raw: bytes, *, label: str = "XML") -> tuple[str, bool]:
    """Decode strict UTF-8 / UTF-8-BOM XML without NUL bytes or non-UTF-8 declarations."""
    if b"\x00" in raw:
        raise ValueError(f"{label} 只接收不含 NUL 的 UTF-8/UTF-8 BOM XML。")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff", b"\xff\xfe\x00\x00")):
        raise ValueError(f"{label} 不接受 UTF-16/UTF-32；请先保存为 UTF-8。")
    bom = raw.startswith(b"\xef\xbb\xbf")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError as exc:
        raise ValueError(f"{label} 只接收 UTF-8/UTF-8 BOM XML。") from exc
    if "\x00" in text:
        raise ValueError(f"{label} 文本包含 NUL。")
    decl = _XML_DECL_RE.match(text)
    if decl:
        enc = _XML_ENC_RE.search(decl.group(0))
        if enc and enc.group(1).lower().replace("_", "-") not in {"utf-8", "utf8"}:
            raise ValueError(f"{label} XML 声明必须使用 UTF-8 编码。")
    return text, bom


def check_xml_limits(
    root: Any,
    *,
    max_elements: int = DEFAULT_MAX_ELEMENTS,
    max_depth: int = DEFAULT_MAX_DEPTH,
    stop_check: Callable[[], Any] | None = None,
    label: str = "XML",
) -> int:
    """Enforce bounded element count and tree nesting depth."""
    count = 1
    checkpoint = 2048

    def _visit(node: Any, depth: int) -> None:
        nonlocal count, checkpoint
        width = len(node)
        count += width
        if count > max_elements or depth + bool(width) > max_depth:
            raise ValueError(f"{label} 超出结构安全上限。")
        if stop_check is not None and count >= checkpoint:
            if stop_check():
                raise InterruptedError(label)
            checkpoint = count + 2048
        for child in node:
            if len(child):
                _visit(child, depth + 1)

    _visit(root, 1)
    return count


def parse_xml_text(
    text: str,
    *,
    allow_external_doctype: bool = False,
    max_elements: int = DEFAULT_MAX_ELEMENTS,
    max_depth: int = DEFAULT_MAX_DEPTH,
    strip_namespaces: bool = False,
    stop_check: Callable[[], Any] | None = None,
    label: str = "XML",
) -> Any:
    """Parse XML text securely using lxml when available, else bounded expat/ElementTree."""
    if not allow_external_doctype:
        reject_dtd_entity(text, label=label)
    if stop_check is not None and stop_check():
        raise InterruptedError(label)

    lxml_et = _load_lxml()
    if lxml_et is not None and not strip_namespaces:
        parser = lxml_et.XMLParser(
            resolve_entities=False,
            no_network=True,
            huge_tree=False,
            strip_cdata=False,
            remove_comments=False,
            load_dtd=False,
        )
        try:
            root = lxml_et.fromstring(text.encode("utf-8"), parser=parser)
        except Exception as exc:
            raise ValueError(f"无法安全解析 {label}：{exc}") from exc
        check_xml_limits(root, max_elements=max_elements, max_depth=max_depth, stop_check=stop_check, label=label)
        return root

    return parse_xml_bytes_expat(
        text.encode("utf-8"),
        allow_external_doctype=allow_external_doctype,
        max_elements=max_elements,
        max_depth=max_depth,
        strip_namespaces=strip_namespaces,
        stop_check=stop_check,
        label=label,
    )


def parse_xml_bytes_expat(
    data: bytes,
    *,
    allow_external_doctype: bool = False,
    max_elements: int = DEFAULT_MAX_ELEMENTS,
    max_depth: int = DEFAULT_MAX_DEPTH,
    strip_namespaces: bool = False,
    stop_check: Callable[[], Any] | None = None,
    label: str = "XML",
) -> _ET.Element:
    """Bounded expat parser that rejects internal DTD subsets and enforces element/depth caps."""
    parser = _expat.ParserCreate(namespace_separator="}")
    builder = _ET.TreeBuilder()
    depth = count = 0

    def _start(name: str, attrs: dict[str, str]) -> None:
        nonlocal depth, count
        depth += 1
        count += 1
        if depth > max_depth or count > max_elements:
            raise ValueError(f"{label} 超出结构安全上限。")
        if stop_check is not None and (count & 2047) == 0 and stop_check():
            raise InterruptedError(label)
        tag = name.rsplit("}", 1)[-1] if strip_namespaces else (
            "{" + name if "}" in name else name
        )
        builder.start(tag, attrs)

    def _end(name: str) -> None:
        nonlocal depth
        tag = name.rsplit("}", 1)[-1] if strip_namespaces else (
            "{" + name if "}" in name else name
        )
        builder.end(tag)
        depth -= 1

    def _doctype(_name: str, _system: str | None, _public: str | None, internal: bool) -> None:
        if not allow_external_doctype or internal:
            raise ValueError(f"{label} 包含不安全的 DTD 声明，拒绝解析。")

    parser.StartElementHandler = _start
    parser.EndElementHandler = _end
    parser.CharacterDataHandler = builder.data
    parser.StartDoctypeDeclHandler = _doctype
    parser.ExternalEntityRefHandler = lambda *_: 0
    parser.SetParamEntityParsing(_expat.XML_PARAM_ENTITY_PARSING_NEVER)
    try:
        parser.Parse(data, True)
        return builder.close()
    except (_expat.ExpatError, LookupError, UnicodeError) as exc:
        raise ValueError(f"无法安全解析 {label}：{exc}") from exc


def make_cdata(text: str) -> Any:
    """Wrap text in lxml.etree.CDATA when lxml is available, else return plain str."""
    lxml_et = _load_lxml()
    if lxml_et is not None:
        return lxml_et.CDATA(str(text))
    return str(text)


def serialize_xml(root: Any, *, xml_declaration: bool = True, encoding: str = "utf-8") -> bytes:
    """Serialize an lxml or ElementTree element cleanly to UTF-8 bytes."""
    lxml_et = _load_lxml()
    if lxml_et is not None and isinstance(root, lxml_et._Element):
        return bytes(lxml_et.tostring(root, xml_declaration=xml_declaration, encoding=encoding))
    return _ET.tostring(root, encoding=encoding, xml_declaration=xml_declaration)


__all__ = (
    "DEFAULT_MAX_DEPTH",
    "DEFAULT_MAX_ELEMENTS",
    "check_xml_limits",
    "has_lxml",
    "make_cdata",
    "parse_xml_bytes_expat",
    "parse_xml_text",
    "reject_dtd_entity",
    "serialize_xml",
    "validate_utf8_xml",
    "xml_backend",
)
