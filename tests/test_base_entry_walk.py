"""The declared tree is composed at run entry, before any configure (issue #171).

``docs/idioms.md`` promises that a malformed composition is refused before any hardware
is touched. Left to the lifecycle, a node first composes after its own ``configure`` and
after every ``configure`` above it, so the refusal used to arrive with the bench already
in use. These tests hold each way of starting a run to the promise for the declared
form, and to the narrower one for a suite that composes from ctx, whose children do not
exist until its ``configure`` has returned. That suite's refusal arrives with the bench in
use, so it is held to a different promise: it settles as a verdict and the record is
written (issue #184).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from hilt import PASS, ContractViolation, TestComponent, TestUtils, Verdict
from hilt.lifecycle import State

if TYPE_CHECKING:
    from _pytest.mark.structures import ParameterSet

    from hilt.results import RunResult

type _Compose = Callable[[_Node], TestComponent]


class _Node(TestComponent):
    """A declared component that records every slot the framework calls on it.

    ``compose`` is the body of ``build_suite``. Each test supplies it, so one class
    serves as the well-formed levels of a tree and as its malformed leaf.
    """

    def __init__(self, name: str, trace: list[str], compose: _Compose) -> None:
        super().__init__(name=name)
        self.trace = trace
        self.compose = compose

    async def configure(self, utils: TestUtils) -> dict[str, object]:
        self.trace.append(f"{self.name} configure")
        return {}

    def build_suite(self) -> TestComponent:
        self.trace.append(f"{self.name} compose")
        return self.compose(self)

    def claim(self, name: str = "claim") -> TestComponent:
        return self.test(name, self.passes)

    async def passes(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
        self.trace.append(f"{self.name} test")
        return PASS

    async def per_cpu(self, ctx: Mapping[str, object], utils: TestUtils, *, cpu: int) -> Verdict:
        del cpu
        return PASS

    async def cleanup(self, ctx: Mapping[str, object], utils: TestUtils) -> None:
        self.trace.append(f"{self.name} cleanup")


class _Chooser(_Node):
    """The same component in the ctx form: it cannot compose until setup has returned."""

    def build_suite(self, ctx: Mapping[str, object]) -> TestComponent:  # pyright: ignore[reportIncompatibleMethodOverride]
        self.trace.append(f"{self.name} compose")
        return self.compose(self)


def _not_async(ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
    """A claim written with ``def``. As a method it would be refused at class definition."""
    return PASS


# The constructors go through these two because the metaclass that freezes an instance
# types construction as ``Any``, and a lambda handed straight to the class would lose
# the type of its parameter.
def _declared(name: str, trace: list[str], compose: _Compose) -> _Node:
    return _Node(name, trace, compose)


def _from_ctx(name: str, trace: list[str], compose: _Compose) -> _Node:
    return _Chooser(name, trace, compose)


def _slots(trace: list[str]) -> list[str]:
    """What touched the bench: every recorded call except composition, which touches nothing."""
    return [entry for entry in trace if not entry.endswith(" compose")]


def _malformed(kind: str, compose: _Compose, error: type[Exception], message: str) -> ParameterSet:
    return pytest.param(compose, error, message, id=kind)


# One entry for each check composition makes. The walk raises whatever ``build_suite``
# raised, so the class is part of what each case pins: most are a ``ContractViolation``,
# and the two that the factories never wrapped arrive as they always have.
_MALFORMED = [
    _malformed(
        "arguments that do not fit the method",
        lambda node: node.test("no cpu", node.per_cpu),
        ContractViolation,
        "missing a required keyword-only argument: 'cpu'",
    ),
    _malformed(
        "a nameless composition below the root",
        lambda node: node.sequence("stage", [node.claim(), node.parallel([node.claim()])]),
        ContractViolation,
        "a nameless composition is nested under 'stage'",
    ),
    _malformed(
        "a name and no children",
        lambda node: node.sequence("stage"),  # pyright: ignore[reportCallIssue, reportArgumentType]
        ContractViolation,
        "was given a name and no children",
    ),
    _malformed(
        "two child lists and no name",
        lambda node: node.parallel([node.claim()], [node.claim()]),  # pyright: ignore[reportCallIssue, reportArgumentType]
        ContractViolation,
        "was given two child lists and no name",
    ),
    _malformed(
        "a sequence with no children",
        lambda node: node.sequence("stage", []),
        ContractViolation,
        "a sequence must contain at least one child",
    ),
    _malformed(
        "a parallel with no children",
        lambda node: node.parallel("stage", []),
        ContractViolation,
        "a parallel node must contain at least one child",
    ),
    _malformed(
        "both budgets on one leaf",
        lambda node: node.test("claim", node.passes, fail_after=1.0, abort_after=1.0),
        ContractViolation,
        "fail_after and abort_after are mutually exclusive",
    ),
    _malformed(
        "a budget that is not a duration",
        lambda node: node.sequence("stage", [node.claim()], abort_after=0),
        ContractViolation,
        "abort_after must be a positive finite number of seconds",
    ),
    _malformed(
        "a test method that is not async",
        lambda node: node.test("sync", _not_async),  # pyright: ignore[reportArgumentType]
        TypeError,
        "must be defined with async def",
    ),
    _malformed(
        "a retired factory",
        lambda node: node.case("claim", node.passes),  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownLambdaType]
        AttributeError,
        "case",
    ),
]

_ENTRIES = [pytest.param("run", id="run()"), pytest.param("main", id="main()")]


async def _start(suite: TestComponent, entry: str, root: Path) -> RunResult:
    """Start ``suite`` the way ``entry`` names, with its evidence aimed at ``root``."""
    env = {"HILT_ARTIFACT_ROOT": str(root)}
    if entry == "run":
        return await suite.run(env=env)
    return await suite.main(TestUtils(env=env))


def _assert_settled_as_a_bug(
    result: RunResult, error: type[Exception], message: str, root: Path
) -> None:
    """The refusal is a verdict: Fail, flagged a developer bug, and on the record.

    A check the factories raise by name is the failure as raised. One they never
    wrapped is bannered by the boundary, which keeps the original as its cause.
    """
    assert result.state is State.FAIL
    failure = result.failure
    assert isinstance(failure, ContractViolation)
    assert failure.is_bug
    refused = failure if isinstance(failure, error) else failure.cause
    assert isinstance(refused, error)
    assert re.search(message, str(refused))
    assert len(list(root.rglob("result.json"))) == 1


def _rack(trace: list[str], last: TestComponent) -> _Node:
    """A rack whose shelf holds a board and then ``last``, three components down."""
    shelf = _declared(
        "shelf",
        trace,
        lambda node: node.sequence([_declared("board", trace, _Node.claim), last]),
    )
    return _declared("rack", trace, lambda node: node.sequence([node.claim("powered"), shelf]))


class TestAMalformedDeclarationIsRefusedAtEntry:
    @pytest.mark.parametrize("entry", _ENTRIES)
    @pytest.mark.parametrize(("compose", "error", "message"), _MALFORMED)
    async def test_a_malformed_leaf_three_components_deep_stops_the_run_before_any_configure(
        self,
        compose: _Compose,
        error: type[Exception],
        message: str,
        entry: str,
        tmp_path: Path,
    ) -> None:
        trace: list[str] = []
        root = tmp_path / "never"
        rack = _rack(trace, _declared("faulty", trace, compose))

        with pytest.raises(error, match=message):
            await _start(rack, entry, root)

        # Before the walk, the rack and the shelf had configured, the rack's own claim
        # and the whole of the first board had run, and the faulty node had configured
        # too, all before its composition was read. Nothing was configured here, so
        # there is nothing for a cleanup to restore and none runs.
        assert _slots(trace) == []
        assert not root.exists()

    async def test_the_walk_reads_each_declaration_in_order_and_stops_at_the_fault(self) -> None:
        trace: list[str] = []
        faulty = _declared("faulty", trace, lambda node: node.sequence("stage", []))

        with pytest.raises(ContractViolation):
            await _rack(trace, faulty).run()

        assert trace == ["rack compose", "shelf compose", "board compose", "faulty compose"]


class TestAWellFormedDeclaration:
    @pytest.mark.parametrize("entry", ["run()", "main()", "run(subtree=())"])
    async def test_each_suite_composes_once_at_entry_and_once_more_in_its_own_lifecycle(
        self, entry: str, tmp_path: Path
    ) -> None:
        trace: list[str] = []
        rack = _rack(trace, _declared("last", trace, _Node.claim))
        env = {"HILT_ARTIFACT_ROOT": str(tmp_path)}

        if entry == "run()":
            result = await rack.run(env=env)
        elif entry == "main()":
            result = await rack.main(TestUtils(env=env))
        else:
            # A selected run has always walked the declaration at entry. It is not
            # walked a second time now that every run is.
            result = await rack.run(env=env, subtree=())

        assert result.state is State.PASS
        assert trace == [
            # The walk: every declaration, and nothing configured.
            "rack compose",
            "shelf compose",
            "board compose",
            "last compose",
            # The run, as it was before the walk existed: each node composes after
            # its own configure and before its own tests.
            "rack configure",
            "rack compose",
            "rack test",
            "shelf configure",
            "shelf compose",
            "board configure",
            "board compose",
            "board test",
            "board cleanup",
            "last configure",
            "last compose",
            "last test",
            "last cleanup",
            "shelf cleanup",
            "rack cleanup",
        ]

    async def test_a_node_selected_below_the_root_is_walked_once_as_well(self) -> None:
        trace: list[str] = []
        shelf = _declared("shelf", trace, _Node.claim)
        rack = _declared("rack", trace, lambda node: node.sequence([node.claim("powered"), shelf]))

        result = await rack.run(subtree=(0, 1))

        assert result.state is State.PASS
        assert trace == [
            "rack compose",
            "shelf compose",
            "rack configure",
            "rack compose",
            "shelf configure",
            "shelf compose",
            "shelf test",
            "shelf cleanup",
            "rack cleanup",
        ]


class TestASuiteThatComposesFromCtx:
    """Its children do not exist at entry, so the walk stops there and the check waits."""

    async def test_the_walk_does_not_compose_it_before_its_configure_has_returned(self) -> None:
        trace: list[str] = []
        chooser = _from_ctx("chooser", trace, _Node.claim)
        rack = _declared(
            "rack", trace, lambda node: node.sequence([node.claim("powered"), chooser])
        )

        result = await rack.run()

        assert result.state is State.PASS
        assert trace == [
            "rack compose",
            "rack configure",
            "rack compose",
            "rack test",
            "chooser configure",
            "chooser compose",
            "chooser test",
            "chooser cleanup",
            "rack cleanup",
        ]

    @pytest.mark.parametrize("entry", _ENTRIES)
    @pytest.mark.parametrize(("compose", "error", "message"), _MALFORMED)
    async def test_its_malformed_composition_settles_fail_after_its_configure_and_before_its_tests(
        self,
        compose: _Compose,
        error: type[Exception],
        message: str,
        entry: str,
        tmp_path: Path,
    ) -> None:
        trace: list[str] = []
        chooser = _from_ctx(
            "chooser",
            trace,
            lambda node: node.sequence("checks", [node.claim(), compose(node)]),
        )
        rack = _declared(
            "rack", trace, lambda node: node.sequence([node.claim("powered"), chooser])
        )

        result = await _start(rack, entry, tmp_path)

        # The bench was in use by the time the suite could compose, so the refusal is
        # a verdict and not an exception: the technician is owed a record for a unit
        # the station touched. What was configured is cleaned up, and none of the
        # chooser's own tests ran.
        _assert_settled_as_a_bug(result, error, message, tmp_path)
        assert _slots(trace) == [
            "rack configure",
            "rack test",
            "chooser configure",
            "chooser cleanup",
            "rack cleanup",
        ]

    async def test_a_malformed_declared_sibling_is_still_refused_at_entry(
        self, tmp_path: Path
    ) -> None:
        trace: list[str] = []
        root = tmp_path / "never"
        chooser = _from_ctx("chooser", trace, _Node.claim)
        faulty = _declared("faulty", trace, lambda node: node.parallel("stage", []))
        rack = _declared("rack", trace, lambda node: node.sequence([chooser, faulty]))

        with pytest.raises(ContractViolation, match="at least one child"):
            await rack.run(env={"HILT_ARTIFACT_ROOT": str(root)})

        # The chooser stands ahead of the fault. It would have configured and run.
        assert trace == ["rack compose", "faulty compose"]
        assert not root.exists()


class TestADeclaredComponentBelowASuiteThatComposesFromCtx:
    """The walk at entry cannot reach it, so it is walked when the suite above composes.

    Without that second walk the component would first compose in its own lifecycle:
    after its own configure, and after every sibling ahead of it had run.
    """

    async def test_it_composes_with_the_suite_above_it_and_once_more_in_its_own_lifecycle(
        self,
    ) -> None:
        trace: list[str] = []
        chooser = _from_ctx(
            "chooser",
            trace,
            lambda node: node.sequence([node.claim(), _declared("board", trace, _Node.claim)]),
        )

        result = await chooser.run()

        assert result.state is State.PASS
        assert trace == [
            "chooser configure",
            "chooser compose",
            # Walked as soon as it exists, before any of the chooser's tests.
            "board compose",
            "chooser test",
            "board configure",
            "board compose",
            "board test",
            "board cleanup",
            "chooser cleanup",
        ]

    @pytest.mark.parametrize("entry", _ENTRIES)
    @pytest.mark.parametrize(("compose", "error", "message"), _MALFORMED)
    async def test_its_malformed_composition_fails_the_suite_above_it_before_any_of_its_tests(
        self,
        compose: _Compose,
        error: type[Exception],
        message: str,
        entry: str,
        tmp_path: Path,
    ) -> None:
        trace: list[str] = []
        chooser = _from_ctx(
            "chooser",
            trace,
            lambda node: node.sequence(
                [
                    node.claim(),
                    _declared("board", trace, _Node.claim),
                    _declared("faulty", trace, compose),
                ]
            ),
        )

        result = await _start(chooser, entry, tmp_path)

        # The fault is found while the chooser composes, so it is the chooser that
        # settles Fail. Only the chooser was configured, so only the chooser is
        # cleaned up. Its own claim and the board ahead of the fault never ran.
        _assert_settled_as_a_bug(result, error, message, tmp_path)
        assert trace == [
            "chooser configure",
            "chooser compose",
            "board compose",
            "faulty compose",
            "chooser cleanup",
        ]

    async def test_a_node_selected_beside_it_does_not_run_first(self) -> None:
        trace: list[str] = []
        chooser = _from_ctx(
            "chooser",
            trace,
            lambda node: node.sequence(
                [node.claim(), _declared("faulty", trace, lambda node: node.sequence("stage", []))]
            ),
        )

        # The selection names the chooser's own claim. Before, that claim ran and the
        # run raised afterwards, when the sibling left pending was read for the record.
        result = await chooser.run(subtree=(0, 0))

        assert result.state is State.FAIL
        assert isinstance(result.failure, ContractViolation)
        assert "at least one child" in str(result.failure)
        assert _slots(trace) == ["chooser configure", "chooser cleanup"]
