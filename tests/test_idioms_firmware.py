"""The firmware idiom in ``docs/idioms.md`` is run exactly as the page prints it.

The page is what a developer copies onto a bench. As first written it took a failed
bootloader query for "not rev 1", skipped the bridge image, and flashed the target
image (Ikora's review of !241). The code is lifted out of the page and run against
scripted command results, so the reference cannot go back to authorizing a flash on
a unit nobody identified without this file going red.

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

_READ = "fw_printenv -n bootloader_rev"
_FLASH_BRIDGE = "fwtool flash bridge.bin"
_VERSION = "fwtool version"
_FLASH_TARGET = "fwtool flash target.bin"


def _ok(stdout: str = "") -> ExecResult:
    return ExecResult(stdout=stdout, stderr="", exit_code=0)


def _failed(stdout: str = "") -> ExecResult:
    return ExecResult(stdout=stdout, stderr="no such variable", exit_code=1)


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
    """Scripted command results, and the commands the suite actually issued."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, script: dict[str, ExecResult]) -> None:
        self.issued: list[str] = []
        issued = self.issued

        async def run(executor: LocalExec, command: str) -> ExecResult:
            del executor
            issued.append(command)
            return script.get(command, _ok())

        monkeypatch.setattr(LocalExec, "run", run)


def _leaves(result: RunResult) -> dict[str, SummaryTreeNode]:
    """The rows under the suite's sequence, by name."""
    sequence = result.summary_tree.children[0]
    return {child.name: child for child in sequence.children}


_NO_ANSWER = [
    pytest.param(_failed(), id="the-read-failed"),
    pytest.param(_failed("1\n"), id="the-read-failed-with-plausible-output"),
    pytest.param(_ok(), id="the-read-said-nothing"),
    pytest.param(_ok("7\n"), id="a-revision-nobody-wrote-this-for"),
    pytest.param(
        ExecResult(stdout="2", stderr="", exit_code=0, truncated=True), id="the-read-was-cut-short"
    ),
]


class TestTheClaimThatSkips:
    async def _run(self, tmp_path: Path) -> RunResult:
        suite = cast(TestComponent, _documented()["FirmwareLoad"](name="firmware"))
        return await suite.run(env={"HILT_ARTIFACT_ROOT": str(tmp_path)})

    async def test_rev_1_takes_the_bridge_image_then_the_target(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bench = _Bench(monkeypatch, {_READ: _ok("1\n"), _VERSION: _ok("bridge-3.2\n")})
        result = await self._run(tmp_path)

        assert result.state is State.PASS
        assert bench.issued == [_READ, _FLASH_BRIDGE, _VERSION, _FLASH_TARGET]
        assert _leaves(result)["flash bridge image"].evidence == {"bridge_version": "bridge-3.2"}

    async def test_rev_2_skips_the_bridge_image_on_a_revision_that_was_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bench = _Bench(monkeypatch, {_READ: _ok("2\n")})
        result = await self._run(tmp_path)

        leaves = _leaves(result)
        assert result.state is State.PASS
        assert leaves["flash bridge image"].state is State.SKIPPED
        assert leaves["flash bridge image"].skip_reason == (
            "bootloader rev 2 boots the target image directly"
        )
        assert bench.issued == [_READ, _FLASH_TARGET]

    @pytest.mark.parametrize("read", _NO_ANSWER)
    async def test_no_answer_from_the_bootloader_flashes_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read: ExecResult
    ) -> None:
        bench = _Bench(monkeypatch, {_READ: read})
        result = await self._run(tmp_path)

        # The unit's verdict, not a bug in the suite: the bench did not answer.
        assert result.state is State.FAIL
        assert isinstance(result.failure, TestFailure)
        assert not isinstance(result.failure, ContractViolation)
        assert bench.issued == [_READ]
        assert {name: leaf.state for name, leaf in _leaves(result).items()} == {
            "flash bridge image": None,
            "flash target image": None,
        }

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
        bench = _Bench(monkeypatch, {_READ: _ok("1\n"), _VERSION: readback})
        result = await self._run(tmp_path)

        leaves = _leaves(result)
        assert result.state is State.FAIL
        assert leaves["flash bridge image"].state is State.FAIL
        assert leaves["flash bridge image"].evidence is None
        assert leaves["flash target image"].state is None
        assert _FLASH_TARGET not in bench.issued

    async def test_a_bridge_flash_that_failed_stops_before_the_target(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bench = _Bench(monkeypatch, {_READ: _ok("1\n"), _FLASH_BRIDGE: _failed()})
        result = await self._run(tmp_path)

        assert result.state is State.FAIL
        assert bench.issued == [_READ, _FLASH_BRIDGE]


class TestThePageKeepsTheRulesItTeaches:
    def test_the_example_is_clean_under_hilt_check_as_printed(self, tmp_path: Path) -> None:
        # What a developer does with the page: paste it into a suite file and lint it.
        # Every rule runs, because the page is not excused from any of them.
        suite = tmp_path / "firmware_suite.py"
        suite.write_text(_printed(), encoding="utf-8")
        out = io.StringIO()

        status = HiltCheckCommand(stdout=out, stderr=io.StringIO()).run([str(suite)])

        assert status == EXIT_CLEAN, out.getvalue()
