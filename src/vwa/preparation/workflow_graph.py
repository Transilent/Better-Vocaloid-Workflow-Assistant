"""Ordered linear preparation-stage descriptor (zero preset/export dependencies)."""
from __future__ import annotations

import math

STAGE_ORDER = ("source", "separation", "midi", "subtitles")
NODES = {
    "source": "音乐输入",
    "separation": "分离声部",
    "midi": "生成 MIDI",
    "subtitles": "导出字幕",
}
LINKS = {pair for pair in zip(STAGE_ORDER, STAGE_ORDER[1:])}
VALID_TARGETS = STAGE_ORDER[1:]  # ("separation", "midi", "subtitles")
_VALID_PREFIXES = {STAGE_ORDER[:end]: STAGE_ORDER[end - 1] for end in range(2, len(STAGE_ORDER) + 1)}


def stage_sequence(target: str = "midi") -> tuple[str, ...]:
    """Return the ordered linear stage prefix ending at ``target``."""
    if target not in VALID_TARGETS:
        raise ValueError("请连接音乐输入和分离节点；后续节点需接入同一条流程。")
    return STAGE_ORDER[: STAGE_ORDER.index(target) + 1]


def default_graph(subtitles: bool = False):
    """Build the serialized linear-stage descriptor for midi (default) or subtitles."""
    names = stage_sequence("subtitles" if subtitles else "midi")
    return {
        "nodes": {name: [60 + index * 235, 150] for index, name in enumerate(names)},
        "edges": [list(pair) for pair in zip(names, names[1:])],
    }


def validate_graph(graph):
    """Validate a serialized linear-stage descriptor and return its terminal stage."""
    if not isinstance(graph, dict) or set(graph) != {"nodes", "edges"}:
        raise ValueError("工作流格式无效。")
    nodes, edges = graph["nodes"], graph["edges"]
    if not isinstance(nodes, dict) or not nodes or set(nodes) - set(NODES):
        raise ValueError("工作流包含未知节点。")
    for position in nodes.values():
        if (
            not isinstance(position, list)
            or len(position) != 2
            or any(
                isinstance(v, bool) or not isinstance(v, (float, int)) or not math.isfinite(v) or abs(v) > 10000
                for v in position
            )
        ):
            raise ValueError("节点坐标无效。")
    if not isinstance(edges, list) or any(
        not isinstance(e, list) or len(e) != 2 or any(not isinstance(n, str) for n in e) for e in edges
    ):
        raise ValueError("工作流连接无效。")
    expected = next((prefix for prefix in _VALID_PREFIXES if set(nodes) == set(prefix)), None)
    if expected is None:
        raise ValueError("请连接音乐输入和分离节点；后续节点需接入同一条流程。")
    expected_edges = list(zip(expected, expected[1:]))
    pairs = [tuple(e) for e in edges]
    if len(pairs) != len(expected_edges) or set(pairs) != set(expected_edges):
        raise ValueError("连接顺序应为：音乐输入 → 分离声部 → MIDI → 字幕。")
    return _VALID_PREFIXES[expected]
