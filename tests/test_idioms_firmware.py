"""The firmware idiom in ``docs/idioms.md`` is run exactly as the page prints it.

The page is what a developer copies onto a bench. As first written it took a failed
bootloader query for "not rev 1", skipped the bridge image, and flashed the target
image (Ikora's review of !241). The code is lifted out of the page and run against
scripted command results, so the reference cannot go back to authorizing a flash on
a unit nobody identified without this file going red.
"""

import re
from pathlib import Path
from typing import Any, cast

import pytest

from hilt import (
    PASS,
    ContractViolation,
    RunResult,
    State,
    SummaryTreeNode,
    TestComponent,
    TestFailure,
    TestUtils,
    Verdict,
)
from hilt.executor import ExecResult, LocalExec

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


def _documented() -> tuple[dict[str, Any], dict[str, Any]]:
    """The page's two examples, executed: the claim that skips, then the suite that does.

    The second example calls ``read_bootloader`` and the revision names "above", so
    it runs in a namespace that already holds what the first one defined.
    """
    section = _SECTION.search(_IDIOMS.read_text(encoding="utf-8"))
    assert section is not None, "the SKIPPED section of docs/idioms.md moved"
    blocks = _PYTHON_BLOCK.findall(section.group(1))
    assert len(blocks) == 2, "the SKIPPED section no longer holds its two examples"
    claim: dict[str, Any] = {}
    exec(compile(blocks[0], "idioms.md: a step some units need", "exec"), claim)
    suite = dict(claim)
    exec(compile(blocks[1], "idioms.md: skipping a whole suite", "exec"), suite)
    return claim, suite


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
        claim, _ = _documented()
        suite = cast(TestComponent, claim["FirmwareLoad"](name="firmware"))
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


class TestTheSuiteThatSkips:
    async def _run(self, tmp_path: Path) -> RunResult:
        """Run the page's suite form, with the claims it leaves to the reader filled in."""
        _, documented = _documented()

        async def passes(self: TestComponent, utils: TestUtils) -> Verdict:
            del self, utils
            return PASS

        # The page prints the two components without the bodies of their claims. They
        # are supplied here and nothing the page prints is replaced.
        bridge = type(
            "BridgeLoad", (documented["BridgeLoad"],), {"_erase": passes, "_write": passes}
        )
        documented["BridgeLoad"] = bridge
        firmware = type("FirmwareLoad", (documented["FirmwareLoad"],), {"_flash_target": passes})
        suite = cast(TestComponent, firmware(name="firmware"))
        return await suite.run(env={"HILT_ARTIFACT_ROOT": str(tmp_path)})

    async def test_rev_2_skips_the_bridge_suite_and_the_target_step_runs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _Bench(monkeypatch, {_READ: _ok("2\n")})
        result = await self._run(tmp_path)

        leaves = _leaves(result)
        assert result.state is State.PASS
        assert leaves["bridge image"].state is State.SKIPPED
        assert leaves["flash target image"].state is State.PASS

    async def test_rev_1_runs_the_bridge_suite(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _Bench(monkeypatch, {_READ: _ok("1\n")})
        result = await self._run(tmp_path)

        leaves = _leaves(result)
        assert result.state is State.PASS
        assert leaves["bridge image"].state is State.PASS
        assert leaves["flash target image"].state is State.PASS

    @pytest.mark.parametrize("read", _NO_ANSWER)
    async def test_no_answer_from_the_bootloader_fails_the_suite_and_leaves_the_target_pending(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read: ExecResult
    ) -> None:
        _Bench(monkeypatch, {_READ: read})
        result = await self._run(tmp_path)

        leaves = _leaves(result)
        assert result.state is State.FAIL
        assert leaves["bridge image"].state is State.FAIL
        assert leaves["flash target image"].state is None
