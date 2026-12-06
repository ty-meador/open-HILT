"""JSON-safe run-data snapshots: the ctx view and the evidence a verdict carries."""

import json
import math
from collections.abc import Callable, Iterator, Mapping
from copy import deepcopy
from typing import NoReturn, cast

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

    # A ``Mapping`` has none of the methods below, so each one used to raise an
    # ``AttributeError`` about this class, where the same call on the ctx a claim
    # receives raises ``ContextImmutable``. One read-only ctx refuses a write one way,
    # whichever view of it the author holds (issue #183).

    def __delitem__(self, key: str) -> NoReturn:
        raise ContextImmutable(self._node, key=key)

    def pop(self, key: str, *default: object) -> NoReturn:
        """Refused: the snapshot loses no keys."""
        raise ContextImmutable(self._node, key=key)

    def popitem(self) -> NoReturn:
        """Refused: the snapshot loses no keys."""
        raise ContextImmutable(self._node, key="popitem()")

    def clear(self) -> NoReturn:
        """Refused: the snapshot loses no keys."""
        raise ContextImmutable(self._node, key="clear()")

    def update(self, *args: object, **kwargs: object) -> NoReturn:
        """Refused: the snapshot gains no keys."""
        raise ContextImmutable(self._node, key="update(...)")

    def setdefault(self, key: str, default: object = None) -> object:
        """Read a key ``configure()`` provided; inserting one it did not is refused."""
        if key not in self._values:
            raise ContextImmutable(self._node, key=key)
        return self[key]

    def __ior__(self, other: object) -> NoReturn:
        raise ContextImmutable(self._node, key="|=")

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

    def record(self, redactions: Redactions) -> tuple[JsonObject, str]:
        """Return the reads as the node records them, and the log text that prints them.

        The record is the reads with each value redacted as JSON
        (:meth:`Redactions.mask_json`), so a redacted value is a string and the object
        still parses. A key is the name the suite read by and is shown as written: two
        names can never fold into one, and no reading is lost (issue #176).

        The text prints that object. The caller logs it through the node's logger, so
        the timeline masks it as text like every other line. The value redaction has
        normally left that mask nothing to find, and the line parses to the record.
        Where a secret is spelled by a key or by the marker's own letters, the line
        hides more than the record does and ``result.json`` is the record to read.

        Absent keys follow the object in the text and stay out of the record. A
        lookup that missed is not a value the suite read.
        """
        reads = cast(JsonObject, deepcopy(redactions.mask_json(self._reads)))
        text = json.dumps(reads)
        if self._absent:
            text = f"{text} (absent keys {json.dumps(list(self._absent))})"
        return reads, text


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
    the log and the node's ``ctx`` already hide. The entries pass
    :meth:`Redactions.mask_json` as one record, exactly as the node's ``ctx`` does,
    so the two views of one context agree in ``result.json``.
    """
    entries: JsonObject = {}
    for key, value in ctx.items():
        if type(key) is not str or key == MEASUREMENTS_KEY:
            continue
        if redacted is not None and redacted(key):
            entries[key] = REDACTED
            continue
        copied = _json_snapshot(value, set())
        if not isinstance(copied, _Unserializable):
            entries[key] = copied
    if redactions is not None:
        entries = cast(JsonObject, redactions.mask_json(entries))
    # The reserved slot is the framework's and is filled after this view is taken;
    # it never passes the mask (docs/measurements.md).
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
