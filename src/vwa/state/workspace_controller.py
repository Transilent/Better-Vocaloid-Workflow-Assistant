"""Own the preparation draft, component browser and cross-page commands."""

from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

from vwa.state.workspace_routes import PAGE_SPECS, resolve_route
from vwa.app.i18n import current_language, tr
from vwa.preparation.preparation_commands import PreparationDraft
from vwa.preparation.preparation_languages import PROFILES, QWEN_FEATURE
from vwa.preparation.workflow import requires_world


@dataclass(frozen=True)
class ComponentRequest:
    operation_id: str
    action: str
    component_id: str
    runtime: str
    source: str
    force: bool = False
    precision: str = ''


def build_task_indexes(rows):
    """Build the immutable task-row indexes without touching any UI state.

    Pure Python: callers may compute this on a worker lane (for example right
    after scanning the library) and hand the returned mapping to
    ``WorkspaceController.set_task_rows(rows, indexes=indexes)`` so the UI
    thread only swaps references instead of sorting twice.
    """
    index = tuple((row, str(row.get('searchText') or row['title']).casefold()) for row in rows)
    title = tuple(sorted(index, key=lambda pair: (str(pair[0].get('title') or '').casefold(),
                                                  pair[0].get('jobId') or '')))
    recent = tuple(sorted(title, key=lambda pair: float(pair[0].get('modified') or 0),
                          reverse=True))
    return {None: index, 'title': title, 'recent': recent}


# Explicit alias for callers that prefer the noun form.
task_row_indexes = build_task_indexes


def _checked_task_indexes(indexes, rows):
    """Return *indexes* only when it still describes exactly *rows*."""
    if not isinstance(indexes, dict):
        return None
    try:
        index = tuple(indexes[None])
        title = tuple(indexes['title'])
        recent = tuple(indexes['recent'])
    except (KeyError, TypeError):
        return None
    if len(index) != len(rows) or len(title) != len(rows) or len(recent) != len(rows):
        return None
    for pair, row in zip(index, rows):
        if not isinstance(pair, (tuple, list)) or len(pair) != 2 or (pair[0] is not row and pair[0] != row):
            return None
    return {None: index, 'title': title, 'recent': recent}


class WorkspaceController:
    """All mutable state belongs to the application, independent of a page instance."""

    available_routes = ('processing', 'tuning', 'tuning_workshop', 'chorus', 'audio_mixdown', 'video_mixdown', 'publishing',
                        'project_convert', 'components', 'results', 'updates')

    def __init__(self, component_sources=None, *, initial_runtime='cpu', initial_onnx_precision='fp16_10s', default_source='auto'):
        self.draft = PreparationDraft()
        self.route = 'processing'
        self.return_route = 'processing'
        self.runtime = initial_runtime if initial_runtime in ('cpu', 'cuda') else 'cpu'
        self.onnx_precision = initial_onnx_precision if initial_onnx_precision in ('fp16_10s', 'fp16') else 'fp16_10s'
        self.component_sources = dict(component_sources or {})
        self.default_source = default_source
        self.query = ''
        self.selected_id = 'builtin'
        self.rows = ()
        self._component_search = ()
        self._component_search_language = None
        self._visible_components = None
        self.rows_runtime = None
        self.rows_onnx_precision = None
        self.active = None
        self.operation = {'state': 'idle', 'action': '', 'message': '', 'done': 0, 'total': 0}
        self.preparation_task = {'id': '', 'state': 'idle', 'job': '', 'message': '',
                                 'current': '', 'completed': 0, 'total': 0, 'elapsed': 0,
                                 'can_retry': False, 'recovery_action': ''}
        self.task_rows = ()
        self._task_index = {None: (), 'recent': (), 'title': ()}
        self.task_query = ''
        self.selected_task_id = ''
        self.selected_task_artifact_id = ''
        self.task_detail = {}
        self.handoff = {}

    @property
    def draft_view(self):
        return self.draft.view

    @property
    def routes(self):
        return sorted((spec for spec in PAGE_SPECS if spec.page_id in self.available_routes),
                      key=lambda spec: spec.sidebar_order)

    def navigate(self, destination):
        resolved = resolve_route(destination)
        target = resolved.canonical_id if resolved is not None else None
        if target not in self.available_routes or target == self.route:
            return False
        if target == 'components':
            self.return_route = self.route
        self.route = target
        return True

    def return_to_preparation(self):
        return self.navigate(self.return_route)

    def set_music(self, path):
        if path:
            candidate = Path(path).expanduser()
            if not candidate.is_file():
                raise ValueError('所选音频文件无法读取。')
            path = str(candidate.resolve())
        if self.draft.music_path != path:
            self.draft = replace(self.draft, music_path=path, revision=self.draft.revision + 1)
            return True
        return False

    def set_draft(self, draft):
        if self.draft == draft:
            return False
        self.draft = draft
        return True

    def set_preparation_field(self, name, value):
        return self.set_draft(self.draft.edit(name, value))

    @property
    def visible_tasks(self):
        return self.find_tasks()

    def find_tasks(self, order=None, states=None):
        needle = self.task_query.strip().casefold()
        index = self._task_index[order]
        return tuple(row for row, text in index
                     if (not needle or needle in text) and (states is None or row.get('state') in states))

    def set_task_rows(self, rows, indexes=None):
        """Install task rows and their search/sort indexes.

        ``indexes`` is optional; when omitted the indexes are built here for
        backward compatibility.  A worker may precompute them with
        :func:`build_task_indexes`; stale or malformed mappings are ignored and
        rebuilt so callers can never observe indexes that disagree with rows.
        """
        rows = tuple(rows)
        self.task_rows = rows
        resolved = _checked_task_indexes(indexes, rows) if indexes is not None else None
        self._task_index = resolved if resolved is not None else build_task_indexes(rows)

    def focus_task(self, job_id):
        """Switch the inspected task without keeping an unrelated file selected."""
        if job_id == self.selected_task_id:
            return False
        self.selected_task_id = job_id
        self.selected_task_artifact_id = ''
        self.task_detail = {}
        return True

    def select_task(self, job_id):
        if not any(row['jobId'] == job_id for row in self.task_rows):
            return False
        return self.focus_task(job_id)

    @property
    def selected_task_artifact(self):
        return next((row for row in self.task_detail.get('artifacts', ())
                     if row['id'] == self.selected_task_artifact_id), {})

    def select_task_artifact(self, artifact_id):
        if (artifact_id == self.selected_task_artifact_id or
                not any(row['id'] == artifact_id for row in self.task_detail.get('artifacts', ()))):
            return False
        self.selected_task_artifact_id = artifact_id
        return True

    def set_task_detail(self, job_id, detail):
        if self.selected_task_id != job_id or detail.get('jobId', job_id) != job_id:
            return False
        self.task_detail = detail
        artifacts = detail.get('artifacts', ())
        if not self.selected_task_artifact:
            by_id = {row['id']: row for row in artifacts}
            delivery = detail.get('delivery', {})
            preferred = (delivery.get('openArtifactId'), *delivery.get('artifactIds', ()))
            self.selected_task_artifact_id = next(
                (key for key in preferred if key in by_id and by_id[key].get('available')),
                next((row['id'] for row in artifacts if row.get('available')),
                     artifacts[0]['id'] if artifacts else ''),
            )
        return True

    @property
    def visible_rows(self):
        needle = self.query.strip().casefold()
        if not needle:
            return self.rows
        language = current_language()
        if self._component_search_language != language:
            self._component_search_language = language
            self._component_search = tuple(' '.join([row.get('search_files', ''), *(tr(row.get(key, ''))
                         for key in ('title', 'summary', 'status_text', 'category_label')),
                         row.get('title', ''), row.get('summary', '')]).casefold() for row in self.rows)
            self._visible_components = None
        if self._visible_components is None or self._visible_components[0] != needle:
            self._visible_components = needle, tuple(row for row, text in zip(self.rows, self._component_search)
                                                     if needle in text)
        return self._visible_components[1]

    @property
    def selected(self):
        return next((row for row in self.visible_rows if row['id'] == self.selected_id), {})

    def set_catalog(self, runtime, rows, *, onnx_precision=None):
        if runtime != self.runtime:
            return False
        if onnx_precision is not None and onnx_precision != self.onnx_precision:
            return False
        self.rows = tuple(dict(row) for row in rows)
        self._component_search_language = None
        self.rows_runtime = runtime
        self.rows_onnx_precision = onnx_precision or self.onnx_precision
        return True

    def set_query(self, query):
        if query == self.query:
            return False
        self.query = query
        return True

    def select(self, component_id):
        if component_id == self.selected_id or not any(row['id'] == component_id for row in self.visible_rows):
            return False
        self.selected_id = component_id
        return True

    def set_runtime(self, runtime):
        if self.active or runtime not in ('cpu', 'cuda') or self.runtime == runtime:
            return False
        self.runtime = runtime
        return True

    def set_onnx_precision(self, precision):
        if self.active or precision not in ('fp16_10s', 'fp16') or self.onnx_precision == precision:
            return False
        self.onnx_precision = precision
        return True

    @property
    def source_options(self):
        return self.selected.get('download_sources', ())

    @property
    def source(self):
        preferred = self.component_sources.get(self.selected_id, self.default_source)
        options = self.source_options
        if preferred == 'mirror' and len(options) > 2:
            return options[2][1]  # Old "prefer mirrors" maps to this component's primary station.
        return preferred if any(value == preferred for _, value in options) else 'auto'

    def set_download_source(self, source, *, save=None):
        if self.active or source == self.source or source not in {value for _, value in self.source_options}:
            return False
        preferences = {**self.component_sources, self.selected_id: source}
        if save is not None:
            save(preferences)
        self.component_sources = preferences
        return True

    @property
    def component_plan(self):
        """Separate what preparation chose from the target browsed in the catalog."""
        draft = self.draft
        voice = draft.voice_mode
        if voice == 'import':
            separators = []
        elif voice == 'duality_karaoke' or (voice in ('dual', 'single') and draft.separator_model == 'duality_karaoke'):
            separators = ['duality_kara2', 'roformer_onnx']
        elif voice == 'duality' or (voice in ('dual', 'single') and draft.separator_model == 'duality'):
            separators = ['duality_kara2']
        elif voice == 'roformer_onnx' or (voice in ('dual', 'single') and draft.separator_model == 'roformer_onnx'):
            separators = ['roformer_onnx']
        elif voice == 'roformer' or (voice in ('dual', 'single') and draft.separator_model == 'roformer'):
            separators = ['roformer']
        else:
            separators = ['builtin']
        required = list(separators)
        if (not draft.injecting and draft.fields['target'] != 'separation' and draft.fields['recognize_lyrics']
                and PROFILES[draft.fields['language']].asr_feature == QWEN_FEATURE):
            required.append(QWEN_FEATURE)

        known = self.rows_runtime == self.runtime and bool(self.rows)
        by_id = {row['id']: row for row in self.rows} if known else {}
        world = draft.injection_timbre if draft.injecting else requires_world(draft.fields)
        if world and (not known or 'expression' in by_id):
            required.append('expression')
        ready = {key for key, row in by_id.items() if row['status'] == 'ready'}
        if by_id.get('builtin', {}).get('can_use') is False:
            ready.discard('builtin')
        if 'roformer' in separators and known:
            roformer_health = by_id.get('roformer', {}).get('health', {})
            installed_list = roformer_health.get('installed_runtimes')
            if isinstance(installed_list, (list, tuple)):
                installed_set = {rt for rt in installed_list if rt in ('cpu', 'cuda')}
            else:
                installed = roformer_health.get('ready_runtime')
                installed_set = {installed} if installed in ('cpu', 'cuda') else set()
            requested = draft.roformer_device
            # A CUDA build can run the CPU path; an explicit CUDA request needs
            # that build. This is a file check, not a GPU/driver guarantee.
            if ('cuda' in installed_set) or (requested != 'cuda' and 'cpu' in installed_set):
                ready.add('roformer')
            else:
                ready.discard('roformer')
        if 'roformer_onnx' in separators and known:
            onnx_health = by_id.get('roformer_onnx', {}).get('health', {})
            if onnx_health.get('installed_precisions'):
                ready.add('roformer_onnx')
            else:
                ready.discard('roformer_onnx')
        if 'duality_kara2' in separators and known:
            if by_id.get('duality_kara2', {}).get('status') == 'ready':
                ready.add('duality_kara2')
            else:
                ready.discard('duality_kara2')
        return {
            'components': required, 'ready': known,
            'readyIds': [key for key in by_id if key in ready],
            'missingIds': [key for key in required if key not in ready] if known else [],
            'builtinReady': 'builtin' in ready,
        }

    @property
    def component_browser_rows(self):
        plan = self.component_plan
        missing, ready = set(plan['missingIds']), set(plan['readyIds'])
        groups = ('missing', 'ready', 'optional')
        grouped = [{**row, 'component_group': 'missing' if row['id'] in missing else
                    'ready' if row['id'] in ready or row['status'] == 'ready' else 'optional'}
                   for row in self.visible_rows]
        return sorted(grouped, key=lambda row: groups.index(row['component_group']))

    def use_component(self, *, navigate=True):
        return self._use_separation_row(self.selected, navigate=navigate)

    def use_builtin_component(self):
        plan = self.component_plan
        if not plan['builtinReady'] or not ({'roformer', 'roformer_onnx', 'duality_kara2'} & set(plan['missingIds'])):
            return False
        mode = self.draft.voice_mode
        if not self._use_separation_row(next(row for row in self.rows if row['id'] == 'builtin')):
            return False
        if mode == 'single':
            self.draft = self.draft.edit('voice_mode', mode)
        return True

    def _use_separation_row(self, row, *, navigate=True):
        if self.active or self.rows_runtime != self.runtime or not row.get('can_use'):
            return False
        model = row.get('model')
        if model not in ('dual', 'roformer', 'roformer_onnx', 'duality', 'duality_karaoke'):
            return False
        device = self.runtime if model == 'roformer' else 'auto'
        if (self.draft.voice_mode, self.draft.separator_model, self.draft.roformer_device) != ('dual', model, device):
            self.draft = replace(self.draft, voice_mode='dual', separator_model=model, roformer_device=device,
                                 revision=self.draft.revision + 1)
        if navigate:
            self.navigate('processing')
        return True

    def begin(self, action, *, force=False):
        capability = {'install': 'can_install', 'verify': 'can_verify'}.get(action)
        row = self.selected
        if self.active or not capability or self.rows_runtime != self.runtime or not row.get(capability):
            return None
        prec = self.onnx_precision if row['id'] == 'roformer_onnx' else ''
        request = ComponentRequest(uuid4().hex, action, row['id'], self.runtime, self.source, bool(force), prec)
        self.active = request
        self.operation = {'state': 'running', 'action': action, 'component': row['title'],
                          'message': '正在准备…', 'done': 0, 'total': 0}
        return request

    def progress(self, operation_id, done, total, message):
        if self.active is None or self.active.operation_id != operation_id:
            return False
        self.operation = {**self.operation, 'done': max(0, int(done or 0)), 'total': max(0, int(total or 0))}
        if self.operation['state'] == 'running':
            self.operation['message'] = str(message)
        return True

    def cancel(self):
        if not self.active or self.operation['state'] != 'running':
            return False
        self.operation = {**self.operation, 'state': 'cancelling', 'message': '正在取消，等待当前操作收尾…'}
        return True

    def complete(self, operation_id, state, message):
        if self.active is None or self.active.operation_id != operation_id:
            return False
        self.active = None
        self.operation = {**self.operation, 'state': state, 'message': str(message)}
        return True
