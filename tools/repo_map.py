"""Compact, zero-dependency line-numbered code skeleton and reference finder for Python and QML.

Helps agents locate exact line ranges in large files (e.g. 2,700-line Main.qml) without reading
thousands of lines into context.

Usage:
  python -B tools/repo_map.py src/quick_ui/Main.qml
  python -B tools/repo_map.py src/vwa/ui/
  python -B tools/repo_map.py --refs verify_source_layout.py
"""
from __future__ import annotations

import argparse
import ast
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]

_QML_TOP_RE = re.compile(r"^([A-Z][A-Za-z0-9_]*)\s*\{")
_QML_ID_RE = re.compile(r"^\s{1,8}id\s*:\s*([A-Za-z_][A-Za-z0-9_]*)")
_QML_OBJ_RE = re.compile(r'^\s+objectName\s*:\s*"([^"]+)"')
_QML_FN_RE = re.compile(r"^\s+function\s+([A-Za-z_][A-Za-z0-9_]*\s*\([^)]*\))")
_QML_SIG_RE = re.compile(r"^\s+signal\s+([A-Za-z_][A-Za-z0-9_]*(?:\s*\([^)]*\))?)")
_QML_PROP_RE = re.compile(r"^\s{1,8}(?:readonly\s+|required\s+|default\s+)?property\s+([A-Za-z0-9_<>.]+)\s+([A-Za-z_][A-Za-z0-9_]*)")


def _fmt_args(args: ast.arguments) -> str:
    names = [a.arg for a in args.posonlyargs + args.args]
    if args.vararg:
        names.append("*" + args.vararg.arg)
    elif args.kwonlyargs:
        names.append("*")
    names.extend(a.arg for a in args.kwonlyargs)
    if args.kwarg:
        names.append("**" + args.kwarg.arg)
    if names and names[0] in ("self", "cls"):
        names = names[1:]
    joined = ", ".join(names)
    return joined if len(joined) <= 60 else joined[:57] + "..."


def _py_decorators(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    tags: list[str] = []
    for dec in node.decorator_list:
        raw = ast.unparse(dec)
        head = raw.split("(", 1)[0].rsplit(".", 1)[-1]
        if head in ("Slot", "Property", "property", "cached_property", "staticmethod", "classmethod"):
            tags.append(f"@{head}")
    return (" ".join(tags) + " ") if tags else ""


def map_python(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    lines_total = len(text.splitlines())
    try:
        rel = path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        rel = str(path)
    out = [f"# {rel} ({lines_total} L)"]
    try:
        tree = ast.parse(text, filename=str(path))
    except SyntaxError as exc:
        out.append(f"  ! SyntaxError L{exc.lineno}: {exc.msg}")
        return out

    doc = ast.get_docstring(tree)
    if doc:
        first = doc.strip().splitlines()[0][:100]
        out.append(f"  doc: {first}")

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            bases = ", ".join(ast.unparse(b) for b in node.bases[:3])
            hdr = f"{node.name}({bases})" if bases else node.name
            out.append(f"  class {hdr}  [L{node.lineno}-L{node.end_lineno}]")
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    dec = _py_decorators(item)
                    prefix = "async " if isinstance(item, ast.AsyncFunctionDef) else ""
                    out.append(f"    {dec}{prefix}def {item.name}({_fmt_args(item.args)})  [L{item.lineno}-L{item.end_lineno}]")
                elif isinstance(item, ast.Assign) and len(item.targets) == 1 and isinstance(item.targets[0], ast.Name):
                    val = ast.unparse(item.value)
                    if val.startswith("Signal("):
                        out.append(f"    signal {item.targets[0].id} = {val}  [L{item.lineno}]")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            dec = _py_decorators(node)
            prefix = "async " if isinstance(node, ast.AsyncFunctionDef) else ""
            out.append(f"  {dec}{prefix}def {node.name}({_fmt_args(node.args)})  [L{node.lineno}-L{node.end_lineno}]")
    return out


def map_qml(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    rows = text.splitlines()
    try:
        rel = path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        rel = str(path)
    out = [f"# {rel} ({len(rows)} L)"]
    for lineno, line in enumerate(rows, 1):
        if m := _QML_TOP_RE.match(line):
            out.append(f"  root {m.group(1)}  [L{lineno}]")
        elif m := _QML_ID_RE.match(line):
            out.append(f"  id:{m.group(1)}  [L{lineno}]")
        elif m := _QML_OBJ_RE.match(line):
            out.append(f"  objectName=\"{m.group(1)}\"  [L{lineno}]")
        elif m := _QML_FN_RE.match(line):
            out.append(f"  function {m.group(1)}  [L{lineno}]")
        elif m := _QML_SIG_RE.match(line):
            out.append(f"  signal {m.group(1)}  [L{lineno}]")
        elif m := _QML_PROP_RE.match(line):
            out.append(f"  prop {m.group(1)} {m.group(2)}  [L{lineno}]")
    return out


def find_refs(token: str, limit: int) -> int:
    scopes = ["src", "tools", "tests", ".github", "packaging"]
    try:
        proc = subprocess.run(
            ["git", "grep", "-n", "-F", "--", token, *scopes],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        hits = proc.stdout.splitlines() if proc.returncode in (0, 1) else []
    except OSError:
        hits = []
        exts = {".py", ".qml", ".js", ".json", ".yml", ".yaml", ".ps1", ".md", ".cs"}
        for sc in scopes:
            base = ROOT / sc
            if not base.is_dir():
                continue
            for p in sorted(base.rglob("*")):
                if p.is_file() and p.suffix in exts and "__pycache__" not in p.parts:
                    rel = p.relative_to(ROOT).as_posix()
                    for idx, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                        if token in line:
                            hits.append(f"{rel}:{idx}:{line}")
    if not hits:
        print(f"No references found for {token!r}")
        return 0
    for line in hits[:limit]:
        print(line[:180])
    if len(hits) > limit:
        print(f"... ({len(hits) - limit} more; re-run with --limit {len(hits)})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("targets", nargs="*", help="Files or directories relative to repo root")
    parser.add_argument("--refs", default="", help="Find all fixed-string references across src/tools/tests/.github/packaging")
    parser.add_argument("--limit", type=int, default=80, help="Max reference hits to print (default: 80)")
    parser.add_argument("--max-lines", type=int, default=300, help="Max output lines per invocation (default: 300)")
    args = parser.parse_args(argv)

    if args.refs:
        return find_refs(args.refs, args.limit)
    if not args.targets:
        parser.error("Provide at least one file/directory target or --refs <token>")

    files: list[Path] = []
    for raw in args.targets:
        p = Path(raw)
        if not p.is_absolute():
            p = (ROOT / p).resolve()
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            for child in sorted(p.rglob("*")):
                if child.is_file() and child.suffix in (".py", ".qml") and "__pycache__" not in child.parts:
                    files.append(child)
        else:
            print(f"WARN: path not found: {raw}", file=sys.stderr)

    printed = 0
    for f in files:
        block = map_python(f) if f.suffix == ".py" else map_qml(f) if f.suffix == ".qml" else []
        for line in block:
            if printed >= args.max_lines:
                print(f"... [truncated at --max-lines {args.max_lines}; narrow target or raise --max-lines]")
                return 0
            print(line)
            printed += 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
