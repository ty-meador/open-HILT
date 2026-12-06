"""The bridge-image idiom in ``docs/idioms.md`` is the procedure the gate runs."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from hilt.base import declared_tree
from hilt.lifecycle import State
from hilt_check import SuiteModule
from hilt_check.rules.pure_build_suite import PureBuildSuiteRule

_IDIOMS = Path(__file__).resolve().parents[1] / "docs" / "idioms.md"
_FENCE = re.compile(r"^```(?P<lang>[\w-]*)\s*$")
_DECLARED_ASSIGN = (
    "logic in build_suite: Assign statement; "
    "build_suite is a table of contents — declare the composition in one return"
)
_DECLARED_IF = (
    "logic in build_suite: If statement; "
    "build_suite is a table of contents — declare the composition in one return"
)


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


class TestBridgeImageIdiom:
    def test_the_documented_example_is_a_quiet_ctx_form(self) -> None:
        module = SuiteModule(Path("idioms.md"), _bridge_example())
        assert list(PureBuildSuiteRule().check(module)) == []

    def test_the_documented_body_is_still_a_finding_when_declared(self) -> None:
        source = _bridge_example().replace(
            "def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:",
            "def build_suite(self) -> TestComponent:",
        )
        violations = sorted(PureBuildSuiteRule().check(SuiteModule(Path("idioms.md"), source)))

        assert [violation.message for violation in violations] == [_DECLARED_ASSIGN, _DECLARED_IF]

    async def test_revision_1_02_flashes_the_bridge_before_the_target(self) -> None:
        assert await _run("1.02") == ["flash-bridge", "flash-target"]

    async def test_a_later_revision_flashes_the_target_alone(self) -> None:
        assert await _run("1.10") == ["flash-target"]

    def test_a_preview_does_not_compose_the_ctx_form(self) -> None:
        firmware = _firmware("1.02")
        tree = declared_tree(firmware)

        assert tree.composition == "runtime"
        assert tree.children == ()


def _firmware(incoming: str) -> Any:
    namespace: dict[str, Any] = {}
    exec(_bridge_example(), namespace)
    return namespace["BridgeFirmware"](name="firmware", incoming=incoming)


async def _run(incoming: str) -> list[str]:
    firmware = _firmware(incoming)
    preview = declared_tree(firmware)
    assert preview.composition == "runtime"
    assert preview.children == ()
    result = await firmware.run()
    assert result.state is State.PASS
    (sequence,) = result.summary_tree.children
    return [node.name for node in sequence.children]
