"""Redaction of ctx values a suite marks not-for-the-record (issue #154).

A suite declares ``redact_ctx`` on its class: a sequence of ctx key names, exact or as
regular expressions. A key that matches is a secret the claims need and the record
must not carry. The framework holds the secret to the same standard it holds an SSH
credential to (``docs/contracts.md``, Evidence Contract): the value never reaches the
scoped log, ``run_data``, ``RunResult.to_json()``, a failure's rendering, or any file
in the run directory.

Two mechanisms do that work. The ctx view replaces a matching key's value with
:data:`REDACTED` by name, without inspecting the value. Everything else is masked by
value: a :class:`Redactions` registry, one per run, learns each secret string as it
enters a context and replaces every occurrence of it on every record surface. The
registry is run-wide because the record is run-wide; a secret is secret wherever it
appears, not only under the key that declared it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping, Sequence
from typing import Any, cast, final

REDACTED = "<REDACTED>"
"""What the record shows in place of a redacted value."""

_MARKER = re.compile(re.escape(REDACTED))


def _occurrences(text: str, needle: str) -> Iterator[int]:
    """Yield every index where ``needle`` starts in ``text``, overlapping ones too."""
    start = text.find(needle)
    while start != -1:
        yield start
        start = text.find(needle, start + 1)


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
    elsewhere. Masking cuts every occurrence of every secret at once, so a secret
    that contains another, or overlaps it, is masked whole whatever order they were
    registered in.
    """

    __slots__ = ("_values",)

    def __init__(self) -> None:
        """Start with nothing to hide."""
        self._values: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        """True once at least one secret is registered."""
        return bool(self._values)

    def register(self, value: object) -> None:
        """Learn one secret value; anything that is not a non-empty ``str`` is ignored."""
        if not isinstance(value, str) or not value or value in self._values:
            return
        self._values = (*self._values, value)

    def mask(self, text: str) -> str:
        """Return ``text`` with every registered secret replaced by :data:`REDACTED`.

        Every occurrence of every secret is found in ``text`` as given, overlapping
        ones included, and each run of found text becomes one marker. Finding them
        all before anything is replaced is what masks a secret whole even when it
        holds the marker's own spelling (``tok<REDACTED>en``): no earlier
        replacement can split it into pieces that no longer match.

        One occurrence is passed over: a secret that lies wholly inside a marker
        already in ``text``, such as ``RED``. That is the marker's spelling, not the
        secret, and cutting it would leave a record masked where it is built and
        again where it is logged as two different texts. A secret that runs into a
        marker takes the whole marker with it, so no fragment of one is left.
        """
        if not any(value in text for value in self._values):
            return text
        markers = [(match.start(), match.end()) for match in _MARKER.finditer(text)]
        cuts = [
            (start, start + len(value))
            for value in self._values
            for start in _occurrences(text, value)
            if not any(left <= start and start + len(value) <= right for left, right in markers)
        ]
        cuts += [
            (left, right)
            for left, right in markers
            if any(start < right and left < end for start, end in cuts)
        ]
        pieces: list[str] = []
        position = 0
        for start, end in sorted(cuts):
            if start >= position:
                pieces += (text[position:start], REDACTED)
            position = max(position, end)
        pieces.append(text[position:])
        return "".join(pieces)

    def mask_json(self, value: Any, *, mask_keys: bool = False) -> Any:
        """Return a copy of a JSON-shaped value with every secret string masked.

        Strings are masked wherever they sit: as values, inside lists, inside nested
        mappings. Set ``mask_keys`` when rendering author-supplied keys in a log.
        Non-string scalars pass through untouched, as does any
        object that is not a list, tuple, mapping, or string.
        """
        if not self._values:
            return value
        if isinstance(value, str):
            return self.mask(value)
        if isinstance(value, list | tuple):
            return [
                self.mask_json(item, mask_keys=mask_keys)
                for item in cast("Sequence[object]", value)
            ]
        if isinstance(value, Mapping):
            items = cast("Mapping[object, object]", value).items()
            return {
                self.mask(key) if mask_keys and isinstance(key, str) else key: self.mask_json(
                    item, mask_keys=mask_keys
                )
                for key, item in items
            }
        return value

    def seal_json(self, value: Any) -> Any:
        """Return a masked copy of a JSON value whose line text :meth:`mask` leaves alone.

        The scoped logger masks every rendered line as text, and the text of a JSON
        value is not the value. A control character is written as an escape, a number
        as its digits, a mapping with its punctuation, and a secret can match any of
        them: ``001`` inside the escape JSON writes for the ESC of a console banner,
        ``200`` inside ``"code": 200``. The logger would then cut into the encoding,
        and the line would no longer parse to the object the record holds.

        So each part is judged by the test the logger will apply, on the text the
        line will carry (:func:`json_line`). A string, a key, a scalar, or a whole
        container that :meth:`mask` would still rewrite becomes :data:`REDACTED`.
        The result is one object for the record and the line. Sealing by the mask
        itself, and not by a list of encodings, is what keeps a new escape from
        reopening the gap. An empty registry returns ``value`` unchanged.
        """
        if not self._values:
            return value
        sealed: Any = value
        if isinstance(value, str):
            sealed = self.mask(value)
        elif isinstance(value, list | tuple):
            sealed = [self.seal_json(item) for item in cast("Sequence[object]", value)]
        elif isinstance(value, Mapping):
            items = cast("Mapping[object, object]", value).items()
            sealed = {
                self.seal_json(key) if isinstance(key, str) else key: self.seal_json(item)
                for key, item in items
            }
        line = json_line(sealed)
        return sealed if self.mask(line) == line else REDACTED


def json_line(value: Any) -> str:
    """Render a JSON value as the scoped log prints it on one line.

    Non-ASCII stays a character, so a thin space is not spelled with the digits of
    its code point and sealed for a credential it never held. :meth:`Redactions.seal_json`
    judges this exact text; a line rendered any other way is not the text it judged.
    """
    return json.dumps(value, allow_nan=False, ensure_ascii=False)
