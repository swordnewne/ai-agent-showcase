"""Platform permission gates: login/read never imply write/save/submit."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Permission(str, Enum):
    LOGIN = "login"
    READ_LIST = "read_list"
    READ_EDITOR = "read_editor"
    WRITE = "write"
    SAVE = "save"
    SUBMIT = "submit"


class Action(str, Enum):
    READ_LIST = "read_list"
    READ_EDITOR = "read_editor"
    WRITE = "write"
    SAVE = "save"
    SUBMIT = "submit"


_REQUIRED = {
    Action.READ_LIST: Permission.READ_LIST,
    Action.READ_EDITOR: Permission.READ_EDITOR,
    Action.WRITE: Permission.WRITE,
    Action.SAVE: Permission.SAVE,
    Action.SUBMIT: Permission.SUBMIT,
}


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reasons: tuple[str, ...]


def authorize(
    action: Action,
    granted: frozenset[Permission],
    *,
    target_scope: tuple[int, ...] = (),
    approved_scope: tuple[int, ...] = (),
    preflight_passed: bool = False,
    manual_reviewed: bool = False,
) -> Decision:
    reasons = []
    if _REQUIRED[action] not in granted:
        reasons.append(f"missing_permission:{_REQUIRED[action].value}")
    if action in {Action.WRITE, Action.SAVE, Action.SUBMIT}:
        if not target_scope or tuple(sorted(target_scope)) != tuple(sorted(approved_scope)):
            reasons.append("scope_not_approved")
    if action in {Action.WRITE, Action.SAVE}:
        if not preflight_passed:
            reasons.append("preflight_not_passed")
        if not manual_reviewed:
            reasons.append("manual_review_missing")
    return Decision(not reasons, tuple(reasons))
