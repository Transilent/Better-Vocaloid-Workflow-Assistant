"""Recovery-oriented boundaries shared by note and curve transactions."""

from dataclasses import dataclass, field
from typing import Any, Literal, Mapping, get_args
from vwa.formats.edit_ir import freeze_mapping

_HINTS = {
    "STALE_REVISION": ("Preview the plan against the current revision.",),
    "SOURCE_CHANGED": ("Reload the source and rebind the selection.",),
    "AMBIGUOUS_TARGET": ("Select unique IDs from the current score.",),
    "SHARED_SCOPE_REQUIRED": ("Use linked to edit all references.", "Use detach to isolate this placement."),
    "EXPLICIT_LOCK": ("Unlock the selected fields first.",),
    "INVALID_GEOMETRY": ("Check finite values, visible bounds, duration and MIDI pitch.",),
    "HOST_OVERLAP": ("Shorten or move the overlapping notes.",),
    "PHONEME_REBIND_REQUIRED": ("Supply replacement phonemes or choose regenerate.",),
    "UNREPRESENTABLE_CURVE": ("Adjust the region or use a supported native interpolation.",),
    "UNSAFE_CONTAINER_WRITE": ("Export an editable native project first.",),
    "UNKNOWN_NATIVE_CONFLICT": ("Inspect the native fields and retry with a supported operation.",),
    "RESOURCE_LIMIT": ("Reduce the selection or split the transaction.",),
}
HARD_BOUNDARY_CODES = frozenset(_HINTS)
HARD_LOCK_KEYS = ("locked", "isLocked")
PHONEME_LOCK_KEYS = ("isProtected",)
TIMING_LOCK_KEYS = ("timingProtected",)
LOCK_KEYS = HARD_LOCK_KEYS + PHONEME_LOCK_KEYS + TIMING_LOCK_KEYS
PHONEME_LOCKED_FIELDS = frozenset(("lyric", "pronunciation", "phonemes"))
TIMING_LOCKED_FIELDS = frozenset(("onset", "duration"))


def explicit_lock_violated(
    obj: Mapping[str, Any],
    fields: Any = (),
    *,
    structural: bool = False,
    legacy_protection: bool = False,
) -> bool:
    """Return True only when an object's explicit lock forbids the requested fields/operation."""
    if not isinstance(obj, Mapping):
        return False
    if any(obj.get(k) for k in HARD_LOCK_KEYS):
        return True
    field_set = set(fields) if fields else set()
    if any(obj.get(k) for k in TIMING_LOCK_KEYS):
        if structural or not field_set or bool(field_set & TIMING_LOCKED_FIELDS):
            return True
    if any(obj.get(k) for k in PHONEME_LOCK_KEYS):
        if (field_set & PHONEME_LOCKED_FIELDS) or (legacy_protection and (structural or not field_set)):
            return True
    locked_fields = obj.get("lockedFields") or ()
    if locked_fields:
        if structural or not field_set:
            return True
        if any(
            k == field or k.startswith(field + ".") or field.startswith(k + ".")
            for field in locked_fields
            for k in field_set
        ):
            return True
    return False


@dataclass(frozen=True)
class EditConflict:
    code: str
    message: str
    recovery_suggestions: tuple[str, ...] = ()
    target_id: str | None = None
    detail: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        object.__setattr__(self, "detail", freeze_mapping(self.detail))
        object.__setattr__(self, "recovery_suggestions", tuple(self.recovery_suggestions or _HINTS[self.code]))


class HardBoundaryError(ValueError):
    def __init__(self, code, message="", target_id=None, **detail):
        self.conflict = (
            code
            if isinstance(code, EditConflict)
            else EditConflict(code, message or code, target_id=target_id, detail=detail)
        )
        self.code = self.conflict.code
        super().__init__(self.conflict.message)


@dataclass(frozen=True)
class EditPolicy:
    curve_follow: Literal["auto", "follow", "fixed"] = "auto"
    shared_scope: Literal["auto", "linked", "detach", "instance"] = "auto"
    phoneme_policy: Literal["preserve", "rebind", "regenerate", "replace"] = "preserve"
    loss_policy: Literal["strict", "allow_approved_approximations"] = "strict"
    respect_explicit_locks: bool = True
    legacy_protection: bool = False

    def __post_init__(self):
        for name, kind in self.__annotations__.items():
            value = getattr(self, name)
            valid = type(value) is bool if kind is bool else value in get_args(kind)
            if not valid:
                raise HardBoundaryError("UNKNOWN_NATIVE_CONFLICT", name)

    @classmethod
    def from_legacy(cls, *, allow_curve_edits: bool = True) -> "EditPolicy":
        return cls(legacy_protection=not allow_curve_edits)
