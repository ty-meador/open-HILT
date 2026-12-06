"""``TestComponent.run(subtree=...)``: one declared node through the sealed lifecycle.

Ty's ruling of 2026-09-10 (issue #89): the Inspector's Re-Run tab executes a node with
the code that ran in production. The framework keeps ownership of configure and cleanup
on the path to that node, and leaves every other leaf pending. These tests hold the
lifecycle to that shape independently of any screen.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from hilt import PASS, ContractViolation, TestComponent, TestFailure, TestUtils, Verdict
from hilt.base import SubtreePath
from hilt.lifecycle import State
from hilt.results import NodeType, RunResult, SummaryTreeNode


def _states(result: RunResult) -> dict[str, State | None]:
    """Every node's state by name; the bench suite's names are unique."""
    states: dict[str, State | None] = {}

    def walk(node: SummaryTreeNode) -> None:
        states[node.name] = node.state
        for child in node.children:
            walk(child)

    walk(result.summary_tree)
    return states


class _Bench(TestComponent):
    """Records which slots ran, so a pruned run proves who executed and who did not."""

    def __init__(self, name: str, trace: list[str]) -> None:
        super().__init__(name=name)
        self.trace = trace

    async def configure(self, utils: TestUtils) -> dict[str, object]:
        self.trace.append("configure")
        return {}

    def build_suite(self) -> TestComponent:
        return self.sequence(
            "steps",
            [
                self.test("a", self._claim, "a"),
                self.parallel(
                    "pair", [self.test("b", self._claim, "b"), self.test("c", self._claim, "c")]
                ),
                self.test("d", self._claim, "d"),
            ],
        )

    async def _claim(self, ctx: Mapping[str, object], utils: TestUtils, name: str) -> Verdict:
        self.trace.append(name)
        return PASS

    async def cleanup(self, ctx: Mapping[str, object], utils: TestUtils) -> None:
        self.trace.append("cleanup")


class _FailsFirst(TestComponent):
    def build_suite(self) -> TestComponent:
        return self.sequence(
            "steps", [self.test("broken", self._broken), self.test("fine", self._fine)]
        )

    async def _broken(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
        raise TestFailure("always")

    async def _fine(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
        return PASS


class TestSubtreeSelection:
    async def test_a_leaf_runs_with_its_ancestors_lifecycle_and_siblings_pending(self) -> None:
        trace: list[str] = []
        result = await _Bench("bench", trace).run(subtree=(0, 1, 1))

        # The root configured and cleaned up because those are its own slots; the
        # selected leaf ran; no other leaf was touched.
        assert trace == ["configure", "c", "cleanup"]
        assert result.state is State.PASS
        assert _states(result) == {
            "bench": State.PASS,
            "steps": State.PASS,
            "a": None,
            "pair": State.PASS,
            "b": None,
            "c": State.PASS,
            "d": None,
        }

    async def test_a_composite_runs_everything_beneath_it(self) -> None:
        trace: list[str] = []
        result = await _Bench("bench", trace).run(subtree=(0, 1))

        assert trace[0] == "configure"
        assert trace[-1] == "cleanup"
        assert set(trace[1:-1]) == {"b", "c"}
        states = _states(result)
        assert (states["a"], states["d"]) == (None, None)
        assert (states["b"], states["c"], states["pair"]) == (State.PASS,) * 3

    async def test_the_root_position_is_the_whole_run(self) -> None:
        trace: list[str] = []
        result = await _Bench("bench", trace).run(subtree=())

        assert trace == ["configure", "a", "b", "c", "d", "cleanup"] or set(trace) == {
            "configure",
            "a",
            "b",
            "c",
            "d",
            "cleanup",
        }
        assert all(state is State.PASS for state in _states(result).values())

    async def test_a_skipped_failing_sibling_does_not_stop_the_sequence(self) -> None:
        result = await _FailsFirst(name="bench").run(subtree=(0, 1))

        assert result.state is State.PASS
        assert _states(result) == {
            "bench": State.PASS,
            "steps": State.PASS,
            "broken": None,
            "fine": State.PASS,
        }

    async def test_a_position_outside_the_declared_tree_is_refused_before_anything_runs(
        self, tmp_path: Path
    ) -> None:
        trace: list[str] = []
        root = tmp_path / "never"

        with pytest.raises(ContractViolation, match=r"names child 7 of 'steps'.*3 children"):
            await _Bench("bench", trace).run(env={"HILT_ARTIFACT_ROOT": str(root)}, subtree=(0, 7))

        assert trace == []
        assert not root.exists()

    async def test_a_leaf_has_no_children_to_select(self) -> None:
        with pytest.raises(ContractViolation, match=r"names child 0 of 'a'.*0 children"):
            await _Bench("bench", []).run(subtree=(0, 0, 0))


class TestSuiteTarget:
    async def test_the_target_is_recorded_when_given_and_null_otherwise(self) -> None:
        recorded = await _Bench("bench", []).run(suite_target="/bench.py::Bench")
        unrecorded = await _Bench("bench", []).run()

        assert recorded.suite_target == "/bench.py::Bench"
        assert recorded.to_json()["suite_target"] == "/bench.py::Bench"
        assert unrecorded.to_json()["suite_target"] is None


class _Station(TestComponent):
    """A suite whose one test exists only once setup has run."""

    def __init__(self, trace: list[str]) -> None:
        super().__init__(name="station")
        self._trace = trace

    def build_suite(self, ctx: Mapping[str, object]) -> TestComponent:
        self._trace.append("compose")
        return self.parallel([self.test("write", self._write)])

    async def _write(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
        self._trace.append("write")
        return PASS


def _warnings(suite: TestComponent) -> list[str]:
    assert suite.log_path is not None
    entries = [json.loads(line) for line in suite.log_path.read_text().splitlines()]
    assert all(entry["level"].lower() != "error" for entry in entries)
    return [entry["message"] for entry in entries if entry["level"].lower() == "warning"]


class TestBelowRuntimeComposition:
    """Positions under a suite that composes from ctx are answered after it composes (#177)."""

    @pytest.mark.parametrize(
        "subtree",
        [
            pytest.param((0, 0), id="positions alone"),
            pytest.param(SubtreePath((0, 0), ("write", NodeType.TEST)), id="named"),
        ],
    )
    async def test_a_node_the_suite_composes_runs(
        self, subtree: tuple[int, ...] | SubtreePath
    ) -> None:
        trace: list[str] = []
        station = _Station(trace)

        result = await station.run(subtree=subtree)

        assert result.state is State.PASS
        assert trace == ["compose", "write"]
        assert _warnings(station) == []

    @pytest.mark.parametrize(
        ("subtree", "sentence"),
        [
            pytest.param(
                (0, 1),
                "You selected entry 2 of station. On this unit, station has no entry 2, "
                "so nothing was run. station now contains: write.",
                id="no such position",
            ),
            pytest.param(
                SubtreePath((0, 0), ("erase", NodeType.TEST)),
                "You selected erase. On this unit, station has changed and no longer has "
                "erase in the same place, so nothing was run. station now contains: write.",
                id="another name in its place",
            ),
            pytest.param(
                SubtreePath((0, 0), ("write", NodeType.SEQUENCE)),
                "You selected write. On this unit, station has changed and no longer has "
                "write in the same place, so nothing was run. station now contains: write.",
                id="another kind under its name",
            ),
        ],
    )
    async def test_a_node_the_suite_does_not_compose_runs_nothing_and_is_not_a_failure(
        self, subtree: tuple[int, ...] | SubtreePath, sentence: str
    ) -> None:
        trace: list[str] = []
        station = _Station(trace)

        result = await station.run(subtree=subtree)

        assert trace == ["compose"]
        # Not a Pass, because nothing was judged; no failure, because nothing failed.
        assert result.state is State.ABORTED
        assert result.failure is None
        assert result.timeout is None
        assert result.is_bug is False
        assert _warnings(station) == [sentence]
        # The composed tree is on the record, pending, for whoever chooses next.
        (composed,) = result.summary_tree.children
        assert [(child.name, child.state) for child in composed.children] == [("write", None)]

    async def test_a_selection_at_the_suite_itself_runs_whatever_it_composes(self) -> None:
        trace: list[str] = []
        # The name belongs to some other run's node. At or above the composing suite
        # nothing is held to it: what runs is the unit's to decide.
        selected = SubtreePath((), ("some other bench", NodeType.SUITE))

        result = await _Station(trace).run(subtree=selected)

        assert result.state is State.PASS
        assert trace == ["compose", "write"]
