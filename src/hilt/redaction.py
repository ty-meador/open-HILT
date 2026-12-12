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
record surface. A number, ``true``, ``false``, or ``null`` whose JSON text holds one
of those strings is written as :data:`REDACTED` whole, and so is a list or mapping
equal to the data a registered secret parses to (issue #197). The registry is
run-wide because the record is run-wide; a secret is secret wherever it appears, not
only under the key that declared it.

:data:`REDACTED` belongs to the framework (Ty's ruling of 2026-12-10). Text can reach
the mask more than once, and the second pass must not take the first one's marker for
text: with ``RED`` registered it read ``<<REDACTED>ACTED>`` (issue #181). So a marker
in a line is never searched. A value that contains the marker therefore cannot be
redacted, and the run warns the author who puts one under a redacted key.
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


def holds_marker(value: object) -> bool:
    """True when ``value`` is text that contains :data:`REDACTED`, and so cannot be redacted."""
    return isinstance(value, str) and REDACTED in value


@final
class Redactions:
    """The secret values of one run, and the masking that keeps them off the record.

    A value is registered when it enters a context under a redacted key. Only a
    non-empty ``str`` is a needle: a number or a handle under a redacted key is still
    shown as :data:`REDACTED` in the ctx view, and is not itself registered. The
    string is hunted in text and in the JSON text of a number, ``true``, ``false``,
    or ``null`` (issue #197). Longer secrets are searched for first so a secret that
    contains another is masked whole.

    :data:`REDACTED` is the framework's own marker and cannot be redacted. A marker
    in the text is left as it stands and never searched, whoever wrote it, and a
    value that contains one is not taken as a secret.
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
        """Learn one secret value; anything that is not a non-empty ``str`` is ignored.

        So is a value that contains :data:`REDACTED`. The mask never searches a
        marker, so it could not find such a value, and the context that holds it
        warns the author instead (:func:`holds_marker`).
        """
        if not isinstance(value, str) or not value or value in self._values:
            return
        if holds_marker(value):
            return
        self._values = tuple(sorted((*self._values, value), key=len, reverse=True))
        # A credential kept as JSON text is the same secret once a suite parses it,
        # and no string inside the parsed data holds the whole text. Learn the data
        # too, so a record can redact it as a value however the text was spaced.
        with suppress(ValueError):
            data = json.loads(value)
            if isinstance(data, list | dict):
                self._data = (*self._data, cast("list[Any] | dict[str, Any]", data))

    def mask(self, text: str) -> str:
        """Return ``text`` with every registered secret replaced by :data:`REDACTED`.

        A secret is looked for in ``text`` as it was given, and never inside a marker:
        not one this call writes, and not one already there. A secret the marker's own
        letters spell therefore cannot cut into one, and text that is masked a second
        time reads as it did after the first.
        """
        # Most text holds no secret. It goes back as the object it came in as, so a
        # ``str`` subclass in a record keeps its type and nothing is cut up to find
        # that out.
        if not any(value in text for value in self._values):
            return text
        # The markers are written once, after the last search. Written as each secret
        # is found, a marker would be text to the next search: with ``hunter2`` and
        # ``RED`` registered, ``pw=hunter2`` would be recorded as
        # ``pw=<<REDACTED>ACTED>`` (issue #181). A marker that arrives in ``text`` is
        # split on first, ahead of every secret, so it is rewritten where it stood.
        # The mask cannot tell a marker the framework wrote a moment ago from one an
        # author typed, and an ``after_each`` hook that logs a failure it was handed
        # is logging text that has been masked once already.
        pieces = text.split(REDACTED)
        for value in self._values:
            pieces = [part for piece in pieces for part in piece.split(value)]
        masked = REDACTED.join(pieces)
        # ``RED`` inside a marker that was already there is found by the test above
        # and claims nothing. That text holds no secret either.
        return text if masked == text else masked

    def mask_json(self, value: Any) -> Any:
        """Return a copy of a JSON-shaped record with every secret in it redacted.

        A redacted value is always a string, so the record still parses and a reader
        never meets half a number (issue #197). A string is masked as :meth:`mask`
        masks it today. Any string, number, ``true``, ``false``, or ``null`` whose
        JSON text then still holds a secret becomes :data:`REDACTED` whole: the digits
        of ``200``, or of the escape a control character is written as. A marker
        already in the text is not searched, in that JSON text either. A list or
        mapping equal to the data a registered secret parses to becomes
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
        reader opens the record by them. They are published as made, because the mask
        is plain text matching: a PIN equal to the year would otherwise rewrite every
        timestamp, and a secret ``1`` every ``format_version``.

        ``framework`` names the fields that still hold what the framework wrote. The
        caller decides that by value, not by the field's name alone: a suite value
        under a name the framework uses is redacted. A field it does not name is
        redacted, so one a subclass adds is hidden until it is named here.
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
        return REDACTED if self._json_spells_secret(text) else value

    def _json_spells_secret(self, text: str) -> bool:
        """True when ``text``, apart from markers already in it, holds a registered secret."""
        return any(secret in piece for piece in text.split(REDACTED) for secret in self._values)
