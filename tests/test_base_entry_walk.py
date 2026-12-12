"""The declared tree is composed at run entry, before any configure (issue #190).

``docs/idioms.md`` promises that a malformed composition is refused before any hardware
is touched. Left to the lifecycle, a node first composed after its own ``configure`` and
after every ``configure`` above it, so the refusal arrived with the bench already in
use. These tests hold each way of starting a run to the promise. They were written for
!238 on ``build_suite_with_context`` and brought over without the ctx form, which this
line withdrew (#186).
"""

from __future__ import annotations

from collections.abc import Callable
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

    async def passes(self, utils: TestUtils) -> Verdict:
        self.trace.append(f"{self.name} test")
        return PASS

    async def per_cpu(self, utils: TestUtils, *, cpu: int) -> Verdict:
        del cpu
        return PASS

    async def cleanup(self, utils: TestUtils) -> None:
        self.trace.append(f"{self.name} cleanup")


def _not_async(utils: TestUtils) -> Verdict:
    """A claim written with ``def``. As a method it would be refused at class definition."""
    return PASS


# The constructor goes through this function because the metaclass that freezes an
# instance types construction as ``Any``, and a lambda handed straight to the class
# would lose the type of its parameter.
def _declared(name: str, trace: list[str], compose: _Compose) -> _Node:
    return _Node(name, trace, compose)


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

    async def test_a_selected_run_is_refused_for_a_fault_outside_its_selection(
        self, tmp_path: Path
    ) -> None:
        trace: list[str] = []
        root = tmp_path / "never"
        faulty = _declared("faulty", trace, lambda node: node.parallel("stage", []))
        rack = _rack(trace, faulty)

        # The selection names the rack's own claim, far from the fault. The run is
        # refused all the same: the suite on the bench is not the suite it declares.
        with pytest.raises(ContractViolation, match="at least one child"):
            await rack.run(env={"HILT_ARTIFACT_ROOT": str(root)}, subtree=(0, 0))

        assert _slots(trace) == []
        assert not root.exists()


class TestAWellFormedDeclaration:
    @pytest.mark.parametrize("entry", ["run()", "main()", "run(subtree=())"])
    async def test_each_suite_composes_once_at_entry_and_the_lifecycle_runs_that_tree(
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
            # The run. Each node keeps what it composed at entry, so no
            # ``build_suite`` is called again and the tree that runs is the one that
            # was checked.
            "rack configure",
            "rack test",
            "shelf configure",
            "board configure",
            "board test",
            "board cleanup",
            "last configure",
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
            "shelf configure",
            "shelf test",
            "shelf cleanup",
            "rack cleanup",
        ]
