"""The public TestComponent atom and its framework-owned execution path."""

from collections.abc import Mapping
from typing import Any, Protocol, TypedDict, cast

import pytest

import hilt
from hilt import PASS, ContractViolation, TestComponent, TestUtils, Verdict
from hilt.lifecycle import State
from hilt.utils import node_runtime


class _ScopedLogRecord(Protocol):
    hilt_scope: tuple[str, ...]


class TestTestComponentPublicSurface:
    def test_test_component_is_the_single_public_node_class(self) -> None:
        assert hilt.TestComponent is TestComponent
        assert "TestComponent" in hilt.__all__
        assert not hasattr(hilt, "_Test")

    def test_main_cannot_be_overridden(self) -> None:
        with pytest.raises(TypeError, match=r"main.*framework-owned"):

            class OverridesMain(TestComponent):  # pyright: ignore[reportUnusedClass]
                async def main(  # pyright: ignore[reportIncompatibleMethodOverride]
                    self, ctx: Mapping[str, object], utils: TestUtils
                ) -> Verdict:
                    return PASS

    def test_a_fresh_node_owns_a_timeline_and_has_nothing_to_report_yet(self) -> None:
        node = TestComponent(name="rack")

        # The constructor's documented defaults: a node owns its timeline unless a
        # composer rolls it up, and before a run there is no log path and no context,
        # only the reserved measurements slot every run_data record carries.
        assert node.discrete_log_file is True
        assert node.log_path is None
        assert node.run_data == {"measurements": []}


class TestTestComponentImmutability:
    def test_subclass_constructor_can_finish_before_instance_freezes(self) -> None:
        class Device(TestComponent):
            def __init__(self, *, name: str, serial: str) -> None:
                super().__init__(name=name)
                self.serial = serial

            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, object], utils: object) -> Verdict:
                return PASS

        device = Device(name="dut", serial="abc123")

        assert device.name == "dut"
        assert device.serial == "abc123"
        with pytest.raises(AttributeError, match="Device is immutable after construction"):
            device.serial = "changed"
        with pytest.raises(AttributeError, match="Device is immutable after construction"):
            del device.serial

    def test_construction_may_take_back_an_attribute_before_the_freeze(self) -> None:
        class Device(TestComponent):
            def __init__(self, *, name: str) -> None:
                super().__init__(name=name)
                # Scratch state is a constructor's business; the freeze only applies
                # once the most-derived constructor has returned.
                self.scratch = object()
                del self.scratch

            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, object], utils: object) -> Verdict:
                return PASS

        assert not hasattr(Device(name="dut"), "scratch")

    def test_framework_has_an_explicit_internal_escape_hatch(self) -> None:
        test = TestComponent(name="evidence")

        object.__setattr__(test, "_name", "settled")

        assert test.name == "settled"


class TestTestComponentMain:
    async def test_bound_verdict_method_reaches_main_only_through_case(self) -> None:
        calls: list[TestUtils] = []

        class Suite(TestComponent):
            def __init__(self, *, name: str) -> None:
                super().__init__(name=name)
                self.calls = calls

            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                self.calls.append(utils)
                return PASS

        marker = TestUtils()

        outcome = await Suite(name="rack").main(marker)

        assert outcome.state is State.PASS
        assert len(calls) == 1
        assert calls[0] is not marker
        assert node_runtime(calls[0]).ctx is node_runtime(marker).ctx

    async def test_instance_cannot_run_twice(self) -> None:
        class Suite(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, object], utils: object) -> Verdict:
                return PASS

        suite = Suite(name="rack")

        outcome = await suite.main(TestUtils())

        assert outcome.state is State.PASS
        with pytest.raises(ContractViolation, match="may run only once"):
            await suite.main(TestUtils())


class TestExecRoutingProvenance:
    async def test_every_executed_node_records_where_its_exec_lands(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        class Suite(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.sequence(
                    "claims",
                    [self.test("first", self._first), self.test("second", self._second)],
                )

            async def _first(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                return PASS

            async def _second(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                return PASS

        with caplog.at_level("INFO", logger="hilt"):
            outcome = await Suite(name="rack").run()

        assert outcome.state is State.PASS
        routing = [
            record for record in caplog.records if record.getMessage().startswith("exec routing:")
        ]
        assert [record.getMessage() for record in routing] == ["exec routing: local"] * 4
        assert [cast("_ScopedLogRecord", record).hilt_scope for record in routing] == [
            ("rack",),
            ("rack", "claims"),
            ("rack", "claims", "first"),
            ("rack", "claims", "second"),
        ]


class TestConfigureReturnTyping:
    """A suite may narrow configure's return with a local TypedDict under pyright strict.

    The override below carries no pyright suppression on purpose: ``make check`` runs
    pyright strict over ``tests/``, so this file type-checking is the proof that the
    framework annotation (``Mapping[str, Any]``) accepts the narrowed return.
    """

    async def test_typed_dict_override_merges_into_ctx_like_a_plain_dict(self) -> None:
        class DeviceContext(TypedDict):
            host: str
            port: int

        seen: dict[str, object] = {}

        class Suite(TestComponent):
            async def configure(self, utils: TestUtils) -> DeviceContext:
                return {"host": "dut", "port": 22}

            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
                seen.update(ctx)
                return PASS

        outcome = await Suite(name="rack").run()

        assert outcome.state is State.PASS
        assert seen["host"] == "dut"
        assert seen["port"] == 22
        assert outcome.run_data["host"] == "dut"
