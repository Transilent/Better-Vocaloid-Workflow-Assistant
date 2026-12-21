"""Audio-time expression measurements shared by the native renderers."""
from dataclasses import asdict, dataclass, field
from math import fsum


@dataclass
class ProposalCurve:
    channel: str
    times: list[float]
    values: list[float]
    unit: str = 'relative'
    source: str = 'reference'
    stats: dict = field(default_factory=dict)
    semantics: str = ''
    target_mode: str = ''
    protected_times: list[float] = field(default_factory=list)

    def __post_init__(self):
        if len(self.times) != len(self.values):
            raise ValueError('Curve times and values must have equal lengths')
        n = len(self.values)
        self.stats = {**self.stats, 'point_count': n, 'min': min(self.values, default=None),
                      'max': max(self.values, default=None), 'mean': fsum(self.values) / n if n else None}

    def points(self):
        return list(zip(self.times, self.values, strict=True))

    def summary(self):
        return {'unit': self.unit, 'source': self.source, **self.stats}


@dataclass
class TrackExpressionProposal:
    track_index: int
    track_name: str
    source_audio: str
    strength: float
    curves: dict[str, ProposalCurve] = field(default_factory=dict)
    events: dict[str, list] = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)

    def summary(self):
        return {'track_index': self.track_index, 'track_name': self.track_name,
                'source_audio': self.source_audio, 'strength': self.strength,
                'curves': {key: curve.summary() for key, curve in self.curves.items()},
                'event_counts': {key: len(rows) for key, rows in self.events.items()},
                'metadata': self.metadata}


@dataclass
class ExpressionProposal:
    source_audio: str = ''
    strength: float = .6
    tracks: list[TrackExpressionProposal] = field(default_factory=list)
    schema_version: int = field(default=1, init=False)

    def to_dict(self):
        data = asdict(self)
        for track in data['tracks']:
            for curve in track['curves'].values():
                for key in ('semantics', 'target_mode', 'protected_times'):
                    if not curve[key]:
                        del curve[key]
        return data

    def summary(self):
        return {'schema_version': self.schema_version, 'source_audio': self.source_audio,
                'strength': self.strength, 'tracks': [track.summary() for track in self.tracks]}


def normalize_loudness_compensation_mode(mode):
    value = str(mode).strip().lower()
    return value if value in ('enabled', 'disabled') else 'auto'


def resolve_loudness_compensation(mode='auto', *, calibration_applied, has_tension, has_breathiness):
    """A calibrated voicebank already accounts for the loudness response."""
    mode = normalize_loudness_compensation_mode(mode)
    if mode == 'disabled':
        reason = 'disabled'
    elif calibration_applied:
        reason = 'calibration_active'
    elif not (has_tension or has_breathiness):
        reason = 'no_coupled_controls'
    else:
        reason = 'coupled_controls'
    return {'apply': reason == 'coupled_controls', 'mode': mode, 'reason': reason}


def build_track_expression_proposal(track_index, track_name, source_audio, strength, measurements,
                                    *, events=None, metadata=None):
    """Snapshot analyzer points before compensation, quantization or report compaction."""
    track = TrackExpressionProposal(track_index, track_name, str(source_audio), strength,
                                    events=events or {}, metadata=metadata or {})
    for name, measurement in measurements.items():
        # USTX energy duplicates the same dynamics measurement.
        if name == 'energy' and 'dynamics' in measurements:
            continue
        channel = 'loudness' if name == 'dynamics' else name
        points = measurement.get('points', [])
        if len(points):
            track.curves[channel] = ProposalCurve(
                channel, [float(t) for t, _ in points], [float(v) for _, v in points],
                'dB' if channel == 'loudness' else 'relative',
                'vocal_expression' if channel == 'loudness' else 'vocal_timbre')
        if measurement.get('events'):
            track.events[channel] = measurement['events']
    return track
