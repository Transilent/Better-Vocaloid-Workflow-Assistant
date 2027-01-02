"""Declarative Separator Engine Registry for preparation separation backends.

Centralizes separation engine specifications, runtime isolation guarantees
(``runtime.amd_roformer_onnx_isolation``), Starter Bundle ``duality``
capability routing (PM-057), readiness gates, fallback ordering, and stage
dispatch so adding new separation backends requires only registration.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from vwa.preparation.separation_stages import (
    SeparationContext,
    SeparationPassResult,
    run_duality_pass,
    run_mdx_pass,
)


@runtime_checkable
class SeparatorEngine(Protocol):
    """Protocol implemented by every registered separation engine specification."""

    @property
    def id(self) -> str: ...

    @property
    def backend(self) -> str: ...

    @property
    def fallback_order(self) -> tuple[str, ...]: ...

    def check_ready(self) -> None: ...

    def execute(self, ctx: SeparationContext) -> SeparationPassResult: ...


@dataclass(frozen=True)
class SeparatorSpec:
    """Declarative specification for one separation engine/mode."""

    id: str
    name: str
    backend: str
    isolated_runtime: bool = False
    requires_pytorch: bool = False
    requires_mdx_vocals: bool = False
    requires_mdx_karaoke: bool = False
    supports_single_mode: bool = False
    supports_dual_mode: bool = True
    supports_independent_flow: bool = False
    normalizes_independent_to_cascade: bool = False
    uses_roformer_device: bool = False
    allowed_devices: tuple[str, ...] = ("auto", "cpu")
    fallback_order: tuple[str, ...] = ()
    pass1_model_id: str = ""
    pass2_model_id: str = ""
    component_ids: tuple[str, ...] = ()
    production_default: bool = False
    experimental: bool = False
    require_ready: Callable[[], Any] | None = None
    executor: Callable[[SeparationContext], SeparationPassResult] | None = None

    def check_ready(self) -> None:
        """Verify runtime/component readiness for this separator engine."""
        if self.require_ready is not None:
            self.require_ready()

    def execute(self, ctx: SeparationContext) -> SeparationPassResult:
        """Execute this separator engine against a prepared SeparationContext."""
        if self.executor is None:
            raise NotImplementedError(f"Separator engine '{self.id}' has no registered executor.")
        return self.executor(ctx)


def _require_roformer_legacy_ready() -> None:
    from vwa.app.optional_components import require_ready

    require_ready()


def _require_roformer_onnx_ready() -> None:
    from vwa.preparation.roformer_onnx_component import require_ready

    require_ready()


def _require_duality_ready() -> None:
    from vwa.preparation.roformer_onnx_component import duality_require_ready

    duality_require_ready()


def _require_duality_karaoke_ready() -> None:
    from vwa.preparation.roformer_onnx_component import duality_require_ready, require_ready

    duality_require_ready()
    require_ready()


def _validate_separator_spec(spec: SeparatorSpec) -> SeparatorSpec:
    if not isinstance(spec, SeparatorSpec):
        raise TypeError("Expected a SeparatorSpec instance.")
    if not isinstance(spec.id, str) or not spec.id.strip():
        raise ValueError("SeparatorSpec.id must be a non-empty string.")
    if spec.id == "import":
        raise ValueError("'import' is reserved for imported stem mode.")
    if not isinstance(spec.backend, str) or not spec.backend.strip():
        raise ValueError(f"SeparatorSpec '{spec.id}' must declare a non-empty backend.")
    if spec.production_default and spec.requires_pytorch:
        raise ValueError(
            "Default production separator must not require PyTorch/CUDA (runtime.amd_roformer_onnx_isolation)."
        )
    if spec.backend == "onnx_webgpu" and not spec.isolated_runtime:
        raise ValueError(
            "Optional WebGPU separation runtimes must stay isolated (runtime.amd_roformer_onnx_isolation)."
        )
    if spec.id in spec.fallback_order:
        raise ValueError(f"SeparatorSpec '{spec.id}' cannot list itself in fallback_order.")
    return spec


def _builtin_specs() -> tuple[SeparatorSpec, ...]:
    return (
        SeparatorSpec(
            id="single",
            name="MDX-Net DirectML (Single Vocal)",
            backend="onnx_dml",
            isolated_runtime=False,
            requires_pytorch=False,
            requires_mdx_vocals=True,
            requires_mdx_karaoke=False,
            supports_single_mode=True,
            supports_dual_mode=False,
            uses_roformer_device=False,
            allowed_devices=("auto", "dml", "cpu"),
            fallback_order=(),
            pass1_model_id="mdx_vocals",
            component_ids=("uvr_inst",),
            executor=run_mdx_pass,
        ),
        SeparatorSpec(
            id="dual",
            name="MDX-Net DirectML + Karaoke 2 (Built-in Dual)",
            backend="onnx_dml",
            isolated_runtime=False,
            requires_pytorch=False,
            requires_mdx_vocals=True,
            requires_mdx_karaoke=True,
            supports_single_mode=False,
            supports_dual_mode=True,
            uses_roformer_device=False,
            allowed_devices=("auto", "dml", "cpu"),
            fallback_order=("single",),
            pass1_model_id="mdx_vocals",
            pass2_model_id="mdx_karaoke",
            component_ids=("uvr_inst", "builtin"),
            production_default=True,
            executor=run_mdx_pass,
        ),
        # PM-057: Starter Bundle duality is self-contained 3-stem and never requires MDX/uvr_inst.
        SeparatorSpec(
            id="duality",
            name="Mel-Band RoFormer Duality+KARA2 (3-Stem ONNX/WebGPU)",
            backend="onnx_webgpu",
            isolated_runtime=True,
            requires_pytorch=False,
            requires_mdx_vocals=False,
            requires_mdx_karaoke=False,
            supports_single_mode=True,
            supports_dual_mode=True,
            uses_roformer_device=True,
            allowed_devices=("auto", "webgpu", "cpu"),
            fallback_order=("dual", "single"),
            pass1_model_id="duality_kara2",
            component_ids=("duality_kara2",),
            require_ready=_require_duality_ready,
            executor=run_duality_pass,
        ),
        SeparatorSpec(
            id="duality_karaoke",
            name="Duality+KARA2 + BS-RoFormer Karaoke (ONNX/WebGPU)",
            backend="onnx_webgpu",
            isolated_runtime=True,
            requires_pytorch=False,
            requires_mdx_vocals=False,
            requires_mdx_karaoke=False,
            supports_single_mode=False,
            supports_dual_mode=True,
            normalizes_independent_to_cascade=True,
            uses_roformer_device=True,
            allowed_devices=("auto", "webgpu", "cpu"),
            fallback_order=("duality", "roformer_onnx", "dual"),
            pass1_model_id="duality_kara2",
            pass2_model_id="bs_roformer_karaoke_onnx",
            component_ids=("duality_kara2", "roformer_onnx"),
            require_ready=_require_duality_karaoke_ready,
            executor=run_duality_pass,
        ),
        SeparatorSpec(
            id="roformer_onnx",
            name="MDX-Net + BS-RoFormer Karaoke (ONNX/WebGPU)",
            backend="hybrid_dml_webgpu",
            isolated_runtime=True,
            requires_pytorch=False,
            requires_mdx_vocals=True,
            requires_mdx_karaoke=False,
            supports_single_mode=True,
            supports_dual_mode=True,
            supports_independent_flow=True,
            uses_roformer_device=True,
            allowed_devices=("auto", "webgpu", "cpu"),
            fallback_order=("duality", "dual"),
            pass1_model_id="mdx_vocals",
            pass2_model_id="bs_roformer_karaoke_onnx",
            component_ids=("uvr_inst", "roformer_onnx"),
            experimental=True,
            require_ready=_require_roformer_onnx_ready,
            executor=run_mdx_pass,
        ),
        SeparatorSpec(
            id="roformer",
            name="MDX-Net + BS-RoFormer Karaoke (Legacy PyTorch)",
            backend="pytorch_legacy",
            isolated_runtime=True,
            requires_pytorch=True,
            requires_mdx_vocals=True,
            requires_mdx_karaoke=False,
            supports_single_mode=True,
            supports_dual_mode=True,
            supports_independent_flow=True,
            uses_roformer_device=True,
            allowed_devices=("auto", "cuda", "cpu"),
            fallback_order=("roformer_onnx", "duality", "dual"),
            pass1_model_id="mdx_vocals",
            pass2_model_id="bs_roformer_karaoke_pt",
            component_ids=("uvr_inst", "roformer"),
            require_ready=_require_roformer_legacy_ready,
            executor=run_mdx_pass,
        ),
    )


class SeparatorRegistry:
    """Mutable registry mapping separator IDs to declarative SeparatorSpec entries."""

    def __init__(self, initial: tuple[SeparatorSpec, ...] = ()) -> None:
        self._specs: dict[str, SeparatorSpec] = {}
        for spec in initial:
            self.register(spec)

    def register(self, spec: SeparatorSpec, *, replace: bool = False) -> SeparatorSpec:
        validated = _validate_separator_spec(spec)
        if not replace and validated.id in self._specs:
            raise ValueError(f"Separator '{validated.id}' is already registered.")
        self._specs[validated.id] = validated
        return validated

    def unregister(self, separator_id: str) -> bool:
        return self._specs.pop(separator_id, None) is not None

    def get(self, separator_id: str) -> SeparatorSpec | None:
        return self._specs.get(separator_id)

    def __contains__(self, separator_id: object) -> bool:
        return isinstance(separator_id, str) and separator_id in self._specs

    def list(
        self,
        *,
        backend: str | None = None,
        production_only: bool = False,
        supports_single: bool | None = None,
        isolated_only: bool | None = None,
    ) -> tuple[SeparatorSpec, ...]:
        result: list[SeparatorSpec] = []
        for spec in self._specs.values():
            if backend is not None and spec.backend != backend:
                continue
            if production_only and (spec.experimental or spec.requires_pytorch):
                continue
            if supports_single is not None and spec.supports_single_mode is not supports_single:
                continue
            if isolated_only is not None and spec.isolated_runtime is not isolated_only:
                continue
            result.append(spec)
        return tuple(result)

    def fallback_chain(self, separator_id: str) -> tuple[SeparatorSpec, ...]:
        """Return the ordered deduplicated resolution chain starting at separator_id."""
        if separator_id not in self._specs:
            raise KeyError(f"Unknown separator '{separator_id}'")
        chain: list[SeparatorSpec] = []
        seen: set[str] = set()
        queue: list[str] = [separator_id]
        while queue:
            current = queue.pop(0)
            if current in seen:
                continue
            seen.add(current)
            spec = self._specs.get(current)
            if spec is None:
                continue
            chain.append(spec)
            for candidate in spec.fallback_order:
                if candidate not in seen:
                    queue.append(candidate)
        return tuple(chain)

    def resolve(
        self,
        separator_id: str,
        *,
        single_separator: str | None = None,
        require_available: bool = False,
        availability: Callable[[SeparatorSpec], bool] | None = None,
    ) -> SeparatorSpec:
        """Resolve an engine spec, optionally walking fallback_order when unavailable."""
        effective_id = resolve_effective_separator_id(separator_id, single_separator)
        if effective_id not in self._specs:
            raise ValueError(f"Unknown separator {effective_id}")
        if not require_available and availability is None:
            return self._specs[effective_id]
        checker = availability if availability is not None else _default_availability
        for spec in self.fallback_chain(effective_id):
            if checker(spec):
                return spec
        raise LookupError(f"No available separator engine found for '{effective_id}'.")


def _default_availability(spec: SeparatorSpec) -> bool:
    try:
        spec.check_ready()
        return True
    except (FileNotFoundError, RuntimeError, ValueError, OSError):
        return False


DEFAULT_SEPARATOR_REGISTRY = SeparatorRegistry(_builtin_specs())


def resolve_effective_separator_id(mode: str, single_separator: str | None = None) -> str:
    """Resolve effective separator ID from voice_mode and optional single_separator."""
    return str(single_separator or mode)


def register_separator(
    spec: SeparatorSpec,
    *,
    replace: bool = False,
    registry: SeparatorRegistry | None = None,
) -> SeparatorSpec:
    """Register a declarative SeparatorSpec in the target (or default) registry."""
    target = registry if registry is not None else DEFAULT_SEPARATOR_REGISTRY
    return target.register(spec, replace=replace)


def unregister_separator(
    separator_id: str,
    *,
    registry: SeparatorRegistry | None = None,
) -> bool:
    """Remove a separator spec by ID from the target (or default) registry."""
    target = registry if registry is not None else DEFAULT_SEPARATOR_REGISTRY
    return target.unregister(separator_id)


def resolve_separator(
    separator_id: str,
    *,
    single_separator: str | None = None,
    require_available: bool = False,
    availability: Callable[[SeparatorSpec], bool] | None = None,
    registry: SeparatorRegistry | None = None,
) -> SeparatorSpec:
    """Resolve a registered separator spec with optional availability fallback."""
    target = registry if registry is not None else DEFAULT_SEPARATOR_REGISTRY
    return target.resolve(
        separator_id,
        single_separator=single_separator,
        require_available=require_available,
        availability=availability,
    )


def list_separators(
    *,
    backend: str | None = None,
    production_only: bool = False,
    supports_single: bool | None = None,
    isolated_only: bool | None = None,
    registry: SeparatorRegistry | None = None,
) -> tuple[SeparatorSpec, ...]:
    """List registered separator specifications matching optional filters."""
    target = registry if registry is not None else DEFAULT_SEPARATOR_REGISTRY
    return target.list(
        backend=backend,
        production_only=production_only,
        supports_single=supports_single,
        isolated_only=isolated_only,
    )


def fallback_chain(
    separator_id: str,
    *,
    registry: SeparatorRegistry | None = None,
) -> tuple[SeparatorSpec, ...]:
    """Return the ordered fallback chain for a registered separator ID."""
    target = registry if registry is not None else DEFAULT_SEPARATOR_REGISTRY
    return target.fallback_chain(separator_id)


def require_separator_ready(
    separator_id: str,
    *,
    registry: SeparatorRegistry | None = None,
) -> None:
    """Verify readiness for a registered separator (no-op for 'import')."""
    if not separator_id or separator_id == "import":
        return
    target = registry if registry is not None else DEFAULT_SEPARATOR_REGISTRY
    spec = target.get(separator_id)
    if spec is not None:
        spec.check_ready()


def validate_separator_selection(
    voice_mode: str,
    single_separator: str | None = None,
    separation_flow: str = "cascade",
    *,
    registry: SeparatorRegistry | None = None,
) -> tuple[str, str]:
    """Validate voice_mode, single_separator, and separation_flow against the registry.

    Returns ``(effective_separator_id, normalized_separation_flow)``.
    """
    target = registry if registry is not None else DEFAULT_SEPARATOR_REGISTRY
    if single_separator is not None:
        single_spec = target.get(single_separator)
        if (
            voice_mode != "single"
            or single_spec is None
            or single_separator == "single"
            or not single_spec.supports_single_mode
        ):
            raise ValueError("所选分离引擎无法用于当前人声输出。")

    mode_spec = target.get(voice_mode) if voice_mode != "import" else None
    if separation_flow == "independent" and mode_spec is not None and mode_spec.normalizes_independent_to_cascade:
        separation_flow = "cascade"
    if separation_flow not in ("cascade", "independent") or (
        separation_flow == "independent" and (mode_spec is None or not mode_spec.supports_independent_flow)
    ):
        raise ValueError("原曲独立提取目前需要选择 BS-RoFormer 分离组件。")

    if voice_mode != "import" and mode_spec is None:
        raise ValueError("未知的分轨模式。")

    return resolve_effective_separator_id(voice_mode, single_separator), separation_flow
