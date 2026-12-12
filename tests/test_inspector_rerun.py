"""The Re-Run session: where the Inspector executes suite code, and what it leaves behind."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import cast

import pytest
from tests.inspector_rack import (
    LEFT,
    MIXED_ROWS,
    PARK,
    PROBE,
    Station,
    mixed_suite,
    other_suite,
    parked_suite,
    record_mixed_run,
    record_parked_run,
    saved_bytes,
)

from hilt import PASS, TestComponent, TestFailure, TestUtils, Verdict
from hilt.base import declared_tree
from hilt.inspector_rerun import (
    RerunSession,
    first_mismatch,
    picked_node_gone,
    row_positions,
    subtree_indices,
    subtree_of,
)
from hilt.inspector_run import SavedRun, SavedRunReader
from hilt.inspector_timeline import TimelineRecord
from hilt.run_data import JsonObject

POWER, CHECKS, VOLTS, SLOW, LATER = 2, 3, 4, 5, 6
"""Row indices in ``MIXED_ROWS``; the recording pins them."""

_A = 3
"""Row of claim ``a`` in ``unit/steps/s/a``, in both shapes of the same-preorder test."""

_LIFTED_REFUSALS = {
    0: "You selected unit. s has changed since this run was saved and no longer holds "
    "the same steps, so nothing was run. s now contains: a.",
    1: "You selected unit/steps. s has changed since this run was saved and no longer "
    "holds the same steps, so nothing was run. s now contains: a.",
    2: "You selected unit/steps/s. s has changed since this run was saved and no longer "
    "holds the same steps, so nothing was run. s now contains: a.",
    4: "You selected unit/steps/s/b. s has changed since this run was saved and no "
    "longer has b in the same place, so nothing was run. s now contains: a.",
}
"""Saved as ``steps[s[a, b]]``, declared now as ``steps[s[a], b]``: each row but ``a``."""

_NESTED_REFUSALS = {
    0: "You selected unit. steps has changed since this run was saved and no longer "
    "holds the same steps, so nothing was run. steps now contains: s.",
    1: "You selected unit/steps. steps has changed since this run was saved and no "
    "longer holds the same steps, so nothing was run. steps now contains: s.",
    2: "You selected unit/steps/s. s has changed since this run was saved and no longer "
    "holds the same steps, so nothing was run. s now contains: a, b.",
    4: "You selected unit/steps/b. steps has changed since this run was saved and no "
    "longer has b in the same place, so nothing was run. steps now contains: s.",
}
"""Saved as ``steps[s[a], b]``, declared now as ``steps[s[a, b]]``: each row but ``a``."""


def _state(session: RerunSession, index: int) -> str | None:
    """The re-run state of a row, or None when no re-run reached it."""
    record = session.record(index)
    return None if record is None else record.row.state


def _source(session: RerunSession, index: int) -> int | None:
    """Which pressed row produced a row's record, or None when no re-run reached it."""
    record = session.record(index)
    if record is None:
        return None
    return row_positions(session.tree.rows).index(record.source)


def _scratch(session: RerunSession, index: int) -> Path:
    """Where the bench keeps the evidence of the row at ``index``: named by its place."""
    assert session.scratch_root is not None
    place = row_positions(session.tree.rows)[index]
    return session.scratch_root / ("-".join(map(str, place)) or "root")


def _names(session: RerunSession) -> list[str]:
    """The names the Re-Run tab draws, in row order."""
    return [cast(str, row.record["name"]) for row in session.tree.rows]


def _partial(session: RerunSession, index: int) -> bool | None:
    """Whether a row's record is a rollup over part of the tree, or None with no record."""
    record = session.record(index)
    return None if record is None else record.partial


def _refusing() -> TestComponent:
    raise RuntimeError("no such module: bench")


async def _mixed_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RerunSession:
    saved = await record_mixed_run(tmp_path, monkeypatch, refuse_execution=False)
    session = RerunSession(saved, mixed_suite, scratch_parent=tmp_path)
    await session.prepare()
    return session


class TestPreparing:
    async def test_a_pending_claim_can_be_retried_after_bench_recovery(
        self, tmp_path: Path
    ) -> None:
        ready = False
        calls: list[str] = []

        class Fixture(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                if not ready:
                    raise TestFailure("fixture unavailable")
                return {}

            def build_suite(self) -> TestComponent:
                return self.sequence(
                    "ports", [self.test(port, self._read, port) for port in ("left", "right")]
                )

            async def _read(self, utils: TestUtils, port: str) -> Verdict:
                calls.append(port)
                return PASS

        def fixture() -> TestComponent:
            return Fixture(name="fixture")

        unit = fixture()
        await unit.run()
        assert calls == []
        assert unit.log_path is not None
        saved = await SavedRunReader().read(unit.log_path.parent.parent / "result.json")
        assert isinstance(saved, SavedRun)
        assert [(row.record["name"], row.state) for row in saved.tree.rows] == [
            ("fixture", "Fail"),
            ("ports", None),
            ("left", None),
            ("right", None),
        ]
        ready = True
        session = RerunSession(saved, fixture, scratch_parent=tmp_path)
        await session.prepare()
        assert session.available
        await session.run(3)
        assert session.diagnostic is None
        assert calls == ["right"]
        assert _state(session, 3) == "Pass"

    async def test_a_matching_suite_is_available_and_nothing_has_run(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        session = await _mixed_session(tmp_path, monkeypatch)

        assert session.available is True
        assert session.unavailable is None
        assert session.scratch_root is None
        assert all(session.record(index) is None for index in range(len(MIXED_ROWS)))
        assert await session.select(POWER) is None

    async def test_a_suite_of_another_shape_is_refused_at_the_first_differing_row(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        saved = await record_mixed_run(tmp_path, monkeypatch, refuse_execution=False)
        session = RerunSession(saved, other_suite, scratch_parent=tmp_path)

        await session.prepare()

        assert session.available is False
        assert session.unavailable is not None
        assert session.unavailable.startswith(
            "the supplied suite differs from the saved run at rack/steps: "
            "saved 'steps' (sequence), suite 'devices' (parallel)"
        )
        assert "--suite" in session.unavailable
        # A refused suite never runs: Enter is inert and no scratch directory appears.
        await session.run(POWER)
        assert session.scratch_root is None

    async def test_a_suite_that_cannot_load_names_the_loader_s_reason(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        saved = await record_mixed_run(tmp_path, monkeypatch)
        session = RerunSession(saved, _refusing, scratch_parent=tmp_path)

        await session.prepare()

        assert session.available is False
        assert session.unavailable == "RuntimeError: no such module: bench"

    async def test_no_suite_keeps_the_reason_the_command_line_gave(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        saved = await record_mixed_run(tmp_path, monkeypatch)
        session = RerunSession(saved, "reopen with --suite", scratch_parent=tmp_path)

        await session.prepare()

        assert session.available is False
        assert session.unavailable == "reopen with --suite"

    async def test_the_mismatch_report_counts_a_shorter_suite(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        saved = await record_mixed_run(tmp_path, monkeypatch)

        class _Shorter(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.sequence("steps", [self.test("power", self._power)])

            async def _power(self, utils: TestUtils) -> Verdict:
                return PASS

        message = first_mismatch(saved.tree.rows, declared_tree(_Shorter(name="rack")))
        assert message is not None
        assert message.startswith("the supplied suite declares 3 nodes where the saved run has 7")


class TestRunning:
    async def test_a_leaf_re_run_records_the_leaf_and_its_ancestors_only(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        session = await _mixed_session(tmp_path, monkeypatch)

        await session.run(POWER)

        assert session.running is None
        assert session.diagnostic is None
        states = {
            index: None if (record := session.record(index)) is None else record.row.state
            for index in range(len(MIXED_ROWS))
        }
        # The path to the leaf ran its lifecycle; every other leaf was left pending
        # and so has no record, exactly as the sealed run left them.
        assert states == {0: "Pass", 1: "Pass", 2: "Pass", 3: None, 4: None, 5: None, 6: None}
        # Only the pressed leaf reached a verdict on the bench. The two nodes above it
        # rolled up over that single child while their other children stayed pending,
        # so their states are marked partial and must not be read as verdicts (#141).
        partial = {index: _partial(session, index) for index in range(3)}
        assert partial == {0: True, 1: True, 2: False}
        assert session.scratch_root is not None
        assert session.scratch_root.name.startswith("hilt-rerun-")
        assert len(list(_scratch(session, POWER).rglob("result.json"))) == 1

        view = await session.select(POWER)
        assert view is not None
        assert view.status == "ready"
        assert view.owner is not None
        assert view.owner.ancestor_names == ("rack", "steps")
        assert view.timeline is not None
        assert any(
            isinstance(row, TimelineRecord)
            and "ripple above expectation" in str(row.data.get("message", ""))
            for row in view.timeline.rows
        )
        assert await session.select(VOLTS) is None

    async def test_a_composite_re_run_executes_every_claim_beneath_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        session = await _mixed_session(tmp_path, monkeypatch)

        await session.run(CHECKS)

        assert _state(session, VOLTS) == "Fail"
        assert _state(session, SLOW) == "Aborted"
        assert _state(session, POWER) is None
        assert _state(session, LATER) is None
        assert _state(session, CHECKS) == "Aborted"
        assert _source(session, CHECKS) == CHECKS
        # A composite re-run reaches every claim it owns, so its own state is a
        # verdict; only the nodes above it are partial.
        assert _partial(session, CHECKS) is False
        assert _partial(session, VOLTS) is False
        assert _partial(session, SLOW) is False
        assert (_partial(session, 0), _partial(session, 1)) == (True, True)

    async def test_re_running_the_whole_suite_leaves_no_partial_rollup(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        session = await _mixed_session(tmp_path, monkeypatch)

        await session.run(0)

        # Nothing sits above the root, so every state the bench recorded covers the
        # whole of its node: the honest picture the floor expects from a full re-run.
        assert all(_partial(session, index) in (None, False) for index in range(len(MIXED_ROWS)))
        assert _partial(session, 0) is False

    async def test_re_running_a_node_replaces_its_previous_evidence(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        session = await _mixed_session(tmp_path, monkeypatch)
        await session.run(POWER)
        assert session.scratch_root is not None
        first = next(_scratch(session, POWER).rglob("result.json"))
        first_bytes = first.read_bytes()

        await session.run(POWER)

        results = list(_scratch(session, POWER).rglob("result.json"))
        assert len(results) == 1
        assert not first.exists() or results[0].read_bytes() != first_bytes

    async def test_a_later_re_run_of_an_ancestor_supersedes_a_leaf_s_record(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        session = await _mixed_session(tmp_path, monkeypatch)
        await session.run(VOLTS)
        assert _source(session, VOLTS) == VOLTS

        await session.run(CHECKS)

        assert _source(session, VOLTS) == CHECKS
        # Re-running the leaf again drops the composite's record of it, but the
        # composite's own record of its other child stays, because that evidence is
        # still on disk under the composite's directory.
        await session.run(VOLTS)
        assert _source(session, VOLTS) == VOLTS
        assert _source(session, SLOW) == CHECKS

    async def test_close_removes_everything_the_bench_wrote(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        session = await _mixed_session(tmp_path, monkeypatch)
        await session.run(POWER)
        root = session.scratch_root
        assert root is not None
        assert root.exists()

        session.close()

        assert not root.exists()
        assert session.scratch_root is None
        assert session.record(POWER) is None
        assert session.view is None
        session.close()

    async def test_a_lifecycle_that_cannot_start_is_reported_not_raised(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        session = await _mixed_session(tmp_path, monkeypatch)

        class _Sabotage(TestComponent):
            def build_suite(self) -> TestComponent:
                raise RuntimeError("build_suite exploded")

        monkeypatch.setattr(session, "_factory", lambda: _Sabotage(name="rack"))

        await session.run(POWER)

        assert session.running is None
        assert session.diagnostic is not None
        assert session.diagnostic.startswith("re-run of rack/steps/power did not settle: ")
        assert "build_suite exploded" in session.diagnostic
        assert session.record(POWER) is None

    async def test_what_the_last_enter_came_to_is_shown_before_an_older_log(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A re-run of the whole suite leaves a log on every row. A later Enter on one
        # of those rows that does not settle must not be answered with the older log:
        # the pane would show a clean chronology and say nothing of what just happened.
        session = await _mixed_session(tmp_path, monkeypatch)
        await session.run(0)
        assert await session.select(POWER) is not None

        class _Sabotage(TestComponent):
            def build_suite(self) -> TestComponent:
                raise RuntimeError("build_suite exploded")

        monkeypatch.setattr(session, "_factory", lambda: _Sabotage(name="rack"))
        await session.run(POWER)

        assert session.diagnostic is not None
        assert _state(session, POWER) == "Pass"
        assert await session.select(POWER) is None
        assert session.view is None
        # Every other row still opens its own log, and the next Enter clears the answer.
        assert await session.select(VOLTS) is not None
        monkeypatch.setattr(session, "_factory", mixed_suite)
        await session.run(VOLTS)
        assert session.diagnostic is None
        assert await session.select(POWER) is not None


class TestInterrupting:
    async def test_interrupt_takes_the_operator_path_and_records_aborted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        saved = await record_parked_run(tmp_path)
        session = RerunSession(saved, parked_suite, scratch_parent=tmp_path)
        await session.prepare()
        started = asyncio.Event()
        monkeypatch.setitem(PARK, "event", started)

        running = asyncio.create_task(session.run(1))
        await asyncio.wait_for(started.wait(), 5)
        assert session.running == 1
        assert session.running_indices() == range(1, 2)

        session.interrupt()
        await asyncio.wait_for(running, 10)

        assert session.running is None
        record = session.record(1)
        assert record is not None
        assert record.row.state == "Aborted"
        failure = cast(JsonObject, record.row.record["failure"])
        assert failure["name"] == "OperatorInterrupt"
        # Nothing is running now, so a second interrupt is a no-op rather than a signal.
        session.interrupt()


class TestPositions:
    async def test_subtree_positions_and_descendant_ranges_follow_declaration_order(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        saved = await record_mixed_run(tmp_path, monkeypatch)
        rows = saved.tree.rows

        assert subtree_of(rows, 0) == ()
        assert subtree_of(rows, 1) == (0,)
        assert subtree_of(rows, POWER) == (0, 0)
        assert subtree_of(rows, SLOW) == (0, 1, 1)
        assert subtree_of(rows, LATER) == (0, 2)
        assert subtree_indices(rows, 0) == range(0, 7)
        assert subtree_indices(rows, CHECKS) == range(3, 6)
        assert subtree_indices(rows, LATER) == range(6, 7)


class TestTheSuiteChangedSinceTheTabOpened:
    """Ty's ruling of 2026-12-07: only the picked node is held to the saved run."""

    async def test_a_picked_claim_the_suite_no_longer_declares_is_not_run(
        self, tmp_path: Path
    ) -> None:
        # Ikora's case on !241. Both trees have four rows, so a count cannot tell them
        # apart, and the position picked for "read left" now holds "read right".
        station = Station()
        saved, session = await station.opened(tmp_path)
        archive = saved_bytes(saved.run_root)

        station.part = "B"
        await session.run(LEFT)

        assert session.diagnostic == (
            "You selected unit/ports/read left. ports has changed since this run was "
            "saved and no longer has read left in the same place, so nothing was run. "
            "ports now contains: read right, probe."
        )
        assert station.calls == []
        assert session.running is None
        assert all(session.record(index) is None for index in range(4))
        # Nothing ran, so the bench has written nothing, not even its scratch directory.
        assert session.scratch_root is None
        assert saved_bytes(saved.run_root) == archive

    async def test_a_refused_re_run_draws_what_stands_there_now_and_marks_it(
        self, tmp_path: Path
    ) -> None:
        # The sentence says what the group holds now; the tab shows it, in the change
        # colour, with the cursor on the row that stands where the picked one was.
        station = Station()
        saved, session = await station.opened(tmp_path)
        await session.select(LEFT)

        station.part = "B"
        await session.run(LEFT)

        assert _names(session) == ["unit", "ports", "read right", "probe"]
        # The whole branch under the group that changed, "probe" included: it kept its
        # name, and it is still not the list production ran.
        assert session.changed == frozenset({LEFT, PROBE})
        assert session.tree.selected.index == LEFT
        assert all(row.state is None for row in session.tree.rows[LEFT:])
        # The group itself is the same node with other contents, and keeps its state.
        assert session.tree.rows[1].state == "Pass"
        # The archive is a different tree and is not redrawn.
        assert [row.record["name"] for row in saved.tree.rows] == [
            "unit",
            "ports",
            "read left",
            "probe",
        ]

    async def test_a_picked_claim_still_declared_runs_beside_a_changed_one(
        self, tmp_path: Path
    ) -> None:
        station = Station()
        _, session = await station.opened(tmp_path)

        station.part = "B"
        await session.run(PROBE)

        assert session.diagnostic is None
        assert station.calls == ["probe"]
        assert _state(session, PROBE) == "Pass"
        assert _partial(session, PROBE) is False
        # "read right" stands where "read left" was. It did not run, and nothing of it
        # is filed under the saved claim's row.
        assert session.record(LEFT) is None
        # It is drawn, though, and marked: the technician sees that the branch beside
        # the claim they re-ran is not the one production ran.
        assert _names(session) == ["unit", "ports", "read right", "probe"]
        assert session.changed == frozenset({LEFT, PROBE})

    async def test_a_row_of_the_changed_branch_can_be_re_run(self, tmp_path: Path) -> None:
        station = Station()
        _, session = await station.opened(tmp_path)
        station.part = "B"
        await session.run(PROBE)
        station.calls.clear()

        # Row LEFT now reads "read right". It is what the suite declares, so it runs.
        await session.run(LEFT)

        assert session.diagnostic is None
        assert station.calls == ["right"]
        assert _state(session, LEFT) == "Pass"
        assert _state(session, PROBE) == "Pass"
        assert session.changed == frozenset({LEFT, PROBE})

    async def test_the_production_rows_return_when_the_suite_declares_them_again(
        self, tmp_path: Path
    ) -> None:
        station = Station()
        saved, session = await station.opened(tmp_path)
        station.part = "wide"
        await session.run(len(session.tree.rows) - 1)
        assert session.changed

        station.part = "A"
        await session.run(len(session.tree.rows) - 1)

        assert session.diagnostic is None
        assert _names(session) == ["unit", "ports", "read left", "probe"]
        assert session.changed == frozenset()
        assert [row.state for row in session.tree.rows] == [row.state for row in saved.tree.rows]
        assert _state(session, PROBE) == "Pass"
        assert session.record(LEFT) is None

    async def test_another_suite_altogether_redraws_nothing(self, tmp_path: Path) -> None:
        station = Station()
        _, session = await station.opened(tmp_path)

        session._factory = mixed_suite  # pyright: ignore[reportPrivateUsage]
        await session.run(PROBE)

        assert session.diagnostic == (
            "You selected unit/ports/probe. The suite that loads now is rack, not unit, "
            "so nothing was run."
        )
        assert _names(session) == ["unit", "ports", "read left", "probe"]
        assert session.changed == frozenset()

    async def test_a_re_run_is_filed_by_node_when_the_rows_before_it_have_moved(
        self, tmp_path: Path
    ) -> None:
        # The suite now declares a group where one claim stood, so "probe" is row 5
        # of the tree it declares where the saved run has it as row 3. The tab is
        # redrawn to that tree, and the re-run is filed on the row that is "probe".
        station = Station()
        _, session = await station.opened(tmp_path)
        await session.select(PROBE)

        station.part = "wide"
        await session.run(PROBE)

        assert session.diagnostic is None
        assert station.calls == ["probe"]
        assert _names(session) == ["unit", "ports", "sides", "read left", "read right", "probe"]
        assert session.changed == frozenset({2, 3, 4, 5})
        probe = 5
        # The cursor went with the node it was on, and nothing ran under another name.
        assert session.tree.selected.index == probe
        states = {index: _state(session, index) for index in range(6)}
        assert states == {0: "Pass", 1: "Pass", 2: None, 3: None, 4: None, probe: "Pass"}
        assert (_partial(session, 1), _partial(session, probe)) == (True, False)
        record = session.record(probe)
        assert record is not None
        assert record.row.index == probe
        assert record.row.ancestor_names == ("unit", "ports", "probe")

        view = await session.select(probe)
        assert view is not None
        assert view.status == "ready"
        assert view.selected.index == probe
        assert view.timeline is not None
        messages = [
            str(row.data.get("message", ""))
            for row in view.timeline.rows
            if isinstance(row, TimelineRecord)
        ]
        assert any("Reading probe" in message for message in messages)
        assert not any("Reading left" in message for message in messages)

    async def test_a_picked_group_that_holds_other_claims_now_is_not_run(
        self, tmp_path: Path
    ) -> None:
        station = Station()
        _, session = await station.opened(tmp_path)

        station.part = "B"
        await session.run(1)

        assert session.diagnostic == (
            "You selected unit/ports. ports has changed since this run was saved and "
            "no longer holds the same steps, so nothing was run. ports now contains: "
            "read right, probe."
        )
        assert station.calls == []

    async def test_a_refused_group_does_not_keep_the_pass_of_the_steps_it_held(
        self, tmp_path: Path
    ) -> None:
        # Ikora's fourth review of !241. The whole suite is re-run on part A, so every
        # row holds a Pass. On part B "ports" holds another step and its re-run is
        # refused. The Pass that "read left" and "probe" earned is not a verdict on
        # "read right" and "probe", for the group or for the suite above it.
        station = Station()
        saved, session = await station.opened(tmp_path)
        await session.run(0)
        assert [_state(session, index) for index in range(4)] == ["Pass"] * 4
        assert not any(_partial(session, index) for index in range(4))
        station.calls.clear()
        archive = saved_bytes(saved.run_root)

        station.part = "B"
        await session.select(1)
        await session.run(1)

        assert station.calls == []
        assert session.diagnostic == (
            "You selected unit/ports. ports has changed since this run was saved and "
            "no longer holds the same steps, so nothing was run. ports now contains: "
            "read right, probe."
        )
        assert _names(session) == ["unit", "ports", "read right", "probe"]
        assert (_partial(session, 0), _partial(session, 1)) == (True, True)
        assert session.record(LEFT) is None
        # "probe" is the same step in the same place, and it did run.
        assert (_state(session, PROBE), _partial(session, PROBE)) == ("Pass", False)
        # The picked row answers with the refusal, not with the log of the earlier
        # re-run that passed through it.
        assert await session.select(1) is None
        assert await session.select(PROBE) is not None
        assert saved_bytes(saved.run_root) == archive

    async def test_a_refusal_is_answered_where_the_cursor_rests_when_the_picked_row_is_gone(
        self, tmp_path: Path
    ) -> None:
        # Ikora's fifth review of !241. The group is re-run, so each of its rows holds
        # a log. Then the suite stops declaring the group's last step, and Enter is
        # pressed on that step. Its row is not drawn any more, so the cursor is carried
        # to the step beside it, and that row has a log of its own from the earlier
        # re-run. The refusal must be what that row answers with, or the technician
        # reads an old chronology under an Enter that ran nothing.
        station = Station()
        saved, session = await station.opened(tmp_path)
        await session.run(1)
        assert await session.select(PROBE) is not None
        station.calls.clear()
        archive = saved_bytes(saved.run_root)

        station.part = "left only"
        await session.run(PROBE)

        assert station.calls == []
        # The sentence still names the step that was picked, by the path it had.
        assert session.diagnostic == (
            "You selected unit/ports/probe. ports has changed since this run was saved "
            "and no longer has probe in the same place, so nothing was run. ports now "
            "contains: read left."
        )
        assert _names(session) == ["unit", "ports", "read left"]
        assert session.tree.selected.index == LEFT
        assert (_partial(session, 0), _partial(session, 1)) == (True, True)
        assert await session.select(LEFT) is None
        # The rows above keep their logs, and coming back finds the sentence again.
        assert await session.select(1) is not None
        assert await session.select(LEFT) is None
        assert saved_bytes(saved.run_root) == archive

        # The next Enter is a new question, and the row opens its log again.
        await session.run(LEFT)
        assert session.diagnostic is None
        assert station.calls == ["left"]
        assert await session.select(LEFT) is not None

    async def test_a_refusal_is_answered_on_the_line_a_folded_group_is_drawn_in(
        self, tmp_path: Path
    ) -> None:
        # Ikora's sixth review of !241. The unit names its group for itself, so the
        # two are drawn as one line, and a re-run of that line leaves a log on it. The
        # station file then names the group "ports" and it gets a row of its own.
        # Enter is pressed on that row after the file has named it "unit" again: the
        # row folds back into the component's line and the cursor goes with it. The
        # refusal belongs on that line. Filed under the group's own place, it sits on
        # a row the cursor cannot rest on, and the line opens the earlier log instead.
        station = Station()
        station.group = "unit"
        saved, session = await station.opened(tmp_path)
        await session.run(0)
        assert await session.select(0) is not None
        station.calls.clear()
        archive = saved_bytes(saved.run_root)

        station.group = "ports"
        await session.run(LEFT)
        assert _names(session) == ["unit", "ports", "read left", "probe"]
        assert [line.index for line in session.tree.lines] == [0, 1, LEFT, PROBE]
        station.group = "unit"
        await session.select(1)
        await session.run(1)

        assert station.calls == []
        assert session.diagnostic == (
            "You selected unit/ports. unit has changed since this run was saved and no "
            "longer has ports in the same place, so nothing was run. unit now contains: "
            "unit."
        )
        assert [line.index for line in session.tree.lines] == [0, LEFT, PROBE]
        assert session.tree.selected.index == 0
        assert await session.select(0) is None
        # The folded group's own index is the same line, for a caller that uses it.
        assert await session.select(1) is None
        # The steps keep the logs of the first re-run, and coming back finds the
        # sentence again and not that re-run's log of the whole unit.
        assert await session.select(LEFT) is not None
        assert await session.select(0) is None
        assert saved_bytes(saved.run_root) == archive

        await session.run(0)
        assert session.diagnostic is None
        assert await session.select(0) is not None

    async def test_an_enter_that_ran_nothing_keeps_the_newest_reading_of_every_row(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The whole unit is re-run and passes. The probe port then goes dead and the
        # group is re-run, so the newest reading of "probe" is a Fail. The part
        # changes and Enter on the group is refused. Had the refusal given up the
        # group's re-run, "probe" would have lost its newest reading under an Enter
        # that ran nothing. When this test was written the row then fell back to the
        # Pass of the first re-run; it would now read not re-run.
        station = Station()
        _, session = await station.opened(tmp_path)
        await session.run(0)
        station.dead = {"probe"}
        await session.run(1)
        assert (_state(session, 1), _state(session, PROBE)) == ("Fail", "Fail")
        station.calls.clear()
        assert session.scratch_root is not None
        bench = saved_bytes(session.scratch_root)

        station.part, station.dead = "B", set()
        await session.run(1)

        assert station.calls == []
        assert session.diagnostic is not None
        assert "so nothing was run" in session.diagnostic
        assert (_state(session, PROBE), _partial(session, PROBE)) == ("Fail", False)
        assert (_state(session, 1), _partial(session, 1)) == ("Fail", True)
        assert saved_bytes(session.scratch_root) == bench

        # A suite that will not load ran nothing either.
        monkeypatch.setattr(session, "_factory", _refusing)
        await session.run(1)

        assert session.diagnostic == (
            "re-run of unit/ports did not settle: RuntimeError: no such module: bench"
        )
        assert (_state(session, PROBE), _partial(session, PROBE)) == ("Fail", False)
        assert saved_bytes(session.scratch_root) == bench

    async def test_a_re_run_that_does_not_settle_restores_no_older_reading(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The whole unit passes, then the group is re-run with the probe dead, so the
        # newest reading of "probe" is a Fail. The group is pressed again and the
        # bench falls over after the scratch was emptied: the Fail is gone with its
        # evidence. The whole-unit Pass is still held, but it is older than a reading
        # that was taken, so it may not come back. Every row the group's re-run was
        # the last to settle reads not re-run.
        station = Station()
        _, session = await station.opened(tmp_path)
        await session.run(0)
        station.dead = {"probe"}
        await session.run(1)
        assert (_state(session, LEFT), _state(session, PROBE)) == ("Pass", "Fail")

        async def fell_over(*args: object, **kwargs: object) -> None:
            raise RuntimeError("bench fell over")

        monkeypatch.setattr(TestComponent, "run", fell_over)
        await session.run(1)

        assert session.diagnostic == (
            "re-run of unit/ports did not settle: RuntimeError: bench fell over"
        )
        assert [_state(session, row) for row in (0, 1, LEFT, PROBE)] == [None] * 4
        assert await session.select(PROBE) is None

    async def test_a_log_loaded_while_the_suite_loads_is_not_shown_under_another_row(
        self, tmp_path: Path
    ) -> None:
        # The cursor can move after Enter, while the suite is still loading, to a row
        # that holds a log from an earlier re-run. The suite then arrives without that
        # row and the tree is redrawn around the cursor. The pane redraws all through
        # a live re-run and reads the session each time. It must not be handed the
        # log that was loaded for the row that went: it would draw one step's log
        # under another, and look up a row the tree no longer has.
        station = Station()
        _, session = await station.opened(tmp_path)
        await session.run(0)
        station.calls.clear()
        station.part = "left only"
        station.door = threading.Event()
        station.hold = asyncio.Event()

        running = asyncio.create_task(session.run(LEFT))
        async with asyncio.timeout(30):
            await asyncio.to_thread(station.waiting.wait)
            view = await session.select(PROBE)
            assert view is not None
            assert view.selected.index == PROBE
            station.door.set()
            await station.on_bench.wait()

        # "read left" is on the bench, and the tree it runs in has no fourth row.
        assert _names(session) == ["unit", "ports", "read left"]
        assert (session.running, session.tree.selected.index) == (LEFT, LEFT)
        assert session.view is None
        station.hold.set()
        await running
        assert session.diagnostic is None
        assert await session.select(LEFT) is not None

    async def test_a_group_s_pass_is_a_verdict_again_when_its_steps_come_back(
        self, tmp_path: Path
    ) -> None:
        station = Station()
        _, session = await station.opened(tmp_path)
        await session.run(0)
        station.part = "B"
        await session.run(1)
        assert (_partial(session, 0), _partial(session, 1)) == (True, True)

        # The part file goes back. The row was showing part B's steps, so this Enter
        # is refused too, and the tree it redraws is the one the whole re-run ran.
        station.part = "A"
        await session.run(1)

        assert station.calls == ["left", "probe"]
        assert _names(session) == ["unit", "ports", "read left", "probe"]
        assert [_state(session, index) for index in range(4)] == ["Pass"] * 4
        assert not any(_partial(session, index) for index in range(4))

    async def test_a_nested_claim_replaced_during_configure_does_not_run(
        self, tmp_path: Path
    ) -> None:
        # Ikora's fourth review of !241. The picked claim sits in a component the
        # suite composes, and that component's constructor reads the part file. The
        # file says A when Enter checks the tree, and B by the time the parent's
        # configure() has waited on the fixture. The lifecycle composed the child a
        # second time there and ran "read right" where "read left" was picked.
        part_file = {"part": "A", "after_the_fixture": "A"}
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

        class Rack(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                trace.append("fixture-ready")
                part_file["part"] = part_file["after_the_fixture"]
                return {}

            def build_suite(self) -> TestComponent:
                return self.sequence("slots", [Ports(name="ports")])

        production = Rack(name="station")
        await production.run()
        assert production.log_path is not None
        saved = await SavedRunReader().read(production.log_path.parent.parent / "result.json")
        assert isinstance(saved, SavedRun)
        session = RerunSession(saved, lambda: Rack(name="station"), scratch_parent=tmp_path)
        await session.prepare()
        assert session.available
        assert _names(session) == ["station", "slots", "ports", "read left"]
        archive = saved_bytes(saved.run_root)
        trace.clear()
        read_left = 3

        part_file["after_the_fixture"] = "B"
        await session.run(read_left)

        # The claim that was checked is the claim that ran, and it is filed on its row.
        assert session.diagnostic is None
        assert trace == ["fixture-ready", "read-left"]
        assert (_state(session, read_left), _partial(session, read_left)) == ("Pass", False)
        assert saved_bytes(saved.run_root) == archive

        # The file says B from here on. The next Enter builds a suite that does not
        # hold the claim, and is refused before the bench is touched.
        trace.clear()
        await session.run(read_left)

        assert trace == []
        assert session.diagnostic == (
            "You selected station/slots/ports/read left. ports has changed since this "
            "run was saved and no longer has read left in the same place, so nothing was "
            "run. ports now contains: read right."
        )

    @pytest.mark.parametrize(
        ("saved_shape", "now_shape", "refusals"),
        [
            pytest.param("nested", "lifted", _LIFTED_REFUSALS, id="b-lifted-out-of-s"),
            pytest.param("lifted", "nested", _NESTED_REFUSALS, id="b-moved-into-s"),
        ],
    )
    async def test_a_tree_with_the_same_preorder_runs_only_the_node_still_in_place(
        self,
        tmp_path: Path,
        saved_shape: str,
        now_shape: str,
        refusals: dict[int, str],
    ) -> None:
        # Ty on #191, 2026-12-12: "I want to prevent running anything under the
        # incorrect name." steps[s[a, b]] and steps[s[a], b] list the same names and
        # kinds in the same preorder, so the check made when the tab opens cannot tell
        # them apart. Enter must, in both directions. Only "a" has the same place and
        # the same name at every level, and the same nodes beneath it. Every other row
        # is refused before the bench is touched.
        #
        # Each Enter is pressed in a tab freshly opened on the saved run. A refusal
        # redraws the tab with the tree the suite declares now, and a second Enter in
        # that tab would be checked against the new rows, not the saved ones.
        shape = {"now": saved_shape}
        calls: list[str] = []

        class Unit(TestComponent):
            def __init__(self, *, name: str) -> None:
                super().__init__(name=name)
                self._shape = shape["now"]

            def build_suite(self) -> TestComponent:
                a = self.test("a", self._step, "a")
                b = self.test("b", self._step, "b")
                if self._shape == "nested":
                    return self.sequence("steps", [self.sequence("s", [a, b])])
                return self.sequence("steps", [self.sequence("s", [a]), b])

            async def _step(self, utils: TestUtils, step: str) -> Verdict:
                del utils
                calls.append(step)
                return PASS

        production = Unit(name="unit")
        await production.run()
        assert production.log_path is not None
        saved = await SavedRunReader().read(production.log_path.parent.parent / "result.json")
        assert isinstance(saved, SavedRun)
        archive = saved_bytes(saved.run_root)

        async def enter(index: int) -> RerunSession:
            """Open the tab on the saved run, change the suite, and press Enter on a row."""
            shape["now"] = saved_shape
            scratch = tmp_path / f"enter-{index}"
            scratch.mkdir()
            session = RerunSession(saved, lambda: Unit(name="unit"), scratch_parent=scratch)
            await session.prepare()
            assert session.available
            assert _names(session) == ["unit", "steps", "s", "a", "b"]
            shape["now"] = now_shape
            calls.clear()
            await session.run(index)
            return session

        # The check made when the tab opens passes on the new tree. That is why Enter
        # checks again.
        shape["now"] = now_shape
        assert first_mismatch(saved.tree.rows, declared_tree(Unit(name="unit"))) is None

        for index, diagnostic in refusals.items():
            session = await enter(index)
            assert (calls, session.diagnostic) == ([], diagnostic)

        session = await enter(_A)
        assert session.diagnostic is None
        assert calls == ["a"]
        assert (_state(session, _A), _partial(session, _A)) == ("Pass", False)
        assert saved_bytes(saved.run_root) == archive

    async def test_another_suite_altogether_is_named(self, tmp_path: Path) -> None:
        station = Station()
        saved, _ = await station.opened(tmp_path)

        gone = picked_node_gone(
            saved.tree.rows, PROBE, declared_tree(mixed_suite()), "unit/ports/probe"
        )

        assert gone == (
            "You selected unit/ports/probe. The suite that loads now is rack, not unit, "
            "so nothing was run."
        )

    async def test_a_record_that_does_not_hold_the_picked_node_is_not_shown(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # One instance holds one composition, so the tree the bench checks is the tree
        # that runs. This holds the bench to its own check should that ever stop being
        # true: the check is handed part A's tree here while part B's suite runs. What
        # ran must not be filed under the row the technician picked.
        station = Station()
        _, session = await station.opened(tmp_path)
        checked = declared_tree(station.suite())
        station.part = "B"

        def part_a_s_tree(suite: TestComponent) -> object:
            del suite
            return checked

        monkeypatch.setattr("hilt.inspector_rerun.declared_tree", part_a_s_tree)

        await session.run(LEFT)

        assert station.calls == ["right"]
        assert session.diagnostic == (
            "re-run of unit/ports/read left recorded a different tree under it than the "
            "suite declared before it ran; nothing from this re-run is shown"
        )
        assert all(session.record(index) is None for index in range(4))
        assert await session.select(LEFT) is None
