"""Typed extension-seam contracts (Protocols & TypedDicts) for VWA core boundaries.

Pure typing module: zero Qt imports, zero heavy runtime imports, zero intra-VWA
imports (leaf node in the import graph so any domain can depend on it safely).
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Literal, Protocol, TypedDict, runtime_checkable

FormatGroup = Literal['core', 'extended', 'lyrics']
FeatureStatus = Literal['direct', 'approximated', 'unsupported', 'disabled', 'skipped']


class CapabilityStatusRecord(TypedDict, total=False):
    """Normalized status payload returned by component probes and UI catalog rows."""

    id: str
    component_id: str
    ready: bool
    state: str
    status: str
    installed_bytes: int
    missing_bytes: int
    download_bytes: int
    install_bytes: int
    required_bytes: int
    reserve_bytes: int | None
    can_install: bool
    can_use: bool
    variant: str
    runtime: str
    error_code: str
    detail: str


@runtime_checkable
class CapabilityProvider(Protocol):
    """Runtime capability evaluator mapping requests and inventory to deterministic plans."""

    def describe(self, component_id: str) -> Mapping[str, Any]: ...

    def dependency_closure(self, requirements: Iterable[Any]) -> tuple[Any, ...]: ...

    def plan(
        self,
        request: Any,
        inventory: Mapping[str, Any],
        *,
        generation: int = 0,
    ) -> Any: ...

    def require(
        self,
        request: Any,
        inventory: Mapping[str, Any],
        *,
        generation: int = 0,
    ) -> Any: ...


@runtime_checkable
class ScoreFormatSpecProtocol(Protocol):
    """Declarative metadata contract for a supported vocal-synth or score format."""

    @property
    def id(self) -> str: ...

    @property
    def label(self) -> str: ...

    @property
    def short_label(self) -> str: ...

    @property
    def extensions(self) -> tuple[str, ...]: ...

    @property
    def group(self) -> str: ...

    @property
    def can_read(self) -> bool: ...

    @property
    def can_write(self) -> bool: ...

    @property
    def supports_pitch(self) -> bool: ...

    @property
    def supports_instrumental(self) -> bool: ...

    @property
    def supports_multitrack(self) -> bool: ...

    @property
    def high_fidelity_reader(self) -> bool: ...

    @property
    def note(self) -> str: ...


@runtime_checkable
class ScoreFormatAdapter(Protocol):
    """Native vocal-synth project adapter contract (read, inspect layout, serialize)."""

    def read(self, path: str | Path) -> Any: ...

    def encode(self, data: Any) -> bytes: ...

    def Layout(self, data: Any) -> Any: ...


@runtime_checkable
class SeparationEngineSpec(Protocol):
    """Declarative contract for a pluggable vocal separation model and backend."""

    @property
    def model_id(self) -> str: ...

    @property
    def backend(self) -> str: ...

    @property
    def adapter(self) -> str: ...

    @property
    def license(self) -> str: ...

    @property
    def status(self) -> str: ...

    @property
    def allowed_in_production(self) -> bool: ...

    @property
    def output_stems(self) -> tuple[str, ...]: ...

    @property
    def model_path(self) -> str: ...

    @property
    def config_path(self) -> str: ...

    @property
    def sha256(self) -> str: ...

    @property
    def chunk_size(self) -> int: ...

    @property
    def num_overlap(self) -> int: ...


class DiagnosticMatch(TypedDict, total=False):
    """Privacy-safe structured classification emitted by a diagnostic rule."""

    code: str
    title: str
    guidance: str
    exception: str
    http: int
    winerror: int
    errno: int
    exit_code: int
    phase: str
    stderr_tail: str


@runtime_checkable
class DiagnosticRuleProtocol(Protocol):
    """Extensible error classification rule emitting structured, privacy-safe diagnostics."""

    @property
    def rule_id(self) -> str: ...

    @property
    def code(self) -> str: ...

    def match(
        self,
        error: BaseException | None = None,
        *,
        raw: str = '',
        exit_code: int | None = None,
        phase: str = '',
    ) -> DiagnosticMatch | None: ...


class PVExportResult(TypedDict, total=False):
    """Result record returned by a PV or editor handoff export target."""

    target_id: str
    output_path: str
    files: list[str]
    warnings: list[str]
    experimental: bool
    metadata: dict[str, Any]


@runtime_checkable
class PVExportTargetProtocol(Protocol):
    """Extensible handoff/export target for video editors and PV toolchains."""

    @property
    def target_id(self) -> str: ...

    @property
    def label(self) -> str: ...

    @property
    def required_components(self) -> tuple[str, ...]: ...

    def is_available(self) -> bool: ...

    def export(
        self,
        stage_dir: str | Path,
        clip: Any,
        **options: Any,
    ) -> PVExportResult | None: ...


__all__ = (
    'CapabilityProvider',
    'CapabilityStatusRecord',
    'DiagnosticMatch',
    'DiagnosticRuleProtocol',
    'FeatureStatus',
    'FormatGroup',
    'PVExportResult',
    'PVExportTargetProtocol',
    'ScoreFormatAdapter',
    'ScoreFormatSpecProtocol',
    'SeparationEngineSpec',
)
