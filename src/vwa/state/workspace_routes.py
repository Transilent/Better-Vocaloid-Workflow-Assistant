"""Stable typed workspace route & page registry shared by desktop and command callers."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PageSpec:
    """One page plus its stable ID, routing aliases and sidebar projection."""

    page_id: str
    legacy_index: int
    title: str
    sidebar_order: int = None
    sidebar_gap_before: bool = False
    english_title: str = None
    target: str = None
    focus_step: str = None


@dataclass(frozen=True)
class RouteSpec:
    """Strongly typed route specification replacing ad-hoc string route aliases."""

    route_id: str
    canonical_id: str
    section: str
    title: str
    legacy_index: int
    stage_tool: bool = False
    restorable: bool = True
    sidebar_order: int | None = None
    sidebar_gap_before: bool = False
    english_title: str | None = None
    focus_step: str | None = None
    aliases: tuple[str, ...] = ()

    @property
    def is_alias(self) -> bool:
        return self.route_id != self.canonical_id


PAGE_SPECS = (
    PageSpec(page_id='processing', legacy_index=0, title='准备工作流', sidebar_order=0),
    PageSpec(page_id='components', legacy_index=1, title='模型与组件', sidebar_order=8,
             english_title='Models'),
    PageSpec(page_id='results', legacy_index=2, title='任务与结果', sidebar_order=9,
             english_title='Tasks and results'),
    PageSpec(page_id='publishing', legacy_index=3, title='发布', sidebar_order=6),
    PageSpec(page_id='updates', legacy_index=4, title='设置与更新', sidebar_order=10,
             english_title='Settings'),
    PageSpec(page_id='workflow', legacy_index=5, title='工作流', target='processing'),
    PageSpec(page_id='storage', legacy_index=6, title='缓存与磁盘', target='updates'),
    PageSpec(page_id='subtitles', legacy_index=7, title='歌词转字幕', target='processing',
             focus_step='subtitles'),
    PageSpec(page_id='video_mixdown', legacy_index=8, title='合成视频', sidebar_order=5),
    PageSpec(page_id='tuning', legacy_index=9, title='校对与快速调教', sidebar_order=1),
    PageSpec(page_id='audio_mixdown', legacy_index=10, title='简易混音', sidebar_order=4),
    PageSpec(page_id='tuning_workshop', legacy_index=11, title='风格卡片库', target='tuning'),
    PageSpec(page_id='chorus', legacy_index=12, title='修音工作台', sidebar_order=3,
             english_title='Pitch & Timing'),
    PageSpec(page_id='project_convert', legacy_index=13, title='工程互转', sidebar_order=7,
             sidebar_gap_before=True, english_title='Convert'),
)

STAGE_TOOL_ROUTES = frozenset({'components'})
_SECTION_MAP = {
    'publishing': 'video_mixdown',
    'workflow': 'processing',
    'subtitles': 'processing',
    'storage': 'updates',
}
_NON_RESTORABLE = frozenset({'components', 'workflow', 'storage', 'subtitles'})


def _build_route_specs() -> tuple[RouteSpec, ...]:
    aliases_by_target: dict[str, list[str]] = {}
    for spec in PAGE_SPECS:
        if spec.target:
            aliases_by_target.setdefault(spec.target, []).append(spec.page_id)
    routes: list[RouteSpec] = []
    for spec in PAGE_SPECS:
        canonical = spec.target or spec.page_id
        section = _SECTION_MAP.get(canonical, canonical)
        routes.append(RouteSpec(
            route_id=spec.page_id,
            canonical_id=canonical,
            section=section,
            title=spec.title,
            legacy_index=spec.legacy_index,
            stage_tool=canonical in STAGE_TOOL_ROUTES,
            restorable=spec.page_id not in _NON_RESTORABLE,
            sidebar_order=spec.sidebar_order,
            sidebar_gap_before=spec.sidebar_gap_before,
            english_title=spec.english_title,
            focus_step=spec.focus_step,
            aliases=tuple(aliases_by_target.get(spec.page_id, ())),
        ))
    return tuple(routes)


ROUTE_SPECS: tuple[RouteSpec, ...] = _build_route_specs()
ROUTE_BY_ID: dict[str, RouteSpec] = {spec.route_id: spec for spec in ROUTE_SPECS}


def resolve_route(destination: str | RouteSpec | None) -> RouteSpec | None:
    """Resolve a route string or RouteSpec into its canonical RouteSpec."""
    if isinstance(destination, RouteSpec):
        return ROUTE_BY_ID.get(destination.canonical_id, destination)
    key = str(destination or '').strip()
    if not key:
        return None
    spec = ROUTE_BY_ID.get(key)
    if spec is None:
        return None
    return ROUTE_BY_ID.get(spec.canonical_id, spec)


def canonical_route(destination: str | RouteSpec | None, *, default: str = 'processing') -> str:
    """Return the canonical route ID for a destination or alias."""
    resolved = resolve_route(destination)
    return resolved.canonical_id if resolved is not None else default


def is_stage_tool(destination: str | RouteSpec | None) -> bool:
    """Return True if the route opens as an overlay stage tool (e.g. components)."""
    resolved = resolve_route(destination)
    return bool(resolved and resolved.stage_tool)


def same_section(first: str | RouteSpec | None, second: str | RouteSpec | None) -> bool:
    """Compare two routes by canonical workspace section (e.g. publishing == video_mixdown)."""
    a = resolve_route(first)
    b = resolve_route(second)
    if a is None or b is None:
        return str(first or '') == str(second or '')
    return a.section == b.section


def restorable_routes() -> frozenset[str]:
    """Return the set of route IDs safe to restore on application launch."""
    return frozenset(spec.route_id for spec in ROUTE_SPECS if spec.restorable)


__all__ = (
    'PageSpec',
    'PAGE_SPECS',
    'RouteSpec',
    'ROUTE_SPECS',
    'ROUTE_BY_ID',
    'STAGE_TOOL_ROUTES',
    'resolve_route',
    'canonical_route',
    'is_stage_tool',
    'same_section',
    'restorable_routes',
)
