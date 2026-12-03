"""``hilt/ctx-provenance``: every ctx read is provided by ``configure()``; ctx is never written.

Strict by ruling (issues #112 and #118): a read is provided by ``configure()``'s returned
dict or ``TypedDict`` and by nothing else. Ctx is read-only after configure returns, so
every write is flagged, in every lifecycle method including ``configure`` itself. Reads
through ``.get()`` and ``in`` are the author declaring a key optional.
"""

import io
from pathlib import Path
from textwrap import dedent

from hilt_check import SuiteModule, Violation
from hilt_check.cli import EXIT_VIOLATIONS, HiltCheckCommand
from hilt_check.rules.ctx_provenance import CtxProvenanceRule

CODE = "hilt/ctx-provenance"


def _check(source: str) -> list[Violation]:
    module = SuiteModule(Path("suite.py"), dedent(source))
    return sorted(CtxProvenanceRule().check(module))


def _lines(source: str) -> list[int]:
    return [violation.line for violation in _check(source)]


class TestCtxProvenanceFiresOnReads:
    def test_read_of_a_key_configure_never_returns(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return {"present": 1}
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    if ctx["absent"] > 0:
                        return PASS
                    raise TestFailure("no", "> 0", "0")
        """
        violations = _check(source)

        assert [(v.line, v.column, v.code) for v in violations] == [(6, 12, CODE)]
        assert '"absent" is read here but configure() does not provide it' in violations[0].message
        assert "read it with .get() if it is optional" in violations[0].message

    def test_ctx_is_the_first_framework_parameter_whatever_the_signature_calls_it(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.sequence("s", [self.test("a", self._a), self.test("b", self._b)])
                async def _renamed(self, data, services: TestUtils[RailCtx]) -> Verdict:
                    return data["missing"]
                async def _quoted(self, data: "RailCtx", services: "TestUtils") -> Verdict:
                    return data["missing"]
                async def _a(self, data, services):
                    return data["missing"]
                async def _b(self, data: RailCtx, services: Services, rail: str) -> Verdict:
                    return data["missing"]
        """
        assert [(v.line, v.column) for v in _check(source)] == [
            (6, 16),
            (8, 16),
            (10, 16),
            (12, 16),
        ]

    def test_a_verdict_helper_that_takes_other_arguments_is_not_a_claim(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return {"limits": {"rail_v": 3.3}}
                def _judge(self, reading: dict[str, float], limits: dict[str, float]) -> Verdict:
                    if reading["rail_v"] <= limits["rail_v"]:
                        return PASS
                    raise TestFailure("rail", str(limits["rail_v"]), str(reading["rail_v"]))
        """
        assert _lines(source) == []

    def test_class_without_configure_provides_nothing(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.test("x", self._claim)
                async def _claim(self, ctx, utils):
                    return ctx["ip"]
        """
        assert _lines(source) == [6]

    def test_cleanup_and_hooks_are_readers(self) -> None:
        source = """
            class Suite(TestComponent):
                def __init__(self, *, name: str) -> None:
                    super().__init__(name=name)
                    self.use_survey(self._snapshot)
                    self.use_audit(1.0, fn=self._watch)
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return {"rail": "on"}
                async def cleanup(self, ctx: dict[str, Any], utils: TestUtils) -> None:
                    ctx["shell"].close()
                async def _snapshot(self, ctx: dict[str, Any], utils: TestUtils) -> object:
                    return ctx["temperature_c"]
                async def _watch(self, ctx: dict[str, Any], utils: TestUtils) -> None:
                    ctx["attempts"]
        """
        assert _lines(source) == [10, 12, 14]

    def test_alias_through_cast_is_still_ctx(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return {"rail": "on"}
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    device = cast("_Device", ctx)
                    plain = ctx
                    if device["rail"] == "on" and plain["missing"]:
                        return PASS
                    raise TestFailure("no", "on", "off")
        """
        violations = _check(source)

        assert [(v.line, v.column) for v in violations] == [(8, 39)]
        assert '"missing"' in violations[0].message

    def test_inherited_configure_from_a_same_module_base(self) -> None:
        source = """
            class Base(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return {"serial": "SN-1"}
            class Suite(Base):
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    if ctx["serial"] and ctx["firmware"]:
                        return PASS
                    raise TestFailure("no", "fw", "none")
        """
        violations = _check(source)

        assert [v.line for v in violations] == [7]
        assert '"firmware"' in violations[0].message

    def test_a_subscripted_verdict_annotation_still_marks_a_test_method(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return {}
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict[_Shape]:
                    return ctx["ip"]
                async def _other(self, ctx: _Ctx, utils: TestUtils) -> "hilt.Verdict[_Shape]":
                    return ctx["ip"]
        """
        assert _lines(source) == [6, 8]


class TestCtxProvenanceFiresOnWrites:
    def test_every_write_is_flagged_and_named(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return {"n": 0, "m": 0}
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    ctx["reading"] = 1.0
                    ctx["n"] = ctx["n"] + 1
                    ctx["m"] += 1
                    ctx.update(attempts=1)
                    ctx.setdefault("samples", [])
                    ctx.pop("n")
                    ctx.popitem()
                    ctx.clear()
                    ctx |= {"o": 1}
                    ctx[name] = 1
                    ctx.pop(name)
                    return PASS
        """
        violations = _check(source)

        assert [v.line for v in violations] == [6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]
        written = [v.message.split(": ", 1)[1].split(" is written")[0] for v in violations]
        assert written == [
            "'reading'",
            "'n'",
            "'m'",
            "update(...)",
            "'samples'",
            "'n'",
            "popitem(...)",
            "clear(...)",
            "ctx |= ...",
            "a computed key",
            "pop(...)",
        ]
        assert all("ctx is read-only after configure()" in v.message for v in violations)
        assert all("carry it as evidence on PASS" in v.message for v in violations)

    def test_a_write_through_an_alias_is_flagged(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return {}
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    device = cast("_Device", ctx)
                    device["reading"] = 1.0
                    return PASS
        """
        assert _lines(source) == [7]

    def test_a_cleanup_write_is_flagged_too(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return {"rail": "on"}
                async def cleanup(self, ctx: dict[str, Any], utils: TestUtils) -> None:
                    ctx["restored"] = True
        """
        assert _lines(source) == [6]

    def test_writes_are_flagged_even_when_configure_is_unreadable(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return self._build()
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    ctx["reading"] = 1.0
                    return ctx["ip"]
        """
        assert _lines(source) == [6]


class TestCtxProvenanceStaysQuiet:
    def test_provided_by_dict_literal_typed_dict_and_local_dict(self) -> None:
        source = """
            class _Ctx(TypedDict):
                rail: str
                temperature_c: float
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> _Ctx:
                    built = {"rail": "on"}
                    built["temperature_c"] = 40.0
                    built.update(attempts=0)
                    return built
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    if ctx["rail"] and ctx["temperature_c"] and ctx["attempts"]:
                        return PASS
                    raise TestFailure("no", "on", "off")
        """
        assert _lines(source) == []

    def test_dict_call_and_cast_return_are_readable(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    if utils.env.get("FAST"):
                        return dict(mode="fast")
                    return cast(dict[str, Any], {"mode": "slow"})
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    if ctx["mode"]:
                        return PASS
                    raise TestFailure("no", "mode", "none")
        """
        assert _lines(source) == []

    def test_optional_reads_and_mutation_of_a_value_held_in_ctx(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return {"samples": [], "rail": rail}
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    optional = ctx.get("optional")
                    present = "flag" in ctx
                    ctx["samples"].append(1)
                    ctx["rail"].drop()
                    if ctx["samples"]:
                        return PASS({"count": len(ctx["samples"])})
                    raise TestFailure("no", str(optional), str(present))
        """
        assert _lines(source) == []

    def test_unreadable_configure_return_silences_the_class_reads(self) -> None:
        spread = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    resolved = await utils.get_arp_resolver().resolve("aa:bb")
                    return {**resolved, "arp": True}
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    return ctx["ip"]
        """
        computed = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return {self.own_key: True}
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    return ctx["ip"]
        """
        helper = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return self._build()
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    return ctx["ip"]
        """
        foreign_base = """
            class Suite(Imported):
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    return ctx["ip"]
        """
        for source in (spread, computed, helper):
            assert _lines(source) == [], source
        assert _lines(foreign_base) == []

    def test_dynamic_keys_and_non_suite_classes(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return {}
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    name = "x"
                    if ctx[name]:
                        return PASS
                    raise TestFailure("no", "x", "none")
            class Helper:
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    ctx["ip"] = 1
                    return ctx["ip"]
        """
        assert _lines(source) == []

    def test_configure_receives_no_ctx_and_a_dict_it_builds_is_not_one(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    ctx = {"rail": "on"}
                    ctx["limit"] = ctx["rail"] and ctx["unset"]
                    return ctx
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    return ctx["rail"] and ctx["limit"]
        """
        assert _lines(source) == []

    def test_a_method_that_cannot_take_both_framework_arguments_has_no_ctx(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return {}
                def build_suite(self) -> TestComponent:
                    return self.test("x", self._claim)
                @property
                def run_data(self) -> JsonObject:
                    return {**super().run_data, "extra": self._ctx["x"]}
                async def _claim(self, ctx: dict[str, Any]) -> Verdict:
                    return ctx["x"]
                async def cleanup(self) -> None:
                    return None
        """
        assert _lines(source) == []

    def test_the_retired_attribute_is_left_to_the_retired_names_rule(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    utils.ctx["early"] = 1
                    return {}
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    return utils.ctx["missing"]
                async def _legacy(self, utils: TestUtils, rail: str) -> Verdict:
                    return utils.ctx["missing"]
        """
        assert _lines(source) == []


class TestCtxProvenanceEdges:
    """The branches a real suite rarely takes, pinned so the rule stays honest."""

    def test_members_that_are_not_readers_are_skipped(self) -> None:
        source = """
            class Suite(TestComponent):
                \"\"\"A docstring and a class attribute are not methods.\"\"\"
                limit_c = 70.0
                def __init__(self, *, name: str) -> None:
                    super().__init__(name=name)
                def build_suite(self) -> TestComponent:
                    return self.test("x", self._other)
                async def cleanup(self) -> None:
                    return None
                def _helper() -> None:
                    return None
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> "Verdict":
                    count: int
                    other["k"] = 1
                    other.update(k=1)
                    if ctx.get("literal"):
                        return PASS
                    raise TestFailure("no", "1", "0")
        """
        assert _lines(source) == []

    def test_configure_edge_returns(self) -> None:
        bare_return = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    if utils.env.get("SKIP"):
                        return
                    return {"rail": "on"}
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    return ctx["rail"]
        """
        assert _lines(bare_return) == []
        local_edges = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    pending: dict[str, Any]
                    other = {}
                    other["ignored"] = 1
                    first, second = pair
                    first["ignored"] = 1
                    first.update(ignored=2)
                    built = {"rail": "on"}
                    built[utils.env["KEY"]] = 1
                    return built
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    return ctx["anything"]
        """
        assert _lines(local_edges) == []
        wildcard_update = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    built = {"rail": "on"}
                    built.update(await self._probe())
                    return built
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    return ctx["anything"]
        """
        assert _lines(wildcard_update) == []
        non_string_key = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return {1: "one"}
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    return ctx["anything"]
        """
        assert _lines(non_string_key) == []
        dict_call_positional = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return dict(await self._probe())
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    return ctx["anything"]
        """
        assert _lines(dict_call_positional) == []
        dict_call_splat = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return dict(**await self._probe())
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    return ctx["anything"]
        """
        assert _lines(dict_call_splat) == []
        local_setdefault = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    built = {}
                    built.setdefault("rail", "on")
                    built.setdefault(name, "on")
                    built.update({"limit": 1})
                    built.update(**extra)
                    return built
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    return ctx["rail"] and ctx["limit"] and ctx["other"]
        """
        assert _lines(local_setdefault) == [11]

    def test_typed_dict_inheritance_and_string_annotation(self) -> None:
        source = """
            class _Base(TypedDict):
                rail: str
            class _Ctx(_Base):
                temperature_c: float
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> "_Ctx":
                    return {}
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    if ctx["rail"] and ctx["temperature_c"]:
                        return PASS
                    raise TestFailure("no", "on", "off")
        """
        assert _lines(source) == []
        not_a_typed_dict = """
            class _Plain:
                rail: str
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> _Plain:
                    return {}
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    return ctx["rail"]
        """
        assert _lines(not_a_typed_dict) == [8]
        imported_annotation = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> Imported:
                    return {}
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    return ctx["rail"]
        """
        assert _lines(imported_annotation) == [6]

    def test_unresolvable_base_silences_a_derived_suite(self) -> None:
        source = """
            class Base(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return {"serial": "SN-1"}
            class Suite(Base, Mixin):
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    return ctx["firmware"]
            class Grandchild(Suite):
                async def _claim(self, ctx: dict[str, Any], utils: TestUtils) -> Verdict:
                    return ctx["firmware"]
        """
        assert _lines(source) == []

    def test_registrar_calls_outside_a_method_are_ignored(self) -> None:
        source = """
            class Suite(TestComponent):
                hooks = register(use_survey)
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    return {}
                def build_suite(*args) -> TestComponent:
                    return args[0].test("x")
                async def _snapshot(self, ctx: dict[str, Any], utils: TestUtils) -> object:
                    return ctx.get("x")
        """
        assert _lines(source) == []


class TestCtxProvenanceAtTheCommandLine:
    def test_seeded_fixture_is_caught_and_clean_fixture_is_not(self) -> None:
        fixtures = Path(__file__).parent / "fixtures" / "hilt_check"
        out = io.StringIO()

        status = HiltCheckCommand(stdout=out, stderr=io.StringIO()).run(
            ["--select", CODE, str(fixtures)]
        )

        assert status == EXIT_VIOLATIONS
        lines = out.getvalue().splitlines()
        assert lines[0].startswith(f"{fixtures / 'seeded_suite.py'}:49:12: {CODE} ")
        assert lines[-1] == "Found 1 violation."
