"""The bridge-image idiom in ``docs/idioms.md`` is the procedure the gate runs.

The documented class is executed as written. It names no host, so every run places it
under a parent that owns the route, and that route ends at a board this module
controls: the revision the example reads and the image it verifies are the board's.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from tests.mock_connector import ConnectorInstaller

from hilt import ExecResult, RunResult, TestComponent, TestFailure, TestUtils
from hilt.base import declared_tree
from hilt.lifecycle import State
from hilt.remote import RemoteInterface
from hilt.results import SummaryTreeNode
from hilt_check import RuleRegistry, SuiteModule
from hilt_check.rules.pure_build_suite import PureBuildSuiteRule

_IDIOMS = Path(__file__).resolve().parents[1] / "docs" / "idioms.md"
_FENCE = re.compile(r"^```(?P<lang>[\w-]*)\s*$")
_DECLARED_READS_A_NAME = (
    "logic in build_suite: Name in the if test; "
    "a declared build_suite branches only on what __init__ stored, "
    "an attribute of self or a literal"
)
_DECLARED_CALL_STATEMENT = (
    "logic in build_suite: Expr statement; "
    "a declared build_suite may name a local or branch on what __init__ stored, "
    "and it declares the composition in its returns"
)
_FLASH = "fwctl flash "


def _bridge_example() -> str:
    """The fenced module under the procedure idiom, and no other block."""
    lines = _IDIOMS.read_text(encoding="utf-8").splitlines()
    start: int | None = None
    body: list[str] = []
    blocks: list[str] = []
    for line in lines:
        fence = _FENCE.match(line)
        if fence is None:
            if start is not None:
                body.append(line)
            continue
        if start is None:
            if fence.group("lang") in {"python", "py"}:
                start, body = 0, []
        else:
            blocks.append("\n".join(body))
            start = None
    examples = [block for block in blocks if "class BridgeFirmware" in block]
    (example,) = examples
    return example


class _Board(RemoteInterface):
    """The unit on the bench, as far as ``fwctl`` shows it.

    It reports a revision and the image it holds. ``takes_flash=False`` is the board
    the claim exists for: it answers the flash with exit 0 and keeps the image it had,
    so only a read-back can tell. ``revision=None`` is a board whose bootloader does
    not answer. ``read_back`` replaces the answer to ``fwctl installed``, for a read
    that fails or says nothing while the board's real image stays what it was.
    """

    def __init__(
        self,
        *,
        revision: str | None,
        takes_flash: bool = True,
        read_back: ExecResult | None = None,
    ) -> None:
        super().__init__()
        self._revision = revision
        self._takes_flash = takes_flash
        self._read_back = read_back
        # Mutable on purpose: the installed image is the state a flash changes, and
        # the attempts are what a test asserts on.
        self._installed = "factory"
        self._flashed: list[str] = []

    @property
    def flashed(self) -> tuple[str, ...]:
        """Every image a flash was attempted with, in order."""
        return tuple(self._flashed)

    async def _connect(self) -> None:
        return None

    async def _disconnect(self) -> None:
        return None

    async def _exec(self, command: str) -> ExecResult:
        if command == "fwctl revision":
            if self._revision is None:
                return ExecResult(stdout="", stderr="no bootloader\n", exit_code=1)
            return ExecResult(stdout=f"{self._revision}\n", stderr="", exit_code=0)
        if command == "fwctl installed":
            if self._read_back is not None:
                return self._read_back
            return ExecResult(stdout=f"{self._installed}\n", stderr="", exit_code=0)
        # Anything else must be a flash. A command the board does not know would mean
        # the example and this double have drifted apart, and that is a red test.
        assert command.startswith(_FLASH), command
        image = command.removeprefix(_FLASH)
        self._flashed.append(image)
        if self._takes_flash:
            self._installed = image
        return ExecResult(stdout="", stderr="", exit_code=0)


class TestBridgeImageIdiom:
    def test_the_documented_example_is_a_quiet_ctx_form(self) -> None:
        module = SuiteModule(Path("idioms.md"), _bridge_example())
        assert list(PureBuildSuiteRule().check(module)) == []

    def test_the_documented_example_is_quiet_under_every_rule(self) -> None:
        # The example is bound by more than one ruling: configure provides what is
        # read, a pass carries its declared evidence, the class declares no route.
        # Each has a rule, so the whole catalogue is held against the example.
        module = SuiteModule(Path("idioms.md"), _bridge_example())
        findings = [finding for rule in RuleRegistry.discover() for finding in rule.check(module)]

        assert findings == []

    def test_the_documented_body_is_still_a_finding_when_declared(self) -> None:
        source = _bridge_example().replace(
            "def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:",
            "def build_suite(self) -> TestComponent:",
        )
        violations = sorted(PureBuildSuiteRule().check(SuiteModule(Path("idioms.md"), source)))

        # The declared form may name the local. It may not branch on what setup read,
        # and it may not call a helper for its effect.
        assert [violation.message for violation in violations] == [
            _DECLARED_READS_A_NAME,
            _DECLARED_CALL_STATEMENT,
        ]

    async def test_revision_1_02_flashes_the_bridge_before_the_target(
        self, install_mock_connector: ConnectorInstaller
    ) -> None:
        board = _Board(revision="1.02")

        result = await _run(board, install_mock_connector)

        assert result.state is State.PASS
        assert [claim.name for claim in _claims(result)] == ["flash-bridge", "flash-target"]
        assert [claim.evidence for claim in _claims(result)] == [
            {"installed": "bridge"},
            {"installed": "target"},
        ]
        assert board.flashed == ("bridge", "target")

    async def test_a_later_revision_flashes_the_target_alone(
        self, install_mock_connector: ConnectorInstaller
    ) -> None:
        board = _Board(revision="1.10")

        result = await _run(board, install_mock_connector)

        assert result.state is State.PASS
        assert [claim.name for claim in _claims(result)] == ["flash-target"]
        assert [claim.evidence for claim in _claims(result)] == [{"installed": "target"}]
        assert board.flashed == ("target",)

    @pytest.mark.parametrize(
        ("revision", "claim", "image"),
        [("1.02", "flash-bridge", "bridge"), ("1.10", "flash-target", "target")],
    )
    async def test_a_board_that_ignores_the_flash_fails_the_claim_that_flashed_it(
        self,
        install_mock_connector: ConnectorInstaller,
        revision: str,
        claim: str,
        image: str,
    ) -> None:
        board = _Board(revision=revision, takes_flash=False)

        result = await _run(board, install_mock_connector)

        assert result.state is State.FAIL
        refused, *later = _claims(result)
        assert (refused.name, refused.state) == (claim, State.FAIL)
        failure = refused.failure
        assert isinstance(failure, TestFailure)
        assert (failure.fail_message, failure.expected, failure.received) == (
            f"{image} image is not installed",
            image,
            "factory",
        )
        assert refused.evidence == {"installed": "factory"}
        # The sequence stops at the claim that failed: on 1.02 the target is never
        # flashed onto a board the bridge did not reach.
        assert [node.state for node in later] == [None] * len(later)
        assert board.flashed == (image,)

    @pytest.mark.parametrize(
        "read_back",
        [
            # The read failed and still printed the image the claim hopes for.
            pytest.param(ExecResult("target\n", "read failed\n", 1), id="failed read"),
            pytest.param(ExecResult("\n", "", 0), id="empty answer"),
        ],
    )
    async def test_an_installed_image_that_cannot_be_read_fails_the_claim(
        self, install_mock_connector: ConnectorInstaller, read_back: ExecResult
    ) -> None:
        board = _Board(revision="1.10", takes_flash=False, read_back=read_back)

        result = await _run(board, install_mock_connector)

        assert result.state is State.FAIL
        (refused,) = _claims(result)
        assert (refused.name, refused.state) == ("flash-target", State.FAIL)
        failure = refused.failure
        assert isinstance(failure, TestFailure)
        assert failure.fail_message == "installed image unreadable"
        # Nothing was read, so nothing is recorded as read: no evidence names an image.
        assert refused.evidence is None

    @pytest.mark.parametrize(
        "revision",
        [
            pytest.param(None, id="read fails"),
            # Exit 0 and whitespace: the bootloader answered and identified nothing.
            pytest.param("  ", id="empty answer"),
        ],
    )
    async def test_a_revision_that_cannot_be_read_fails_setup_and_composes_nothing(
        self, install_mock_connector: ConnectorInstaller, revision: str | None
    ) -> None:
        board = _Board(revision=revision)

        result = await _run(board, install_mock_connector)

        assert result.state is State.FAIL
        (firmware,) = result.summary_tree.children
        assert firmware.state is State.FAIL
        assert firmware.composition == "runtime"
        assert firmware.children == ()
        assert board.flashed == ()

    def test_a_preview_does_not_compose_the_ctx_form(self) -> None:
        tree = declared_tree(_firmware())

        assert tree.composition == "runtime"
        assert tree.children == ()


def _firmware() -> Any:
    namespace: dict[str, Any] = {}
    exec(_bridge_example(), namespace)
    return namespace["BridgeFirmware"](name="firmware")


async def _run(board: _Board, install: ConnectorInstaller) -> RunResult:
    """Run the documented component behind a parent whose route ends at ``board``."""
    firmware = _firmware()
    preview = declared_tree(firmware)
    assert preview.composition == "runtime"
    assert preview.children == ()

    class Bench(TestComponent):
        async def configure(self, utils: TestUtils) -> dict[str, object]:
            install(utils, board)
            await utils.use_shell(host="bench", username="ops")
            return {}

        def build_suite(self) -> TestComponent:
            return firmware

    return await Bench(name="bench").run()


def _claims(result: RunResult) -> tuple[SummaryTreeNode, ...]:
    """The flashes the firmware component composed, in the order it placed them."""
    (firmware,) = result.summary_tree.children
    (sequence,) = firmware.children
    return sequence.children
