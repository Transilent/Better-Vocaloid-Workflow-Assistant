"""Source choices and review state shared across the Quick preparation page."""
from pathlib import Path

from PySide6.QtCore import QObject, Property, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices

from vwa.app.common import load_config
from vwa.app.i18n import tr
from vwa.preparation import bilibili_session
from vwa.preparation import lyrics_sources
from vwa.preparation import preparation_commands as preparation
from vwa.preparation import preparation_recommendation
from vwa.preparation.preparation_languages import PROFILES
from vwa.state.task_store import format_size
from vwa.ui.quick_work import WorkerLane


class QuickPreparationSources(QObject):
    changed = Signal()
    localLrcChanged = Signal()
    recommendationChanged = Signal()

    def __init__(self, owner, worker):
        super().__init__(owner)
        self.owner, self.worker = owner, worker
        self._songs, self._downloads, self._issues = [], [], []
        self._checked_draft_revision = None
        self._check_error = ''
        self._reference = None
        self._reference_revision = None
        self._checked_bv = self._selected_job = self._selected_bv = ''
        self._message = ''
        self._source_preview = {}
        self._login = ''
        self._network = {'use_login': False, 'timeout': 30, 'retries': 3}
        self._network_loaded = False
        worker.changed.connect(self.changed)
        owner.draftChanged.connect(self.changed)
        self._local_lrc = None
        owner.draftChanged.connect(self._check_local_lrc)
        owner.navigationChanged.connect(self.cancelLocalLrc)
        owner.songs.changed.connect(self._check_local_lrc)
        self._recommendation = {}
        self._recommendation_request = None
        self._recommendation_ready = None
        self._recommendation_cards = {}
        self._recommendation_probe_cache = {}
        self._pending_card_language = None
        self._card_worker = WorkerLane(self, 'vwa-recommendation-cards', journal=owner.journal, poll_ms=12)
        owner.draftChanged.connect(self._on_draft_changed_for_recommendation)
        owner.navigationChanged.connect(self.clearRecommendation)

    @property
    def draft(self):
        return self.owner.state.draft

    def _lyric_revision(self):
        return self.draft.revision

    @Property('QVariantMap', notify=localLrcChanged)
    def localLrcPreview(self):
        if self._local_lrc is None:
            return {}
        _, _, reference = self._local_lrc
        return {'text': reference.display_text, 'name': reference.origin['name']}

    def _check_local_lrc(self):
        if self._local_lrc is not None:
            lyrics, song, _ = self._local_lrc
            if (song != self.owner.songs.current.get('id') or self.draft.fields['target'] == 'separation'
                    or lyrics != self.draft.fields['lyrics']):
                self.cancelLocalLrc()

    @Slot(QUrl, result=bool)
    def isLocalLrc(self, url):
        return bool(url.isLocalFile() and not url.host() and Path(url.toLocalFile()).suffix.casefold() == '.lrc')

    @Slot(QUrl, result=bool)
    def offerLocalLrc(self, url):
        self.cancelLocalLrc()
        if self.owner.workBusy or self.owner.route != 'processing' or self.draft.fields['target'] == 'separation':
            return False
        try:
            if not self.isLocalLrc(url):
                raise ValueError('请选择一个本地 .lrc 文件。')
            reference = lyrics_sources.preparation_lrc(url.toLocalFile())
            # Validate against the actual preparation field before displaying a candidate.
            self.draft.edit('lyrics', reference.display_text)
        except ValueError as error:
            self.owner.pushToast(tr(str(error)), 'warning')
            return False
        self._local_lrc = (self.draft.fields['lyrics'], self.owner.songs.current.get('id'), reference)
        if not self.draft.fields['lyrics'].strip():
            return self.replaceLocalLrc()
        self.localLrcChanged.emit()
        return True

    @Slot()
    def cancelLocalLrc(self):
        if self._local_lrc is not None:
            self._local_lrc = None
            self.localLrcChanged.emit()

    @Slot(result=bool)
    def replaceLocalLrc(self):
        if self._local_lrc is None:
            return False
        _, song, reference = self._local_lrc
        self.cancelLocalLrc()
        if (self.owner.workBusy or self.owner.route != 'processing' or self.draft.fields['target'] == 'separation'
                or song != self.owner.songs.current.get('id')):
            return False
        updated = self.draft.apply_lyrics('lead', reference, display_raw=True).edit('reference_mode', 'local')
        self.owner._update_draft(lambda: self.owner.state.set_draft(updated))
        return True

    @Property('QVariantMap', notify=recommendationChanged)
    def recommendation(self):
        return self._recommendation

    def _on_draft_changed_for_recommendation(self):
        # Keep open 3-card picker live-synced if a card probe is active; otherwise clear stale single-plan cache.
        if self._recommendation.get('cardsMode') and self.owner.route == 'processing':
            self._request_cards(self.draft.fields.get('language', 'zh'))
        else:
            self.clearRecommendation()

    @Slot()
    def clearRecommendation(self):
        self._recommendation_probe_cache = {}
        self._pending_card_language = None
        self._card_worker.cancel()
        if self._recommendation or self._recommendation_request or self._recommendation_ready or self._recommendation_cards:
            if self._recommendation_request is not None and self.worker.kind == 'preparation-recommendation':
                self.worker.cancel()
            self._recommendation = {}
            self._recommendation_cards = {}
            self._recommendation_request = self._recommendation_ready = None
            self.recommendationChanged.emit()

    @Slot(str)
    def recommendCards(self, language):
        self._recommendation_probe_cache = {}
        self._request_cards(language)

    def _request_cards(self, language):
        if self.owner.route != 'processing':
            return
        if self._card_worker.kind:
            self._pending_card_language = language
            self._recommendation_cards = {}
            self._recommendation = {'busy': True, 'cardsMode': True, 'language': language, 'cards': []}
            self.recommendationChanged.emit()
            return
        if self.owner.workBusy:
            self.clearRecommendation()
            return
        token, draft = object(), self.draft
        active_lang = language if language in PROFILES else draft.fields.get('language', 'zh')
        self._recommendation_request = token
        self._recommendation_cards = {}
        self._recommendation = {'busy': True, 'cardsMode': True, 'language': active_lang, 'cards': []}
        self.recommendationChanged.emit()
        cache = self._recommendation_probe_cache

        def work(stop, _send):
            preference = load_config(False).get('gpu_backend', 'auto')
            return preparation_recommendation.probe_recommendation_cards(
                draft, active_lang, preference, stop.is_set, cache=cache)

        def finish(result, error):
            if self._pending_card_language is not None:
                pending, self._pending_card_language = self._pending_card_language, None
                self._request_cards(pending)
                return
            if token is not self._recommendation_request or draft is not self.draft:
                return
            self._recommendation_request = None
            if error is not None:
                self._recommendation = {
                    'cardsMode': True, 'language': active_lang, 'cards': [],
                    'error': tr('暂时无法核对本机组件和硬件。'),
                }
            else:
                resources, resolved_lang, raw_cards = result
                self._recommendation = self._recommendation_cards_view(draft, resources, resolved_lang, raw_cards)
                self._recommendation_cards = {
                    key: (draft, dict(plan['changes']))
                    for key, plan in raw_cards.items() if plan.get('can_apply')
                }
            self.recommendationChanged.emit()

        self._card_worker.start('preparation-recommendation', work, finish)

    def close(self, timeout=2.5):
        self.clearRecommendation()
        self._card_worker.close(timeout=timeout)

    @Slot(str, result=bool)
    def applyRecommendationCard(self, priority):
        entry = self._recommendation_cards.get(priority)
        if entry is None or self.owner.workBusy or self.owner.route != 'processing':
            return False
        draft, changes = entry
        if draft is not self.draft:
            return False
        self.clearRecommendation()
        updated = preparation.apply_recommendation(draft, changes)
        self.owner._update_draft(lambda: self.owner.state.set_draft(updated))
        return True

    def _recommendation_cards_view(self, draft, resources, active_lang, raw_cards):
        labels = {'language': '演唱语言', 'recognize_lyrics': '识别歌词', 'separator_model': '分离质量',
                  'midi_device': '扒谱设备', 'separation_device': '分离设备', 'roformer_device': '分离设备',
                  'midi_steps': '扒谱精度', 'analysis_dereverb': '自动去混响',
                  'expression_tier': '音高与参数', 'svp_version': 'SynthV 版本',
                  'auto_harmony_mode': '自动附加和声轨'}
        values = {'dual': '内置轻量', 'duality': '高质三轨',
                  'duality_karaoke': '和声精修', 'roformer': '旧版 PyTorch', 'roformer_onnx': '经典两段 ONNX',
                  'auto': '自动加速', 'cpu': 'CPU', 'dml': 'DirectML', 'cuda': 'CUDA', 'webgpu': 'WebGPU',
                  'notes_only': '不带音高线', 'pitch_only': '带音高线', 'full_reference': '带参数',
                  'sv1_compat': 'SV1 通用版', 'sv2_native': 'SV2 专用版',
                  True: '开启', False: '关闭',
                  8: '快速（8 步）', 16: '标准（16 步）', 32: '精细（32 步）',
                  **{key: profile.label for key, profile in PROFILES.items()}}
        current = preparation.configured_hardware(draft, {'gpu_backend': resources.preference}).view
        lang_label = tr(PROFILES[active_lang].label) if active_lang in PROFILES else active_lang

        def capacity(value):
            return tr('未知') if value is None else format_size(value)

        hw_parts = []
        if resources.vendor:
            hw_parts.append(f'{resources.vendor} ' + (f'{capacity(resources.vram)} ' + tr('显存') if resources.vram else 'GPU'))
        elif resources.vram:
            hw_parts.append(f'{capacity(resources.vram)} ' + tr('显存'))
        else:
            hw_parts.append('CPU')
        if resources.ram:
            hw_parts.append(tr('可用内存 {0}', capacity(resources.ram)))
        if resources.output_free:
            hw_parts.append(tr('磁盘可用 {0}', capacity(resources.output_free)))

        meta = {
            'speed': ('极速出谱', '内置快速分离 + 快速扒谱，优先省时，适合快速试听与打底稿。', 'play'),
            'balanced': ('均衡翻调', '标准精度扒谱 + 优先高质三轨分离与自动去混响，大多数歌曲首选。', 'sparkles'),
            'quality': ('精细精修', '精细精度扒谱 + 优先和声精修、去混响并写入完整唱腔参数，适合密集配器与多层和声。', 'waveform'),
        }
        recommended_key = 'balanced'

        cards_out = []
        for key in ('speed', 'balanced', 'quality'):
            plan = raw_cards[key]
            title_zh, subtitle_zh, glyph = meta[key]
            sep_key = plan.get('separator', '')
            bs_installed = bool(plan.get('bs_installed'))
            bs_banner = plan.get('bs_banner') or {}
            sep_name = {'builtin': tr('内置轻量'), 'duality': tr('高质三轨'),
                        'duality_kara2': tr('高质三轨'), 'duality_karaoke': tr('和声精修'),
                        'roformer': tr('旧版 PyTorch'), 'roformer_onnx': tr('经典两段 ONNX'),
                        '': tr('使用导入的分轨')}.get(sep_key, sep_key)
            dev_key = plan['changes'].get('roformer_device') or plan['changes'].get('separation_device') or plan.get('core_device', 'cpu')
            dev_name = tr(values.get(dev_key, str(dev_key).upper()))
            if sep_key == 'builtin' and bs_banner:
                engine_line = tr('暂用 {0} · {1}', sep_name, dev_name)
            elif sep_key:
                derev_tag = ' · ' + tr('去混响') if (plan['changes'].get('analysis_dereverb') and plan.get('foxjoy_ready')) else ''
                engine_line = f'{sep_name} · {dev_name}{derev_tag}'
            else:
                engine_line = sep_name

            bs_install_id = bs_banner.get('component') or ''
            bs_bundle_id = bs_banner.get('bundle_id') or ''
            bs_banner_text = ''
            if bs_install_id:
                dl_bytes = int(bs_banner.get('download') or 0)
                size_part = f' ({format_size(dl_bytes)})' if dl_bytes > 0 else ''
                bs_banner_text = tr('推荐装 {0}{1}', tr(bs_banner.get('title') or bs_install_id), size_part)

            changes = [tr('{0}改为 {1}', tr(labels[name]), tr(values[val]))
                       for name, val in plan['changes'].items() if name in labels and val != current.get(name)]
            missing_lyrics = [tr(t) for t in (plan.get('missing_lyrics') or ())]
            missing_core = [tr(t) for t in (plan.get('missing') or ())]

            if draft.fields['target'] == 'separation':
                lyric_line = tr('仅分离干声与伴奏，无需歌词组件')
            elif not draft.fields.get('recognize_lyrics', True):
                lyric_line = tr('{0} · 当前未开启自动识别歌词', lang_label)
            elif missing_lyrics:
                lyric_line = tr('{0}歌词待补：{1}', lang_label, ' · '.join(missing_lyrics))
            else:
                lyric_line = tr('{0}歌词识别与对齐已就绪', lang_label)

            install_id = plan.get('missing_install_id') or ''
            install_bundle = plan.get('missing_install_bundle') or ''
            install_bytes = int(plan.get('missing_install_bytes') or 0)
            install_label = ''
            if install_id:
                size_part = f' ({format_size(install_bytes)})' if install_bytes > 0 else ''
                install_label = tr('去安装 {0}{1}', tr(plan.get('missing_install_title') or install_id), size_part)

            cards_out.append({
                'key': key,
                'title': tr(title_zh),
                'subtitle': tr(subtitle_zh),
                'glyph': glyph,
                'recommended': key == recommended_key,
                'engine': engine_line,
                'bsInstalled': bs_installed,
                'bsInstallId': bs_install_id,
                'bsBundleId': bs_bundle_id,
                'bsBannerText': bs_banner_text,
                'bsSpaceOk': bool(bs_banner.get('space_ok', True)),
                'lyricStatus': lyric_line,
                'lyricMissing': bool(missing_lyrics),
                'changes': changes,
                'alreadyMatched': bool(plan.get('can_apply') and not changes),
                'canApply': bool(plan.get('can_apply')),
                'missingCore': missing_core,
                'installId': install_id,
                'installBundle': install_bundle,
                'installLabel': install_label,
            })

        return {
            'cardsMode': True,
            'busy': False,
            'language': active_lang,
            'languageLabel': lang_label,
            'hardware': ' · '.join(hw_parts),
            'cards': cards_out,
        }

    @Slot(str, str)
    def recommendPreparation(self, language, priority):
        if self.owner.workBusy or self.owner.route != 'processing':
            return
        self.clearRecommendation()
        token, draft = object(), self.draft
        self._recommendation_request = token
        self._recommendation = {'busy': True}
        self.recommendationChanged.emit()
        preference = load_config(False).get('gpu_backend', 'auto')

        def finish(result, error):
            if token is not self._recommendation_request or draft is not self.draft:
                return
            self._recommendation_request = None
            if error is not None:
                self._recommendation = {'error': tr('暂时无法核对本机组件和硬件。')}
            else:
                resources, plan = result
                self._recommendation = self._recommendation_view(draft, resources, plan)
                if plan['can_apply']:
                    self._recommendation_ready = (draft, plan['changes'])
            self.recommendationChanged.emit()

        self.worker.start('preparation-recommendation',
                          lambda stop, _send: preparation_recommendation.probe_recommendation(
                              draft, language, priority, preference, stop.is_set), finish)

    def _recommendation_view(self, draft, resources, plan):
        labels = {'language': '演唱语言', 'recognize_lyrics': '识别歌词', 'separator_model': '分离模型',
                  'midi_device': '扒谱设备', 'separation_device': '分离设备', 'roformer_device': '分离设备'}
        values = {'dual': 'Karaoke 2', 'duality': 'Mel-Band RoFormer 三轨',
                  'duality_karaoke': '双段精修和声', 'roformer': 'BS-RoFormer', 'roformer_onnx': 'BS-RoFormer ONNX',
                  'cpu': 'CPU', 'dml': 'DirectML', 'cuda': 'CUDA', 'webgpu': 'WebGPU', False: '关闭',
                  **{key: profile.label for key, profile in PROFILES.items()}}
        # Show the changes against the effective execution configuration, including global preferences.
        current = preparation.configured_hardware(draft, {'gpu_backend': resources.preference}).view
        changes = [tr('{0}改为 {1}', tr(labels[name]), tr(values[value]))
                   for name, value in plan['changes'].items() if value != current[name]]
        alternate = dict(plan['alternative'])
        if alternate:
            alternate['title'] = tr(alternate['title'])
            alternate['condition'] = tr(alternate['condition'])
            alternate['device'] = values[alternate['device']]
            if not alternate['installed']:
                alternate['downloadLabel'] = tr('下载约 {0}，需预留 {1} 空间。',
                                                format_size(alternate['download']), format_size(alternate['reserve']))
        def capacity(value):
            return tr('未知') if value is None else format_size(value)

        separator = plan['separator']
        name = {'builtin': 'Karaoke 2', 'duality': 'Mel-Band RoFormer 三轨',
                'duality_kara2': 'Mel-Band RoFormer 三轨', 'duality_karaoke': '双段精修和声',
                'roformer': 'BS-RoFormer', 'roformer_onnx': 'BS-RoFormer ONNX',
                '': '使用导入的分轨'}[separator]
        return {
            'name': tr(name), 'changes': changes, 'reasons': [tr(reason) for reason in plan['reasons']],
            'canApply': plan['can_apply'], 'missing': [tr(title) for title in plan['missing']],
            'missingLyrics': [tr(title) for title in plan['missing_lyrics']], 'alternative': alternate,
            'resources': tr('可用内存 {0} · 专用显存 {1} · 输出盘可用 {2} · 安装盘可用 {3}',
                            capacity(resources.ram), capacity(resources.vram), capacity(resources.output_free),
                            capacity(resources.install_free)),
        }

    @Slot(result=bool)
    def applyRecommendation(self):
        if self._recommendation_ready is None or self.owner.workBusy or self.owner.route != 'processing':
            return False
        draft, changes = self._recommendation_ready
        if draft is not self.draft:
            self.clearRecommendation()
            return False
        updated = preparation.apply_recommendation(draft, changes)
        self.owner._update_draft(lambda: self.owner.state.set_draft(updated))
        self.clearRecommendation()
        return True

    def reusable_job(self):
        if self._selected_job:
            try:
                if preparation.bilibili_draft_bv(self.draft) == self._selected_bv and self.draft.voice_mode != 'import':
                    return self._selected_job
            except ValueError:
                pass
        return ''

    @Property('QVariantMap', notify=changed)
    def view(self):
        reference = self._reference
        current_check = self._checked_draft_revision == self.draft.revision
        issues = self._issues if current_check else []
        check_state = ('checking' if self.worker.kind == 'preparation-source-check' else
                       'unchecked' if not current_check else 'error' if self._check_error else
                       'issues' if issues else 'passed')
        return {'busy': bool(self.worker.kind), 'songs': self._songs, 'downloads': self._downloads,
                'preview': reference.display_text if reference else '',
                'previewId': reference.origin.get('song_id', '') if reference else '',
                'canApply': bool(reference and self._reference_revision == self._lyric_revision()),
                'selectedDownload': Path(self.reusable_job()).name if self.reusable_job() else '',
                'sourcePreview': self._source_preview,
                'message': self._message, 'issues': issues, 'network': self._network,
                'componentCheck': {'state': check_state, 'issues': issues,
                                   'error': self._check_error if current_check else ''},
                'networkLoaded': self._network_loaded, 'login': self._login}

    def _start(self, kind, label, work, accept):
        if self.worker.kind:
            return
        self._message = label

        def finish(value, error):
            if error is None:
                try:
                    accept(value)
                except (OSError, ValueError, TypeError, KeyError) as failure:
                    error = failure
            if error is not None:
                self._message = str(error)[:1000]
            self.changed.emit()

        self.worker.start('preparation-source-' + kind, work, finish)

    @Slot(str)
    def searchSongs(self, keyword):
        if self.worker.kind:
            return
        keyword = keyword.strip()
        if not keyword:
            return
        self._songs = []
        self._reference = None
        try:
            identifier = lyrics_sources.song_id(keyword)
        except ValueError as error:
            if keyword.lower().startswith(('http://', 'https://')):
                self._message = str(error)
                self.changed.emit()
                return
            identifier = None
        if identifier:
            self.previewSong(identifier)
            return
        def accept(songs):
            self._songs = [{**song, 'label': f"{song['title']} · {song['artists']} · {song['album']} · "
                                            f"{int(song['duration']) // 60}:{int(song['duration']) % 60:02d}"}
                           for song in songs]
            self._message = ('选择版本并预览歌词后，再填入草稿。' if songs else
                             '没找到歌曲。可试试「歌名 + 歌手」，或输入歌曲 ID／链接。')

        self._start('search', '正在查找歌曲版本…', lambda _stop, _send: lyrics_sources.search(keyword), accept)

    @Slot(str)
    def previewSong(self, song):
        if self.worker.kind:
            return
        self._reference = None
        revision = self._lyric_revision()

        def accept(reference):
            self._reference, self._reference_revision = reference, revision
            self._message = f'已读取 {len(reference.cues)} 行歌词。确认版本后再填入草稿。'

        self._start('lyrics', '正在读取原文歌词…', lambda _stop, _send: lyrics_sources.fetch(song), accept)

    @Slot(str)
    def auditionSong(self, song):
        try:
            identity = lyrics_sources.song_id(song)
            if not QDesktopServices.openUrl(QUrl('https://music.163.com/song?id=' + identity)):
                raise ValueError('无法打开歌曲网页。')
        except (OSError, ValueError) as error:
            self._message = str(error)
            self.changed.emit()

    @Slot(result=bool)
    def applyLyrics(self):
        if self.worker.kind or not self.view['canApply']:
            return False
        draft = self.draft.apply_lyrics('lead', self._reference, display_raw=True).edit('reference_mode', 'netease')
        self.owner._update_draft(lambda: self.owner.state.set_draft(draft))
        self._reference = None
        self.changed.emit()
        return True

    @Slot()
    def checkComponents(self):
        if self.worker.kind:
            return
        draft = self.draft
        self._checked_draft_revision = None
        self._check_error = ''
        self._issues = []
        self._message = '正在检查所选组件…'

        def finish(issues, error):
            if self.draft.revision != draft.revision:
                self._message = '准备选择已变化，请重新检查。'
            else:
                self._checked_draft_revision = draft.revision
                if error is not None:
                    self._check_error = self._message = str(error)[:1000] or type(error).__name__
                else:
                    self._issues = issues
                    self._message = ('请处理当前选择的问题后继续。' if issues
                                     else '当前所选的可选组件检查通过。')
            self.changed.emit()

        self.worker.start('preparation-source-check',
                          lambda _stop, _send: preparation.selected_component_issues(draft), finish)

    def invalidate_component_check(self):
        if self._checked_draft_revision is not None:
            self._checked_draft_revision = None
            self.changed.emit()

    @Slot()
    def refreshDownloadSettings(self):
        self._start('network', '正在读取本机下载设置…',
                    lambda _stop, _send: self._download_settings(), self._apply_download_settings)

    def _download_settings(self):
        values = bilibili_session.options()
        if not values['use_login']:
            return values, '当前不使用下载登录。'
        try:
            bilibili_session.download_cookies(values)
        except (ImportError, OSError, ValueError):
            return values, '找不到可用的 B 站登录信息。请导入登录文件，或关闭下载登录。'
        return values, '已找到 B 站登录信息，下载时会检查是否仍然有效。'

    def _apply_download_settings(self, value):
        self._network, self._login = value
        self._network_loaded = True
        self._message = ''

    @Slot(bool, int, int)
    def saveDownloadSettings(self, use_login, timeout, retries):
        if self.worker.kind or not self._network_loaded:
            return
        try:
            bilibili_session.save_options(use_login=use_login, timeout=timeout, retries=retries)
        except (OSError, ValueError) as error:
            self._message = str(error)
            self.changed.emit()
            return
        self.refreshDownloadSettings()

    @Slot(QUrl)
    def importDownloadCookies(self, url):
        if self.worker.kind or not url.isLocalFile():
            return
        path = Path(url.toLocalFile())

        def work(_stop, _send):
            bilibili_session.import_cookie_file(path)
            return self._download_settings()

        def accept(value):
            self._apply_download_settings(value)
            self._message = ('已导入 B 站登录文件。' if self._network['use_login'] else
                             '已导入 B 站登录文件。勾选使用登录状态并保存，下载时才会使用。')

        self._start('network', '正在导入 B 站登录文件…', work, accept)

    @Slot()
    def inspectVideo(self):
        if self.worker.kind:
            return
        try:
            bv = preparation.bilibili_draft_bv(self.draft)
        except ValueError:
            return
        self._source_preview, self._downloads = {}, []
        def work(stop, _send):
            from vwa.preparation.pipeline import verified_download_reuse
            from vwa.state.task_store import records
            matches = []
            for row in records(check=stop.is_set):
                if row.get('request', {}).get('bv') == bv and verified_download_reuse(row['path'], bv):
                    matches.append({'job': str(row['path']), 'label': str(row['title']), 'bv': bv})
                    break
            metadata = {}
            if not stop.is_set():
                try:
                    metadata = bilibili_session.fetch_view(bv, tools={'bilibili_timeout': 5, 'bilibili_retries': 0})
                except (OSError, ValueError, RuntimeError):
                    pass
            return matches, metadata
        def accept(value):
            if preparation.bilibili_draft_bv(self.draft) != bv:
                return
            self._checked_bv = bv
            self._downloads, metadata = value
            preview = self._downloads[0]['label'] if self._downloads else ''
            cover = ''
            if metadata.get('pic'):
                from vwa.delivery.cover_art import _cover_url
                try:
                    cover = _cover_url(metadata)
                except ValueError:
                    cover = ''
            self._source_preview = {'bv': bv, 'title': metadata.get('title') or preview,
                                    'cover': cover, 'seconds': metadata.get('duration', 0)}
        self._start('preview', '正在读取视频资料…', work, accept)

    @Slot()
    def findDownloads(self):
        if self.worker.kind:
            return
        self._downloads = []
        try:
            bv = preparation.bilibili_draft_bv(self.draft)
            if self.draft.voice_mode == 'import':
                raise ValueError('导入分轨不需要下载原素材。')
        except ValueError as error:
            self._message = str(error)
            self.changed.emit()
            return

        def work(stop, _send):
            from vwa.preparation.pipeline import verified_download_reuse
            from vwa.state.task_store import records

            matches = []
            for row in records(check=stop.is_set):
                if stop.is_set():
                    raise InterruptedError('已停止检查。')
                if row.get('request', {}).get('bv') == bv and verified_download_reuse(row['path'], bv):
                    matches.append({'job': str(row['path']), 'label': str(row['title']), 'bv': bv})
                    if len(matches) >= 20:
                        break
            return matches

        def accept(matches):
            if preparation.bilibili_draft_bv(self.draft) != bv:
                raise ValueError('来源已变化，请重新查找。')
            self._checked_bv = bv
            self._downloads = matches
            self._message = f'找到 {len(matches)} 个下载回执完整的同源任务。'

        self._start('download-reuse', '正在核验同一 BV 的下载文件…', work, accept)

    @Slot(str, result=bool)
    def selectDownload(self, job):
        if not self.worker.kind and not job:
            self._selected_job = self._selected_bv = ''
        elif not self.worker.kind and any(row['job'] == job for row in self._downloads):
            try:
                if preparation.bilibili_draft_bv(self.draft) != self._checked_bv:
                    return False
            except ValueError:
                return False
            self._selected_job, self._selected_bv = job, self._checked_bv
        else:
            return False
        self.changed.emit()
        return True
