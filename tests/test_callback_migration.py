"""Verdicts that must survive the change from 1.x to 2.0.0 callback dispatch."""

import functools
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

import pytest

from hilt import PASS, TestComponent, TestFailure
from hilt.errors import CallbackSignatureError
from hilt.lifecycle import State

if TYPE_CHECKING:
    from hilt import TestUtils, Verdict


class TestCallbackMigration:
    async def test_claim_runs_with_type_only_imports(self) -> None:
        class Fixture(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.test("route", self._route)

            async def _route(self, ctx: object, utils: TestUtils) -> Verdict:
                if utils.exec_route == "local":
                    return PASS
                raise TestFailure("expected the fixture to run locally")

        assert (await Fixture(name="station").run()).state is State.PASS

    def test_type_only_verdict_still_identifies_a_synchronous_claim(self) -> None:
        with pytest.raises(TypeError, match=r"Fixture\._route must be defined with async def"):

            class Fixture(TestComponent):  # pyright: ignore[reportUnusedClass]
                def _route(self, ctx: object, utils: TestUtils) -> Verdict:
                    return PASS

    def test_unconfirmed_fixture_cannot_pass_when_a_framework_argument_is_added(self) -> None:
        class Fixture(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.test("fixture ready", self._ready)

            # This is deliberately the 1.x signature. A second framework argument
            # would bind to the author's readiness flag and make the claim pass.
            async def _ready(self, utils: TestUtils, confirmed: bool = False) -> Verdict:
                if confirmed:
                    return PASS
                raise TestFailure("fixture readiness was never confirmed")

        with pytest.raises(CallbackSignatureError) as refused:
            Fixture(name="station").build_suite()
        detail = refused.value.detail
        assert "Fixture._ready" in detail
        assert "self.test" in detail
        assert "`confirmed` would receive the services object" in detail
        assert "def _ready(self, ctx, utils, *, confirmed=False)" in detail

    async def _plain(self, ctx: object, utils: object) -> Verdict:
        return PASS

    async def _optional(self, ctx: object, utils: object, n: int = 1) -> Verdict:
        return PASS

    async def _rest(self, ctx: object, utils: object, *rest: int) -> Verdict:
        return PASS

    async def _required(self, ctx: object, utils: object, n: int) -> Verdict:
        return PASS

    async def _keyword(self, ctx: object, utils: object, *, n: int = 1) -> Verdict:
        return PASS

    async def _posonly(self, a: object, b: object, /) -> Verdict:
        return PASS

    @pytest.mark.parametrize(
        ("name", "args", "kwargs"),
        [
            ("_plain", (), {}),
            ("_optional", (), {}),
            ("_rest", (), {}),
            ("_required", (5,), {}),
            ("_optional", (), {"n": 5}),
            ("_keyword", (), {"n": 5}),
            ("_posonly", (), {}),
        ],
    )
    async def test_unambiguous_call_dispatches(
        self, name: str, args: tuple[int, ...], kwargs: dict[str, int]
    ) -> None:
        callback: Callable[..., Awaitable[Verdict]] = getattr(self, name)
        leaf = TestComponent(name="rack").test("fixture", callback, *args, **kwargs)
        assert (await leaf.run()).state is State.PASS

    def test_wrapped_signature_is_preserved(self) -> None:
        @functools.wraps(self._plain)
        async def wrapper(*args: object, **kwargs: object) -> Verdict:
            return PASS

        TestComponent(name="rack").test("fixture", wrapper)

    @pytest.mark.parametrize(
        ("name", "remedy"),
        [
            ("_optional", "pass `n` by keyword"),
            ("_rest", "keyword-only"),
        ],
    )
    def test_ambiguous_positional_input_names_its_remedy(self, name: str, remedy: str) -> None:
        with pytest.raises(CallbackSignatureError) as refused:
            TestComponent(name="rack").test("fixture", getattr(self, name), 5)
        detail = refused.value.detail
        assert name in detail
        assert "self.test" in detail
        assert "`utils` would receive the services object" in detail
        assert remedy in detail

    def test_unwrapped_decorator_names_wraps(self) -> None:
        async def wrapper(*args: object, **kwargs: object) -> Verdict:
            return PASS

        with pytest.raises(CallbackSignatureError) as refused:
            TestComponent(name="rack").test("fixture", wrapper)
        detail = refused.value.detail
        assert wrapper.__qualname__ in detail
        assert "self.test" in detail
        assert "`*args` would receive the services object" in detail
        assert "functools.wraps" in detail

    def test_other_overlapping_shape_names_both_bindings(self) -> None:
        async def variadic(first: object, *values: object) -> Verdict:
            return PASS

        with pytest.raises(CallbackSignatureError) as refused:
            TestComponent(name="rack").test("fixture", variadic)
        detail = refused.value.detail
        assert variadic.__qualname__ in detail
        assert "`*values` would receive the services object" in detail
        assert "1.x fills (first) and 2.0.0 fills (first, values)" in detail

    def test_optional_positional_only_input_needs_a_keyword_only_parameter(self) -> None:
        async def positional(ctx: object, utils: object, n: int = 1, /) -> Verdict:
            return PASS

        with pytest.raises(CallbackSignatureError, match="declare `n` keyword-only"):
            TestComponent(name="rack").test("fixture", positional, 5)

    def test_ambiguous_cleanup_is_refused_at_class_definition(self) -> None:
        with pytest.raises(CallbackSignatureError) as refused:

            class Fixture(TestComponent):  # pyright: ignore[reportUnusedClass]
                async def cleanup(self, utils: object, confirmed: bool = False) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
                    pass

        assert "cleanup at class definition" in refused.value.detail
        assert "Fixture.cleanup" in refused.value.detail
        assert "`confirmed` would receive the services object" in refused.value.detail
        assert "def cleanup(self, ctx, utils, *, confirmed=False)" in refused.value.detail

    @pytest.mark.parametrize("kind", ["survey", "audit"])
    def test_hook_refusal_names_the_flag_and_remedy(self, kind: str) -> None:
        class Fixture(TestComponent):
            def __init__(self) -> None:
                super().__init__(name="fixture")
                if kind == "survey":
                    self.use_survey(self._ready)
                else:
                    self.use_audit(fn=self._ready, interval=1)

            async def _ready(self, utils: object, confirmed: bool = False) -> None:
                pass

            def build_suite(self) -> TestComponent:
                raise AssertionError("registration must refuse the callback during construction")

        with pytest.raises(CallbackSignatureError) as refused:
            Fixture()
        assert f"use_{kind} callback" in refused.value.detail
        assert "Fixture._ready" in refused.value.detail
        assert "`confirmed` would receive the services object" in refused.value.detail
        assert "def _ready(self, ctx, utils, *, confirmed=False)" in refused.value.detail

    def test_every_optional_positional_input_must_move_to_a_keyword(self) -> None:
        async def probe(ctx: object, utils: object, n: int = 1, m: int = 2) -> Verdict:
            return PASS

        suite = TestComponent(name="rack")
        with pytest.raises(CallbackSignatureError, match="pass `n`, `m` by keyword"):
            suite.test("fixture", probe, 4, 5)
        suite.test("fixture", probe, n=4, m=5)
