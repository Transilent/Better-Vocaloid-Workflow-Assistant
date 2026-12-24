"""One native score transaction, one journal entry and one versioned asset."""
from pathlib import Path
from uuid import uuid4

from vwa.app.common import file_hash
from vwa.app.vwa_io import replace_file
from vwa.tuning.edit_policy import HardBoundaryError
from vwa.tuning.score_edit_engine import ScoreEditEngine
from .project_state import resolve_paths
from .song_commands import commit_song_mutation, prepare_mutation
from .song_edit_contract import normalize, plain


class SongEditService:
    def __init__(self, source_loader):
        self.source_loader = source_loader

    def execute(self, job, action, *, source=None, actor="agent", command_id=None, if_revision=None,
                note="", expected_source_sha256=None, source_sha256=None, _asset=Path, **args):
        plan = normalize(action, **args)
        if expected_source_sha256 is not None and source_sha256 is not None and expected_source_sha256 != source_sha256:
            raise ValueError("Conflicting source digests.")
        expected = expected_source_sha256 if expected_source_sha256 is not None else source_sha256
        request = dict(note=note, source=str(source) if source else None, expected_source_sha256=expected, **args)
        command = dict(action=action, actor=actor, command_id=None if plan.dry_run else command_id,
                       request_payload=request, note=note)
        doc, replay = prepare_mutation(job, if_revision=if_revision, **command)
        if replay:
            return replay
        revision = doc.get("song_revision", 0)
        snap = self.source_loader(job, resolve_paths(job, doc), source, _asset)
        path = snap.path.resolve()
        if expected is not None and expected != snap.sha256:
            raise HardBoundaryError("STALE_REVISION")
        receipt = ScoreEditEngine.apply(snap.data, snap.format, plan)
        preview = plain(receipt.preview)
        preview["source_sha256"] = snap.sha256
        result = dict(**preview, preview=preview, dry_run=plan.dry_run, source=str(path),
                      curve_receipts=plain(receipt.curve_receipts))
        if plan.dry_run:
            return dict(result, song_revision=revision)
        if not receipt.ok:
            raise HardBoundaryError(receipt.preview.conflicts[0])

        from vwa.tuning.tuning_workflow import export_processed_project

        path.relative_to(Path(job).resolve())
        staged = path.with_name(f".vwa-edit-{uuid4().hex}{path.suffix}")

        def publish(current):
            if file_hash(path) != snap.sha256:
                raise HardBoundaryError("SOURCE_CHANGED")
            replace_file(staged, path)
            from vwa.formats.project_io import clear_source_cache
            clear_source_cache()
            current["tuning"]["active_project_path"] = str(path)

        try:
            export_processed_project(snap, receipt.output_data, staged)
            result.update(file=str(path), output_sha256=file_hash(staged))
            return commit_song_mutation(job, if_revision=revision, asset_paths=[path],
                                        mutate_fn=publish, result=result, **command)
        finally:
            staged.unlink(missing_ok=True)
