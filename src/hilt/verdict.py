"""The non-forgeable sentinels and the `Verdict` every test method returns.

A test method has exactly three exits: `return PASS(...)`, `return SKIPPED("why")`,
and `raise TestFailure(...)`. Evidence leaves with a pass. The bare `PASS` is a
verdict with no evidence; `PASS(evidence)` is a verdict carrying a mapping of
readings. `SKIPPED("why")` is a verdict that says the claim does not apply to this
unit, and the reason is the whole of its record. The child boundary accepts a
`Verdict` instance and nothing else: a string, a truthy value, a parsed config all
fail the type check, and a `Verdict` can only be obtained by importing `PASS` or
`SKIPPED` and calling it. The payload and the reason are validated at the boundary,
not here, so the violation can name the leaf as well as the fault (issues #118, #186).

A skip has a type of its own, `Skip`, because `configure()` may return one and may
not return a pass: it returns its context or `SKIPPED("why")`, nothing else. The
annotation `-> MyCtx | Skip` says exactly that, where `-> MyCtx | Verdict` would have
let `PASS` through pyright and left the refusal to the bench.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar, Never, Self, cast, final


class Verdict[E: Mapping[str, object] = Mapping[str, object]]:
    """The value a test method returns: the node passed, or it did not apply.

    Contract:
      - Exactly one bare instance exists per interpreter. `Verdict()` returns it;
        copying, deep-copying, and unpickling all return it. It is the value bound to
        `PASS`.
      - `PASS(evidence)` mints a verdict that carries a detached copy of `evidence`.
        It is a distinct object, so identity with `PASS` is never the check: the
        child boundary asks `isinstance(result, Verdict)`.
      - `SKIPPED(reason)` mints a `Skip`, the one subclass: a verdict that carries the
        reason and no evidence. `skipped` tells the two kinds apart. The reason does
        not: it is kept as it was written, usable or not, for the boundary to judge.
      - No other subclass can be defined. The boundary's check is `isinstance`, so a
        class an author derived would be a verdict nobody imported.
      - `evidence` is read-only. The boundary copies it into `run_data` after checking
        every entry; a carrying verdict cannot be edited after it is returned.
      - `repr()` is the bare word `PASS`, `PASS({...})` for a carrying verdict, or
        `SKIPPED('...')`, so logs and artifacts read as the FT expects rather than
        showing an address.

    The type parameter is the evidence shape. A method annotated
    `-> Verdict[MyEvidence]` with a `TypedDict` has its `PASS({...})` payload checked
    against that shape by pyright; the bare `-> Verdict` accepts any mapping. A skip
    carries no evidence, so `SKIPPED(...)` satisfies either annotation.
    """

    __slots__ = ("_evidence", "_skip_reason")

    _evidence: Mapping[str, object] | None
    _skip_reason: str | None
    _bare: ClassVar[Verdict[Never] | None] = None

    def __init_subclass__(cls) -> None:
        # `@final` would say this to pyright, but `Skip` has to be a `Verdict` for a
        # test method's `-> Verdict` to cover it. So the class is sealed here instead,
        # to the one subclass this module defines.
        super().__init_subclass__()
        if cls.__module__ != __name__ or cls.__qualname__ != "Skip":
            msg = (
                "Verdict cannot be subclassed; a verdict is obtained from PASS, "
                'PASS(evidence), or SKIPPED("why")'
            )
            raise TypeError(msg)

    def __new__(cls) -> Verdict[Never]:
        """Return the one bare ``PASS``, so identity is the only test the boundary needs."""
        if Verdict._bare is None:
            bare = cast("Verdict[Never]", object.__new__(Verdict))
            object.__setattr__(bare, "_evidence", None)
            object.__setattr__(bare, "_skip_reason", None)
            Verdict._bare = bare
        return Verdict._bare

    def __call__[P: Mapping[str, object]](self, evidence: P) -> Verdict[P]:
        """Mint a verdict carrying a detached copy of ``evidence``."""
        carrying = cast("Verdict[P]", object.__new__(Verdict))
        object.__setattr__(carrying, "_evidence", MappingProxyType(dict(evidence)))
        object.__setattr__(carrying, "_skip_reason", None)
        return carrying

    @property
    def evidence(self) -> Mapping[str, object] | None:
        """The readings this verdict carries, or ``None`` for the bare ``PASS`` and a skip."""
        return self._evidence

    @property
    def skipped(self) -> bool:
        """Whether this verdict is a skip rather than a pass."""
        return isinstance(self, Skip)

    @property
    def skip_reason(self) -> str | None:
        """Why the claim did not apply, as written; ``None`` when this verdict is a pass."""
        return self._skip_reason

    def __setattr__(self, name: str, value: object) -> Never:
        msg = "a Verdict is immutable; mint a new one with PASS(evidence) or SKIPPED(reason)"
        raise AttributeError(msg)

    def __repr__(self) -> str:
        if self._evidence is None:
            return "PASS"
        return f"PASS({dict(self._evidence)!r})"

    def __copy__(self) -> Self:
        return self

    def __deepcopy__(self, memo: dict[int, object]) -> Self:
        return self

    def __reduce__(self) -> tuple[object, tuple[object, ...]]:
        # Unpickling must route back through __new__ so a round-trip cannot mint a
        # second bare instance that would fail the type check while looking correct.
        # A carrying verdict rebuilds through PASS so its payload stays a copy.
        if self._evidence is None:
            return (Verdict, ())
        return (_carrying, (dict[str, object](self._evidence),))


@final
class Skip(Verdict[Never]):
    """What `SKIPPED("why")` returns: the verdict that a claim or a suite does not apply.

    Contract:
      - Only `SKIPPED(reason)` mints one. `Skip()` is refused, and so is calling a
        skip for evidence: a claim that did not apply has no readings to carry.
      - It is a `Verdict`, so a test method annotated `-> Verdict` may return it.
      - It is the only verdict `configure()` may return. A `configure()` that can skip
        its suite is annotated `-> MyCtx | Skip`: the context or a skip, nothing
        else. `PASS` fails that annotation under pyright, and the boundary refuses
        whatever reaches it anyway.
      - It cannot be turned into a pass. What it is, is its class, and a verdict
        refuses every assignment.
    """

    __slots__ = ()

    def __new__(cls) -> Never:
        """Refuse construction, which on `Verdict` would hand back the bare ``PASS``."""
        msg = 'a Skip is minted by SKIPPED("why"), never constructed'
        raise TypeError(msg)

    def __call__(self, evidence: Mapping[str, object]) -> Never:
        """Refuse evidence, which on a pass would mint a carrying verdict."""
        msg = "a skip carries no evidence; return PASS(evidence) from a claim that applied"
        raise TypeError(msg)

    def __repr__(self) -> str:
        return f"SKIPPED({self._skip_reason!r})"

    def __reduce__(self) -> tuple[object, tuple[object, ...]]:
        # Rebuilt through SKIPPED, so a round-trip stays a skip with its reason.
        return (_skipping, (self._skip_reason,))


def _carrying(evidence: Mapping[str, object]) -> Verdict[Mapping[str, object]]:
    return PASS(evidence)


def _skipping(reason: str) -> Skip:
    return SKIPPED(reason)


PASS: Verdict[Never] = Verdict()
"""The verdict. `return PASS` passes with no evidence; `return PASS({...})` passes
and carries the readings that prove it."""


@final
class SkipSentinel:
    """The type of the bare `SKIPPED`: a word that becomes a verdict only when called.

    Contract:
      - Exactly one instance exists per interpreter; copying, deep-copying, and
        unpickling all return it. It is the value bound to `SKIPPED`.
      - `SKIPPED(reason)` mints a `Skip` whose `skip_reason` is `reason`.
      - It is neither a `Verdict` nor a `Skip`. A skip with no reason is the one a
        Floor Technician cannot act on, so the bare word fails a `-> Verdict` or
        `-> MyCtx | Skip` annotation under pyright, and the boundary reports it with
        the correction when it is returned anyway. Whether the reason is usable is
        also the boundary's check, where the report can name the node.
    """

    __slots__ = ()

    _instance: ClassVar[SkipSentinel | None] = None

    def __new__(cls) -> SkipSentinel:
        """Return the one ``SKIPPED``, so a round-trip cannot mint a second."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __call__(self, reason: str) -> Skip:
        """Mint the verdict that says this claim does not apply, and why."""
        skipping = object.__new__(Skip)
        object.__setattr__(skipping, "_evidence", None)
        object.__setattr__(skipping, "_skip_reason", reason)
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
to this unit; from `configure()` it says so for the whole suite. The reason is
required: it is what the Floor Technician reads in place of a verdict."""


def is_skip(value: object) -> bool:
    """Whether ``value`` is a skip as an author can write one, with a reason or without.

    The bare `SKIPPED` counts. It is a skip the author meant and wrote incompletely,
    and the boundary must see it as one to report it; treated as an ordinary return
    it would be merged as context or reported as a missing verdict, and neither names
    the fix.
    """
    return isinstance(value, SkipSentinel | Skip)
