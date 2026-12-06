"""The framework-owned configure, suite, and cleanup lifecycle."""

import asyncio
from collections.abc import Mapping
from typing import Any

import pytest

from hilt import (
    PASS,
    AfterEachContext,
    BeforeEachContext,
    ContractViolation,
    ExternalIntegrationFailure,
    TestComponent,
    TestFailure,
    TestUtils,
    Verdict,
)
from hilt.inspector_run import SavedRun, SavedRunReader
from hilt.lifecycle import State


class _BreaksAfterEntry(TestComponent):
    """A declared suite that composes for the walk at run entry and raises when asked again.

    A declaration that always raises is refused at entry and never reaches configure
    (issue #171). The settlement tests below pin the other case: a declaration that
    broke once the run was under way, as one that reads state its own setup changed
    can. ``hilt/pure-build-suite`` flags such a suite, and the lifecycle still has to
    settle it without losing the original cause. ``calls`` is shared by every instance
    a test constructs, because a parent composes its children afresh each time.
    """

    def __init__(self, *, name: str, error: Exception, calls: list[str]) -> None:
        super().__init__(name=name)
        self.error = error
        self.calls = calls

    def build_suite(self) -> TestComponent:
        self.calls.append("declare")
        if self.calls.count("declare") == 1:
            return self.test("claim", self._claim)
        raise self.error

    async def _claim(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
        return PASS


class TestLifecycleOrder:
    async def test_configure_context_reaches_suite_and_cleanup_in_order(self) -> None:
        calls: list[tuple[str, dict[str, object]]] = []

        class Suite(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                assert not hasattr(utils, "ctx")
                calls.append(("configure", {}))
                return {"serial": "SN-0042", "station": "west"}

            def build_suite(self) -> TestComponent:
                calls.append(("build_suite", {}))
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
                calls.append(("test", dict(ctx)))
                return PASS

            async def cleanup(self, ctx: Mapping[str, Any], utils: TestUtils) -> None:
                calls.append(("cleanup", dict(ctx)))

        utils = TestUtils(ctx={"station": "east"})

        outcome = await Suite(name="rack").main(utils)

        assert outcome.state is State.PASS
        assert outcome.run_data == {"measurements": [], "serial": "SN-0042", "station": "west"}
        assert calls == [
            # The declaration is composed once at entry, so a malformed one is refused
            # before any configure (issue #171). The lifecycle's order follows.
            ("build_suite", {}),
            ("configure", {}),
            ("build_suite", {}),
            ("test", {"serial": "SN-0042", "station": "west"}),
            ("cleanup", {"serial": "SN-0042", "station": "west"}),
        ]

    async def test_configure_failure_records_pending_claim_and_still_cleans_up(self) -> None:
        calls: list[str] = []
        readiness = TestFailure("device did not reach a testable state")

        class Suite(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                calls.append("configure")
                raise readiness

            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                calls.append("test")
                return PASS

            async def cleanup(self, ctx: Mapping[str, object], utils: TestUtils) -> None:
                calls.append("cleanup")

        outcome = await Suite(name="rack").main(TestUtils())

        assert outcome.state is State.FAIL
        assert outcome.failure is readiness
        assert calls == ["configure", "cleanup"]
        (claim,) = outcome.summary_tree.children
        assert (claim.name, claim.state, claim.failure, claim.log_path) == (
            "claim",
            None,
            None,
            None,
        )

    @pytest.mark.parametrize("stop", ["failure", "timeout", "before_each"])
    async def test_interrupted_setup_cannot_borrow_a_childs_earlier_verdict(
        self, stop: str
    ) -> None:
        class Probe(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.test("voltage", self._voltage)

            async def _voltage(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                return PASS

        probe = Probe(name="probe")
        assert (await probe.run()).state is State.PASS

        class Rack(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                if stop == "timeout":
                    await asyncio.Event().wait()
                raise TestFailure("fixture unavailable")

            def build_suite(self) -> TestComponent:
                return self.sequence("checks", [probe])

        cause = RuntimeError("station offline")
        completed: list[AfterEachContext] = []

        async def before_each(ctx: BeforeEachContext) -> None:
            if stop == "before_each":
                raise cause

        async def after_each(ctx: AfterEachContext) -> None:
            completed.append(ctx)

        result = await Rack(name="rack").run(
            before_each=before_each,
            after_each=after_each,
            fail_after=0.03 if stop == "timeout" else None,
        )
        assert len(completed) == 1
        assert completed[0].result.summary_tree == result.summary_tree
        if stop == "before_each":
            assert result.state is State.ABORTED
            assert isinstance(result.failure, ExternalIntegrationFailure)
            assert result.failure.cause is cause
        else:
            assert result.state is State.FAIL
        assert (result.timeout is not None) is (stop == "timeout")
        (checks,) = result.summary_tree.children
        (device,) = checks.children
        (claim,) = device.children
        assert [node.state for node in (checks, device, claim)] == [None, None, None]
        assert all(node.log_path is None for node in (checks, device, claim))

    async def test_partial_sequence_timeout_keeps_only_this_runs_probe_readings(self) -> None:
        class Probe(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.test("voltage", self._read)

            async def _read(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                return PASS({"volts": 3.3})

        first = Probe(name="first")
        last = Probe(name="last")
        assert (await last.run()).state is State.PASS

        class Rack(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.sequence(
                    "checks", [first, self.test("wait", self._wait), first, last], fail_after=0.2
                )

            async def _wait(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                await asyncio.Event().wait()
                return PASS

        result = await Rack(name="rack").run()
        assert result.state is State.FAIL
        assert result.timeout is not None
        (checks,) = result.summary_tree.children
        completed, interrupted, repeated, previous_run = checks.children
        assert completed.state is State.PASS
        assert completed.log_path is not None
        assert completed.children[0].evidence == {"volts": 3.3}
        assert interrupted.state is State.FAIL
        assert interrupted.timeout == result.timeout
        assert (completed.name, repeated.name, previous_run.name) == ("first", "first", "last")
        for pending in (repeated, previous_run):
            assert pending.state is None
            assert pending.log_path is None
            assert pending.children[0].state is None
            assert pending.children[0].evidence is None

    @pytest.mark.parametrize("error_type", [ValueError, TestFailure])
    async def test_plain_configure_error_survives_an_invalid_declaration(
        self, error_type: type[Exception], caplog: pytest.LogCaptureFixture
    ) -> None:
        calls: list[str] = []

        class Suite(_BreaksAfterEntry):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                raise ValueError("malformed readiness probe")

            async def cleanup(self, ctx: Mapping[str, object], utils: TestUtils) -> None:
                calls.append("cleanup")

        suite = Suite(name="rack", error=error_type("invalid claim table"), calls=calls)
        outcome = await suite.main(TestUtils())

        assert outcome.state is State.FAIL
        assert isinstance(outcome.failure, ContractViolation)
        assert isinstance(outcome.failure.cause, ValueError)
        assert str(outcome.failure.cause) == "malformed readiness probe"
        assert outcome.summary_tree.children == ()
        assert "invalid claim table" in caplog.text
        assert ("in build_suite" in caplog.text) is (error_type is ValueError)
        assert calls == ["declare", "cleanup", "declare"]

    @pytest.mark.parametrize("stop", ["timeout", "before_each"])
    async def test_invalid_declaration_preserves_the_timeout_or_halt(
        self, stop: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        calls: list[str] = []

        class Rack(_BreaksAfterEntry):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                await asyncio.Event().wait()
                return {}

            async def cleanup(self, ctx: Mapping[str, object], utils: TestUtils) -> None:
                calls.append("cleanup")

        async def before_each(ctx: BeforeEachContext) -> None:
            if stop == "before_each":
                raise RuntimeError("station offline")

        async def after_each(ctx: AfterEachContext) -> None:
            calls.append("after_each")

        rack = Rack(name="rack", error=ValueError("invalid claim table"), calls=calls)
        result = await rack.run(fail_after=0.03, before_each=before_each, after_each=after_each)
        if stop == "timeout":
            assert result.state is State.FAIL
            assert result.timeout is not None
            assert calls == ["declare", "cleanup", "declare", "after_each"]
        else:
            assert result.state is State.ABORTED
            assert isinstance(result.failure, ExternalIntegrationFailure)
            assert result.failure.hook == "before_each"
            assert calls == ["declare", "declare", "after_each"]
        assert result.summary_tree.children == ()
        assert "invalid claim table" in caplog.text
        assert "in build_suite" in caplog.text

    async def test_halt_preserves_settled_evidence_beside_a_broken_pending_declaration(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        declared: list[str] = []
        unreadable = ValueError("unreadable fixture declaration")

        class Rack(TestComponent):
            def build_suite(self) -> TestComponent:
                voltage = self.test("voltage", self._voltage)
                fixture = _BreaksAfterEntry(name="fixture", error=unreadable, calls=declared)
                return self.sequence(
                    "checks", [voltage, self.sequence("second sample", [voltage]), fixture]
                )

            async def _voltage(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                return PASS({"volts": 3.3})

        async def before_each(ctx: BeforeEachContext) -> None:
            if ctx.name == "second sample":
                raise RuntimeError("station offline")

        rack = Rack(name="rack")
        result = await rack.run(before_each=before_each, allow_unpaired_hooks=True)
        assert isinstance(result.failure, ExternalIntegrationFailure)
        assert "unreadable fixture declaration" in caplog.text
        assert rack.log_path is not None
        saved = await SavedRunReader().read(rack.log_path.parent.parent / "result.json")
        assert isinstance(saved, SavedRun)
        assert [(row.record["name"], row.state) for row in saved.tree.rows] == [
            ("rack", "Aborted"),
            ("checks", "Aborted"),
            ("voltage", "Pass"),
            ("second sample", "Aborted"),
            ("voltage", None),
            ("fixture", None),
        ]
        assert saved.tree.rows[2].record["evidence"] == {"volts": 3.3}
        assert saved.tree.rows[4].record["evidence"] is None
        assert saved.tree.rows[5].record["log_path"] is None


class TestCleanupGuarantee:
    async def test_test_failure_still_reaches_cleanup(self) -> None:
        calls: list[str] = []
        failed_check = TestFailure("firmware revision mismatch")

        class Suite(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                raise failed_check

            async def cleanup(self, ctx: Mapping[str, object], utils: TestUtils) -> None:
                calls.append("cleanup")

        outcome = await Suite(name="rack").main(TestUtils())

        assert outcome.state is State.FAIL
        assert outcome.failure is failed_check
        assert calls == ["cleanup"]

    async def test_run_abort_still_reaches_cleanup(self) -> None:
        calls: list[str] = []
        abort = ExternalIntegrationFailure(
            "before_each", RuntimeError("shop-floor database refused the record")
        )

        class Suite(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                calls.append("test")
                raise abort

            async def cleanup(self, ctx: Mapping[str, object], utils: TestUtils) -> None:
                calls.append("cleanup")

        outcome = await Suite(name="rack").main(TestUtils())

        assert outcome.state is State.ABORTED
        assert outcome.failure is abort
        assert calls == ["test", "cleanup"]

    async def test_cleanup_error_is_logged_and_does_not_mask_the_verdict(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        class Suite(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                return PASS

            async def cleanup(self, ctx: Mapping[str, object], utils: TestUtils) -> None:
                raise RuntimeError("relay refused neutral state")

        with caplog.at_level("ERROR", logger="hilt"):
            outcome = await Suite(name="rack").main(TestUtils())

        assert outcome.state is State.PASS
        messages = [record.getMessage() for record in caplog.records]
        assert "cleanup failed (verdict unaffected)" in messages[0]
        assert "CONTRACT VIOLATION IN rack" in messages[0]
        # One event: the swallow line, then the traceback that says where (#167).
        assert messages[1] == "Traceback (most recent call last):"
        assert messages[2].endswith(", in cleanup")
        assert messages[-1] == "RuntimeError: relay refused neutral state"
        assert sum("verdict unaffected" in message for message in messages) == 1

    async def test_cancellation_waits_for_shielded_cleanup(self) -> None:
        cleanup_started = asyncio.Event()
        cleanup_release = asyncio.Event()
        calls: list[str] = []

        class Suite(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                calls.append("test")
                return PASS

            async def cleanup(self, ctx: Mapping[str, object], utils: TestUtils) -> None:
                calls.append("cleanup-started")
                cleanup_started.set()
                await cleanup_release.wait()
                calls.append("cleanup-finished")

        running = asyncio.create_task(Suite(name="rack").main(TestUtils()))
        await cleanup_started.wait()

        running.cancel()
        await asyncio.sleep(0)

        assert not running.done()
        cleanup_release.set()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert calls == ["test", "cleanup-started", "cleanup-finished"]

    async def test_second_cancellation_still_waits_for_cleanup(self) -> None:
        test_started = asyncio.Event()
        cleanup_started = asyncio.Event()
        cleanup_release = asyncio.Event()
        calls: list[str] = []

        class Suite(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                calls.append("test-started")
                test_started.set()
                await asyncio.Event().wait()
                return PASS

            async def cleanup(self, ctx: Mapping[str, object], utils: TestUtils) -> None:
                calls.append("cleanup-started")
                cleanup_started.set()
                await cleanup_release.wait()
                calls.append("cleanup-finished")

        running = asyncio.create_task(Suite(name="rack").main(TestUtils()))
        await test_started.wait()

        # The first cancellation aborts active work and enters finalization.
        running.cancel()
        await cleanup_started.wait()

        # A repeated cancellation must not orphan cleanup in flight.
        running.cancel()
        await asyncio.sleep(0)

        assert not running.done()
        cleanup_release.set()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert calls == ["test-started", "cleanup-started", "cleanup-finished"]

    async def test_cancellation_is_re_raised_after_cleanup_reaches_its_timeout(
        self,
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        cleanup_started = asyncio.Event()
        cleanup_cancelled = asyncio.Event()

        class Suite(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                return PASS

            async def cleanup(self, ctx: Mapping[str, object], utils: TestUtils) -> None:
                cleanup_started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cleanup_cancelled.set()

        monkeypatch.setattr("hilt.base._FINALIZATION_TIMEOUT_SECONDS", 0.01)
        running = asyncio.create_task(Suite(name="rack").main(TestUtils()))
        await cleanup_started.wait()
        running.cancel()

        with (
            caplog.at_level("ERROR", logger="hilt"),
            pytest.raises(asyncio.CancelledError),
        ):
            await running

        await cleanup_cancelled.wait()
        assert len(caplog.records) == 1
        assert "cleanup failed (verdict unaffected)" in caplog.records[0].getMessage()
        assert "CONTRACT VIOLATION IN rack" in caplog.records[0].getMessage()
        assert (
            "cleanup exceeded its 0.01-second finalization timeout; "
            "return from cleanup within the evidence budget" in caplog.records[0].getMessage()
        )
        assert "{operation}" not in caplog.records[0].getMessage()


class TestBuildSuiteClassification:
    """What a plain exception out of ``build_suite`` becomes depends on what has run.

    A declared suite is composed at run entry (issue #171). Nothing has run, so there
    is no verdict to give and the exception leaves ``main`` as raised. A suite that
    composes from ctx composes after its configure, with the bench in use. Ty's ruling
    on #184 replaces the !17 decision for that case: the composition runs inside the
    child boundary and the node settles Fail as a failed setup does.
    """

    async def test_plain_build_suite_error_escapes_raw_before_anything_is_configured(
        self,
    ) -> None:
        calls: list[str] = []

        class Suite(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                calls.append("configure")
                return {}

            def build_suite(self) -> TestComponent:
                raise ValueError("composition table is malformed")

            async def cleanup(self, ctx: Mapping[str, object], utils: TestUtils) -> None:
                calls.append("cleanup")

        with pytest.raises(ValueError, match="composition table is malformed"):
            await Suite(name="rack").main(TestUtils())

        # Nothing was configured, so there is nothing for cleanup to restore.
        assert calls == []

    async def test_plain_ctx_form_build_suite_error_settles_fail_as_a_bug_and_cleans_up(
        self,
    ) -> None:
        calls: list[str] = []

        class Suite(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                calls.append("configure")
                return {}

            def build_suite(self, ctx: Mapping[str, object]) -> TestComponent:
                raise ValueError("composition table is malformed")

            async def cleanup(self, ctx: Mapping[str, object], utils: TestUtils) -> None:
                calls.append("cleanup")

        result = await Suite(name="rack").main(TestUtils())

        assert result.state is State.FAIL
        assert isinstance(result.failure, ContractViolation)
        assert result.failure.is_bug
        assert "ValueError escaped the node: composition table is malformed" in str(result.failure)
        assert calls == ["configure", "cleanup"]

    async def test_a_test_failure_raised_while_composing_is_the_authors_verdict(self) -> None:
        class Suite(TestComponent):
            def build_suite(self, ctx: Mapping[str, object]) -> TestComponent:
                raise TestFailure("no procedure exists for this board revision")

        result = await Suite(name="rack").main(TestUtils())

        # Composition is held to configure's policy, and configure signals a verdict
        # with TestFailure. The author said Fail, so it is not flagged a bug.
        assert result.state is State.FAIL
        assert type(result.failure) is TestFailure
