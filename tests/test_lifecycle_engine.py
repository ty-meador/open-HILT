"""The framework-owned configure, suite, and cleanup lifecycle."""

import asyncio

import pytest

from hilt import (
    PASS,
    ContractViolation,
    ExternalIntegrationFailure,
    TestComponent,
    TestFailure,
    TestUtils,
    Verdict,
)
from hilt.lifecycle import State


class TestLifecycleOrder:
    async def test_configure_context_reaches_suite_and_cleanup_in_order(self) -> None:
        calls: list[tuple[str, dict[str, object]]] = []

        class Suite(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                calls.append(("configure", dict(utils.ctx)))
                return {"serial": "SN-0042", "station": "west"}

            def build_suite(self) -> TestComponent:
                calls.append(("build_suite", {}))
                return self.test("claim", self._claim)

            async def _claim(self, utils: TestUtils) -> Verdict:
                calls.append(("test", dict(utils.ctx)))
                return PASS

            async def cleanup(self, utils: TestUtils) -> None:
                calls.append(("cleanup", dict(utils.ctx)))

        utils = TestUtils(ctx={"station": "east"})

        outcome = await Suite(name="rack").main(utils)

        assert outcome.state is State.PASS
        assert utils.ctx == {"serial": "SN-0042", "station": "west"}
        assert calls == [
            ("configure", {"station": "east"}),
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

            async def _claim(self, utils: TestUtils) -> Verdict:
                calls.append("test")
                return PASS

            async def cleanup(self, utils: TestUtils) -> None:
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

    async def test_failed_setup_cannot_borrow_a_childs_earlier_verdict(self) -> None:
        class Probe(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.test("voltage", self._voltage)

            async def _voltage(self, utils: TestUtils) -> Verdict:
                return PASS

        probe = Probe(name="probe")
        assert (await probe.run()).state is State.PASS

        class Rack(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                raise TestFailure("fixture unavailable")

            def build_suite(self) -> TestComponent:
                return self.sequence("checks", [probe])

        result = await Rack(name="rack").run()
        (checks,) = result.summary_tree.children
        (device,) = checks.children
        (claim,) = device.children
        assert result.state is State.FAIL
        assert [node.state for node in (checks, device, claim)] == [None, None, None]
        assert all(node.log_path is None for node in (checks, device, claim))

    @pytest.mark.parametrize("error_type", [ValueError, TestFailure])
    async def test_plain_configure_error_survives_an_invalid_declaration(
        self, error_type: type[Exception], caplog: pytest.LogCaptureFixture
    ) -> None:
        calls: list[str] = []

        class Suite(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                raise ValueError("malformed readiness probe")

            def build_suite(self) -> TestComponent:
                raise error_type("invalid claim table")

            async def cleanup(self, utils: TestUtils) -> None:
                calls.append("cleanup")

        outcome = await Suite(name="rack").main(TestUtils())

        assert outcome.state is State.FAIL
        assert isinstance(outcome.failure, ContractViolation)
        assert isinstance(outcome.failure.cause, ValueError)
        assert str(outcome.failure.cause) == "malformed readiness probe"
        assert outcome.summary_tree.children == ()
        assert "invalid claim table" in caplog.text
        assert ("in build_suite" in caplog.text) is (error_type is ValueError)
        assert calls == ["cleanup"]


class TestCleanupGuarantee:
    async def test_test_failure_still_reaches_cleanup(self) -> None:
        calls: list[str] = []
        failed_check = TestFailure("firmware revision mismatch")

        class Suite(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _claim(self, utils: TestUtils) -> Verdict:
                raise failed_check

            async def cleanup(self, utils: TestUtils) -> None:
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

            async def _claim(self, utils: TestUtils) -> Verdict:
                calls.append("test")
                raise abort

            async def cleanup(self, utils: TestUtils) -> None:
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

            async def _claim(self, utils: TestUtils) -> Verdict:
                return PASS

            async def cleanup(self, utils: TestUtils) -> None:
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

            async def _claim(self, utils: TestUtils) -> Verdict:
                calls.append("test")
                return PASS

            async def cleanup(self, utils: TestUtils) -> None:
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

            async def _claim(self, utils: TestUtils) -> Verdict:
                calls.append("test-started")
                test_started.set()
                await asyncio.Event().wait()
                return PASS

            async def cleanup(self, utils: TestUtils) -> None:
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

            async def _claim(self, utils: TestUtils) -> Verdict:
                return PASS

            async def cleanup(self, utils: TestUtils) -> None:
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
    """Pinned decision from the !17 review: build_suite runs outside any child boundary.

    A plain exception raised there escapes main raw. Classification of composition-time
    errors is deferred to the tier-2 checks (#12, #13).
    """

    async def test_plain_build_suite_error_escapes_raw_but_still_cleans_up(self) -> None:
        calls: list[str] = []

        class Suite(TestComponent):
            def build_suite(self) -> TestComponent:
                raise ValueError("composition table is malformed")

            async def cleanup(self, utils: TestUtils) -> None:
                calls.append("cleanup")

        with pytest.raises(ValueError, match="composition table is malformed"):
            await Suite(name="rack").main(TestUtils())

        assert calls == ["cleanup"]
