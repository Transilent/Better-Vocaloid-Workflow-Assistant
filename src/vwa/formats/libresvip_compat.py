"""Version-checked LibreSVIP compatibility adapter and scoped environment session.

Isolates upstream LibreSVIP 2.9.2 quirks and APPDATA sandboxing out of
``project_convert_worker.py`` so callers never leak mutated process environment
variables across runs.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import sys
from typing import Iterator

from vwa.app.common import DATA_ROOT, ROOT
from vwa.formats.conversion_registry import export_runtime

SUPPORTED_LIBRESVIP_PREFIX = "2.9."


@dataclass(frozen=True)
class LibreSvipRuntimeInfo:
    runtime_dir: Path
    settings_dir: Path
    version: str
    vsqx_patch_applied: bool
    svip_patch_applied: bool = False


def svp_continuation_marker(text: str | None) -> str | None:
    """Recognize standalone holds and syllable markers without changing words."""
    token = str(text or "").strip()
    if token in ("-", "－", "−", "—", "―", "–"):
        return "-"
    return "+" if token == "+" else None


def protect_svp_continuations() -> None:
    """Preserve tied notes when LibreSVIP serializes a Synthesizer V project."""
    from libresvip.plugins.svp import phoneme_utils, synthv_generator
    from libresvip.plugins.svp.model import SVNote

    if getattr(phoneme_utils.sv_g2p, "_vwa_preserves_continuations", False):
        return
    base_g2p = phoneme_utils.sv_g2p
    base_normalize = SVNote.normalize_phoneme

    def normalize_phoneme(cls, note):
        marker = svp_continuation_marker(note.lyric)
        return marker if marker and not note.pronunciation else base_normalize(note)

    def sv_g2p(lyrics, languages):
        # Feed the original converter contiguous sung words. A tied note has
        # no new syllable or phoneme timing of its own.
        phonemes, words, locales = [], [], []
        for lyric, language in zip(lyrics, languages):
            if svp_continuation_marker(lyric):
                phonemes.extend(base_g2p(words, locales))
                words.clear()
                locales.clear()
                phonemes.append("-")
            else:
                words.append(lyric)
                locales.append(language)
        phonemes.extend(base_g2p(words, locales))
        return phonemes

    sv_g2p._vwa_preserves_continuations = True
    phoneme_utils.sv_g2p = synthv_generator.sv_g2p = sv_g2p
    SVNote.normalize_phoneme = classmethod(normalize_phoneme)


def svip_continuation_marker(text: str | None) -> str | None:
    """Recognize cross-editor slur/melisma continuation markers for X Studio SVIP."""
    raw = str(text or "").strip()
    if not raw:
        return None
    if raw in ("-", "－", "−", "—", "―", "–"):
        return "-"
    from vwa.preparation.preparation_languages import lyric_continuation

    if lyric_continuation(raw) is not None:
        return "-"
    return None


def apply_svip_compat_patches() -> tuple[str, bool]:
    """Preserve slur/continuation notes as '-' when LibreSVIP 2.9.x writes binary SVIP."""
    try:
        import libresvip
        version = str(getattr(libresvip, "__version__", "unknown"))
    except ImportError:
        return "missing", False

    try:
        from libresvip.plugins.svip.binsvip_generator import BinarySvipGenerator
    except ImportError:
        return version, False

    if getattr(BinarySvipGenerator.generate_note, "_vwa_preserves_continuations", False):
        return version, True

    base_generate_note = BinarySvipGenerator.generate_note

    def _patched_generate_note(self, note):
        xs_note = base_generate_note(self, note)
        if xs_note is not None and svip_continuation_marker(note.lyric) == "-":
            xs_note.lyric = "-"
            xs_note.pronouncing = ""
        return xs_note

    _patched_generate_note._vwa_preserves_continuations = True
    BinarySvipGenerator.generate_note = _patched_generate_note
    return version, True


def apply_vsqx_compat_patches() -> tuple[str, bool]:
    """Apply narrow compatibility shims for LibreSVIP 2.9.x VSQX controller bugs."""
    try:
        import libresvip
        version = str(getattr(libresvip, "__version__", "unknown"))
    except ImportError:
        return "missing", False

    try:
        from libresvip.model.vocaloid.controller_registry import VocaloidParameterDef, get_param_def
        from libresvip.plugins.vsqx.model import Vsq3MCtrl, Vsq3TypeParamAttr, Vsq4MCtrl, Vsq4TypeParamAttr
        from libresvip.plugins.vsqx.vocaloid_controllers import VsqxControllerAdapter
    except ImportError:
        return version, False

    applied = False
    if not hasattr(VocaloidParameterDef, "vsqx_name"):
        VocaloidParameterDef.vsqx_name = property(lambda self: self.vsq_name)
        applied = True

    if not getattr(VsqxControllerAdapter, "_vwa_patched", False):
        def _patched_create_mctrl_list(self, curve, mctrl_class):
            if curve.is_empty():
                return []
            param_def = get_param_def(curve.name)
            if param_def is not None and param_def.vsq_name and hasattr(self.param_names, param_def.vsq_name):
                vsqx_param_id = self.param_names[param_def.vsq_name].value
            elif param_def is not None and param_def.vsq_name:
                vsqx_param_id = param_def.vsq_name
            else:
                vsqx_param_id = curve.name
            attr_cls = (
                Vsq4TypeParamAttr if mctrl_class is Vsq4MCtrl else (
                    Vsq3TypeParamAttr if mctrl_class is Vsq3MCtrl else None
                )
            )
            mctrl_list = []
            for event in curve.events:
                attr_val = (
                    attr_cls(type_param_attr_id=vsqx_param_id, value=event.value)
                    if attr_cls is not None
                    else {"type_param_attr_id": vsqx_param_id, "value": event.value}
                )
                mctrl_list.append(mctrl_class(pos_tick=event.pos, attr=attr_val))
            return mctrl_list

        VsqxControllerAdapter.create_mctrl_list = _patched_create_mctrl_list
        VsqxControllerAdapter._vwa_patched = True
        applied = True

    return version, applied or bool(getattr(VsqxControllerAdapter, "_vwa_patched", False))


def bootstrap_libresvip(
    *,
    root: Path | None = None,
    data_root: Path | None = None,
    protect_svp: bool = False,
) -> LibreSvipRuntimeInfo:
    """Initialize LibreSVIP in the isolated converter worker process."""
    base_root = ROOT if root is None else Path(root)
    base_data = DATA_ROOT if data_root is None else Path(data_root)
    runtime = export_runtime(base_root)
    if runtime is None:
        raise FileNotFoundError("工程互转运行库缺失（dependencies/export/libresvip）。")
    settings = base_data / "cache" / "export-app"
    settings.mkdir(parents=True, exist_ok=True)
    os.environ["APPDATA"] = os.environ["LOCALAPPDATA"] = str(settings)
    if str(runtime) not in sys.path:
        sys.path.insert(0, str(runtime))
    if protect_svp:
        protect_svp_continuations()
    version, patched = apply_vsqx_compat_patches()
    _, svip_patched = apply_svip_compat_patches()
    return LibreSvipRuntimeInfo(
        runtime_dir=runtime,
        settings_dir=settings,
        version=version,
        vsqx_patch_applied=patched,
        svip_patch_applied=svip_patched,
    )


@contextmanager
def LibreSvipSession(
    *,
    root: Path | None = None,
    data_root: Path | None = None,
    protect_svp: bool = False,
) -> Iterator[LibreSvipRuntimeInfo]:
    """Scoped context manager that isolates APPDATA/LOCALAPPDATA and restores them on exit."""
    prev_appdata = os.environ.get("APPDATA")
    prev_local = os.environ.get("LOCALAPPDATA")
    try:
        yield bootstrap_libresvip(root=root, data_root=data_root, protect_svp=protect_svp)
    finally:
        if prev_appdata is None:
            os.environ.pop("APPDATA", None)
        else:
            os.environ["APPDATA"] = prev_appdata
        if prev_local is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = prev_local


__all__ = (
    "LibreSvipRuntimeInfo",
    "LibreSvipSession",
    "SUPPORTED_LIBRESVIP_PREFIX",
    "apply_svip_compat_patches",
    "apply_vsqx_compat_patches",
    "bootstrap_libresvip",
    "protect_svp_continuations",
    "svip_continuation_marker",
    "svp_continuation_marker",
)
