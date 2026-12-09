"""The non-forgeable sentinels and the `Verdict` every test method returns.

A test method has exactly three exits: `return PASS(...)`, `return SKIPPED("why")`,
and `raise TestFailure(...)`. Evidence may leave with any of them. The bare `PASS` is
a verdict with no evidence; `PASS(evidence)` is a verdict carrying a mapping of
readings. `SKIPPED("why")` is a verdict that says the claim does not apply to this
unit. The reason is required and is what the Floor Technician reads;
`SKIPPED("why", evidence={...})` also carries what the claim read on the way to
deciding (Ty's ruling of 2026-12-08). The child boundary accepts a
`Verdict` instance and nothing else: a string, a truthy value, a parsed config all
fail the type check, and a `Verdict` can only be obtained by importing `PASS` or
`SKIPPED` and calling it. The payload and the reason are validated at the boundary,
not here, so the violation can name the leaf as well as the fault (issues #118, #186).
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar, Never, cast, final, overload


@final
class Verdict[E: Mapping[str, object] = Mapping[str, object]]:
    """The value a test method returns: the node passed, or it did not apply.

    Contract:
      - Exactly one bare instance exists per interpreter. `Verdict()` returns it;
        copying, deep-copying, and unpickling all return it. It is the value bound to
        `PASS`.
      - `PASS(evidence)` mints a verdict that carries a detached copy of `evidence`.
        It is a distinct object, so identity with `PASS` is never the check: the
        child boundary asks `isinstance(result, Verdict)`.
      - `SKIPPED(reason)` mints a verdict that carries the reason, and
        `SKIPPED(reason, evidence=...)` one that also carries a detached copy of
        `evidence`. `skipped` tells a skip from a pass. The reason does not: it is
        kept as it was written, usable or not, for the boundary to judge.
      - A skip takes its evidence by keyword and cannot be called for it. On a pass
        the call mints a carrying verdict, and a skip that answered the same call
        would leave as a pass.
      - `evidence` is read-only. The boundary copies it into `run_data` after checking
        every entry; a carrying verdict cannot be edited after it is returned.
      - `repr()` is the bare word `PASS`, `PASS({...})` for a carrying verdict,
        `SKIPPED('...')`, or `SKIPPED('...', evidence={...})`, so logs and artifacts
        read as the FT expects rather than showing an address.

    The type parameter is the evidence shape. A method annotated
    `-> Verdict[MyEvidence]` with a `TypedDict` has its `PASS({...})` payload checked
    against that shape by pyright; the bare `-> Verdict` accepts any mapping. A skip
    with no evidence satisfies either annotation, and one that carries evidence is
    checked against the shape as a pass is.
    """

    __slots__ = ("_evidence", "_skip_reason", "_skipped")

    _evidence: Mapping[str, object] | None
    _skip_reason: str | None
    _skipped: bool
    _bare: ClassVar[Verdict[Never] | None] = None

    def __new__(cls) -> Verdict[Never]:
        """Return the one bare ``PASS``, so identity is the only test the boundary needs."""
        if cls._bare is None:
            bare = cast("Verdict[Never]", super().__new__(cls))
            object.__setattr__(bare, "_evidence", None)
            object.__setattr__(bare, "_skip_reason", None)
            object.__setattr__(bare, "_skipped", False)
            cls._bare = bare
        return cls._bare

    def __call__[P: Mapping[str, object]](self, evidence: P) -> Verdict[P]:
        """Mint a verdict carrying a detached copy of ``evidence``."""
        if self._skipped:
            msg = 'a skip takes its evidence by keyword: SKIPPED("why", evidence={...})'
            raise TypeError(msg)
        carrying = cast("Verdict[P]", object.__new__(Verdict))
        object.__setattr__(carrying, "_evidence", MappingProxyType(dict(evidence)))
        object.__setattr__(carrying, "_skip_reason", None)
        object.__setattr__(carrying, "_skipped", False)
        return carrying

    @property
    def evidence(self) -> Mapping[str, object] | None:
        """The readings this verdict carries, or ``None`` when it carries none."""
        return self._evidence

    @property
    def skipped(self) -> bool:
        """Whether this verdict is a skip rather than a pass."""
        return self._skipped

    @property
    def skip_reason(self) -> str | None:
        """Why the claim did not apply, as written; ``None`` when this verdict is a pass."""
        return self._skip_reason

    def __setattr__(self, name: str, value: object) -> Never:
        msg = "a Verdict is immutable; mint a new one with PASS(evidence) or SKIPPED(reason)"
        raise AttributeError(msg)

    def __repr__(self) -> str:
        if self._skipped:
            if self._evidence is None:
                return f"SKIPPED({self._skip_reason!r})"
            return f"SKIPPED({self._skip_reason!r}, evidence={dict(self._evidence)!r})"
        if self._evidence is None:
            return "PASS"
        return f"PASS({dict(self._evidence)!r})"

    def __copy__(self) -> Verdict[E]:
        return self

    def __deepcopy__(self, memo: dict[int, object]) -> Verdict[E]:
        return self

    def __reduce__(self) -> tuple[object, tuple[object, ...]]:
        # Unpickling must route back through __new__ so a round-trip cannot mint a
        # second bare instance that would fail the type check while looking correct.
        # A carrying verdict rebuilds through PASS so its payload stays a copy, and a
        # skip rebuilds through SKIPPED so it stays a skip, with what it carried.
        if self._skipped:
            carried = None if self._evidence is None else dict[str, object](self._evidence)
            return (_skipping, (self._skip_reason, carried))
        if self._evidence is None:
            return (Verdict, ())
        return (_carrying, (dict[str, object](self._evidence),))


def _carrying(evidence: Mapping[str, object]) -> Verdict[Mapping[str, object]]:
    return PASS(evidence)


def _skipping(reason: str, evidence: Mapping[str, object] | None) -> Verdict[Mapping[str, object]]:
    if evidence is None:
        return SKIPPED(reason)
    return SKIPPED(reason, evidence=evidence)


PASS: Verdict[Never] = Verdict()
"""The verdict. `return PASS` passes with no evidence; `return PASS({...})` passes
and carries the readings that prove it."""


@final
class SkipSentinel:
    """The type of the bare `SKIPPED`: a word that becomes a verdict only when called.

    Contract:
      - Exactly one instance exists per interpreter; copying, deep-copying, and
        unpickling all return it. It is the value bound to `SKIPPED`.
      - `SKIPPED(reason)` mints a `Verdict` whose `skip_reason` is `reason`.
        `SKIPPED(reason, evidence={...})` mints one that also carries the readings,
        by keyword, as `TestFailure(..., evidence=...)` does.
      - It is not a `Verdict`. A skip with no reason is the one a Floor Technician
        cannot act on, so the bare word fails a `-> Verdict` annotation under
        pyright, and the boundary reports it with the correction when it is returned
        anyway. Whether the reason is usable is also the boundary's check, where the
        report can name the node.
    """

    __slots__ = ()

    _instance: ClassVar[SkipSentinel | None] = None

    def __new__(cls) -> SkipSentinel:
        """Return the one ``SKIPPED``, so a round-trip cannot mint a second."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    @overload
    def __call__(self, reason: str) -> Verdict[Never]: ...

    @overload
    def __call__[P: Mapping[str, object]](self, reason: str, *, evidence: P) -> Verdict[P]: ...

    def __call__(
        self, reason: str, *, evidence: Mapping[str, object] | None = None
    ) -> Verdict[Mapping[str, object]]:
        """Mint the verdict that says this claim does not apply, and why.

        ``evidence`` is what the claim read on the way to deciding, such as the
        version that made the step unnecessary. It is optional, and it is copied so
        the verdict cannot be edited through the mapping that was passed.
        """
        skipping = object.__new__(Verdict)
        carried = None if evidence is None else MappingProxyType(dict(evidence))
        object.__setattr__(skipping, "_evidence", carried)
        object.__setattr__(skipping, "_skip_reason", reason)
        object.__setattr__(skipping, "_skipped", True)
        return skipping

    def __repr__(self) -> str:
        return "SKIPPED"

    def __copy__(self) -> SkipSentinel:
        return self

    def __deepcopy__(self, memo: dict[int, object]) -> SkipSentinel:
        return self

    def __reduce__(self) -> tuple[object, tuple[object, ...]]:
        return (SkipSentinel, ())


SKIPPED: SkipSentinel = SkipSentinel()
"""The skip. `return SKIPPED("why")` from a test method says the claim does not apply
to this unit. Only a test method returns it: a skip is a verdict on one claim, and a
test method is the one place a verdict is returned. The reason is required: it is
what the Floor Technician reads in place of a verdict. `SKIPPED("why", evidence={...})`
also carries what the claim read before it decided."""


def is_skip(value: object) -> bool:
    """Whether ``value`` is a skip as an author can write one, with a reason or without.

    The bare `SKIPPED` counts. It is a skip the author meant and wrote incompletely,
    and the boundary must see it as one to report it; treated as an ordinary return
    it would be merged as context or reported as a missing verdict, and neither names
    the fix.
    """
    if isinstance(value, SkipSentinel):
        return True
    return isinstance(value, Verdict) and cast("Verdict[Mapping[str, object]]", value).skipped
