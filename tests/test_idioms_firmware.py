"""The firmware idiom in ``docs/idioms.md`` is run exactly as the page prints it.

The page is what a developer copies onto a bench. As first written it took a failed
version query for "does not need the bridge", skipped the bridge firmware, and flashed
the latest (Ikora's review of !241). The code is lifted out of the page and run
against scripted command results, so the reference cannot go back to authorizing a
flash on a unit nobody identified without this file going red.

The shape is Ty's (!241, 2026-12-07): ``configure()`` collects the version and judges
nothing, and the suite is one sequence, ``fw_version_check`` then ``flash_bridge_fw``
then ``flash_latest_fw``. The check is a row of its own and fails when the context
does not hold a version the flash steps can act on.

The same text is handed to ``hilt-check``. The page once returned its pass at the
bottom of the method, after the guards, which is the shape ``hilt/gated-pass``
exists to refuse (Ikora's second review of !241). A reference that breaks the rules
the project teaches sends its reader to the linter's first complaint.
"""

import io
import re
from pathlib import Path
from typing import Any, cast

import pytest

from hilt import (
    ContractViolation,
    RunResult,
    State,
    SummaryTreeNode,
    TestComponent,
    TestFailure,
)
from hilt.executor import ExecResult, LocalExec
from hilt_check.cli import EXIT_CLEAN, HiltCheckCommand

_IDIOMS = Path(__file__).resolve().parents[1] / "docs" / "idioms.md"
_SECTION = re.compile(
    r"^## A Step Some Units Need: `SKIPPED`$(.*?)^### Identity or the Unit\?$",
    re.MULTILINE | re.DOTALL,
)
_PYTHON_BLOCK = re.compile(r"^```python\n(.*?)^```$", re.MULTILINE | re.DOTALL)

_VERSION = "fwtool version"
_FLASH_BRIDGE = "fwtool flash bridge.bin"
_FLASH_LATEST = "fwtool flash latest.bin"

_CHECK = "fw_version_check"
_BRIDGE = "flash_bridge_fw"
_LATEST = "flash_latest_fw"


def _ok(stdout: str = "") -> ExecResult:
    return ExecResult(stdout=stdout, stderr="", exit_code=0)


def _failed(stdout: str = "") -> ExecResult:
    return ExecResult(stdout=stdout, stderr="no such command", exit_code=1)


def _printed() -> str:
    """The page's example as source: the suite whose bridge claim skips itself.

    It is the only code the section prints. A suite is not skipped from
    ``configure()``, so there is no second form for a developer to copy.
    """
    section = _SECTION.search(_IDIOMS.read_text(encoding="utf-8"))
    assert section is not None, "the SKIPPED section of docs/idioms.md moved"
    blocks = _PYTHON_BLOCK.findall(section.group(1))
    assert len(blocks) == 1, "the SKIPPED section no longer holds its one example"
    return cast(str, blocks[0])


def _documented() -> dict[str, Any]:
    """The page's example, executed."""
    documented: dict[str, Any] = {}
    exec(compile(_printed(), "idioms.md: a step some units need", "exec"), documented)
    return documented


class _Bench:
    """Scripted command results, and the commands the suite actually issued.

    The version is asked for twice on a unit that takes the bridge: once by
    ``configure()`` and once to read the bridge back. A command scripted with a list
    answers in that order; one scripted with a single result gives it every time.
    """

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        script: dict[str, ExecResult | list[ExecResult]],
    ) -> None:
        self.issued: list[str] = []
        issued = self.issued
        pending = {
            command: list(answer) for command, answer in script.items() if isinstance(answer, list)
        }

        async def run(executor: LocalExec, command: str) -> ExecResult:
            del executor
            issued.append(command)
            if command in pending:
                return pending[command].pop(0)
            answer = script.get(command, _ok())
            assert isinstance(answer, ExecResult)
            return answer

        monkeypatch.setattr(LocalExec, "run", run)


def _states(result: RunResult) -> dict[str, State | None]:
    """The state of each row under the suite's sequence, by name."""
    return {name: leaf.state for name, leaf in _leaves(result).items()}


def _leaves(result: RunResult) -> dict[str, SummaryTreeNode]:
    """The rows under the suite's sequence, by name."""
    sequence = result.summary_tree.children[0]
    return {child.name: child for child in sequence.children}


_NO_ANSWER = [
    pytest.param(_failed(), "no version was read", id="the-read-failed"),
    pytest.param(
        _failed("1.4\n"), "no version was read", id="the-read-failed-with-plausible-output"
    ),
    pytest.param(_ok(), "", id="the-read-said-nothing"),
    pytest.param(_ok("7.0\n"), "7.0", id="a-firmware-line-nobody-wrote-this-for"),
    pytest.param(
        ExecResult(stdout="2.1", stderr="", exit_code=0, truncated=True),
        "no version was read",
        id="the-read-was-cut-short",
    ),
]


class TestTheClaimThatSkips:
    async def _run(self, tmp_path: Path) -> RunResult:
        suite = cast(TestComponent, _documented()["FirmwareLoad"](name="firmware"))
        return await suite.run(env={"HILT_ARTIFACT_ROOT": str(tmp_path)})

    async def test_the_tree_is_the_three_steps_in_order(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _Bench(monkeypatch, {_VERSION: _ok("2.1\n")})
        result = await self._run(tmp_path)

        assert list(_leaves(result)) == [_CHECK, _BRIDGE, _LATEST]

    async def test_a_1x_unit_takes_the_bridge_then_the_latest(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bench = _Bench(monkeypatch, {_VERSION: [_ok("1.4\n"), _ok("bridge-3.2\n")]})
        result = await self._run(tmp_path)

        assert result.state is State.PASS
        assert bench.issued == [_VERSION, _FLASH_BRIDGE, _VERSION, _FLASH_LATEST]
        assert _states(result) == {_CHECK: State.PASS, _BRIDGE: State.PASS, _LATEST: State.PASS}
        assert _leaves(result)[_BRIDGE].evidence == {"bridge_version": "bridge-3.2"}

    async def test_a_2x_unit_skips_the_bridge_on_a_version_that_was_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bench = _Bench(monkeypatch, {_VERSION: _ok("2.1\n")})
        result = await self._run(tmp_path)

        leaves = _leaves(result)
        assert result.state is State.PASS
        assert _states(result) == {
            _CHECK: State.PASS,
            _BRIDGE: State.SKIPPED,
            _LATEST: State.PASS,
        }
        assert leaves[_BRIDGE].skip_reason == "firmware 2.1 takes the latest firmware directly"
        assert bench.issued == [_VERSION, _FLASH_LATEST]

    @pytest.mark.parametrize(("read", "received"), _NO_ANSWER)
    async def test_no_usable_version_fails_the_check_and_flashes_nothing(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        read: ExecResult,
        received: str,
    ) -> None:
        bench = _Bench(monkeypatch, {_VERSION: read})
        result = await self._run(tmp_path)

        # The unit's verdict, on the check's own row, and not a bug in the suite.
        # configure() collected and judged nothing, so the suite did start.
        check = _leaves(result)[_CHECK]
        assert result.state is State.FAIL
        assert isinstance(check.failure, TestFailure)
        assert not isinstance(check.failure, ContractViolation)
        assert check.failure.to_json()["received"] == received
        assert bench.issued == [_VERSION]
        assert _states(result) == {_CHECK: State.FAIL, _BRIDGE: None, _LATEST: None}

    async def test_a_read_that_failed_leaves_the_version_out_of_the_context(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Nothing stands in for a reading that was not taken: no empty string and no
        # default that a later step could take for an answer.
        _Bench(monkeypatch, {_VERSION: _failed("1.4\n")})
        result = await self._run(tmp_path)

        assert "fw_version" not in result.run_data

    @pytest.mark.parametrize(
        "readback",
        [
            pytest.param(_failed("bridge-3.2\n"), id="the-readback-failed"),
            pytest.param(_ok(), id="the-readback-said-nothing"),
            pytest.param(
                ExecResult(stdout="bridge-3.2", stderr="", exit_code=0, truncated=True),
                id="the-readback-was-cut-short",
            ),
        ],
    )
    async def test_a_version_that_was_not_read_back_is_not_published_as_a_pass(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, readback: ExecResult
    ) -> None:
        bench = _Bench(monkeypatch, {_VERSION: [_ok("1.4\n"), readback]})
        result = await self._run(tmp_path)

        leaves = _leaves(result)
        assert result.state is State.FAIL
        assert leaves[_BRIDGE].state is State.FAIL
        assert leaves[_BRIDGE].evidence is None
        assert leaves[_LATEST].state is None
        assert _FLASH_LATEST not in bench.issued

    async def test_a_bridge_flash_that_failed_stops_before_the_latest(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bench = _Bench(monkeypatch, {_VERSION: _ok("1.4\n"), _FLASH_BRIDGE: _failed()})
        result = await self._run(tmp_path)

        assert result.state is State.FAIL
        assert bench.issued == [_VERSION, _FLASH_BRIDGE]


_BRIDGE_ALONE, _LATEST_ALONE = (0, 1), (0, 2)
"""``run(subtree=)`` for one flash step, as the Inspector's Re-Run selects it."""


class TestAFlashStepRunAlone:
    """The Inspector's Re-Run can run one step without ``fw_version_check`` before it.

    Ty's ruling of 2026-12-08 (!241): the framework runs the step it is told to run,
    and what that step refuses is the suite author's discipline. The page's author
    writes two refusals: neither flash step writes to a unit whose version was never
    read. A step picked alone on a version that was read runs, known line or not; the
    technician chose to run it without the check.
    """

    async def _alone(self, tmp_path: Path, step: tuple[int, int]) -> RunResult:
        suite = cast(TestComponent, _documented()["FirmwareLoad"](name="firmware"))
        return await suite.run(env={"HILT_ARTIFACT_ROOT": str(tmp_path)}, subtree=step)

    @pytest.mark.parametrize(
        "read",
        [
            pytest.param(_failed(), id="the-read-failed"),
            pytest.param(_failed("1.4\n"), id="the-read-failed-with-plausible-output"),
            pytest.param(_ok(), id="the-read-said-nothing"),
            pytest.param(
                ExecResult(stdout="2.1", stderr="", exit_code=0, truncated=True),
                id="the-read-was-cut-short",
            ),
        ],
    )
    @pytest.mark.parametrize(
        ("step", "name"),
        [
            pytest.param(_BRIDGE_ALONE, _BRIDGE, id="bridge"),
            pytest.param(_LATEST_ALONE, _LATEST, id="latest"),
        ],
    )
    async def test_it_writes_nothing_to_a_unit_whose_version_was_not_read(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        read: ExecResult,
        step: tuple[int, int],
        name: str,
    ) -> None:
        bench = _Bench(monkeypatch, {_VERSION: read})
        result = await self._alone(tmp_path, step)

        # The unit's verdict on the step's own row, in words for the technician, and
        # not a bug in the suite.
        failure = _leaves(result)[name].failure
        assert result.state is State.FAIL
        assert isinstance(failure, TestFailure)
        assert not isinstance(failure, ContractViolation)
        assert failure.to_json()["received"] == "no version was read"
        assert bench.issued == [_VERSION]

    @pytest.mark.parametrize(
        "version",
        [
            pytest.param("2.1", id="ready-for-the-latest"),
            pytest.param("1.4", id="needs-the-bridge-first"),
            pytest.param("7.0", id="a-firmware-line-nobody-wrote-this-for"),
        ],
    )
    async def test_the_latest_step_runs_on_a_version_that_was_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str
    ) -> None:
        # The check that would have stopped two of these was not picked. The step
        # was, by name, and it does what it says.
        bench = _Bench(monkeypatch, {_VERSION: _ok(f"{version}\n")})
        result = await self._alone(tmp_path, _LATEST_ALONE)

        assert _states(result) == {_CHECK: None, _BRIDGE: None, _LATEST: State.PASS}
        assert bench.issued == [_VERSION, _FLASH_LATEST]

    @pytest.mark.parametrize(
        ("version", "state", "issued"),
        [
            pytest.param("2.1", State.SKIPPED, [_VERSION], id="ready-for-the-latest"),
            pytest.param(
                "1.4", State.PASS, [_VERSION, _FLASH_BRIDGE, _VERSION], id="needs-the-bridge"
            ),
            pytest.param(
                "7.0",
                State.PASS,
                [_VERSION, _FLASH_BRIDGE, _VERSION],
                id="a-firmware-line-nobody-wrote-this-for",
            ),
        ],
    )
    async def test_the_bridge_step_runs_on_a_version_that_was_read(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        version: str,
        state: State,
        issued: list[str],
    ) -> None:
        bench = _Bench(monkeypatch, {_VERSION: [_ok(f"{version}\n"), _ok("bridge-3.2\n")]})
        result = await self._alone(tmp_path, _BRIDGE_ALONE)

        assert _leaves(result)[_BRIDGE].state is state
        assert bench.issued == issued


class TestThePageKeepsTheRulesItTeaches:
    def test_the_example_is_clean_under_hilt_check_as_printed(self, tmp_path: Path) -> None:
        # What a developer does with the page: paste it into a suite file and lint it.
        # Every rule runs, because the page is not excused from any of them.
        suite = tmp_path / "firmware_suite.py"
        suite.write_text(_printed(), encoding="utf-8")
        out = io.StringIO()

        status = HiltCheckCommand(stdout=out, stderr=io.StringIO()).run([str(suite)])

        assert status == EXIT_CLEAN, out.getvalue()
