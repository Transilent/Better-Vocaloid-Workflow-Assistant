"""Still PV presets. Explicit style and visual selections override preset defaults."""

PV_TEMPLATES = {
    'classic': dict(aspect='16:9', lyric_style='line'),
    'karaoke': dict(aspect='16:9', lyric_style='karaoke'),
    'vertical_jp': dict(aspect='16:9', lyric_style='vertical_jp'),
    'kichiku_bold': dict(aspect='16:9', lyric_style='kichiku_bold'),
    'chorus_vertical': dict(aspect='9:16', lyric_style='karaoke'),
}
AUDIO_VISUAL_MODES = ('none', 'waveform', 'spectrum')
LYRIC_STYLES = ('line', 'karaoke', 'vertical_jp', 'kichiku_bold')


def resolve_template_config(template_id, *, aspect=None, lyric_style=None, audio_visual=None):
    if template_id not in PV_TEMPLATES:
        raise ValueError('Unknown PV template')
    preset = PV_TEMPLATES[template_id]
    aspect = aspect or preset['aspect']
    style = lyric_style or preset['lyric_style']
    visual = audio_visual or 'waveform'
    if aspect not in ('16:9', '9:16') or style not in LYRIC_STYLES or visual not in AUDIO_VISUAL_MODES:
        raise ValueError('Invalid PV settings')
    return dict(template=template_id, aspect='9:16' if template_id == 'chorus_vertical' else aspect,
                lyric_style=style, audio_visual=visual)
