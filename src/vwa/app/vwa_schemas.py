"""Pydantic v2 typed schemas for VWA configuration and preparation job specs.

Lazily imports Pydantic v2 from the bundled ``dependencies/export/`` runtime via
``vwa.app.runtime_deps.import_pydantic()`` so startup stays fast and zero extra wheels
are duplicated.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Any, Literal, Mapping

from vwa.app.runtime_deps import import_pydantic


@lru_cache(maxsize=1)
def _build_models():
    pyd = import_pydantic()
    BaseModel = pyd.BaseModel
    ConfigDict = pyd.ConfigDict
    Field = pyd.Field

    class GeneralConfigModel(BaseModel):
        model_config = ConfigDict(extra="allow")
        language: str = "zh_CN"
        theme: str = "system"
        material: str = "auto"
        ui_scale: float = Field(default=1.0, ge=0.5, le=3.0)
        reduced_motion: bool = False

    class HardwareConfigModel(BaseModel):
        model_config = ConfigDict(extra="allow")
        audio_device_id: str = "auto"
        gpu_backend: str = "auto"
        cpu_threads: int = Field(default=0, ge=0, le=256)
        qt_graphics_api: str = "auto"
        alignment_engine: str = "tifa"

    class NetworkStorageConfigModel(BaseModel):
        model_config = ConfigDict(extra="allow")
        proxy_mode: str = "system"
        proxy_url: str = ""
        preferred_mirror: str = "auto"
        max_parallel_downloads: int = Field(default=2, ge=1, le=16)
        default_jobs_dir: str = ""
        registered_job_roots: list[str] = Field(default_factory=list)
        registered_jobs: list[str] = Field(default_factory=list)

    class UpdatesConfigModel(BaseModel):
        model_config = ConfigDict(extra="allow")
        auto_check: bool = True
        auto_download: bool = True
        channel: str = "stable"

    class VwaConfigModel(BaseModel):
        model_config = ConfigDict(extra="allow")
        schema_version: int = 4
        python: str = "dependencies/vocal2midi/python/python.exe"
        vocal2midi: str = "dependencies/vocal2midi2"
        ffmpeg: str = "dependencies/ffmpeg/ffmpeg.exe"
        mdx_model: str = "dependencies/models/UVR-MDX-NET-Inst_HQ_3.onnx"
        mdx_metadata: str = "dependencies/models/mdx-model-data.json"
        default_source: str = ""
        attribution: str = "source_and_upstream"
        separation_device: str = "dml"
        midi_device: str = "dml"
        chorus_model: str = "models/UVR_MDXNET_KARA_2.onnx"
        chorus_metadata: str = "models/mdx-model-data.json"
        mdx_overlap: float = Field(default=0.5, ge=0.0, le=0.99)
        mdx_denoise: bool = True
        general: GeneralConfigModel = Field(default_factory=GeneralConfigModel)
        hardware: HardwareConfigModel = Field(default_factory=HardwareConfigModel)
        network_storage: NetworkStorageConfigModel = Field(default_factory=NetworkStorageConfigModel)
        updates: UpdatesConfigModel = Field(default_factory=UpdatesConfigModel)

    class CreateJobSpec(BaseModel):
        """Typed specification replacing 45 loose positional/keyword parameters of pipeline.create_job."""

        model_config = ConfigDict(extra="forbid")
        source: str = ""
        lyrics: str = ""
        language: str = "zh"
        recognize_lyrics: bool = True
        parent: Any = None
        voice_mode: str = "dual"
        imported_stems: Any = None
        midi_steps: int = Field(default=8, ge=1, le=256)
        midi_quantize_grid: Literal["off", "1/4", "1/8", "1/16", "1/32", "1/64"] = "off"
        midi_quantize_mode: Literal["smart", "simple", "bayes", "dp"] = "smart"
        midi_quantize_simplicity: float = Field(default=2.5, ge=0.0, le=6.0)
        backing_lyrics: str = ""
        backing_fill_from_lead: bool = False
        remember: bool = True
        local_music: Any = None
        roformer_device: str = "auto"
        zh_lyric_mode: str = "hanzi"
        yue_lyric_mode: str = "hanzi"
        ja_lyric_mode: str = "romaji"
        workflow_graph: Any = None
        separation_device: str | None = None
        midi_device: str | None = None
        midi_backend: str | None = None
        alignment_engine: str | None = None
        project_formats: Any = None
        auto_harmony_mode: Literal["none", "upper_3rd", "lower_3rd", "dual_3rd", "octave_up", "octave_down"] = "none"
        svp_version: str = "sv1_compat"
        audio_formats: Any = None
        wav_bit_depth: Literal["float32", "pcm24", "pcm16"] = "float32"
        export_pitch: Any = None
        include_instrumental: bool = True
        lyric_reference: Any = None
        backing_reference: Any = None
        reference_mode: str = "local"
        subtitles_mode: str = "midi"
        dml_adapter: Any = None
        cpu_threads: int | None = None
        reference_dynamics: bool = False
        dynamics_strength: float = Field(default=0.6, ge=0.0, le=2.0)
        reference_tension: bool = False
        reference_breathiness: bool = False
        reference_voicing: bool = False
        reference_falsetto: bool = False
        separation_flow: str = "cascade"
        analysis_dereverb: bool = True
        reference_calibration: Any = None
        bpm: float | None = None
        expression_density: str = "dense"
        project_export_enabled: bool | None = None
        audio_export_enabled: bool | None = None
        export_preferences: Any = None
        performance_style: str = "none"
        style_strength: float = Field(default=0.6, ge=0.0, le=2.0)
        style_scope: str = "lead"
        style_pitch: bool = False
        prepare_only: bool = False
        style_detail: Any = None
        source_provenance: Any = None
        local_audio_sha256: str | None = None
        single_separator: str | None = None
        expression_tier: str | None = None
        stabilize_pitch_intonation: bool = True
        reference_phoneme_timing: bool = False
        reference_mouth_opening: bool = False
        reference_auto_breath: bool = False

    return {
        "GeneralConfigModel": GeneralConfigModel,
        "HardwareConfigModel": HardwareConfigModel,
        "NetworkStorageConfigModel": NetworkStorageConfigModel,
        "UpdatesConfigModel": UpdatesConfigModel,
        "VwaConfigModel": VwaConfigModel,
        "CreateJobSpec": CreateJobSpec,
    }


def validate_config_model(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a canonical VWA config dict through Pydantic v2 and return a normalized dict."""
    model_cls = _build_models()["VwaConfigModel"]
    return model_cls.model_validate(dict(raw)).model_dump()


def export_config_json_schema() -> dict[str, Any]:
    """Generate JSON Schema for VWA config.json directly from Pydantic v2."""
    return _build_models()["VwaConfigModel"].model_json_schema()


def export_config_example() -> dict[str, Any]:
    """Generate default config.example.json payload from Pydantic v2."""
    return _build_models()["VwaConfigModel"]().model_dump()


def build_create_job_spec(**kwargs: Any) -> Any:
    """Validate and construct a ``CreateJobSpec`` Pydantic v2 instance."""
    return _build_models()["CreateJobSpec"](**kwargs)
