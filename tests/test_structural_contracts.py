"""Import-time structural enforcement for authored TestComponent subclasses."""

from collections.abc import Mapping

import pytest

from hilt import PASS, ContractViolation, TestComponent, TestUtils, Verdict
from hilt.errors import CallbackSignatureError


def _suite(self: TestComponent) -> TestComponent:
    return self.test("claim", self._claim)  # type: ignore[attr-defined]


async def _replacement(self: TestComponent, ctx: Mapping[str, object], utils: object) -> Verdict:
    return PASS


class TestSealedInternals:
    @pytest.mark.parametrize(
        "method_name",
        [
            "__delattr__",
            "__init_subclass__",
            "__setattr__",
            "test",
            "parallel",
            "main",
            "run",
            "sequence",
            "_run_lifecycle",
            "_run_parallel",
            "_run_sequence",
            "_configure_and_merge_context",
            "_run_cleanup",
            "_safe_cleanup",
            "_safe_survey",
            "use_audit",
            "use_survey",
        ],
    )
    def test_framework_owned_methods_reject_overrides(self, method_name: str) -> None:
        namespace: dict[str, object] = {
            "build_suite": _suite,
            method_name: _replacement,
        }

        with pytest.raises(TypeError, match=rf"{method_name}.*framework-owned"):
            type(f"Overrides_{method_name}", (TestComponent,), namespace)


class TestCoroutineContracts:
    @pytest.mark.parametrize("method_name", ["configure", "cleanup"])
    def test_lifecycle_methods_must_be_coroutines(self, method_name: str) -> None:
        def synchronous(self: TestComponent, utils: object) -> object:
            return {}

        namespace: dict[str, object] = {
            "build_suite": _suite,
            method_name: synchronous,
        }

        with pytest.raises(TypeError, match=rf"{method_name}.*async def"):
            type(f"Synchronous_{method_name}", (TestComponent,), namespace)

    def test_verdict_annotated_test_method_must_be_a_coroutine(self) -> None:
        with pytest.raises(TypeError, match=r"_claim.*async def"):

            class SynchronousClaim(TestComponent):  # pyright: ignore[reportUnusedClass]
                def build_suite(self) -> TestComponent:
                    return self.test(
                        "claim",
                        self._claim,  # pyright: ignore[reportArgumentType]
                    )

                def _claim(self, ctx: Mapping[str, object], utils: object) -> Verdict:
                    return PASS

    def test_a_parameterized_verdict_annotation_is_also_enforced(self) -> None:
        # `Verdict[...]` is a generic alias, not the class; the contract still has to
        # recognize it, or an evidence-carrying method could quietly be synchronous.
        with pytest.raises(TypeError, match=r"_claim.*async def"):

            class SynchronousClaim(TestComponent):  # pyright: ignore[reportUnusedClass]
                def build_suite(self) -> TestComponent:
                    return self.test(
                        "claim",
                        self._claim,  # pyright: ignore[reportArgumentType]
                    )

                def _claim(
                    self, ctx: Mapping[str, object], utils: object
                ) -> Verdict[Mapping[str, object]]:
                    return PASS({})

    @pytest.mark.parametrize(
        "annotation",
        [
            "Verdict",
            "hilt.verdict.Verdict",
            "Verdict[Mapping[str, object]]",
            "hilt.verdict.Verdict[Mapping[str, object]]",
        ],
    )
    def test_deferred_verdict_annotation_is_also_enforced(self, annotation: str) -> None:
        # Under `from __future__ import annotations` the hint is a string. Authors write
        # it bare, qualified, parameterized, or all three; each spelling is the contract.
        def synchronous(self: TestComponent, utils: object) -> object:
            return PASS

        synchronous.__annotations__["return"] = annotation
        namespace: dict[str, object] = {
            "build_suite": _suite,
            "_claim": synchronous,
        }

        with pytest.raises(TypeError, match=r"_claim.*async def"):
            type("SynchronousClaim", (TestComponent,), namespace)

    def test_sync_helper_without_a_verdict_contract_remains_valid(self) -> None:
        class Suite(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            def _label(self) -> str:
                return "claim"

            async def _claim(self, ctx: Mapping[str, object], utils: object) -> Verdict:
                assert self._label() == "claim"
                return PASS

        assert Suite(name="rack").name == "rack"

    def test_specialization_cannot_drop_an_inherited_async_verdict_contract(self) -> None:
        class BaseSuite(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, object], utils: object) -> Verdict:
                return PASS

        with pytest.raises(TypeError, match=r"_claim.*async def"):

            class SynchronousSpecialization(  # pyright: ignore[reportUnusedClass]
                BaseSuite
            ):
                def _claim(  # pyright: ignore[reportIncompatibleMethodOverride]
                    self, ctx: Mapping[str, object], utils: object
                ) -> object:
                    return PASS


class TestBuildSuiteContract:
    def test_build_suite_must_be_implemented_by_an_authored_lineage(self) -> None:
        with pytest.raises(TypeError, match=r"build_suite.*must be overridden"):

            class MissingSuite(TestComponent):  # pyright: ignore[reportUnusedClass]
                pass

    def test_specialization_may_inherit_an_authored_build_suite(self) -> None:
        class BaseSuite(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, object], utils: object) -> Verdict:
                return PASS

        class SpecializedSuite(BaseSuite):
            async def _claim(self, ctx: Mapping[str, object], utils: object) -> Verdict:
                return PASS

        assert SpecializedSuite(name="specialized").name == "specialized"

    def test_build_suite_must_be_a_synchronous_method(self) -> None:
        with pytest.raises(TypeError, match=r"build_suite.*def, not async def"):

            class AsyncSuite(TestComponent):  # pyright: ignore[reportUnusedClass]
                async def build_suite(  # pyright: ignore[reportIncompatibleMethodOverride]
                    self,
                ) -> TestComponent:
                    return self

    def test_build_suite_must_be_a_method(self) -> None:
        with pytest.raises(TypeError, match=r"build_suite.*defined with def"):
            type("DataSuite", (TestComponent,), {"build_suite": object()})


class TestHookRegistrationShape:
    def test_audit_requires_interval_and_function_during_construction(self) -> None:
        class MissingInterval(TestComponent):
            def __init__(self, *, name: str) -> None:
                super().__init__(name=name)
                self.use_audit(  # pyright: ignore[reportCallIssue]
                    fn=self._audit
                )

            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _audit(self, ctx: Mapping[str, object], utils: object) -> object:
                return None

            async def _claim(self, ctx: Mapping[str, object], utils: object) -> Verdict:
                return PASS

        with pytest.raises(TypeError, match="interval"):
            MissingInterval(name="rack")

    def test_registered_hook_functions_must_be_coroutines(self) -> None:
        class SynchronousAudit(TestComponent):
            def __init__(self, *, name: str) -> None:
                super().__init__(name=name)
                self.use_audit(interval=1.0, fn=self._audit)  # type: ignore[arg-type]

            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            def _audit(self, ctx: Mapping[str, object], utils: object) -> object:
                return None

            async def _claim(self, ctx: Mapping[str, object], utils: object) -> Verdict:
                return PASS

        with pytest.raises(TypeError, match=r"audit.*async def"):
            SynchronousAudit(name="rack")

    def test_complete_hooks_register_during_construction(self) -> None:
        class Suite(TestComponent):
            def __init__(self, *, name: str) -> None:
                super().__init__(name=name)
                self.use_survey(self._survey)
                self.use_audit(interval=1.0, fn=self._audit)

            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _survey(self, ctx: Mapping[str, object], utils: object) -> object:
                return None

            async def _audit(self, ctx: Mapping[str, object], utils: object) -> object:
                return None

            async def _claim(self, ctx: Mapping[str, object], utils: object) -> Verdict:
                return PASS

        assert Suite(name="rack").name == "rack"

    def test_hooks_cannot_be_registered_after_construction(self) -> None:
        class Suite(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _survey(self, ctx: Mapping[str, object], utils: object) -> object:
                return None

            async def _claim(self, ctx: Mapping[str, object], utils: object) -> Verdict:
                return PASS

        suite = Suite(name="rack")

        with pytest.raises(ContractViolation, match="during construction"):
            suite.use_survey(suite._survey)  # pyright: ignore[reportPrivateUsage]
        with pytest.raises(ContractViolation, match="during construction"):
            suite.use_audit(interval=1, fn=suite._survey)  # pyright: ignore[reportPrivateUsage]


class TestExplicitContextSignatures:
    def test_static_cleanup_cannot_replace_an_authored_instance_method(self) -> None:
        async def cleanup(ctx: object, utils: object) -> None:
            pass

        with pytest.raises(TypeError, match=r"Station.cleanup.*cleanup\(self, ctx, utils\)"):
            type(
                "Station",
                (TestComponent,),
                {"build_suite": _suite, "cleanup": staticmethod(cleanup)},
            )

    def test_inherited_cleanup_is_checked_with_its_actual_receiver_binding(self) -> None:
        class Mixin:
            @staticmethod
            async def cleanup(utils: object, confirmed: bool = False) -> None:
                pass

        with pytest.raises(CallbackSignatureError) as refused:
            type("Station", (Mixin, TestComponent), {"build_suite": _suite})
        assert "cleanup at class definition" in refused.value.detail
        assert "Mixin.cleanup" in refused.value.detail
        assert "`confirmed` would receive the services object" in refused.value.detail
        assert "def cleanup(ctx, utils, *, confirmed=False)" in refused.value.detail

    def test_old_cleanup_is_refused_at_class_definition(self) -> None:
        with pytest.raises(
            CallbackSignatureError, match=r"cleanup at class definition.*Legacy.cleanup.*Add ctx"
        ):

            class Legacy(TestComponent):  # pyright: ignore[reportUnusedClass]
                async def cleanup(self, utils: TestUtils) -> None:  # pyright: ignore[reportIncompatibleMethodOverride]
                    pass

    def test_old_leaf_is_refused_at_composition(self) -> None:
        async def old_leaf(utils: TestUtils) -> Verdict:
            return PASS

        with pytest.raises(
            CallbackSignatureError, match=r"self.test.*old_leaf.*one framework argument.*Add ctx"
        ):
            TestComponent(name="rack").test("claim", old_leaf)

    @pytest.mark.parametrize("kind", ["survey", "audit"])
    def test_old_hook_is_refused_at_registration(self, kind: str) -> None:
        async def old_hook(utils: TestUtils) -> object:
            return None

        class Suite(TestComponent):
            def __init__(self) -> None:
                super().__init__(name="rack")
                if kind == "audit":
                    self.use_audit(interval=1, fn=old_hook)  # pyright: ignore[reportArgumentType]
                else:
                    self.use_survey(old_hook)  # pyright: ignore[reportArgumentType]

            def build_suite(self) -> TestComponent:
                raise AssertionError("registration must fail before composition")

        with pytest.raises(
            CallbackSignatureError, match=rf"use_{kind}.*old_hook.*one framework argument.*Add ctx"
        ):
            Suite()
