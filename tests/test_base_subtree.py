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


class _Drifts(TestComponent):
    """A suite whose ``build_suite`` answers differently once ``configure()`` has run.

    ``run_data`` is rooted at ``self`` and is not what ``__init__`` stored: the run
    fills it in. ``same_name`` makes the two answers indistinguishable by name, which
    is the case a comparison of trees cannot see.
    """

    def __init__(self, name: str, ran: list[str], *, same_name: bool = False) -> None:
        super().__init__(name=name)
        self.ran = ran
        self._same_name = same_name

    async def configure(self, utils: TestUtils) -> dict[str, object]:
        return {"board": "X"}

    def build_suite(self) -> TestComponent:
        if "board" in self.run_data:
            if self._same_name:
                return self.test("flash", self._configured)
            return self.test("configured", self._configured)
        if self._same_name:
            return self.test("flash", self._previewed)
        return self.test("previewed", self._previewed)

    async def _previewed(self, utils: TestUtils) -> Verdict:
        self.ran.append("previewed")
        return PASS

    async def _configured(self, utils: TestUtils) -> Verdict:
        self.ran.append("configured")
        return PASS

    async def cleanup(self, utils: TestUtils) -> None:
        self.ran.append("cleanup")


class _DriftsBeneath(TestComponent):
    """The same root composition after ``configure()``, with a different tree under it."""

    def __init__(self, name: str, ran: list[str], *, change: str) -> None:
        super().__init__(name=name)
        self.ran = ran
        self._change = change

    async def configure(self, utils: TestUtils) -> dict[str, object]:
        return {"board": "X"}

    def build_suite(self) -> TestComponent:
        first = self.test("erase", self._claim, "erase")
        if "board" not in self.run_data:
            return self.sequence("steps", [first])
        if self._change == "a step is added":
            return self.sequence("steps", [first, self.test("write", self._claim, "write")])
        return self.sequence("steps", [self.test("write", self._claim, "write")])

    async def _claim(self, utils: TestUtils, name: str) -> Verdict:
        self.ran.append(name)
        return PASS


class _Rack(TestComponent):
    """Holds a drifting suite one level down, where its own ``configure()`` runs."""

    def __init__(self, name: str, ran: list[str]) -> None:
        super().__init__(name=name)
        self.ran = ran

    def build_suite(self) -> TestComponent:
        return self.sequence("slots", [_Drifts("slot", self.ran), self.test("power", self._power)])

    async def _power(self, utils: TestUtils) -> Verdict:
        self.ran.append("power")
        return PASS


class TestASelectionRunsWhatWasChecked:
    """Ikora's review of !241: a selection is positions, and positions were all it held.

    Her suite declared ``previewed`` at ``(0,)``. After ``configure()`` the same
    position held ``configured``, which ran and was reported Pass under a selection
    nobody had checked it against. Each test records the method that actually ran.
    """

    async def test_a_tree_that_changed_after_configure_is_refused_before_any_claim_runs(
        self,
    ) -> None:
        ran: list[str] = []

        with pytest.raises(ContractViolation) as refused:
            await _Drifts("bench", ran).run(subtree=(0,))

        assert refused.value.detail == (
            "build_suite() declared test 'previewed' before configure() and test "
            "'configured' after it, so the node this run selected is not the node that was "
            "checked; build_suite must return the same composition every time it is "
            "called: branch only on what __init__ stored, and let a claim the unit "
            'decides return SKIPPED("why")'
        )
        # Neither claim was called, and the bench configure() touched was put back.
        assert ran == ["cleanup"]

    @pytest.mark.parametrize(
        ("change", "named"),
        [
            ("a step is added", "'steps' with 1 child before configure() and with 2 children"),
            ("a step is replaced", "test 'erase' before configure() and test 'write' after it"),
        ],
    )
    async def test_a_change_beneath_an_unchanged_root_is_refused_where_it_first_differs(
        self, change: str, named: str
    ) -> None:
        # The selected position still exists in both trees, so only the comparison of
        # what stands there can tell that the run would execute something unchecked.
        ran: list[str] = []

        with pytest.raises(ContractViolation) as refused:
            await _DriftsBeneath("bench", ran, change=change).run(subtree=(0, 0))

        assert f"build_suite() declared {named}" in refused.value.detail
        assert ran == []

    async def test_the_claim_that_was_checked_runs_where_two_answers_share_a_name(self) -> None:
        ran: list[str] = []
        result = await _Drifts("bench", ran, same_name=True).run(subtree=(0,))

        # The trees read the same, so there is nothing to refuse by name. The method
        # bound when the selection was checked is the one that executes.
        assert ran == ["previewed", "cleanup"]
        assert result.state is State.PASS

    async def test_a_suite_inside_the_selection_is_held_to_it_too(self) -> None:
        ran: list[str] = []

        with pytest.raises(ContractViolation, match=r"IN slot: build_suite\(\) declared test"):
            await _Rack("rack", ran).run(subtree=(0, 0))

        assert ran == ["cleanup"]

    async def test_the_whole_run_selected_by_the_root_position_is_held_as_well(self) -> None:
        ran: list[str] = []

        with pytest.raises(ContractViolation, match=r"IN slot: build_suite\(\) declared test"):
            await _Rack("rack", ran).run(subtree=())

        assert "configured" not in ran
        assert "previewed" not in ran

    async def test_a_run_that_selects_nothing_is_checked_against_nothing(self) -> None:
        # No selection, so no declaration was checked and none is held: the run
        # executes what build_suite returns after configure(), as it always has.
        # hilt/pure-build-suite is what tells the author about the read of run_data.
        ran: list[str] = []
        result = await _Drifts("bench", ran).run()

        assert ran == ["configured", "cleanup"]
        assert result.state is State.PASS

    async def test_a_declaration_that_is_not_a_composition_is_refused_by_name(
        self, tmp_path: Path
    ) -> None:
        class Empty(TestComponent):
            def build_suite(self) -> TestComponent:
                return None  # type: ignore[return-value]

        root = tmp_path / "never"
        with pytest.raises(ContractViolation) as refused:
            await Empty(name="bench").run(env={"HILT_ARTIFACT_ROOT": str(root)}, subtree=())

        assert refused.value.detail == (
            "build_suite() returned None, not a composition; return self.test(...), "
            "self.sequence(...), or self.parallel(...) on every path through it"
        )
        assert not root.exists()


class TestSuiteTarget:
    async def test_the_target_is_recorded_when_given_and_null_otherwise(self) -> None:
        recorded = await _Bench("bench", []).run(suite_target="/bench.py::Bench")
        unrecorded = await _Bench("bench", []).run()

        assert recorded.suite_target == "/bench.py::Bench"
        assert recorded.to_json()["suite_target"] == "/bench.py::Bench"
        assert unrecorded.to_json()["suite_target"] is None
