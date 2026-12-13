"""``TestComponent.run(subtree=...)``: one declared node through the sealed lifecycle.

Ty's ruling of 2026-09-10 (issue #89): the Inspector's Re-Run tab executes a node with
the code that ran in production. The framework keeps ownership of configure and cleanup
on the path to that node, and leaves every other leaf pending. These tests hold the
lifecycle to that shape independently of any screen.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hilt import PASS, ContractViolation, TestComponent, TestFailure, TestUtils, Verdict
from hilt.base import declared_tree
from hilt.lifecycle import State
from hilt.results import RunResult, SummaryTreeNode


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

    async def _claim(self, utils: TestUtils, name: str) -> Verdict:
        self.trace.append(name)
        return PASS

    async def cleanup(self, utils: TestUtils) -> None:
        self.trace.append("cleanup")


class _FailsFirst(TestComponent):
    def build_suite(self) -> TestComponent:
        return self.sequence(
            "steps", [self.test("broken", self._broken), self.test("fine", self._fine)]
        )

    async def _broken(self, utils: TestUtils) -> Verdict:
        raise TestFailure("always")

    async def _fine(self, utils: TestUtils) -> Verdict:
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


class TestTheDeclarationIsAComposition:
    async def test_a_declaration_that_is_not_a_composition_is_refused_by_name(
        self, tmp_path: Path
    ) -> None:
        class Empty(TestComponent):
            def build_suite(self) -> TestComponent:
                return None  # type: ignore[return-value]

        root = tmp_path / "never"
        with pytest.raises(ContractViolation) as refused:
            await Empty(name="bench").run(env={"HILT_ARTIFACT_ROOT": str(root)}, subtree=())

        code = Empty.build_suite.__code__
        assert refused.value.detail == (
            "build_suite() returned None, not a composition; return self.test(...), "
            "self.sequence(...), or self.parallel(...) on every path through it "
            f"(build_suite is defined at {code.co_filename}:{code.co_firstlineno})"
        )
        assert not root.exists()


class TestOneInstanceOneComposition:
    """Ty's ruling of 2026-12-08 (!241): ``build_suite`` is asked once and its answer kept."""

    async def test_the_claim_that_was_checked_is_the_claim_that_runs(self) -> None:
        # Ikora's fourth review of !241. The suite composes a component whose
        # constructor reads the part file, the idiom of #185. run() checks the
        # selection against the tree before configure(), and the file changes while
        # configure() waits on the fixture. Composed a second time there, the child
        # declared another claim in the selected place, and that claim ran.
        part_file = {"part": "A"}
        trace: list[str] = []

        class Ports(TestComponent):
            def __init__(self, *, name: str) -> None:
                super().__init__(name=name)
                self._part = part_file["part"]

            def build_suite(self) -> TestComponent:
                if self._part == "A":
                    return self.test("read left", self._read, "left")
                return self.test("read right", self._read, "right")

            async def _read(self, utils: TestUtils, port: str) -> Verdict:
                trace.append(f"read-{port}")
                return PASS

        class Station(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                trace.append("fixture-ready")
                part_file["part"] = "B"
                return {}

            def build_suite(self) -> TestComponent:
                return self.sequence("slots", [Ports(name="ports")])

        result = await Station(name="station").run(subtree=(0, 0, 0))

        assert trace == ["fixture-ready", "read-left"]
        assert _states(result) == {
            "station": State.PASS,
            "slots": State.PASS,
            "ports": State.PASS,
            "read left": State.PASS,
        }

    async def test_build_suite_is_asked_once_however_often_the_tree_is_read(self) -> None:
        asked: list[str] = []

        class Counted(TestComponent):
            def build_suite(self) -> TestComponent:
                asked.append("build_suite")
                return self.test("claim", self._claim)

            async def _claim(self, utils: TestUtils) -> Verdict:
                return PASS

        suite = Counted(name="bench")
        previews = [declared_tree(suite).to_json(), declared_tree(suite).to_json()]
        result = await suite.run(subtree=(0,))

        assert asked == ["build_suite"]
        assert previews[0] == previews[1]
        assert result.state is State.PASS

    def test_a_build_suite_that_raised_has_given_no_answer_and_is_asked_again(self) -> None:
        asked: list[str] = []

        class NotYet(TestComponent):
            def build_suite(self) -> TestComponent:
                asked.append("build_suite")
                if len(asked) == 1:
                    raise RuntimeError("the table is not loaded")
                return self.test("claim", self._claim)

            async def _claim(self, utils: TestUtils) -> Verdict:
                return PASS

        suite = NotYet(name="bench")
        with pytest.raises(RuntimeError, match="the table is not loaded"):
            declared_tree(suite)

        assert [child.name for child in declared_tree(suite).children] == ["claim"]
        assert asked == ["build_suite", "build_suite"]


class TestSuiteTarget:
    async def test_the_target_is_recorded_when_given_and_null_otherwise(self) -> None:
        recorded = await _Bench("bench", []).run(suite_target="/bench.py::Bench")
        unrecorded = await _Bench("bench", []).run()

        assert recorded.suite_target == "/bench.py::Bench"
        assert recorded.to_json()["suite_target"] == "/bench.py::Bench"
        assert unrecorded.to_json()["suite_target"] is None
