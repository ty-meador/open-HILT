"""``hilt/pure-build-suite``: ``build_suite`` declares its composition in its returns.

It may name a local, call a helper, and branch on what ``__init__`` stored (issues
#185, #186). Every path returns a composition, and nothing else chooses.
"""

import io
from pathlib import Path
from textwrap import dedent

import pytest

from hilt_check import SuiteModule, Violation
from hilt_check.cli import EXIT_VIOLATIONS, HiltCheckCommand
from hilt_check.rules.pure_build_suite import PureBuildSuiteRule

CODE = "hilt/pure-build-suite"


def _check(source: str) -> list[Violation]:
    module = SuiteModule(Path("suite.py"), dedent(source))
    return sorted(PureBuildSuiteRule().check(module))


def _lines(source: str) -> list[int]:
    return [violation.line for violation in _check(source)]


class TestPureBuildSuiteFires:
    def test_an_assignment_to_self_before_the_return(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    self._children = [self.test("a", self._a)]
                    return self.sequence(self.name, self._children)
        """
        violations = _check(source)

        assert [(v.line, v.column, v.code) for v in violations] == [(4, 9, CODE)]
        assert "Assign statement" in violations[0].message

    def test_branching_on_a_call_is_flagged_in_the_test(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    if self._probe():
                        return self.test("quick", self._quick)
                    return self.parallel(self.name, [self.test("slow", self._slow)])
        """
        violations = _check(source)

        assert [(v.line, v.column) for v in violations] == [(4, 12)]
        assert "Call in the if test" in violations[0].message

    def test_a_second_top_level_return_is_flagged_on_its_own(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.test("a", self._a)
                    return self.test("b", self._b)
        """
        violations = _check(source)

        assert [v.line for v in violations] == [5]
        assert "more than one return" in violations[0].message

    def test_loop_building_children(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    for port in self._ports:
                        self._children.append(self.test(str(port), self._probe))
                    return self.parallel(self.name, self._children)
        """
        assert _lines(source) == [4]

    def test_conditional_expressions_inside_the_return(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.sequence(
                        self.name,
                        [
                            self.test("a", self._a if self._fast else self._slow),
                            self.test("b", self._b) if self._enabled else self.test("c", self._c),
                        ],
                    )
        """
        assert _lines(source) == [7, 8]

    def test_filtered_comprehensions_lambdas_and_boolean_logic_inside_the_return(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.parallel(
                        self.name,
                        [self.test(n, self._probe) for n in self._names if n and n != "x"],
                    )
        """
        violations = _check(source)
        kinds = [v.message.split(":")[1].split()[0] for v in violations]

        assert kinds == ["ListComp", "BoolOp", "Compare"]
        assert "filters the composition" in violations[0].message

    def test_enumeration_by_unfiltered_comprehension_is_allowed(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.parallel(
                        "stress",
                        [
                            self.test(f"cpu{i}_stress", self._cpu_stress, cpu=i)
                            for i in range(self.cpu_count)
                        ],
                    )
        """
        assert _lines(source) == []

    def test_a_generator_with_a_filter_is_still_flagged(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return self.parallel(
                        "rails",
                        list(self.test(r, self._rail) for r in self._rails if r.enabled),
                    )
        """
        assert _lines(source) == [6]

    def test_await_and_walrus_inside_the_return(self) -> None:
        source = """
            class Suite(TestComponent):
                async def build_suite(self) -> TestComponent:
                    return self.test((label := await self._label()), self._a)
        """
        kinds = [v.message.split(":")[1].split()[0] for v in _check(source)]

        assert kinds == ["NamedExpr", "Await"]

    def test_docstring_is_allowed_but_a_second_bare_expression_is_not(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    \"\"\"Declare the claims.\"\"\"
                    "a second string names nothing"
                    self._children
                    return self.test("a", self._a)
        """
        assert _lines(source) == [5, 6]

    def test_transitive_subclasses_are_covered(self) -> None:
        source = """
            class Base(TestComponent): ...
            class Suite(Base):
                def build_suite(self) -> TestComponent:
                    self._x = 1
                    return self.test("a", self._a)
        """
        assert _lines(source) == [5]


class TestPureBuildSuiteStaysQuiet:
    def test_nested_factories_fstrings_and_child_constructors(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    \"\"\"Declare the composition.\"\"\"
                    return self.sequence(
                        self.name,
                        [
                            self.test(f"probe {self._host}", self._probe),
                            self.parallel("sensors", [self.test("t", self._t)]),
                            Child(name="child", ports=self._ports[1:]),
                            -self._weight,
                            self._names[0] + "-suffix",
                        ],
                    )
        """
        assert _lines(source) == []

    def test_only_hilt_classes_are_inspected(self) -> None:
        source = """
            class Builder:
                def build_suite(self):
                    if True:
                        x = 1
                    return x
            def build_suite():
                y = 2
                return y
        """
        assert _lines(source) == []

    def test_other_methods_may_hold_logic(self) -> None:
        source = """
            class Suite(TestComponent):
                async def configure(self, utils: TestUtils) -> dict[str, Any]:
                    if utils.env.get("FAST"):
                        return {"fast": True}
                    return {"fast": False}
                def build_suite(self) -> TestComponent:
                    return self.test("a", self._a)
        """
        assert _lines(source) == []


# The body #185 was signed on: one claim exists for some part numbers and not others,
# and the choice is made where the tree is built.
_FIRMWARE = """
    class Firmware(TestComponent):
        def build_suite(self) -> TestComponent:
            \"\"\"Independent claims: a stale version and a legacy boot are both reported.\"\"\"
            claims = [
                self.test("bom-check", self._bom_check),
                self.test("vendor", self._dmi_field, field="bios_vendor"),
                self.test("version", self._dmi_field, field="bios_version"),
            ]
            if self._uefi:
                return self.parallel(self.name, [*claims, self.test("uefi-boot", self._uefi_boot)])
            return self.parallel(self.name, claims)
"""

# Tests that read only what ``__init__`` stored, joined by operators.
_READS_IDENTITY = [
    "self._uefi",
    "not self._uefi",
    "self._eeprom is None",
    'self._mode == "a"',
    'self._mode in ("a", "b")',
    "self._a and not self._b or self._c",
    "self._slots[0] is None",
    'self._limits["rail"] > 2',
    "self._ports[1:]",
    "self._count - 1 > 0",
    "self._by_part[self._part]",
    "self.board.ports",
]
# Tests that read something else, with the one node each is reported on.
_READS_SOMETHING_ELSE = {
    "self._probe()": "Call",
    "len(self._links) > 1": "Call",
    'os.environ.get("UEFI")': "Call",
    "time.monotonic() > 0": "Call",
    "uefi": "Name",
    "self._part in UEFI_PARTS": "Name",
    "self._by_part[part]": "Name",
    "(found := self._uefi)": "NamedExpr",
    "self._a if self._b else self._c": "IfExp",
    "[p for p in self._ports if p]": "ListComp",
    "self._make().uefi": "Call",
}

_BRIDGE_FIRST = (
    'self.sequence([self.test("flash-bridge", self._a), self.test("flash-target", self._a)])'
)
_TARGET_ALONE = 'self.test("flash-target", self._a)'
_NO_COMPOSITION = "every path through build_suite returns its composition"
_RUNS_OFF_THE_END = (2, 5, f"logic in build_suite: a path ends without a return; {_NO_COMPOSITION}")
_RETURNS_NOTHING = f"logic in build_suite: return hands back nothing; {_NO_COMPOSITION}"


def _suite(*body: str) -> str:
    """A suite whose ``build_suite`` is ``body``; its first line is line 3, column 9."""
    lines = ["class Suite(TestComponent):", "    def build_suite(self) -> TestComponent:"]
    return "\n".join([*lines, *(f"        {line}" for line in body), ""])


def _branching_on(test: str) -> str:
    """A suite whose ``build_suite`` returns one of two compositions on ``test``."""
    return _suite(
        f"if {test}:",
        '    return self.test("uefi-boot", self._uefi_boot)',
        'return self.test("legacy-boot", self._legacy_boot)',
    )


def _located(violations: list[Violation]) -> list[tuple[int, int, str]]:
    return [(v.line, v.column, v.message) for v in violations]


def _kinds(violations: list[Violation]) -> list[tuple[int, str]]:
    return [(v.line, v.message.split(":")[1].split()[0]) for v in violations]


class TestBranchesOnWhatInitStored:
    def test_the_signed_firmware_body_is_quiet(self) -> None:
        assert _check(_FIRMWARE) == []

    @pytest.mark.parametrize("test", _READS_IDENTITY)
    def test_a_test_that_reads_what_init_stored_is_quiet(self, test: str) -> None:
        assert _check(_branching_on(test)) == []

    @pytest.mark.parametrize(("test", "kind"), _READS_SOMETHING_ELSE.items())
    def test_a_test_that_reads_anything_else_is_one_finding_in_the_test(
        self, test: str, kind: str
    ) -> None:
        violations = _check(_branching_on(test))

        assert _kinds(violations) == [(3, kind)]
        assert violations[0].message.endswith(
            "build_suite branches only on what __init__ stored, an attribute of self or a literal"
        )

    def test_a_local_bound_from_self_is_still_a_local_in_the_test(self) -> None:
        # The rule does not follow what a local holds. Read ``self._uefi`` in the test.
        source = _suite(
            "uefi = self._uefi",
            "if uefi:",
            '    return self.test("uefi-boot", self._uefi_boot)',
            'return self.test("legacy-boot", self._legacy_boot)',
        )

        assert [(v.line, v.column) for v in _check(source)] == [(4, 12)]

    def test_the_receiver_is_read_by_position_not_by_name(self) -> None:
        source = _branching_on("this._uefi").replace("build_suite(self)", "build_suite(this)")
        named_self = _branching_on("self._uefi").replace("build_suite(self)", "build_suite(this)")

        assert _check(source) == []
        assert _kinds(_check(named_self)) == [(3, "Name")]
        assert _check(named_self)[0].message.endswith("an attribute of this or a literal")

    def test_a_conditional_expression_does_not_stand_in_for_the_if(self) -> None:
        # One way to choose, and it is the one a reader sees at the left margin.
        source = _suite(
            'boot = "uefi-boot" if self._uefi else "legacy-boot"',
            "return self.test(boot, self._boot)",
        )

        violations = _check(source)

        assert _kinds(violations) == [(3, "IfExp")]
        assert "branch with an if statement" in violations[0].message


# Rooted at ``self`` and still not what ``__init__`` stored: the run fills these in.
_READS_WHAT_THE_RUN_WRITES = {
    '"board" in self.run_data': "run_data",
    'self.run_data["board"] == "X"': "run_data",
    "self.log_path is None": "log_path",
    'self._ctx["board"]': "_ctx",
    "self._log_path": "_log_path",
    "self._run_position is None": "_run_position",
    "self._summary_tree is None": "_summary_tree",
}


def _run_written(receiver: str, attribute: str) -> str:
    return (
        f"logic in build_suite: {receiver}.{attribute} is filled in by the run, so the tree "
        "previewed before configure() is not the tree that runs after it; branch only on "
        'what __init__ stored, and let a claim the unit decides return SKIPPED("why")'
    )


class TestReadsWhatTheRunWrites:
    """Ikora's review of !241: ``if "board" in self.run_data`` passed as a read of ``self``.

    It is one, and ``configure()`` is what fills it. The preview saw one tree and the
    run built another, so a selection checked against the first ran a claim of the second.
    """

    @pytest.mark.parametrize(("test", "attribute"), _READS_WHAT_THE_RUN_WRITES.items())
    def test_a_branch_on_what_the_run_writes_is_a_finding(self, test: str, attribute: str) -> None:
        violations = _check(_branching_on(test))

        assert [(v.line, v.message) for v in violations] == [(3, _run_written("self", attribute))]

    def test_the_read_is_a_finding_outside_an_if_test_as_well(self) -> None:
        # An attribute read is otherwise allowed in an expression, and a leaf named or
        # counted from run_data changes the tree as surely as a branch does.
        named = _suite('return self.test(self.run_data["board"], self._claim)')
        counted = _suite(
            "return self.parallel(",
            '    [self.test(f"cpu{i}", self._cpu, i) for i in range(self.run_data["cores"])]',
            ")",
        )

        assert [(v.line, v.message) for v in _check(named)] == [
            (3, _run_written("self", "run_data"))
        ]
        assert [(v.line, v.message) for v in _check(counted)] == [
            (4, _run_written("self", "run_data"))
        ]

    def test_every_read_is_reported_where_it_stands(self) -> None:
        source = _suite(
            'if "board" in self.run_data:',
            '    return self.test(self.run_data["board"], self._claim)',
            'return self.test("claim", self._claim)',
        )

        assert _lines(source) == [3, 4]

    def test_the_receiver_is_read_by_position_here_too(self) -> None:
        source = _branching_on("this.log_path").replace("build_suite(self)", "build_suite(this)")

        assert [v.message for v in _check(source)] == [_run_written("this", "log_path")]

    def test_identity_that_only_shares_the_word_is_quiet(self) -> None:
        # What __init__ stored under a name of the author's own is still identity.
        assert _check(_branching_on("self._run_data_limit > 2")) == []
        assert _check(_branching_on("self.name")) == []
        assert _check(_branching_on("self.discrete_log_file")) == []


class TestWhatMayStand:
    def test_locals_a_helper_call_and_an_else_are_quiet(self) -> None:
        source = _suite(
            '"""Bridge image first, on the boards that carry one."""',
            "names: list[str] = []",
            "first, second = self._a, self._b",
            "if self._bridged:",
            '    names.append("flash-bridge")',
            "else:",
            '    self._note("no bridge on this part number")',
            'names.append("flash-target")',
            "return self.sequence([self.test(name, first) for name in names])",
        )

        assert _check(source) == []

    @pytest.mark.parametrize(
        ("statement", "kind"),
        [
            ("self._children = []", "Assign"),
            ('self._limits["rail"] = 2', "Assign"),
            ("count += 1", "AugAssign"),
            ("names: list[str]", "AnnAssign"),
            ('raise TestFailure("unknown part number")', "Raise"),
            ("pass", "Pass"),
            ("del self._children", "Delete"),
        ],
    )
    def test_any_other_statement_is_a_finding(self, statement: str, kind: str) -> None:
        violations = _check(_suite(statement, f"return {_TARGET_ALONE}"))

        assert _kinds(violations) == [(3, kind)]
        assert violations[0].message.endswith(
            "build_suite may name a local, call a helper, or branch on what __init__ stored, "
            "and it declares the composition in its returns"
        )

    def test_logic_inside_a_helper_call_or_a_local_is_still_logic(self) -> None:
        source = _suite(
            "names = [name for name in self._names if name]",
            "self._note(lambda: self._names)",
            "return self.sequence([self.test(name, self._a) for name in names])",
        )

        assert _kinds(_check(source)) == [(3, "ListComp"), (4, "Lambda")]

    def test_a_statement_after_the_return_and_a_second_return_stay_flagged(self) -> None:
        source = _suite(
            f"return {_TARGET_ALONE}",
            "names = []",
            f"return {_BRIDGE_FIRST}",
        )

        violations = _check(source)

        assert [(v.line, v.message.split(": ", 1)[1].split(";")[0]) for v in violations] == [
            (4, "Assign statement"),
            (5, "more than one return"),
        ]


# Bodies built only from what the rule permits, where some path reaches the end.
_A_PATH_RUNS_OFF_THE_END: dict[str, tuple[str, ...]] = {
    "the only return is inside an if": (
        "if self._bridged:",
        f"    return {_BRIDGE_FIRST}",
    ),
    "an if and an elif return and there is no else": (
        "if self._bridged:",
        f"    return {_BRIDGE_FIRST}",
        'elif self._board == "b":',
        f"    return {_TARGET_ALONE}",
    ),
    "the else names a local and does not return": (
        "if self._bridged:",
        f"    return {_BRIDGE_FIRST}",
        "else:",
        '    names = ["flash-target"]',
    ),
    "a nested if has no else": (
        "if self._bridged:",
        f"    return {_BRIDGE_FIRST}",
        "else:",
        '    if self._board == "b":',
        f"        return {_TARGET_ALONE}",
    ),
    "a branch calls a helper and does not return": (
        "if self._bridged:",
        '    self._note("bridge")',
        "else:",
        f"    return {_TARGET_ALONE}",
    ),
    "the body names a local and never returns": ('names = ["flash-target"]',),
    "the body is a docstring": ('"""Bridge image first."""',),
}
# The same shapes with every path closed.
_EVERY_PATH_RETURNS: dict[str, tuple[str, ...]] = {
    "an if without an else is followed by a return": (
        "if self._bridged:",
        f"    return {_BRIDGE_FIRST}",
        f"return {_TARGET_ALONE}",
    ),
    "both branches return": (
        "if self._bridged:",
        f"    return {_BRIDGE_FIRST}",
        "else:",
        f"    return {_TARGET_ALONE}",
    ),
    "an if, an elif, and an else return": (
        "if self._bridged:",
        f"    return {_BRIDGE_FIRST}",
        'elif self._board == "b":',
        f"    return {_TARGET_ALONE}",
        "else:",
        f"    return {_TARGET_ALONE}",
    ),
    "a nested if returns on both sides": (
        "if self._bridged:",
        f"    return {_BRIDGE_FIRST}",
        "else:",
        '    if self._board == "b":',
        f"        return {_TARGET_ALONE}",
        "    else:",
        f"        return {_BRIDGE_FIRST}",
    ),
    "a nested if without an else is followed by a return": (
        "if self._bridged:",
        '    if self._board == "b":',
        f"        return {_BRIDGE_FIRST}",
        f"    return {_TARGET_ALONE}",
        f"return {_TARGET_ALONE}",
    ),
}
# Compound statements the rule does not permit, each closing the body with returns
# inside it. Whether control can leave one without returning is not worked out.
_REPORTED_AS_ITSELF: dict[str, tuple[str, ...]] = {
    "For": ("for name in self._names:", "    return self.test(name, self._a)"),
    "AsyncFor": ("async for name in self._names:", "    return self.test(name, self._a)"),
    "While": ("while self._names:", f"    return {_TARGET_ALONE}"),
    "With": ("with self._lock:", f"    return {_TARGET_ALONE}"),
    "AsyncWith": ("async with self._lock:", f"    return {_TARGET_ALONE}"),
    "Try": (
        "try:",
        f"    return {_BRIDGE_FIRST}",
        "except KeyError:",
        f"    return {_TARGET_ALONE}",
    ),
    "TryStar": (
        "try:",
        f"    return {_BRIDGE_FIRST}",
        "except* KeyError:",
        "    pass",
    ),
    "Match": (
        "match self._board:",
        '    case "b":',
        f"        return {_BRIDGE_FIRST}",
        "    case _:",
        f"        return {_TARGET_ALONE}",
    ),
}


class TestEveryPathReturns:
    @pytest.mark.parametrize("shape", _A_PATH_RUNS_OFF_THE_END)
    def test_a_path_that_runs_off_the_end_is_a_finding_on_the_def(self, shape: str) -> None:
        source = _suite(*_A_PATH_RUNS_OFF_THE_END[shape])

        assert _located(_check(source)) == [_RUNS_OFF_THE_END]

    @pytest.mark.parametrize("shape", _EVERY_PATH_RETURNS)
    def test_a_body_that_returns_on_every_path_is_quiet(self, shape: str) -> None:
        assert _check(_suite(*_EVERY_PATH_RETURNS[shape])) == []

    @pytest.mark.parametrize("nothing", ["return", "return None"])
    def test_a_return_that_hands_back_nothing_is_a_finding_where_it_stands(
        self, nothing: str
    ) -> None:
        alone = _suite(nothing)
        in_a_branch = _suite("if self._bridged:", f"    {nothing}", f"return {_TARGET_ALONE}")

        assert _located(_check(alone)) == [(3, 9, _RETURNS_NOTHING)]
        assert _located(_check(in_a_branch)) == [(4, 13, _RETURNS_NOTHING)]

    def test_a_returned_name_is_a_return_whatever_it_holds(self) -> None:
        # The rule sees that a value is handed back, not what the value is.
        assert _check(_suite('names = ["flash-target"]', "return names")) == []

    def test_a_raise_ends_its_path_and_is_reported_only_as_itself(self) -> None:
        closes_the_body = _suite(
            "if self._bridged:",
            f"    return {_BRIDGE_FIRST}",
            'raise TestFailure("unknown revision")',
        )
        leaves_the_else_open = _suite(
            "if self._retired:",
            '    raise TestFailure("unsupported revision")',
        )

        assert _kinds(_check(closes_the_body)) == [(5, "Raise")]
        assert _kinds(_check(leaves_the_else_open)) == [(2, "a"), (4, "Raise")]

    @pytest.mark.parametrize("kind", _REPORTED_AS_ITSELF)
    def test_a_compound_statement_is_reported_and_not_followed(self, kind: str) -> None:
        assert _kinds(_check(_suite(*_REPORTED_AS_ITSELF[kind]))) == [(3, kind)]

    def test_a_helper_that_never_returns_is_read_as_running_on(self) -> None:
        # ``_refuse`` may raise every time. That is not visible from here, and the
        # finding is the safe reading: the fix is a return the author can see.
        source = _suite(
            "if self._bridged:",
            f"    return {_BRIDGE_FIRST}",
            "self._refuse(self._board)",
        )

        assert _located(_check(source)) == [_RUNS_OFF_THE_END]


class TestPureBuildSuiteAtTheCommandLine:
    def test_seeded_fixture_is_caught_and_clean_fixture_is_not(self) -> None:
        fixtures = Path(__file__).parent / "fixtures" / "hilt_check"
        out = io.StringIO()

        status = HiltCheckCommand(stdout=out, stderr=io.StringIO()).run(
            ["--select", CODE, str(fixtures)]
        )

        assert status == EXIT_VIOLATIONS
        lines = out.getvalue().splitlines()
        assert lines[0].startswith(f"{fixtures / 'seeded_suite.py'}:26:44: {CODE} ")
        assert lines[-1] == "Found 1 violation."
