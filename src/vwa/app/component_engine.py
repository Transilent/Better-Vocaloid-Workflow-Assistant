"""Unified Pydantic v2 ComponentSpec & strategy registry backed by ``components/catalog.json``.

Eliminates duplicated if/elif dispatch across component managers by modeling all 14
components declaratively with 3 install/verify strategies:
  - ``repair_archive``: core models/runtimes verified against ``dependencies/manifest.json``
  - ``raw_files``: multi-file SHA-256 feature/ONNX downloads (``chinese``, ``expression``, ``roformer_onnx``)
  - ``wheel_venv``: isolated wheel-based optional runtimes (``roformer``)
"""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
from typing import Any, Callable, Mapping

from vwa import APP_ROOT
from vwa.app.runtime_deps import import_pydantic


_STRATEGY_BY_ID: dict[str, str] = {
    "chinese": "raw_files",
    "expression": "raw_files",
    "roformer_onnx": "raw_files",
    "duality_kara2": "raw_files",
    "dereverb_foxjoy": "raw_files",
    "jizura_pv": "raw_files",
    "pv_jianying": "raw_files",
    "pv_midivisualizer": "raw_files",
    "roformer": "wheel_venv",
}


@lru_cache(maxsize=1)
def _build_catalog_models():
    pyd = import_pydantic()
    BaseModel = pyd.BaseModel
    ConfigDict = pyd.ConfigDict
    Field = pyd.Field

    class MirrorPolicySpec(BaseModel):
        model_config = ConfigDict(extra="allow")
        primary_provider: str = "modelscope"
        modelscope_repo: str = ""
        require_immutable_commit_sha: bool = True

    class ComponentSpec(BaseModel):
        model_config = ConfigDict(extra="allow")
        id: str
        category: str
        title: str
        managed_kind: str
        strategy: str
        selectors: list[str] = Field(default_factory=list)
        manifest_ref: str = ""
        mirror_policy: str = "dual_source_required"
        deprecated: bool = False

    class ComponentCatalogSpec(BaseModel):
        model_config = ConfigDict(extra="allow")
        schema_version: int = Field(default=1, alias="schema")
        description: str = ""
        mirror_policy: MirrorPolicySpec = Field(default_factory=MirrorPolicySpec)
        components: dict[str, ComponentSpec] = Field(default_factory=dict)

    return {
        "MirrorPolicySpec": MirrorPolicySpec,
        "ComponentSpec": ComponentSpec,
        "ComponentCatalogSpec": ComponentCatalogSpec,
    }


def strategy_for_component(component_id: str, managed_kind: str = "") -> str:
    """Resolve canonical installation strategy for a component id."""
    if component_id in _STRATEGY_BY_ID:
        return _STRATEGY_BY_ID[component_id]
    if managed_kind == "core":
        return "repair_archive"
    return "raw_files"


def load_component_catalog(root: str | Path | None = None) -> Any:
    """Parse and validate ``components/catalog.json`` into a Pydantic v2 ``ComponentCatalogSpec``."""
    base = Path(APP_ROOT if root is None else root).resolve()
    catalog_path = base / "components" / "catalog.json"
    raw = json.loads(catalog_path.read_text(encoding="utf-8-sig"))
    models = _build_catalog_models()
    components_raw = raw.get("components") or {}
    enriched: dict[str, dict[str, Any]] = {}
    for cid, row in components_raw.items():
        if not isinstance(row, Mapping):
            continue
        item = dict(row)
        item["id"] = str(cid)
        item.setdefault("strategy", strategy_for_component(str(cid), str(item.get("managed_kind") or "")))
        enriched[str(cid)] = item
    payload = {**raw, "components": enriched}
    return models["ComponentCatalogSpec"].model_validate(payload)


class ComponentStrategyRegistry:
    """Declarative handler registry for ``install`` / ``verify`` / ``uninstall`` dispatch."""

    def __init__(self) -> None:
        self._installers: dict[str, Callable[..., Any]] = {}
        self._verifiers: dict[str, Callable[..., Any]] = {}
        self._uninstallers: dict[str, Callable[..., Any]] = {}

    def register(
        self,
        key: str,
        *,
        install: Callable[..., Any] | None = None,
        verify: Callable[..., Any] | None = None,
        uninstall: Callable[..., Any] | None = None,
    ) -> None:
        if install is not None:
            self._installers[key] = install
        if verify is not None:
            self._verifiers[key] = verify
        if uninstall is not None:
            self._uninstallers[key] = uninstall

    def resolve(self, mapping: Mapping[str, Callable[..., Any]], component_id: str, strategy: str) -> Callable[..., Any] | None:
        return mapping.get(component_id) or mapping.get(strategy)

    def install(self, component_id: str, *, strategy: str, **kwargs: Any) -> Any:
        fn = self.resolve(self._installers, component_id, strategy)
        if fn is None:
            raise ValueError("未知的组件标识。")
        return fn(component_id, **kwargs)

    def verify(self, component_id: str, *, strategy: str, **kwargs: Any) -> Any:
        fn = self.resolve(self._verifiers, component_id, strategy)
        if fn is None:
            raise ValueError("未知的组件标识。")
        return fn(component_id, **kwargs)

    def uninstall(self, component_id: str, *, strategy: str, **kwargs: Any) -> Any:
        fn = self.resolve(self._uninstallers, component_id, strategy)
        if fn is None:
            raise ValueError("这个组件不能单独卸载。")
        return fn(component_id, **kwargs)
