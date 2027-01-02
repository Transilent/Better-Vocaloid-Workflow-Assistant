"""One format catalog for preflight and the isolated LibreSVIP worker."""
from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any

from vwa.app.contracts import FormatGroup


@dataclass(frozen=True)
class FormatSpec:
    id: str
    label: str
    short_label: str
    extensions: tuple[str, ...]
    group: FormatGroup
    can_read: bool
    can_write: bool
    supports_pitch: bool
    supports_instrumental: bool
    supports_multitrack: bool
    high_fidelity_reader: bool = False
    note: str = ''


FORMAT_SPECS: tuple[FormatSpec, ...] = (
    # Core bidirectional + high-fidelity formats
    FormatSpec(
        id='svp', label='Synthesizer V (.svp)', short_label='SVP',
        extensions=('.svp',), group='core',
        can_read=True, can_write=True, supports_pitch=True, supports_instrumental=True,
        supports_multitrack=True, high_fidelity_reader=True,
        note='支持读取 SV1 与 SV2。导出的通用 SVP 可在 SV1 和 SV2 打开。',
    ),
    FormatSpec(
        id='ustx', label='OpenUtau (.ustx)', short_label='USTX',
        extensions=('.ustx',), group='core',
        can_read=True, can_write=True, supports_pitch=True, supports_instrumental=True,
        supports_multitrack=True, high_fidelity_reader=True,
        note='支持多轨、音高曲线与中/日/英续唱符自动适配。',
    ),
    FormatSpec(
        id='vpr', label='VOCALOID 5/6 (.vpr)', short_label='VPR',
        extensions=('.vpr',), group='core',
        can_read=True, can_write=True, supports_pitch=True, supports_instrumental=True,
        supports_multitrack=True, high_fidelity_reader=True,
        note='支持 VOCALOID 5/6 工程读写与多轨结构。',
    ),
    FormatSpec(
        id='vprx', label='VOCALOID 7 (.vprx)', short_label='VPRX',
        extensions=('.vprx',), group='core',
        can_read=True, can_write=True, supports_pitch=True, supports_instrumental=True,
        supports_multitrack=True, high_fidelity_reader=True,
        note='支持 VOCALOID7 乐谱与兼容参数。调音副本保留原工程专有数据。',
    ),
    FormatSpec(
        id='vsqx', label='VOCALOID 3/4 (.vsqx)', short_label='VSQX',
        extensions=('.vsqx',), group='core',
        can_read=True, can_write=True, supports_pitch=True, supports_instrumental=True,
        supports_multitrack=True, high_fidelity_reader=True,
        note='支持 VSQX3/4，英文工程自动补写标准发音音素。',
    ),
    FormatSpec(
        id='ufdata', label='UtaFormatix / ACE 交换 (.ufdata)', short_label='UFData',
        extensions=('.ufdata',), group='core',
        can_read=True, can_write=True, supports_pitch=True, supports_instrumental=False,
        supports_multitrack=True, high_fidelity_reader=True,
        note='通用交换格式。部分编辑器仅导入音符，需保留音高时可尝试 ACEP2。',
    ),
    FormatSpec(
        id='mid', label='标准 MIDI (.mid)', short_label='MIDI',
        extensions=('.mid', '.midi'), group='core',
        can_read=True, can_write=True, supports_pitch=False, supports_instrumental=False,
        supports_multitrack=True, high_fidelity_reader=True,
        note='通用乐谱与歌词 MIDI，适合 DAW、扒谱或参考谱轨。',
    ),
    FormatSpec(
        id='acep', label='ACE Studio (.acep)', short_label='ACEP',
        extensions=('.acep',), group='core',
        can_read=True, can_write=True, supports_pitch=True, supports_instrumental=True,
        supports_multitrack=True, high_fidelity_reader=True,
        note='读取 JSON 与 ACEP2，实验性导出 ACEP2（绝对音高锚点）。请在 ACE Studio 中复核声库和参数。',
    ),
    # Lyrics export formats (output-only)
    FormatSpec(
        id='lrc', label='LRC 滚动歌词 (.lrc)', short_label='LRC',
        extensions=('.lrc',), group='lyrics',
        can_read=False, can_write=True, supports_pitch=False, supports_instrumental=False,
        supports_multitrack=False,
        note='按工程音符时间轴自动生成 UTF-8 LRC 时间戳歌词。',
    ),
    FormatSpec(
        id='srt', label='SRT 视频字幕 (.srt)', short_label='SRT',
        extensions=('.srt',), group='lyrics',
        can_read=False, can_write=True, supports_pitch=False, supports_instrumental=False,
        supports_multitrack=False,
        note='按工程音符时间轴自动生成 UTF-8 SRT 字幕文件。',
    ),
    # Extended formats (powered by bundled LibreSVIP plugins)
    FormatSpec(
        id='ust', label='UTAU (.ust)', short_label='UST',
        extensions=('.ust',), group='extended',
        can_read=True, can_write=True, supports_pitch=True, supports_instrumental=False,
        supports_multitrack=False,
        note='经典 UTAU 单轨格式；多轨导出时建议开启「按人声轨拆分」。',
    ),
    FormatSpec(
        id='svip', label='旧版 X Studio (.svip)', short_label='SVIP',
        extensions=('.svip',), group='extended',
        can_read=True, can_write=True, supports_pitch=True, supports_instrumental=True,
        supports_multitrack=True,
        note='支持 X Studio 二进制工程互转。',
    ),
    FormatSpec(
        id='svip3', label='X Studio 3 (.svip3)', short_label='SVIP3',
        extensions=('.svip3',), group='extended',
        can_read=True, can_write=False, supports_pitch=False, supports_instrumental=False,
        supports_multitrack=True,
        note='读取 X Studio 3 和网易云音乐 X Studio 工程。可将已验证项目的唱音与时间轴转为 MIDI 或 USTX。',
    ),
    FormatSpec(
        id='ccs', label='CeVIO (.ccs)', short_label='CCS',
        extensions=('.ccs',), group='extended',
        can_read=True, can_write=True, supports_pitch=True, supports_instrumental=True,
        supports_multitrack=True,
        note='支持 CeVIO Creative Studio / AI 工程互转。',
    ),
    FormatSpec(
        id='ds', label='DiffSinger (.ds)', short_label='DS',
        extensions=('.ds',), group='extended',
        can_read=True, can_write=True, supports_pitch=True, supports_instrumental=False,
        supports_multitrack=False,
        note='DiffSinger 推理脚本格式；多轨建议勾选单轨或拆分导出。',
    ),
    FormatSpec(
        id='dspx', label='OpenVPI DSPX (.dspx)', short_label='DSPX',
        extensions=('.dspx',), group='extended',
        can_read=True, can_write=True, supports_pitch=True, supports_instrumental=True,
        supports_multitrack=True,
        note='OpenVPI / DiffScope 工程格式。',
    ),
    FormatSpec(
        id='tlpx', label='TuneLab (.tlpx)', short_label='TLPX',
        extensions=('.tlpx',), group='extended',
        can_read=True, can_write=True, supports_pitch=True, supports_instrumental=True,
        supports_multitrack=True,
        note='TuneLab 2.x 默认工程格式（CBOR）。导出后可直接通过「发送到 TuneLab」打开。',
    ),
    FormatSpec(
        id='tlp', label='TuneLab Legacy (.tlp)', short_label='TLP',
        extensions=('.tlp',), group='extended',
        can_read=True, can_write=True, supports_pitch=True, supports_instrumental=True,
        supports_multitrack=True,
        note='TuneLab 旧版 JSON 工程格式；新工程建议使用 .tlpx。',
    ),
    FormatSpec(
        id='musicxml', label='MusicXML (.musicxml)', short_label='MusicXML',
        extensions=('.musicxml', '.xml', '.mxl'), group='extended',
        can_read=True, can_write=True, supports_pitch=False, supports_instrumental=False,
        supports_multitrack=True,
        high_fidelity_reader=True,
        note='通用五线谱交换格式，支持读取压缩 MXL；输出为未压缩 MusicXML。',
    ),
)

SPECS_BY_ID: dict[str, FormatSpec] = {spec.id: spec for spec in FORMAT_SPECS}
EXTENSION_TO_FORMAT: dict[str, str] = {
    ext: spec.id for spec in FORMAT_SPECS for ext in spec.extensions
}
READABLE_FORMATS: tuple[FormatSpec, ...] = tuple(spec for spec in FORMAT_SPECS if spec.can_read)
WRITABLE_FORMATS: tuple[FormatSpec, ...] = tuple(spec for spec in FORMAT_SPECS if spec.can_write)
NATIVE_INSPECT_FORMATS: frozenset[str] = frozenset(('svp', 'ustx', 'vpr', 'vprx', 'vsqx', 'acep', 'ufdata'))
NATIVE_INSPECT_SUFFIXES: frozenset[str] = frozenset(
    ext for fmt in NATIVE_INSPECT_FORMATS for ext in SPECS_BY_ID[fmt].extensions
)
MIDI_SUFFIXES: frozenset[str] = frozenset(SPECS_BY_ID['mid'].extensions)
EXTENDED_PROJECT_SUFFIXES: frozenset[str] = frozenset(
    ext for spec in FORMAT_SPECS if spec.group == 'extended' for ext in spec.extensions if ext != '.xml'
)

# Single source of truth for exportable singing-synth / score project formats.
# Downstream modules (project_io, task_contract, project_state, preset_documents,
# quick_results, quick_history, ui_state) derive their format/suffix sets from these constants.
PROJECT_FORMATS: tuple[str, ...] = (
    'ustx', 'vsqx', 'svp', 'vpr', 'vprx', 'acep', 'ufdata', 'mid',
    'ust', 'svip', 'ccs', 'ds', 'dspx', 'tlpx', 'tlp', 'musicxml',
)
PROJECT_PRIMARY_SUFFIXES: frozenset[str] = frozenset(
    SPECS_BY_ID[fmt].extensions[0] for fmt in PROJECT_FORMATS
)
EDITOR_PROJECT_SUFFIXES: frozenset[str] = frozenset(
    SPECS_BY_ID[fmt].extensions[0] for fmt in PROJECT_FORMATS if fmt != 'mid'
)
BINDABLE_PROJECT_SUFFIXES: frozenset[str] = frozenset(
    ext for fmt in PROJECT_FORMATS for ext in SPECS_BY_ID[fmt].extensions if ext != '.xml'
)

CONVERTER_REGISTRY: dict[str, tuple[str, str]] = {
    'svp': ('libresvip.plugins.svp.synthv_studio_converter', 'SynthVStudioConverter'),
    'ustx': ('libresvip.plugins.ustx.ustx_converter', 'OpenUtauConverter'),
    'vpr': ('vwa.formats.project_convert_worker', '_VprConverter'),
    'vprx': ('vwa.formats.project_convert_worker', '_VprxConverter'),
    'vsqx': ('libresvip.plugins.vsqx.vsqx_converter', 'VsqxConverter'),
    'acep': ('libresvip.plugins.acep.ace_studio_converter', 'ACEStudioConverter'),
    'ufdata': ('libresvip.plugins.ufdata.ufdata_converter', 'UFDataConverter'),
    'ust': ('libresvip.plugins.ust.ust_converter', 'USTConverter'),
    'svip': ('libresvip.plugins.svip.binsvip_converter', 'SvipConverter'),
    'ccs': ('libresvip.plugins.ccs.cevio_converter', 'CeVIOConverter'),
    'ds': ('libresvip.plugins.ds.diffsinger_converter', 'DiffSingerConverter'),
    'dspx': ('libresvip.plugins.dspx.dspx_converter', 'DspxConverter'),
    'tlpx': ('libresvip.plugins.tlpx.tlpx_converter', 'TuneLabXConverter'),
    'tlp': ('libresvip.plugins.tlp.tunelab_converter', 'TuneLabConverter'),
    'musicxml': ('libresvip.plugins.musicxml.musicxml_converter', 'MusicXMLConverter'),
}


def export_runtime(root: str | Path) -> Path | None:
    from vwa.app.vwa_paths import export_runtime_dir
    return export_runtime_dir(root, required='libresvip/__init__.py')


def converter_class(format_id: str) -> type[Any]:
    module, name = CONVERTER_REGISTRY[format_id]
    return getattr(import_module(module), name)
