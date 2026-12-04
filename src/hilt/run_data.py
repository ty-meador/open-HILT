"""JSON-safe run-data snapshots: the ctx view and the evidence a verdict carries."""

import json
import math
from collections.abc import Callable, Iterator, Mapping
from copy import deepcopy
from typing import cast

from hilt.errors import ContextImmutable, ContextInsufficient, ContractViolation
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


class CompositionContext(Mapping[str, object]):
    """The data a runtime suite can read, with a record of the keys used to compose it.

    Snapshot each complete entry before handing the mapping to suite code. Keep a
    refusal marker for an unreadable entry so an unused session can coexist with a
    firmware revision. A container read returns a detached JSON value, preserving
    its Python type without giving the author a write path into setup or the record.
    """

    def __init__(
        self, node: str, provided: Mapping[str, object], redacted: Callable[[str], bool]
    ) -> None:
        self._node = node
        self._values: dict[str, JsonValue | _Unserializable] = {}
        self._secret_keys: set[str] = set()
        self._reads: JsonObject = {}
        self._absent: dict[str, None] = {}
        for key, value in provided.items():
            if type(key) is not str:
                raise ContractViolation(node, "build_suite ctx requires plain string keys")
            self._values[key] = _json_snapshot(value, set())
            if redacted(key):
                self._secret_keys.add(key)

    def _read(self, key: str) -> JsonValue:
        if key not in self._values:
            raise ContextInsufficient(self._node, key=key)
        value = self._values[key]
        if isinstance(value, _Unserializable):
            raise ContractViolation(
                self._node,
                f"build_suite cannot read ctx key {key!r}: provide plain JSON data "
                "from configure() and use live handles in a claim",
            )
        self._reads[key] = REDACTED if key in self._secret_keys else value
        return value

    def __getitem__(self, key: str) -> JsonValue:
        return deepcopy(self._read(key))

    def __setitem__(self, key: str, value: object) -> None:
        raise ContextImmutable(self._node, key=key)

    def __contains__(self, key: object) -> bool:
        if not isinstance(key, str):
            return False
        if key not in self._values:
            self._absent[key] = None
            return False
        self._read(key)
        return True

    def get(self, key: str, default: object = None) -> object:
        """An optional read records the missing key when the default decides the tree."""
        if key not in self._values:
            self._absent[key] = None
            return default
        return self[key]

    def __iter__(self) -> Iterator[str]:
        for key in self._values:
            self._read(key)
            yield key

    def __len__(self) -> int:
        # A choice based on size depends on the whole input, including handle keys.
        for key in self._values:
            self._read(key)
        return len(self._values)

    def recorded_ctx(self, redactions: Redactions) -> JsonObject:
        """The keys this composition read, masked exactly as the log line masks them.

        The object is what ``json.loads`` yields from the JSON object on the
        ``build_suite ctx`` line. Absent keys stay on that line's suffix: a lookup
        that missed is not a value the suite read. A non-string scalar whose JSON
        text contains a registered secret is :data:`REDACTED`, so a short numeric
        credential cannot leave the record and the line as two different objects.
        """
        masked = redactions.mask_json(self._reads, mask_keys=True)
        sealed = redactions.redact_encoded_scalars(masked)
        return cast(JsonObject, json.loads(json.dumps(sealed)))

    def log_inputs(self, redactions: Redactions) -> str:
        """Render one line, masking registered secrets before JSON escapes them.

        Non-ASCII stays a character. An ASCII hex escape of U+2009 contains the
        digits of a short credential, and the logger's text mask would split the
        line so it no longer parses or matches the node's ``ctx``.
        """
        values = json.dumps(self.recorded_ctx(redactions), allow_nan=False, ensure_ascii=False)
        if self._absent:
            missing = json.dumps(
                [redactions.mask(key) for key in self._absent],
                allow_nan=False,
                ensure_ascii=False,
            )
            return f"{values} (absent keys {missing})"
        return values


def snapshot_run_data(
    ctx: Mapping[str, object],
    *,
    redacted: Callable[[str], bool] | None = None,
) -> JsonObject:
    """Return a detached JSON-safe snapshot of the serializable top-level ctx entries.

    A top-level entry survives only when its complete value is serializable. Silently
    pruning an invalid nested handle would make the remaining evidence look complete
    when it is not. Context is typed with string keys; a runtime value that violates
    that contract is stripped rather than coerced into a different JSON key.

    A key ``redacted`` claims (the suite's ``redact_ctx``, issue #154) appears with
    the value :data:`REDACTED` whatever it holds; the value is never inspected, so a
    secret under a redacted key is neither copied nor judged for serializability.
    """
    snapshot = default_run_data()
    for key, value in ctx.items():
        if type(key) is not str or key == MEASUREMENTS_KEY:
            continue
        if redacted is not None and redacted(key):
            snapshot[key] = REDACTED
            continue
        copied = _json_snapshot(value, set())
        if not isinstance(copied, _Unserializable):
            snapshot[key] = copied
    return snapshot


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
