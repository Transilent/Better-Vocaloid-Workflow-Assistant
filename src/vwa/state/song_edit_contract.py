"""Normalize song_ops JSON into a single ordered score transaction."""
from collections.abc import Mapping
from dataclasses import fields, is_dataclass

from vwa.tuning.edit_plan import EditOperation, EditPlan
from vwa.tuning.edit_policy import EditPolicy
from vwa.tuning.note_edit_engine import NOTE_OPERATIONS as NOTES
from vwa.tuning.score_edit_engine import CURVES

ACTIONS = ("edit_notes", "edit_curves", "batch", "preview_edits")


def plain(value):
    if is_dataclass(value):
        return {f.name: plain(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, Mapping):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [plain(v) for v in value]
    return value


def _operations(action, items):
    allowed = NOTES if action == "edit_notes" else CURVES if action == "edit_curves" else NOTES | CURVES
    if not isinstance(items, list) or not items or len(items) > 4096:
        raise ValueError("Expected a nonempty list of up to 4096 operations.")
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Expected an operation object.")
        row = dict(item)
        op = row.pop("op", None) or row.pop("action", None)
        if op in ACTIONS[:2] and action in ACTIONS[2:]:
            nested = row.get("args", row)
            if not isinstance(nested, dict) or set(nested) not in ({"ops"}, {"operations"}):
                raise ValueError("Batch entries must contain one operations array.")
            yield from _operations(op, nested.get("operations", nested.get("ops")))
            continue
        if op not in allowed:
            raise ValueError(f"Unsupported {action} operation: {op}. Supported operations: {', '.join(sorted(allowed))}")
        payload = row.pop("payload", row)
        if not isinstance(payload, dict) or payload is not row and row:
            raise ValueError("Ambiguous operation payload.")
        if op == "update" and "fields" in payload:
            if "patch" in payload:
                raise ValueError("Choose either fields or patch for update.")
            payload = dict(payload, patch=payload["fields"])
        if op == "add" and "patch" in payload:
            if "note" in payload:
                raise ValueError("Choose either note or patch for add.")
            payload = dict(payload, note=payload["patch"])
        if op == "decimate_curve" and {"anchors", "points", "samples"} & payload.keys():
            raise ValueError("decimate_curve operates on existing anchors.")
        yield EditOperation(op, payload)


def normalize(action, *, operations=None, ops=None, policy=None, dry_run=False, timebase="music", ppq=None):
    if action not in ACTIONS or type(dry_run) is not bool or (operations is None) == (ops is None):
        raise ValueError("Expected one operations array and an optional boolean dry_run.")
    if policy is not None and not isinstance(policy, dict):
        raise ValueError("Expected a policy object.")
    return EditPlan(tuple(_operations(action, operations if operations is not None else ops)),
                    EditPolicy(**(policy or {})), timebase=timebase, ppq=ppq,
                    dry_run=dry_run or action == "preview_edits")
