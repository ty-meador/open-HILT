"""JSON-safe run-data snapshots: the ctx view and the evidence a verdict carries."""

import math
from collections.abc import Callable, Mapping
from typing import cast

from hilt.redaction import REDACTED, Redactions

type JsonScalar = bool | int | float | str | None
type JsonValue = JsonScalar | list[JsonValue] | dict[str, JsonValue]
type JsonObject = dict[str, JsonValue]

MEASUREMENTS_KEY = "measurements"


class _Unserializable:
    """Sentinel type kept distinct from every valid JSON value, including ``None``."""

    __slots__ = ()


_UNSERIALIZABLE = _Unserializable()


def default_run_data() -> JsonObject:
    """Return a fresh default evidence object with its reserved design slots."""
    return {MEASUREMENTS_KEY: []}


def _json_snapshot(
    value: object,
    active_containers: set[int],
) -> JsonValue | _Unserializable:
    """Copy one JSON value, rejecting instances, non-finite numbers, and cycles."""
    value_type = type(value)
    if value is None:
        return None
    if value_type is bool:
        return cast(bool, value)
    if value_type is int:
        return cast(int, value)
    if value_type is float:
        number = cast(float, value)
        return number if math.isfinite(number) else _UNSERIALIZABLE
    if value_type is str:
        return cast(str, value)

    if value_type not in (list, dict):
        return _UNSERIALIZABLE

    container_id = id(value)
    if container_id in active_containers:
        return _UNSERIALIZABLE
    active_containers.add(container_id)
    try:
        if value_type is list:
            copied_list: list[JsonValue] = []
            for item in cast(list[object], value):
                copied = _json_snapshot(item, active_containers)
                if isinstance(copied, _Unserializable):
                    return _UNSERIALIZABLE
                copied_list.append(copied)
            return copied_list

        copied_dict: dict[str, JsonValue] = {}
        for key, item in cast(dict[object, object], value).items():
            if type(key) is not str:
                return _UNSERIALIZABLE
            copied = _json_snapshot(item, active_containers)
            if isinstance(copied, _Unserializable):
                return _UNSERIALIZABLE
            copied_dict[key] = copied
        return copied_dict
    finally:
        active_containers.remove(container_id)


def snapshot_run_data(
    ctx: Mapping[str, object],
    *,
    redacted: Callable[[str], bool] | None = None,
    redactions: Redactions | None = None,
) -> JsonObject:
    """Return a detached JSON-safe snapshot of the serializable top-level ctx entries.

    A top-level entry survives only when its complete value is serializable. Silently
    pruning an invalid nested handle would make the remaining evidence look complete
    when it is not. Context is typed with string keys; a runtime value that violates
    that contract is stripped rather than coerced into a different JSON key.

    A key ``redacted`` claims (the suite's ``redact_ctx``, issue #154) appears with
    the value :data:`REDACTED` whatever it holds; the value is never inspected, so a
    secret under a redacted key is neither copied nor judged for serializability.

    Every other entry is then redacted by value against ``redactions``, the run's
    registry (issue #180). ``configure()`` often builds a second value from a
    credential, a URL or a header, and returns it under a key the declaration does
    not name. The declaration reads as complete, so the view must not publish what
    the log and the evidence on a verdict already hide. Each entry is a member of
    the view, not the view itself: a number, ``true``, ``false``, or ``null`` whose
    JSON text holds a secret is written as the string :data:`REDACTED`, and a list
    or mapping equal to the data a registered secret parses to is written as
    :data:`REDACTED` whole (issue #197). :meth:`Redactions.mask_json` would keep
    that object and redact only what it holds, which is the rule for a record the
    caller is publishing.

    The marker written for a redacted key is the framework's and is not sent
    through the mask: there is nothing under it left to hide.
    """
    entries: JsonObject = {}
    for key, value in ctx.items():
        if type(key) is not str or key == MEASUREMENTS_KEY:
            continue
        if redacted is not None and redacted(key):
            entries[key] = REDACTED
            continue
        copied = _json_snapshot(value, set())
        if isinstance(copied, _Unserializable):
            continue
        if redactions is None:
            entries[key] = copied
        else:
            # Member rule, not the record rule. See the docstring above.
            entries[key] = redactions.mask_record({key: copied}, framework=())[key]
    # The reserved slot is the framework's and is filled after this view is taken, so
    # it is added outside the mask (docs/measurements.md).
    return {**default_run_data(), **entries}


def invalid_evidence_key(payload: Mapping[str, object]) -> str | None:
    """Return the first key whose value cannot be carried as evidence, or ``None``.

    Evidence is checked entry by entry at the child boundary so the violation names the
    key; nothing is stripped. A non-string key is reported as its ``repr`` because the
    payload is typed with string keys and the offence is the key itself.
    """
    for key, value in payload.items():
        if type(key) is not str:
            return repr(key)
        if isinstance(_json_snapshot(value, set()), _Unserializable):
            return key
    return None


def json_evidence(payload: Mapping[str, object]) -> JsonObject:
    """Copy an already-validated evidence payload into a detached JSON object."""
    copied: JsonObject = {}
    for key, value in payload.items():
        snapshot = _json_snapshot(value, set())
        if isinstance(
            snapshot, _Unserializable
        ):  # pragma: no cover - guarded by invalid_evidence_key
            continue
        copied[key] = snapshot
    return copied
