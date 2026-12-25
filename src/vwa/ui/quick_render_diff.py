"""Qt controller for the inline Reference-vs-Rendered Vocal Acoustic Diff Critic."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, Property, QUrl, Signal, Slot

from vwa.analysis.vocal_render_diff import analyze_vocal_render_diff
from vwa.app.i18n import tr
from vwa.app.vwa_io import atomic_json
from vwa.formats.host_capabilities import inspect_project_capabilities
from vwa.tuning.tuning_timeline import stop_check
from vwa.ui.quick_work import WorkerLane


class QuickRenderDiff(QObject):
    changed = Signal()

    def __init__(self, phrases):
        super().__init__(phrases)
        self.phrases = phrases
        self.tuning = phrases.tuning
        self._worker = None
        self._reference_override = ''
        self._rendered_path = ''
        self._report: dict = {}
        self._notice = ''
        self._playing_key = ''
        self.tuning.reviewAudioChanged.connect(self._sync_playing)

    @property
    def worker(self):
        if self._worker is None:
            self._worker = WorkerLane(self, 'vwa-render-diff', needs_scipy=True)
            self._worker.changed.connect(self.changed)
        return self._worker

    def close(self, timeout=5.0):
        try:
            self.tuning.reviewAudioChanged.disconnect(self._sync_playing)
        except (RuntimeError, TypeError):
            pass
        if self._worker is not None and not self._worker.is_closed:
            self._worker.close(timeout=timeout)

    def _sync_playing(self):
        if not self.tuning._review_preview.playing and self._playing_key:
            self._playing_key = ''
            self.changed.emit()

    @Property(str, notify=changed)
    def referencePath(self):
        if self._reference_override and Path(self._reference_override).is_file():
            return self._reference_override
        resolved = self.tuning._resolve_phrase_audio_path()
        return str(resolved) if resolved else ''

    @Property(str, notify=changed)
    def renderedPath(self):
        return self._rendered_path

    @Property(bool, notify=changed)
    def busy(self):
        return bool(self._worker and self._worker.kind)

    @Property(str, notify=changed)
    def notice(self):
        return self._notice

    @Property(str, notify=changed)
    def playingKey(self):
        return self._playing_key

    @Property('QVariantMap', notify=changed)
    def report(self):
        return self._report

    @Property('QVariantList', notify=changed)
    def rankedPhrases(self):
        phrases = self._report.get('phrases') or []
        return sorted(phrases, key=lambda p: (-float(p.get('severity_score', 0.0)), -len(p.get('issues') or ()), p.get('number', 0)))

    @Slot(QUrl)
    def setReferenceAudio(self, url):
        if url.isLocalFile() and Path(url.toLocalFile()).is_file():
            self._reference_override = url.toLocalFile()
            self._notice = ''
            self.changed.emit()

    @Slot(QUrl)
    def setRenderedAudio(self, url):
        if url.isLocalFile() and Path(url.toLocalFile()).is_file():
            self._rendered_path = url.toLocalFile()
            self._notice = ''
            self.changed.emit()

    @Slot()
    def clearReport(self):
        self.stopAudition()
        self._report = {}
        self._notice = ''
        self.changed.emit()

    @Slot(result=bool)
    def runDiff(self):
        if self.worker.kind:
            return False
        ref = self.referencePath
        ren = self._rendered_path
        if not ref or not Path(ref).is_file():
            self._notice = tr('请先选择原唱干声音频。')
            self.changed.emit()
            return False
        if not ren or not Path(ren).is_file():
            self._notice = tr('请先选择外部编辑器导出的渲染干声音频。')
            self.changed.emit()
            return False

        owner = self.tuning
        phrases_snapshot = []
        notes_snapshot = []
        caps = None
        if owner.project:
            rows = self.phrases.rows
            items = self.phrases.items
            for r, p in zip(rows, items):
                phrases_snapshot.append({
                    'phrase_id': p.phrase_id, 'number': r['number'],
                    'start': p.start, 'end': p.end,
                    'lyric_display': r['lyric'], 'score_lyrics': r['score'],
                    'note_ids': p.note_ids,
                })
            notes_snapshot = list(self.phrases.notes())
            fmt = str(owner.project.project.get('format') or '').lower()
            sv2 = bool(owner.project.snapshot.score.geometry[1].sv2) if fmt == 'svp' and getattr(
                owner.project.snapshot, 'score', None) else None
            caps = inspect_project_capabilities(owner.project.snapshot.data, fmt, sv2_native=sv2)
        job_dir = Path(owner.job) if owner.job else None
        self.clearReport()
        self._notice = tr('正在对齐原唱与渲染干声并逐句分析声学差异…')
        self.changed.emit()

        def work(stop, _send):
            report = analyze_vocal_render_diff(
                ref, ren,
                phrases=phrases_snapshot or None,
                notes=notes_snapshot or None,
                host_capabilities=caps,
                cancel=lambda: stop_check(stop),
            )
            if not report.get('phrases'):
                raise ValueError(tr('没有可比较的乐句，请检查工程与干声的起始时间和时长。'))
            if job_dir and job_dir.is_dir():
                out = job_dir / 'tuning' / 'render_diff_report.json'
                out.parent.mkdir(parents=True, exist_ok=True)
                atomic_json(out, report)
            return report

        def finish(result, error):
            if error is not None:
                if isinstance(error, InterruptedError):
                    self._notice = ''
                else:
                    self._notice = tr('成品质检未能完成：') + str(error)[:120]
            else:
                self._report = result or {}
                flagged = (self._report.get('summary') or {}).get('flagged_phrases', 0)
                score = self._report.get('overall_similarity_score', 0.0)
                self._notice = f"{tr('成品质检完成')} · {tr('相似度')} {score:.0f}/100 · {flagged} {tr('句存在偏差')}"
            self.changed.emit()

        started = self.worker.start('render-diff', work, finish)
        if not started:
            self._notice = tr('当前有其他调音操作正在进行，请稍后再试。')
            self.changed.emit()
        return started

    @Slot(int, str)
    def auditionAB(self, phrase_number, which):
        key = f'{phrase_number}:{which}'
        if self._playing_key == key and self.tuning._review_preview.playing:
            self.stopAudition()
            return
        self.stopAudition()
        entry = next((p for p in (self._report.get('phrases') or ()) if p.get('number') == phrase_number), None)
        if not entry:
            return
        is_ref = which == 'reference'
        audio_path = self._report.get('reference_audio') if is_ref else self._report.get('rendered_audio')
        if not audio_path or not Path(audio_path).is_file():
            self._notice = tr('找不到对应的干声音频文件。')
            self.changed.emit()
            return
        offset_s = 0.0 if is_ref else float(self._report.get('global_offset_ms', 0.0)) / 1000.0
        gain_db = 0.0 if is_ref else float(self._report.get('loudness_match_gain_db', 0.0))
        start = max(0.0, float(entry['start']) + offset_s)
        end = max(start + 0.15, float(entry['end']) + offset_s)
        self._playing_key = key
        self.changed.emit()
        preview = self.tuning._review_preview
        try:
            ok = preview.play(audio_path, start, end, key=f'diff:{key}', pad_sec=0.15, mode='vocal', gain_db=gain_db)
            if ok:
                self.tuning._review_audio_timer.start()
            else:
                self._playing_key = ''
        except (OSError, ValueError, RuntimeError) as exc:
            self._playing_key = ''
            self._notice = tr('无法试听该干声片段：') + str(exc)[:80]
        self.changed.emit()

    @Slot()
    def stopAudition(self):
        if self._playing_key:
            self._playing_key = ''
            self.tuning.stopReviewAudio()
            self.changed.emit()

    @Slot(QUrl)
    def exportReportJson(self, url):
        if not url.isLocalFile() or not self._report:
            return
        try:
            atomic_json(url.toLocalFile(), self._report)
            self._notice = tr('已导出成品质检报告 JSON。')
        except (OSError, ValueError) as exc:
            self._notice = tr('导出报告失败：') + str(exc)[:80]
        self.changed.emit()
