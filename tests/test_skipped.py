"""Skipped, the fourth terminal state (issue #186).

A step some units need and others do not is always declared and always run. Where
this unit does not need it, the claim's test method returns ``SKIPPED("why")``. Only
a test method does: a skip is a verdict on one claim, and ``configure()`` returns
context, never a verdict. The Floor Technician reads the same tree on every unit,
and a skipped line carries the developer's reason. The framework never infers the
state, and a skip without a reason is the author's bug.
"""

import asyncio
import copy
import json
import logging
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
        assert verdict.skipped
        assert verdict.skip_reason == _NO_BRIDGE
        assert verdict.evidence is None
        assert verdict is not PASS
        assert repr(verdict) == f"SKIPPED({_NO_BRIDGE!r})"

    def test_a_pass_is_never_a_skip(self) -> None:
        for verdict in (PASS, PASS({"volts": 12.1})):
            assert not verdict.skipped
            assert verdict.skip_reason is None
            assert not is_skip(verdict)

    def test_the_bare_word_is_not_a_verdict(self) -> None:
        # A skip with no reason is the one nobody can act on. The bare word fails the
        # `-> Verdict` annotation, and the boundary still knows it for a skip.
        assert not isinstance(SKIPPED, Verdict)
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
        assert isinstance(restored, Verdict)
        assert restored.skipped
        assert restored.skip_reason == _NO_BRIDGE

    def test_a_skip_cannot_be_edited_into_a_pass(self) -> None:
        verdict = SKIPPED(_NO_BRIDGE)

        # A verdict refuses every assignment, the one that says what it is included.
        with pytest.raises(AttributeError, match="immutable"):
            verdict._skipped = False  # pyright: ignore[reportPrivateUsage]
        with pytest.raises(AttributeError, match="immutable"):
            verdict._skip_reason = None  # pyright: ignore[reportPrivateUsage]
        assert verdict.skipped

    def test_a_skip_carries_evidence_handed_to_it_by_keyword(self) -> None:
        # Ty's ruling of 2026-12-08. What the claim read on the way to deciding leaves
        # with the skip, spelled as a failure spells it.
        readings = {"board_rev": "C"}
        verdict = SKIPPED(_NO_BRIDGE, evidence=readings)
        readings["board_rev"] = "A"

        assert verdict.skipped
        assert verdict.skip_reason == _NO_BRIDGE
        # A detached, read-only copy, as a pass carries.
        assert verdict.evidence == {"board_rev": "C"}
        with pytest.raises(TypeError):
            verdict.evidence["board_rev"] = "A"  # pyright: ignore[reportOptionalSubscript, reportIndexIssue]
        assert repr(verdict) == f"SKIPPED({_NO_BRIDGE!r}, evidence={{'board_rev': 'C'}})"

    def test_a_skip_with_evidence_survives_pickle_with_what_it_carried(self) -> None:
        restored = pickle.loads(pickle.dumps(SKIPPED(_NO_BRIDGE, evidence={"board_rev": "C"})))

        assert isinstance(restored, Verdict)
        assert restored.skipped
        assert restored.skip_reason == _NO_BRIDGE
        assert restored.evidence == {"board_rev": "C"}

    def test_a_skip_cannot_be_called_for_evidence(self) -> None:
        # On a pass the call mints a carrying verdict, and a skip that answered the
        # same call would leave as a pass. A skip takes its evidence by keyword, and
        # the refusal says so.
        with pytest.raises(TypeError, match=r'SKIPPED\("why", evidence=\{\.\.\.\}\)'):
            SKIPPED(_NO_BRIDGE)({"volts": 12.1})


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

    async def test_a_skipped_claim_owes_no_evidence(self) -> None:
        # The claim declares `bridge_version`. A pass without it is not a pass; a skip
        # did not take that reading and is not held to the declaration.
        result = await _Flash(name="unit", bridge=SKIPPED(_NO_BRIDGE)).run()

        bridge = _root(result.summary_tree).children[0]
        assert bridge.state is State.SKIPPED
        assert bridge.evidence is None
        assert bridge.evidence_declared == ("bridge_version",)

    async def test_a_skipped_claim_may_carry_what_it_read(self) -> None:
        # Ty's ruling of 2026-12-08. The key is not the declared one: the declaration
        # says what a pass carries, and a skip records what it was handed.
        skip = SKIPPED(_NO_BRIDGE, evidence={"board_rev": "C"})
        suite = _Flash(name="unit", bridge=skip)
        result = await suite.run()

        bridge, target = _root(result.summary_tree).children
        assert result.state is State.PASS
        assert (bridge.state, bridge.skip_reason) == (State.SKIPPED, _NO_BRIDGE)
        assert bridge.failure is None
        assert bridge.evidence == {"board_rev": "C"}
        assert bridge.evidence_declared == ("bridge_version",)
        # The sequence goes on past it as past any skip.
        assert target.state is State.PASS
        assert suite.ran == ["flash-bridge", "flash-target"]

        payload = json.loads(json.dumps(result.to_json()))
        recorded = payload["summary_tree"]["children"][0]["children"][0]
        assert (recorded["state"], recorded["evidence"]) == ("Skipped", {"board_rev": "C"})
        validator = Draft202012Validator(json.loads(_RESULT_SCHEMA.read_text()))
        assert validator.is_valid(payload)  # pyright: ignore[reportUnknownMemberType]

    async def test_evidence_on_a_skip_is_held_to_the_contract_like_any_other(self) -> None:
        # Published evidence is published evidence. A value that cannot be written is
        # the author's bug on a skip as on a pass, and the node does not read Skipped.
        skip = SKIPPED(_NO_BRIDGE, evidence={"handle": object()})
        result = await _Flash(name="unit", bridge=skip).run()

        bridge, target = _root(result.summary_tree).children
        assert result.state is State.FAIL
        assert bridge.state is State.FAIL
        assert bridge.skip_reason is None
        assert bridge.evidence is None
        failure = bridge.failure
        assert isinstance(failure, ContractViolation)
        assert failure.is_bug
        assert failure.to_json()["key"] == "handle"
        assert target.state is None

    async def test_evidence_on_a_skip_may_not_reuse_a_ctx_key(self) -> None:
        class Rev(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"board_rev": "C"}

            def build_suite(self) -> TestComponent:
                return self.test("flash-bridge", self._flash_bridge)

            async def _flash_bridge(self, utils: TestUtils) -> Verdict:
                return SKIPPED(_NO_BRIDGE, evidence={"board_rev": utils.ctx["board_rev"]})

        result = await Rev(name="unit").run()

        bridge = result.summary_tree.children[0]
        assert bridge.state is State.FAIL
        failure = bridge.failure
        assert isinstance(failure, ContractViolation)
        assert failure.to_json()["key"] == "board_rev"
        assert "shadows a ctx key" in str(failure)

    async def test_evidence_on_a_skip_is_masked_like_any_other(self) -> None:
        class Login(TestComponent):
            redact_ctx = ("password",)

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"password": "hunter2-not-for-the-record"}

            def build_suite(self) -> TestComponent:
                return self.test("login", self._login)

            async def _login(self, utils: TestUtils) -> Verdict:
                tried = f"tried {utils.ctx['password']}"
                return SKIPPED("this unit has no console", evidence={"attempt": tried})

        result = await Login(name="unit").run()

        login = result.summary_tree.children[0]
        assert login.state is State.SKIPPED
        assert login.evidence == {"attempt": "tried <REDACTED>"}
        assert "hunter2" not in json.dumps(result.to_json())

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
    async def test_only_a_test_method_may_skip(self) -> None:
        async def skip() -> object:
            return SKIPPED(_NO_BRIDGE)

        for slot in Slot:
            outcome = await ChildBoundary("node").run(slot, skip())

            if slot is Slot.TEST_METHOD:
                assert outcome.state is State.SKIPPED
                assert outcome.skip_reason == _NO_BRIDGE
            else:
                # No other slot owes a verdict, so none of them settles a node with
                # one. That is all the boundary decides. What configure() returned is
                # judged where it is merged, and what a survey or an audit returned
                # where it is published: TestAVerdictReturnedOutsideATestMethod.
                assert outcome.state is None
                assert outcome.skip_reason is None

    async def test_a_value_that_is_not_a_verdict_is_still_no_verdict(self) -> None:
        async def forge() -> object:
            return "SKIPPED"

        outcome = await ChildBoundary("node").run(Slot.TEST_METHOD, forge())

        assert outcome.state is State.ABORTED
        assert isinstance(outcome.failure, MissingVerdict)


_MISPLACED = [
    pytest.param(SKIPPED(_NO_BRIDGE), "SKIPPED", id="a-skip-with-its-reason"),
    pytest.param(SKIPPED, "SKIPPED", id="the-bare-word"),
    pytest.param(PASS, "PASS", id="a-pass"),
]


class _Watched(TestComponent):
    """One claim, and a scripted return from one slot that owes no verdict."""

    def __init__(self, *, name: str, slot: Slot, returned: object) -> None:
        super().__init__(name=name)
        self._slot = slot
        self._returned = returned
        self._calls: list[str] = []
        if slot is Slot.SURVEY:
            self.use_survey(self._hook)
        if slot is Slot.AUDIT:
            self.use_audit(interval=0.001, fn=self._hook)

    @property
    def calls(self) -> list[str]:
        return self._calls

    def build_suite(self) -> TestComponent:
        return self.test("claim", self._claim)

    async def _hook(self, utils: TestUtils) -> object:
        return self._returned

    async def _claim(self, utils: TestUtils) -> Verdict:
        if self._slot is not Slot.AUDIT:
            return PASS
        # Held open so that nothing but the audit can end this claim.
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self._calls.append("claim cancelled")
            raise
        raise TestFailure("unreachable")

    async def cleanup(self, utils: TestUtils) -> None:
        self._calls.append("cleanup")
        return self._returned if self._slot is Slot.CLEANUP else None  # pyright: ignore[reportReturnType]


class TestAVerdictReturnedOutsideATestMethod:
    """What the suite runner does with a verdict from a slot that owes none.

    The boundary test above shows only that these slots settle no node. The runner
    does more with a hook's return than the boundary does: a survey or an audit that
    returns anything but ``None`` has handed over an observation, and the framework
    publishes it. A verdict is not an observation, so the framework refuses it by
    name before the publication, and what that refusal costs is the slot's own rule
    for any failure in it. A survey's is logged; an audit's is the run's verdict. The
    first statement of this in !241 said such a return was ignored, which was true of
    ``cleanup()`` alone (Ikora's second review). The same holds for ``PASS``, and
    did before there was a skip to return.

    The refusal says what the hook should have returned (Ty, !241). It used to be the
    serializer's "Object of type Verdict is not JSON serializable", which named
    neither the mistake nor the fix.
    """

    @pytest.mark.parametrize(("returned", "word"), _MISPLACED)
    async def test_cleanup_return_is_not_read(self, returned: object, word: str) -> None:
        del word
        suite = _Watched(name="rack", slot=Slot.CLEANUP, returned=returned)

        result = await suite.run()

        assert result.state is State.PASS
        assert result.failure is None
        assert result.skip_reason is None
        assert suite.calls == ["cleanup"]

    @pytest.mark.parametrize(("returned", "word"), _MISPLACED)
    async def test_before_each_and_after_each_returns_are_not_read(
        self, returned: object, word: str
    ) -> None:
        del word
        suite = _Watched(name="rack", slot=Slot.BEFORE_EACH, returned=returned)

        async def integration(ctx: object) -> Any:
            del ctx
            return returned

        result = await suite.run(before_each=integration, after_each=integration)

        assert result.state is State.PASS
        assert result.failure is None
        assert result.skip_reason is None

    @pytest.mark.parametrize(("returned", "word"), _MISPLACED)
    async def test_a_survey_that_returns_one_publishes_nothing_and_costs_nothing(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
        returned: object,
        word: str,
    ) -> None:
        suite = _Watched(name="rack", slot=Slot.SURVEY, returned=returned)

        with caplog.at_level(logging.ERROR, logger="hilt"):
            result = await suite.run(env={"HILT_ARTIFACT_ROOT": str(tmp_path)})

        assert result.state is State.PASS
        assert result.failure is None
        assert result.skip_reason is None
        assert await asyncio.to_thread(lambda: list(tmp_path.rglob("*.artifact"))) == []
        refused = [
            record.getMessage()
            for record in caplog.records
            if "verdict unaffected" in record.getMessage()
        ]
        # Once per phase boundary: the survey is dispatched at all six.
        assert len(refused) == len(Phase)
        said = "\n".join(record.getMessage() for record in caplog.records)
        assert f"returned {word}, a test method's verdict" in said
        assert "a survey returns the observation to publish, or None" in said
        assert "not JSON serializable" not in said

    @pytest.mark.parametrize(("returned", "word"), _MISPLACED)
    async def test_an_audit_that_returns_one_fails_the_run_as_the_authors_bug(
        self, tmp_path: Path, returned: object, word: str
    ) -> None:
        suite = _Watched(name="rack", slot=Slot.AUDIT, returned=returned)

        result = await suite.run(env={"HILT_ARTIFACT_ROOT": str(tmp_path)})

        # Never Skipped and never ignored: the audit's publication failed, and a
        # failure in an audit cancels the claim under it and becomes the verdict.
        assert result.state is State.FAIL
        assert result.slot is Slot.AUDIT
        assert result.skip_reason is None
        assert isinstance(result.failure, ContractViolation)
        message = result.failure.fail_message
        assert f"audit hook #1 dispatch #1 returned {word}, a test method's verdict" in message
        assert "raises TestFailure to fail the run" in message
        assert "not JSON serializable" not in message
        assert result.to_json()["failure"]["bug"] is True
        assert suite.calls == ["claim cancelled", "cleanup"]
        assert await asyncio.to_thread(lambda: list(tmp_path.rglob("*.artifact"))) == []


class _Bridge(TestComponent):
    """A suite whose ``configure`` return and whose claims' verdict are scripted."""

    def __init__(self, *, name: str, configured: object, verdict: Verdict = PASS) -> None:
        super().__init__(name=name)
        self._configured = configured
        self._verdict = verdict
        self._calls: list[str] = []
        self._ctx_at_cleanup: dict[str, Any] = {}
        self.use_survey(self._survey)

    @property
    def calls(self) -> list[str]:
        return self._calls

    @property
    def ctx_at_cleanup(self) -> dict[str, Any]:
        return self._ctx_at_cleanup

    async def configure(self, utils: TestUtils) -> dict[str, Any]:
        self._calls.append("configure")
        return self._configured  # pyright: ignore[reportReturnType]

    def build_suite(self) -> TestComponent:
        return self.sequence([self.test("erase", self._claim), self.test("write", self._claim)])

    async def _claim(self, utils: TestUtils) -> Verdict:
        self._calls.append("claim")
        return self._verdict

    async def _survey(self, utils: TestUtils) -> object:
        self._calls.append("survey")
        return {}

    async def cleanup(self, utils: TestUtils) -> None:
        self._calls.append("cleanup")
        self._ctx_at_cleanup.update(utils.ctx)


class TestConfigureReturnsContextAndNothingElse:
    """Ty's ruling on !241: a suite is not skipped from ``configure()``.

    Skipped is a verdict, and a verdict is returned by a test method. ``configure()``
    returns the context, so a verdict from it is the author's bug whichever verdict
    it is, and the report says where a skip belongs.
    """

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
            (SKIPPED(_NO_BRIDGE), "SKIPPED, a test method's verdict"),
            (SKIPPED, "SKIPPED, a test method's verdict"),
            (PASS, "PASS, a test method's verdict"),
            (PASS({"image": "bridge-2.4.bin"}), "PASS, a test method's verdict"),
            (None, "None"),
            ("bridge-2.4.bin", "a str"),
            ([("image", "bridge-2.4.bin")], "a list"),
        ],
    )
    async def test_anything_that_is_not_a_mapping_is_the_authors_bug(
        self, configured: object, named: str
    ) -> None:
        suite = _Bridge(name="bridge", configured=configured)

        result = await suite.run()

        assert result.state is State.FAIL
        assert result.skip_reason is None
        assert isinstance(result.failure, ContractViolation)
        assert result.failure.to_json()["bug"] is True
        assert (
            f"configure returned {named}; configure() returns the context its tests "
            "read (a mapping), nothing else"
        ) in str(result.failure)
        assert "claim" not in suite.calls
        assert suite.ctx_at_cleanup == {}

    @pytest.mark.parametrize("skip", [SKIPPED(_NO_BRIDGE), SKIPPED])
    async def test_a_skip_from_configure_is_told_where_it_belongs(self, skip: object) -> None:
        # The author who writes this wants the suite skipped. Told only that a mapping
        # was expected, they would go looking for another way to do it.
        result = await _Bridge(name="bridge", configured=skip).run()

        assert str(result.failure).endswith(
            'A suite is not skipped from configure(): return SKIPPED("why") from the '
            "test method whose claim this unit does not need"
        )

    async def test_the_refused_suite_is_torn_down_as_after_any_failed_configure(self) -> None:
        # A refused skip shortens nothing a failed configure does not: both surveys
        # around cleanup still fire, and the claims stay declared and never run.
        suite = _Bridge(name="bridge", configured=SKIPPED(_NO_BRIDGE))

        result = await suite.run()

        assert suite.calls == ["survey", "configure", "survey", "cleanup", "survey"]
        composition = _root(result.summary_tree)
        assert composition.state is None
        assert [(child.name, child.state) for child in composition.children] == [
            ("erase", None),
            ("write", None),
        ]

    async def test_the_refusal_names_the_kind_and_never_the_value(self) -> None:
        # The value may be a credential the run has not registered.
        result = await _Bridge(name="bridge", configured="hunter2").run()

        assert "hunter2" not in str(result.failure)


class TestAComponentWhoseEveryClaimSkipped:
    """How a whole component comes to read Skipped: each of its claims said so."""

    async def test_the_component_reads_skipped_with_the_first_claims_reason(self) -> None:
        suite = _Bridge(name="bridge", configured={}, verdict=SKIPPED(_NO_BRIDGE))

        result = await suite.run()

        assert result.state is State.SKIPPED
        assert result.skip_reason == _NO_BRIDGE
        assert result.failure is None
        # Each claim ran and answered for itself, so no row is left pending.
        assert [child.state for child in _root(result.summary_tree).children] == [
            State.SKIPPED,
            State.SKIPPED,
        ]
        assert suite.calls.count("claim") == 2

    async def test_it_does_not_stop_the_sequence_it_sits_in(self) -> None:
        class Unit(TestComponent):
            def __init__(self, *, name: str) -> None:
                super().__init__(name=name)
                self._bridge = _Bridge(name="bridge", configured={}, verdict=SKIPPED(_NO_BRIDGE))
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
        # A skipped claim is a claim that ran, inside a suite that ran, so no survey
        # phase is passed over on its account.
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
