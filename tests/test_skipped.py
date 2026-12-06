"""Skipped, the fourth terminal state (issue #186).

A step some units need and others do not is always declared and always run. Where
this unit does not need it, the author returns ``SKIPPED("why")``: from the claim to
skip the claim, from ``configure()`` to skip the suite. The Floor Technician reads
the same tree on every unit, and a skipped line carries the developer's reason. The
framework never infers the state, and a skip without a reason is the author's bug.
"""

import copy
import json
import pickle
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from hilt import (
    PASS,
    SKIPPED,
    ContractViolation,
    MissingVerdict,
    Phase,
    Skip,
    State,
    SummaryTreeNode,
    TestComponent,
    TestFailure,
    TestUtils,
    Verdict,
    evidence,
)
from hilt.lifecycle import ChildBoundary, Slot
from hilt.verdict import SkipSentinel, is_skip

_NO_BRIDGE = "rev C boots the target image directly; no bridge image to flash"
_RESULT_SCHEMA = Path(__file__).resolve().parents[1] / "docs" / "schema" / "result-v2.schema.json"


def _root(tree: SummaryTreeNode) -> SummaryTreeNode:
    """The composition ``build_suite`` returned, under the authored node."""
    return tree.children[0]


class TestSkipSentinel:
    def test_a_called_skip_is_a_verdict_that_is_not_a_pass(self) -> None:
        verdict = SKIPPED(_NO_BRIDGE)

        assert isinstance(verdict, Verdict)
        assert isinstance(verdict, Skip)
        assert verdict.skipped
        assert verdict.skip_reason == _NO_BRIDGE
        assert verdict.evidence is None
        assert verdict is not PASS
        assert repr(verdict) == f"SKIPPED({_NO_BRIDGE!r})"

    def test_a_pass_is_never_a_skip(self) -> None:
        for verdict in (PASS, PASS({"volts": 12.1})):
            assert not isinstance(verdict, Skip)
            assert not verdict.skipped
            assert verdict.skip_reason is None
            assert not is_skip(verdict)

    def test_the_bare_word_is_not_a_verdict(self) -> None:
        # A skip with no reason is the one nobody can act on. The bare word fails the
        # `-> Verdict` annotation, and the boundary still knows it for a skip.
        assert not isinstance(SKIPPED, Verdict)
        assert not isinstance(SKIPPED, Skip)
        assert repr(SKIPPED) == "SKIPPED"
        assert is_skip(SKIPPED)

    def test_a_skip_minted_without_a_reason_is_still_a_skip(self) -> None:
        # The reason cannot be what tells a skip from a pass: a skip whose reason was
        # lost would then be recorded as a claim the unit met.
        for reason in (None, "", 0):
            verdict = SKIPPED(reason)  # pyright: ignore[reportArgumentType]

            assert verdict.skipped
            assert is_skip(verdict)

    def test_no_other_value_is_a_skip(self) -> None:
        for impostor in ("SKIPPED", None, False, {"skipped": True}, object()):
            assert not is_skip(impostor)

    def test_copying_and_pickling_cannot_mint_a_second_sentinel(self) -> None:
        assert SkipSentinel() is SKIPPED
        assert copy.copy(SKIPPED) is SKIPPED
        assert copy.deepcopy(SKIPPED) is SKIPPED
        assert pickle.loads(pickle.dumps(SKIPPED)) is SKIPPED

    def test_a_skip_survives_copy_and_pickle_as_a_skip(self) -> None:
        verdict = SKIPPED(_NO_BRIDGE)

        assert copy.copy(verdict) is verdict
        assert copy.deepcopy(verdict) is verdict
        restored = pickle.loads(pickle.dumps(verdict))
        assert isinstance(restored, Skip)
        assert restored.skipped
        assert restored.skip_reason == _NO_BRIDGE

    def test_a_skip_cannot_be_edited_into_a_pass(self) -> None:
        verdict = SKIPPED(_NO_BRIDGE)

        # What makes it a skip is its class, and a verdict refuses every assignment,
        # that one included.
        with pytest.raises(AttributeError, match="immutable"):
            verdict.__class__ = Verdict  # pyright: ignore[reportAttributeAccessIssue]
        with pytest.raises(AttributeError, match="immutable"):
            verdict._skip_reason = None  # pyright: ignore[reportPrivateUsage]
        assert verdict.skipped

    def test_only_the_sentinel_mints_a_skip(self) -> None:
        # Inherited from Verdict, construction would hand back the bare PASS under
        # the name of a skip.
        with pytest.raises(TypeError, match=r"minted by SKIPPED\("):
            Skip()

    def test_a_skip_cannot_be_called_for_evidence(self) -> None:
        # On a pass the call mints a carrying verdict. A claim that did not apply has
        # no readings, and a skip that could be called would turn into a pass.
        with pytest.raises(TypeError, match="carries no evidence"):
            SKIPPED(_NO_BRIDGE)({"volts": 12.1})

    def test_no_author_can_derive_a_verdict(self) -> None:
        # The boundary accepts whatever is a Verdict. Skip is the one subclass, so a
        # derived class cannot become a verdict nobody imported.
        with pytest.raises(TypeError, match="cannot be subclassed"):

            class Mine(Verdict):  # pyright: ignore[reportUnusedClass]
                pass


class _Flash(TestComponent):
    """Bridge image, then target image; the bridge claim is scripted by the constructor."""

    def __init__(self, *, name: str, bridge: object) -> None:
        super().__init__(name=name)
        self._bridge = bridge
        self._ran: list[str] = []

    @property
    def ran(self) -> list[str]:
        return self._ran

    def build_suite(self) -> TestComponent:
        return self.sequence(
            [
                self.test("flash-bridge", self._flash_bridge),
                self.test("flash-target", self._flash_target),
            ]
        )

    @evidence("bridge_version")
    async def _flash_bridge(self, utils: TestUtils) -> Verdict:
        self._ran.append("flash-bridge")
        return self._bridge  # pyright: ignore[reportReturnType]

    async def _flash_target(self, utils: TestUtils) -> Verdict:
        self._ran.append("flash-target")
        return PASS


class TestSkippedClaim:
    async def test_the_claim_reads_skipped_and_carries_the_reason(self) -> None:
        result = await _Flash(name="unit", bridge=SKIPPED(_NO_BRIDGE)).run()

        bridge, target = _root(result.summary_tree).children
        assert bridge.state is State.SKIPPED
        assert bridge.skip_reason == _NO_BRIDGE
        assert bridge.failure is None
        assert target.state is State.PASS
        assert target.skip_reason is None

    async def test_a_skipped_claim_carries_no_evidence_and_owes_none(self) -> None:
        # The claim declares `bridge_version`. A pass without it is not a pass; a skip
        # took no reading, and its reason is the whole of its record.
        result = await _Flash(name="unit", bridge=SKIPPED(_NO_BRIDGE)).run()

        bridge = _root(result.summary_tree).children[0]
        assert bridge.state is State.SKIPPED
        assert bridge.evidence is None
        assert bridge.evidence_declared == ("bridge_version",)

    async def test_the_record_publishes_the_reason_on_the_node(self) -> None:
        result = await _Flash(name="unit", bridge=SKIPPED(_NO_BRIDGE)).run()

        payload = json.loads(json.dumps(result.to_json()))
        bridge, target = payload["summary_tree"]["children"][0]["children"]
        assert (bridge["state"], bridge["skip_reason"]) == ("Skipped", _NO_BRIDGE)
        assert (target["state"], target["skip_reason"]) == ("Pass", None)
        assert payload["format_version"] == 2
        assert payload["skip_reason"] is None
        validator = Draft202012Validator(json.loads(_RESULT_SCHEMA.read_text()))
        # jsonschema ships no py.typed: its second overload is untyped (see test_inspector_schema).
        assert validator.is_valid(payload)  # pyright: ignore[reportUnknownMemberType]

    @pytest.mark.parametrize(
        ("returned", "written"),
        [
            (SKIPPED, "SKIPPED"),
            (SKIPPED(""), "SKIPPED('')"),
            (SKIPPED("   "), "SKIPPED('   ')"),
            (SKIPPED(404), "SKIPPED(404)"),  # pyright: ignore[reportArgumentType]
        ],
    )
    async def test_a_skip_without_a_reason_is_the_authors_bug(
        self, returned: object, written: str
    ) -> None:
        result = await _Flash(name="unit", bridge=returned).run()

        bridge, target = _root(result.summary_tree).children
        assert result.state is State.FAIL
        assert bridge.state is State.FAIL
        assert bridge.skip_reason is None
        failure = bridge.failure
        assert isinstance(failure, ContractViolation)
        assert failure.is_bug
        assert f"test method returned {written}, a skip with no reason" in str(failure)
        assert 'return SKIPPED("why")' in str(failure)
        # The sequence stops at a Fail as it always has.
        assert target.state is None

    async def test_a_reason_is_masked_like_any_other_published_line(self) -> None:
        class Login(TestComponent):
            redact_ctx = ("password",)

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"password": "hunter2-not-for-the-record"}

            def build_suite(self) -> TestComponent:
                return self.test("rotate", self._rotate)

            async def _rotate(self, utils: TestUtils) -> Verdict:
                return SKIPPED(f"password {utils.ctx['password']} is already current")

        result = await Login(name="unit").run()

        leaf = _root(result.summary_tree)
        assert leaf.state is State.SKIPPED
        assert leaf.skip_reason == "password <REDACTED> is already current"
        assert "hunter2" not in json.dumps(result.to_json())


class TestBoundary:
    async def test_only_a_test_method_and_configure_may_skip(self) -> None:
        async def skip() -> object:
            return SKIPPED(_NO_BRIDGE)

        for slot in Slot:
            outcome = await ChildBoundary("node").run(slot, skip())

            if slot in (Slot.TEST_METHOD, Slot.CONFIGURE):
                assert outcome.state is State.SKIPPED
                assert outcome.skip_reason == _NO_BRIDGE
            else:
                # Every other slot returns nothing the framework reads.
                assert outcome.state is None
                assert outcome.skip_reason is None

    async def test_a_value_that_is_not_a_verdict_is_still_no_verdict(self) -> None:
        async def forge() -> object:
            return "SKIPPED"

        outcome = await ChildBoundary("node").run(Slot.TEST_METHOD, forge())

        assert outcome.state is State.ABORTED
        assert isinstance(outcome.failure, MissingVerdict)


class _Bridge(TestComponent):
    """A suite whose own ``configure`` decides whether this unit needs it."""

    def __init__(self, *, name: str, configured: object) -> None:
        super().__init__(name=name)
        self._configured = configured
        self._calls: list[str] = []
        self._ctx_at_cleanup: dict[str, Any] = {}
        self.use_survey(self._survey)

    @property
    def calls(self) -> list[str]:
        return self._calls

    @property
    def ctx_at_cleanup(self) -> dict[str, Any]:
        return self._ctx_at_cleanup

    async def configure(self, utils: TestUtils) -> dict[str, Any] | Skip:
        self._calls.append("configure")
        return self._configured  # pyright: ignore[reportReturnType]

    def build_suite(self) -> TestComponent:
        return self.sequence([self.test("erase", self._claim), self.test("write", self._claim)])

    async def _claim(self, utils: TestUtils) -> Verdict:
        self._calls.append("claim")
        return PASS

    async def _survey(self, utils: TestUtils) -> object:
        self._calls.append("survey")
        return {}

    async def cleanup(self, utils: TestUtils) -> None:
        self._calls.append("cleanup")
        self._ctx_at_cleanup.update(utils.ctx)


class TestSkippedFromConfigure:
    async def test_the_suite_reads_skipped_and_no_child_runs(self) -> None:
        suite = _Bridge(name="bridge", configured=SKIPPED(_NO_BRIDGE))

        result = await suite.run()

        assert result.state is State.SKIPPED
        assert result.skip_reason == _NO_BRIDGE
        assert result.failure is None
        assert "claim" not in suite.calls

    async def test_the_children_are_declared_and_never_run(self) -> None:
        # The same record a failed configure leaves: every claim named, none settled.
        result = await _Bridge(name="bridge", configured=SKIPPED(_NO_BRIDGE)).run()

        composition = _root(result.summary_tree)
        assert composition.state is None
        assert composition.skip_reason is None
        assert [(child.name, child.state) for child in composition.children] == [
            ("erase", None),
            ("write", None),
        ]

    async def test_cleanup_and_the_survey_after_it_run_and_nothing_between_does(self) -> None:
        # configure ran and may have touched the bench, so cleanup is owed. The
        # pre-configure survey had already read the bench; the one survey left is the
        # one that asks whether cleanup put it back.
        suite = _Bridge(name="bridge", configured=SKIPPED(_NO_BRIDGE))

        await suite.run()

        assert suite.calls == ["survey", "configure", "cleanup", "survey"]

    async def test_the_skip_is_not_merged_as_context(self) -> None:
        suite = _Bridge(name="bridge", configured=SKIPPED(_NO_BRIDGE))

        result = await suite.run()

        assert suite.ctx_at_cleanup == {}
        assert result.run_data == {"measurements": []}

    async def test_a_mapping_configure_returns_is_context(self) -> None:
        suite = _Bridge(name="bridge", configured={"image": "bridge-2.4.bin"})

        result = await suite.run()

        assert result.state is State.PASS
        assert result.skip_reason is None
        assert suite.calls.count("claim") == 2
        assert suite.ctx_at_cleanup == {"image": "bridge-2.4.bin"}

    @pytest.mark.parametrize(
        ("configured", "named"),
        [
            (PASS, "PASS, a test method's verdict"),
            (PASS({"image": "bridge-2.4.bin"}), "PASS, a test method's verdict"),
            (None, "None"),
            ("bridge-2.4.bin", "a str"),
            ([("image", "bridge-2.4.bin")], "a list"),
        ],
    )
    async def test_configure_returns_context_or_a_skip_and_nothing_else(
        self, configured: object, named: str
    ) -> None:
        # Ty's ruling on !241: context, or skipped with a reason. A pass here would
        # be a suite that claimed nothing and read as proven, so it is the author's
        # bug, and the report names the two returns that are valid.
        suite = _Bridge(name="bridge", configured=configured)

        result = await suite.run()

        assert result.state is State.FAIL
        assert isinstance(result.failure, ContractViolation)
        assert result.failure.to_json()["bug"] is True
        message = str(result.failure)
        assert f"configure returned {named};" in message
        assert 'SKIPPED("why")' in message
        assert "claim" not in suite.calls
        assert "cleanup" in suite.calls
        assert suite.ctx_at_cleanup == {}

    async def test_the_refusal_names_the_kind_and_never_the_value(self) -> None:
        # The value may be a credential the run has not registered.
        result = await _Bridge(name="bridge", configured="hunter2").run()

        assert "hunter2" not in str(result.failure)

    async def test_a_bare_skip_from_configure_is_the_authors_bug(self) -> None:
        suite = _Bridge(name="bridge", configured=SKIPPED)

        result = await suite.run()

        assert result.state is State.FAIL
        assert isinstance(result.failure, ContractViolation)
        assert "configure returned SKIPPED, a skip with no reason" in str(result.failure)
        assert "claim" not in suite.calls
        assert "cleanup" in suite.calls

    async def test_a_skipped_suite_does_not_stop_the_sequence_it_sits_in(self) -> None:
        class Unit(TestComponent):
            def __init__(self, *, name: str) -> None:
                super().__init__(name=name)
                self._bridge = _Bridge(name="bridge", configured=SKIPPED(_NO_BRIDGE))
                self._target = _Bridge(name="target", configured={})

            def build_suite(self) -> TestComponent:
                return self.sequence([self._bridge, self._target])

        result = await Unit(name="unit").run()

        bridge, target = _root(result.summary_tree).children
        assert (bridge.state, bridge.skip_reason) == (State.SKIPPED, _NO_BRIDGE)
        assert target.state is State.PASS
        assert result.state is State.PASS


def _scripted(kind: str, verdicts: list[object]) -> TestComponent:
    """A suite whose composition is one sequence or parallel of scripted leaves."""

    class Scripted(TestComponent):
        def build_suite(self) -> TestComponent:
            leaves = [
                self.test(f"claim-{index}", self._claim, verdict)
                for index, verdict in enumerate(verdicts)
            ]
            return self.sequence(leaves) if kind == "sequence" else self.parallel(leaves)

        async def _claim(self, utils: TestUtils, verdict: object) -> Verdict:
            if isinstance(verdict, BaseException):
                raise verdict
            return verdict  # pyright: ignore[reportReturnType]

    return Scripted(name="unit")


@pytest.mark.parametrize("kind", ["sequence", "parallel"])
class TestRollUp:
    async def test_one_child_that_passed_makes_the_composition_pass(self, kind: str) -> None:
        result = await _scripted(kind, [SKIPPED("first"), PASS, SKIPPED("third")]).run()

        assert result.state is State.PASS
        assert result.skip_reason is None
        assert [child.state for child in _root(result.summary_tree).children] == [
            State.SKIPPED,
            State.PASS,
            State.SKIPPED,
        ]

    async def test_skipped_only_when_every_child_skipped(self, kind: str) -> None:
        result = await _scripted(kind, [SKIPPED("first"), SKIPPED("second")]).run()

        composition = _root(result.summary_tree)
        assert composition.state is State.SKIPPED
        # The first skipped child tells why, as the first failure does for a Fail.
        assert composition.skip_reason == "first"
        assert result.state is State.SKIPPED
        assert result.skip_reason == "first"

    async def test_fail_dominates_a_skip(self, kind: str) -> None:
        failure = TestFailure("rail low", 12.0, 9.1)

        result = await _scripted(kind, [SKIPPED("first"), failure]).run()

        assert result.state is State.FAIL
        assert result.failure is failure
        assert result.skip_reason is None

    async def test_aborted_dominates_a_skip(self, kind: str) -> None:
        result = await _scripted(kind, [SKIPPED("first"), "no verdict"]).run()

        assert result.state is State.ABORTED
        assert isinstance(result.failure, MissingVerdict)
        assert result.skip_reason is None


class TestSequenceOrder:
    async def test_a_sequence_continues_past_a_skipped_child(self) -> None:
        suite = _Flash(name="unit", bridge=SKIPPED(_NO_BRIDGE))

        result = await suite.run()

        assert suite.ran == ["flash-bridge", "flash-target"]
        assert result.state is State.PASS

    async def test_a_selected_child_that_skips_is_all_its_parent_can_report(self) -> None:
        # Re-Run points the bench at one child; the parent rolls up only what ran.
        suite = _Flash(name="unit", bridge=SKIPPED(_NO_BRIDGE))

        result = await suite.run(subtree=(0, 0))

        bridge, target = _root(result.summary_tree).children
        assert bridge.state is State.SKIPPED
        assert target.state is None
        assert result.state is State.SKIPPED


class TestSurveyReach:
    async def test_a_skipped_claim_leaves_every_survey_phase_in_place(self, tmp_path: Path) -> None:
        # Only a skip from configure shortens the lifecycle. A skipped claim is a
        # claim that ran, inside a suite that ran.
        seen: list[int] = []

        class Unit(TestComponent):
            def __init__(self, *, name: str) -> None:
                super().__init__(name=name)
                self.use_survey(self._survey, phases=list(Phase))

            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _claim(self, utils: TestUtils) -> Verdict:
                return SKIPPED(_NO_BRIDGE)

            async def _survey(self, utils: TestUtils) -> object:
                seen.append(len(seen))
                return {}

        result = await Unit(name="unit").run()

        assert result.state is State.SKIPPED
        assert len(seen) == len(Phase)
