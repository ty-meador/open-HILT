"""Where a Skipped run is read: the station's exit status and the Inspector's row (#186).

The state is only as useful as the places it reaches. A station script branches on
the exit status and must not take a run that claimed nothing for a good unit. The
Floor Technician reads the tree and must find the developer's reason beside the word.
"""

import io
import json
from pathlib import Path
from textwrap import dedent

from hilt import PASS, SKIPPED, TestComponent, TestUtils, Verdict
from hilt.cli import EXIT_ABORTED, EXIT_FAIL, EXIT_PASS, EXIT_SKIPPED, EXIT_USAGE, HiltCommand
from hilt.inspector_app import (
    _STATE_STYLES,  # pyright: ignore[reportPrivateUsage]
    InspectorApp,
    RowDisplay,
    _row_text,  # pyright: ignore[reportPrivateUsage]
)
from hilt.inspector_run import SavedRun, SavedRunReader
from hilt.inspector_tree import TreeRow
from hilt.run_data import JsonObject

_SKIPPED_ROOT = '''
from hilt import PASS, SKIPPED, Skip, TestComponent, TestUtils, Verdict


class Bridge(TestComponent):
    """A suite this unit does not need."""

    async def configure(self, utils: TestUtils) -> dict[str, object] | Skip:
        return SKIPPED("rev C has no bridge image")

    def build_suite(self) -> TestComponent:
        return self.test("erase", self._erase)

    async def _erase(self, utils: TestUtils) -> Verdict:
        if utils.env is not None:
            return PASS
        raise AssertionError("unreachable")
'''

_SKIPPED_CLAIM = '''
from hilt import PASS, SKIPPED, TestComponent, TestUtils, Verdict


class Unit(TestComponent):
    """One claim this unit does not need, and one it does."""

    def build_suite(self) -> TestComponent:
        return self.sequence(
            [self.test("flash-bridge", self._bridge), self.test("flash-target", self._target)]
        )

    async def _bridge(self, utils: TestUtils) -> Verdict:
        return SKIPPED("rev C has no bridge image")

    async def _target(self, utils: TestUtils) -> Verdict:
        if utils.env is not None:
            return PASS
        raise AssertionError("unreachable")
'''


def _run(tmp_path: Path, source: str, *flags: str) -> tuple[int, str, str]:
    suite = tmp_path / "suite.py"
    suite.write_text(dedent(source), encoding="utf-8")
    out, err = io.StringIO(), io.StringIO()
    status = HiltCommand(stdout=out, stderr=err).run(["run", *flags, str(suite)])
    return status, out.getvalue(), err.getvalue()


class TestExitStatus:
    def test_a_skipped_root_has_a_status_of_its_own(self, tmp_path: Path) -> None:
        status, _out, err = _run(tmp_path, _SKIPPED_ROOT)

        assert status == EXIT_SKIPPED == 4
        assert status not in (EXIT_PASS, EXIT_FAIL, EXIT_ABORTED, EXIT_USAGE)
        # The reason is on the verdict line: a skipped run has no failure to explain it.
        assert "hilt run: Bridge: Skipped (rev C has no bridge image)" in err.splitlines()

    def test_a_skipped_claim_under_a_passing_root_exits_zero(self, tmp_path: Path) -> None:
        status, _out, err = _run(tmp_path, _SKIPPED_CLAIM)

        assert status == EXIT_PASS
        assert "hilt run: Unit: Pass" in err.splitlines()

    def test_the_json_record_carries_the_state_and_the_reason(self, tmp_path: Path) -> None:
        status, out, _err = _run(tmp_path, _SKIPPED_ROOT, "--json")

        record = json.loads(out)
        assert status == EXIT_SKIPPED
        assert record["format_version"] == 2
        assert (record["state"], record["skip_reason"]) == ("Skipped", "rev C has no bridge image")
        tree = record["summary_tree"]
        assert (tree["state"], tree["skip_reason"]) == ("Skipped", "rev C has no bridge image")
        assert [(child["state"], child["skip_reason"]) for child in tree["children"]] == [
            (None, None)
        ]


def _row(state: str | None, skip_reason: str | None) -> TreeRow:
    record: JsonObject = {
        "name": "flash-bridge",
        "state": state,
        "skip_reason": skip_reason,
        "evidence": None,
        "evidence_declared": None,
    }
    return TreeRow(
        index=0, parent_index=None, ancestor_names=("unit",), record=record, log_owner_index=None
    )


class TestInspectorRow:
    def test_the_row_reads_the_reason_from_the_record(self) -> None:
        assert _row("Skipped", "rev C has no bridge image").skip_reason == (
            "rev C has no bridge image"
        )
        assert _row("Pass", None).skip_reason is None

    def test_a_skipped_claim_is_not_marked_for_readings_it_never_owed(self) -> None:
        # "not taken" sends the technician after a missing reading. A skipped claim
        # owes none, so its declaration must not raise that flag on the row.
        skipped = _row("Skipped", "rev C has no bridge image")
        skipped.record["evidence_declared"] = ["bridge_version"]
        passed = _row("Pass", None)
        passed.record["evidence_declared"] = ["bridge_version"]

        assert skipped.not_taken == ()
        assert passed.not_taken == ("bridge_version",)

    def test_a_skip_is_not_drawn_as_a_pass_or_as_pending_and_asks_for_no_attention(self) -> None:
        label, style = _STATE_STYLES["Skipped"]

        assert label == "Skipped"
        assert style not in (_STATE_STYLES["Pass"][1], _STATE_STYLES[None][1])
        assert not _row("Skipped", "rev C has no bridge image").needs_attention

    def test_the_reason_is_drawn_beside_the_word(self) -> None:
        label, style = _STATE_STYLES["Skipped"]
        display = RowDisplay(
            name="flash-bridge",
            prefix="",
            label=label,
            style=style,
            not_taken=(),
            selected=False,
            owner=False,
            skip_reason="rev C has no bridge image",
        )

        assert _row_text(display).plain == "  flash-bridge  Skipped: rev C has no bridge image"

    def test_a_row_in_any_other_state_draws_no_reason(self) -> None:
        label, style = _STATE_STYLES["Pass"]
        display = RowDisplay(
            name="flash-target",
            prefix="",
            label=label,
            style=style,
            not_taken=(),
            selected=False,
            owner=False,
        )

        assert _row_text(display).plain == "  flash-target  Pass"


class _Unit(TestComponent):
    def build_suite(self) -> TestComponent:
        return self.sequence(
            "flash",
            [self.test("bridge", self._bridge), self.test("target", self._target)],
        )

    async def _bridge(self, _utils: TestUtils) -> Verdict:
        return SKIPPED("rev C has no bridge image")

    async def _target(self, _utils: TestUtils) -> Verdict:
        return PASS


class TestInspectorOnASavedRun:
    async def test_hiding_passes_keeps_the_skipped_row_and_its_reason(self) -> None:
        # A technician who hides passes is looking for what was not claimed. A skipped
        # step is exactly that, so the filter must not fold it away with the passes.
        unit = _Unit(name="unit")
        await unit.run()
        assert unit.log_path is not None
        saved = await SavedRunReader().read(unit.log_path.parent.parent / "result.json")
        assert isinstance(saved, SavedRun), saved
        app = InspectorApp(saved)

        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            assert app.tree_lines == (
                "> unit  Pass",
                "  └─ flash  Pass",
                "     ├─ bridge  Skipped: rev C has no bridge image",
                "     └─ target  Pass",
            )

            await pilot.press("h")
            await pilot.pause()
            assert [line.strip(" >│├└─") for line in app.tree_lines] == [
                "bridge  Skipped: rev C has no bridge image"
            ]
