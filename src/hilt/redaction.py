"""Redaction of ctx values a suite marks not-for-the-record (issue #154).

A suite declares ``redact_ctx`` on its class: a sequence of ctx key names, exact or as
regular expressions. A key that matches is a secret the claims need and the record
must not carry. The framework holds the secret to the same standard it holds an SSH
credential to (``docs/contracts.md``, Evidence Contract): the value never reaches the
scoped log, ``run_data``, ``RunResult.to_json()``, a failure's rendering, or any file
in the run directory.

Two mechanisms do that work. The ctx view replaces a matching key's value with
:data:`REDACTED` by name, without inspecting the value, so a handle or a number under
a redacted key is hidden too. Everything is then masked by value, the rest of the ctx
view included (issue #180): a :class:`Redactions` registry, one per run, learns each
secret string as it enters a context and replaces every occurrence of it on every
record surface. The registry is run-wide because the record is run-wide; a secret is
secret wherever it appears, not only under the key that declared it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Mapping, Sequence
from contextlib import suppress
from typing import Any, cast, final

REDACTED = "<REDACTED>"
"""What the record shows in place of a redacted value."""


def compile_redact_ctx(
    owner: str,
    declared: object,
    *,
    inherited: Sequence[re.Pattern[str]] = (),
) -> tuple[re.Pattern[str], ...]:
    """Validate a class's ``redact_ctx`` declaration and compile its entries.

    Each entry is a ``str`` matched against a ctx key whole: an exact name matches
    itself, and a regular expression matches every key it fully matches. A compiled
    ``re.Pattern`` is taken as written, so an author can pass flags. A ``str`` on its
    own, an empty or non-string entry, or an entry that is not a valid regular
    expression is a ``TypeError`` at class definition, before any instance exists.

    ``inherited`` is what the bases declared. A subclass adds to it and never
    replaces it: an ordinary attribute override would quietly put a base's secret
    back on the record, and redaction fails closed.
    """
    if isinstance(declared, str) or not isinstance(declared, Sequence | set | frozenset):
        msg = (
            f"{owner}.redact_ctx must be a sequence of ctx key names or regular "
            f'expressions, not {type(declared).__name__}; write redact_ctx = ("sid",)'
        )
        raise TypeError(msg)
    patterns: list[re.Pattern[str]] = list(inherited)
    for entry in cast("Sequence[object] | set[object] | frozenset[object]", declared):
        kind = type(entry).__name__
        if isinstance(entry, re.Pattern):
            compiled = cast("re.Pattern[Any]", entry)
            if isinstance(compiled.pattern, str):
                patterns.append(cast("re.Pattern[str]", compiled))
                continue
        if not isinstance(entry, str) or not entry:
            msg = (
                f"{owner}.redact_ctx entries must be non-empty str, not {kind}; "
                "name the ctx key exactly or as a regular expression"
            )
            raise TypeError(msg)
        try:
            patterns.append(re.compile(entry))
        except re.error as error:
            msg = (
                f"{owner}.redact_ctx entry {entry!r} is not a valid regular expression "
                f"({error}); escape it with re.escape() to match the key exactly"
            )
            raise TypeError(msg) from error
    return tuple(dict.fromkeys(patterns))


def key_is_redacted(key: str, patterns: Sequence[re.Pattern[str]]) -> bool:
    """True when ``key`` is one of the declared names or fully matches a pattern."""
    return any(pattern.pattern == key or pattern.fullmatch(key) is not None for pattern in patterns)


@final
class Redactions:
    """The secret values of one run, and the masking that keeps them off the record.

    A value is registered when it enters a context under a redacted key. Only a
    non-empty ``str`` is a needle: a number or a handle under a redacted key is still
    shown as :data:`REDACTED` in the ctx view, but there is no text to hunt for
    elsewhere. Longer secrets are searched for first so a secret that contains another
    is masked whole.
    """

    __slots__ = ("_data", "_values")

    def __init__(self) -> None:
        """Start with nothing to hide."""
        self._values: tuple[str, ...] = ()
        self._data: tuple[list[Any] | dict[str, Any], ...] = ()

    def __bool__(self) -> bool:
        """True once at least one secret is registered."""
        return bool(self._values)

    def register(self, value: object) -> None:
        """Learn one secret value; anything that is not a non-empty ``str`` is ignored."""
        if not isinstance(value, str) or not value or value in self._values:
            return
        self._values = tuple(sorted((*self._values, value), key=len, reverse=True))
        # A credential kept as JSON text (a key file, a token bundle) is the same
        # secret once a suite parses it, and no string inside the parsed data holds
        # the whole text. Learn the data too, so a record can redact it as a value
        # however the text was spaced or ordered.
        with suppress(ValueError):
            data = json.loads(value)
            if isinstance(data, list | dict):
                self._data = (*self._data, cast("list[Any] | dict[str, Any]", data))

    def mask(self, text: str) -> str:
        """Return ``text`` with every registered secret replaced by :data:`REDACTED`.

        A secret is looked for in ``text`` as it was given and never in a marker this
        call writes, so a secret the marker's own letters spell cannot cut into one.
        A marker already in ``text`` is text like any other and is searched.
        """
        # Most text holds no secret. It goes back as the object it came in as, so a
        # ``str`` subclass in a record keeps its type and nothing is cut up to find
        # that out.
        if not any(value in text for value in self._values):
            return text
        # The markers are written once, after the last search. Written as each secret
        # is found, a marker would be text to the next search: with ``hunter2`` and
        # ``RED`` registered, ``pw=hunter2`` would be recorded as
        # ``pw=<<REDACTED>ACTED>`` (issue #181). Markers that arrive in ``text`` are
        # not set aside. A credential that contains one would be split there, match
        # in neither half, and be written back verbatim.
        pieces = [text]
        for value in self._values:
            pieces = [part for piece in pieces for part in piece.split(value)]
        return REDACTED.join(pieces)

    def mask_json(self, value: Any) -> Any:
        """Return a copy of a JSON-shaped record with every secret in it redacted.

        A redacted value is always a string, so the record still parses and a reader
        never meets half a number. A string has each secret cut out of it. Any string,
        number, ``true``, ``false``, or ``null`` whose JSON text then still holds a
        secret becomes :data:`REDACTED` whole: the digits of ``200``, or of the escape
        a control character is written as, are text to whoever reads the file. A list
        or mapping equal to the data a registered secret parses to becomes
        :data:`REDACTED` whole.

        A key is a name and is shown as written. Masking one could fold two names
        into one and lose a reading, and a name is not where a secret belongs.

        A list or mapping passed in stays one, because its caller publishes a record
        of that shape: the rule applies to what it holds, and when the record is
        itself a secret's data every value in it is redacted. Any object that is not
        JSON data passes through untouched.
        """
        if not self._values:
            return value
        whole = any(value == data for data in self._data)
        if isinstance(value, list | tuple):
            return [
                REDACTED if whole else self._redacted(item)
                for item in cast("Sequence[object]", value)
            ]
        if isinstance(value, Mapping):
            items = cast("Mapping[object, object]", value).items()
            return {key: REDACTED if whole else self._redacted(item) for key, item in items}
        return self._redacted(value)

    def mask_record(
        self, record: Mapping[str, Any], *, framework: Collection[str]
    ) -> dict[str, Any]:
        """Redact the author's values in a record whose ``framework`` fields are not theirs.

        A record the framework publishes holds two kinds of field. Some carry what the
        suite supplied: a failure's message, an artifact's ``data``. Those are redacted
        as :meth:`mask_json` redacts a member. The rest the framework wrote itself: a
        format version, a state, a timestamp, the name of a class or an artifact. A
        reader opens the record by them. They are names, times, and discriminators, and
        like a key they are not where a secret belongs. They are published as made,
        because the mask is plain text matching: a PIN equal to the year would otherwise
        rewrite every timestamp, and a secret ``1`` every ``format_version``, and the
        run could no longer be opened.

        ``framework`` names those fields. A field it does not name is redacted, so one
        a subclass or a later release adds is hidden until it is named here.
        """
        if not self._values:
            return dict(record)
        return {
            key: value if key in framework else self._redacted(value)
            for key, value in record.items()
        }

    def _redacted(self, value: object) -> Any:
        """Redact one value: a member of a record, or a record that is a single scalar."""
        if isinstance(value, list | tuple | Mapping):
            if any(value == data for data in self._data):
                return REDACTED
            return self.mask_json(value)
        if isinstance(value, str):
            value = self.mask(value)
        elif not (value is None or isinstance(value, bool | int | float)):
            return value
        text = json.dumps(value)
        return REDACTED if any(secret in text for secret in self._values) else value
