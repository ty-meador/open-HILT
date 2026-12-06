"""``hilt/pure-build-suite``: ``build_suite`` declares one composition and no logic."""

import io
from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest

from hilt.errors import ContextImmutable
from hilt.lifecycle import State
from hilt_check import SuiteModule, Violation
from hilt_check.cli import EXIT_VIOLATIONS, HiltCheckCommand
from hilt_check.rules.pure_build_suite import SNAPSHOT_WRITES, PureBuildSuiteRule

CODE = "hilt/pure-build-suite"


def _check(source: str) -> list[Violation]:
    module = SuiteModule(Path("suite.py"), dedent(source))
    return sorted(PureBuildSuiteRule().check(module))


def _lines(source: str) -> list[int]:
    return [violation.line for violation in _check(source)]


class TestPureBuildSuiteFires:
    def test_assignment_before_the_return(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    children = [self.test("a", self._a)]
                    return self.sequence(self.name, children)
        """
        violations = _check(source)

        assert [(v.line, v.column, v.code) for v in violations] == [(4, 9, CODE)]
        assert "Assign statement" in violations[0].message

    def test_branching_between_compositions(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    if self._fast:
                        return self.test("quick", self._quick)
                    return self.parallel(self.name, [self.test("slow", self._slow)])
        """
        violations = _check(source)

        assert [v.line for v in violations] == [4]
        assert "If statement" in violations[0].message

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

    def test_docstring_is_allowed_but_a_second_expression_statement_is_not(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    \"\"\"Declare the claims.\"\"\"
                    print("building")
                    return self.test("a", self._a)
        """
        assert _lines(source) == [5]

    def test_transitive_subclasses_are_covered(self) -> None:
        source = """
            class Base(TestComponent): ...
            class Suite(Base):
                def build_suite(self) -> TestComponent:
                    x = 1
                    return self.test("a", self._a)
        """
        assert _lines(source) == [5]


class TestPureBuildSuiteStaysQuiet:
    def test_a_bare_return_has_nothing_to_walk(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return
        """
        assert _lines(source) == []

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


_BRIDGE = """
    class Suite(TestComponent):
        def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:
            names = ["flash-target"]
            if ctx["incoming"] == "1.02":
                names.insert(0, "flash-bridge")
            return self.sequence([self.test(name, self._flash, name) for name in names])
"""

_DECLARED_ASSIGN = (
    "logic in build_suite: Assign statement; "
    "build_suite is a table of contents — declare the composition in one return"
)
_DECLARED_IF = (
    "logic in build_suite: If statement; "
    "build_suite is a table of contents — declare the composition in one return"
)


class TestCtxFormPureBuildSuite:
    def test_local_read_and_branch_is_quiet(self) -> None:
        assert _lines(_BRIDGE) == []

    def test_a_docstring_an_annotation_an_unpack_and_an_else_are_quiet(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:
                    \"\"\"Bridge image first when this revision cannot take the target.\"\"\"
                    names = ["flash-target"]
                    (image,) = names
                    board: str = image
                    if ctx["incoming"] == "1.02" and image:
                        names.insert(0, "flash-bridge")
                    else:
                        names.append(board)
                    return self.sequence([self.test(name, self._flash, name) for name in names])
        """
        assert _lines(source) == []

    def test_the_second_parameter_need_not_be_named_ctx(self) -> None:
        source = _BRIDGE.replace("ctx: Mapping[str, str]", "state: Mapping[str, str]").replace(
            'ctx["incoming"]', 'state["incoming"]'
        )
        assert _lines(source) == []

    def test_declared_form_reports_that_same_body(self) -> None:
        source = _BRIDGE.replace(
            "def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:",
            "def build_suite(self) -> TestComponent:",
        )
        violations = _check(source)

        assert [violation.message for violation in violations] == [_DECLARED_ASSIGN, _DECLARED_IF]
        assert {violation.code for violation in violations} == {CODE}

    def test_a_default_or_a_third_parameter_stays_declared(self) -> None:
        optional = _BRIDGE.replace("ctx: Mapping[str, str]", "ctx: Mapping[str, str] = {}")
        third = _BRIDGE.replace("ctx: Mapping[str, str]", "ctx: Mapping[str, str], extra: object")
        keyword = """
            class Suite(TestComponent):
                def build_suite(self, *, ctx: Mapping[str, str]) -> TestComponent:
                    names = ["flash-target"]
                    return self.sequence(names)
        """
        star = """
            class Suite(TestComponent):
                def build_suite(self, ctx: Mapping[str, str], *extra: object) -> TestComponent:
                    names = ["flash-target"]
                    return self.sequence(names)
        """
        double = """
            class Suite(TestComponent):
                def build_suite(self, ctx: Mapping[str, str], **extra: object) -> TestComponent:
                    names = ["flash-target"]
                    return self.sequence(names)
        """

        assert [violation.message for violation in _check(optional)] == [
            _DECLARED_ASSIGN,
            _DECLARED_IF,
        ]
        assert [violation.message for violation in _check(third)] == [
            _DECLARED_ASSIGN,
            _DECLARED_IF,
        ]
        assert [violation.message for violation in _check(keyword)] == [_DECLARED_ASSIGN]
        assert [violation.message for violation in _check(star)] == [_DECLARED_ASSIGN]
        assert [violation.message for violation in _check(double)] == [_DECLARED_ASSIGN]

    def test_self_assignment_augmented_assignment_and_a_loop_stay_flagged(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:
                    self._children = [self.test("a", self._a)]
                    count = 1
                    count += 1
                    for name in ctx["names"]:
                        pass
                    return self.test("a", self._a)
        """
        kinds = [violation.message.split(":")[1].split()[0] for violation in _check(source)]

        assert kinds == ["Assign", "AugAssign", "For"]

    def test_await_walrus_filter_conditional_and_a_snapshot_write_stay_flagged(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:
                    if (chosen := ctx["incoming"]):
                        probe = self._fast if self._quick else self._slow
                    ctx["incoming"] = "1.02"
                    ctx.update({"incoming": "1.02"})
                    ops["clear"]()
                    return self.sequence(
                        [
                            self.test(name, self._flash, name)
                            for name in ctx["names"]
                            if name and name != "x"
                        ],
                        ready=(await self._ready),
                        label=(tag := "bridge"),
                    )
        """
        kinds = [violation.message.split(":")[1].split()[0] for violation in _check(source)]

        assert kinds == [
            "NamedExpr",
            "IfExp",
            "Assign",
            "update",
            "ListComp",
            "BoolOp",
            "Compare",
            "Await",
            "NamedExpr",
        ]

    def test_a_statement_after_the_return_and_a_second_return_stay_flagged(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:
                    return self.test("a", self._a)
                    leftover = self.test("b", self._b)
                    return self.test("c", self._c)
        """
        violations = _check(source)

        assert [violation.line for violation in violations] == [5, 6]
        assert "Assign statement" in violations[0].message
        assert "more than one return" in violations[1].message

    def test_a_snapshot_write_nested_in_an_expression_is_flagged(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self, state: Mapping[str, str]) -> TestComponent:
                    saved = state.pop("incoming")
                    names = ["flash-target"]
                    names.insert(0, state.pop("bridge"))
                    if state.setdefault("incoming", "1.02") == "1.02":
                        names.append(saved)
                    return self.test("a", self._a, note=state.update({"incoming": saved}))
        """
        violations = _check(source)

        assert [(v.line, v.message.split(":")[1].split()[0]) for v in violations] == [
            (4, "pop"),
            (6, "pop"),
            (7, "setdefault"),
            (9, "update"),
        ]
        assert all("writes the snapshot" in violation.message for violation in violations)

    def test_popping_a_local_list_is_not_a_snapshot_write(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:
                    names = ["flash-target"]
                    names.pop()
                    return self.sequence([self.test(name, self._flash, name) for name in names])
        """
        assert _lines(source) == []

    def test_a_bare_annotation_is_not_a_name(self) -> None:
        source = """
            class Suite(TestComponent):
                def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:
                    children: list[TestComponent]
                    return self.test("a", self._a)
        """
        assert [violation.message.split(":")[1].split()[0] for violation in _check(source)] == [
            "AnnAssign"
        ]


_WRITE = (
    "logic in build_suite: {method} writes the snapshot; "
    "build_suite reads ctx and does not write it"
)

# The rule's definition, as a table. A snapshot write is one of SNAPSHOT_WRITES looked
# up on the snapshot: the second parameter, or a local name bound to it. Each row is
# the lines that come first and the receiver the method is then looked up on.
_HOLDS_THE_SNAPSHOT: dict[str, tuple[tuple[str, ...], str]] = {
    "the parameter": ((), "ctx"),
    "a direct alias": (("snapshot = ctx",), "snapshot"),
    "a transitive alias": (("first = ctx", "second = first"), "second"),
    "an annotated alias": (("snapshot: Mapping[str, str] = ctx",), "snapshot"),
    "a chained alias": (("first = second = ctx",), "first"),
    "an alias unpacked beside a list": (('snapshot, names = ctx, ["a"]',), "snapshot"),
    "an alias bound in one branch": (
        ('names = ["a"]', 'if ctx["incoming"] == "1.02":', "    names = ctx"),
        "names",
    ),
    "an alias one branch rebound": (
        ("snapshot = ctx", 'if ctx["incoming"] == "1.02":', "    snapshot = dict(ctx)"),
        "snapshot",
    ),
}
_HOLDS_SOMETHING_ELSE: dict[str, tuple[tuple[str, ...], str]] = {
    "a fresh dict": ((), "dict(ctx)"),
    "a fresh list": ((), "list(ctx)"),
    "an unpacked copy": ((), "{**ctx}"),
    "a local bound to a copy": (("copied = dict(ctx)",), "copied"),
    "an entry read from the snapshot": ((), 'ctx["names"]'),
    "an alias rebound to a copy": (("snapshot = ctx", "snapshot = dict(ctx)"), "snapshot"),
    "the parameter rebound to a copy": (("ctx = dict(ctx)",), "ctx"),
    "the list unpacked beside an alias": (('snapshot, names = ctx, ["a"]',), "names"),
    "a key unpacked from the snapshot": (("first, second = ctx",), "first"),
    "an unrelated local": (('names = ["a"]',), "names"),
}
# Where the lookup stands. A check that looks in one of these and not the others
# passes the same write in another spelling, so every receiver is tried in each.
_STANDS_IN: dict[str, tuple[str, ...]] = {
    "a statement": ("{write}()",),
    "an assignment": ("saved = {write}()",),
    "an argument": ("self._note({write}())",),
    "an if test": ("if {write}() == 1:", "    saved = 1"),
    "the return": ('return self.test("a", self._a, note={write}())',),
    "a reference nothing calls here": ("drop = {write}",),
}
_BODY_INDENT = " " * 8
_BODY_STARTS = 3


def _ctx_form(*body: str, returns: bool = True) -> str:
    """A ctx-form suite whose ``build_suite`` holds ``body``.

    One claim is returned after ``body`` unless it ends in a ``return`` of its own, so
    a test about names does not also have to close every path. ``returns=False``
    leaves the body exactly as written.
    """
    lines = [
        "class Suite(TestComponent):",
        "    def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:",
        *(_BODY_INDENT + line for line in body),
    ]
    if returns and not body[-1].startswith("return"):
        lines.append(_BODY_INDENT + 'return self.test("a", self._a)')
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize("method", sorted(SNAPSHOT_WRITES))
@pytest.mark.parametrize("stands_in", _STANDS_IN)
class TestSnapshotWriteIsDecidedByTheReceiver:
    @pytest.mark.parametrize("receiver", _HOLDS_THE_SNAPSHOT)
    def test_a_mutating_method_on_the_snapshot_is_a_finding(
        self, method: str, stands_in: str, receiver: str
    ) -> None:
        before, name = _HOLDS_THE_SNAPSHOT[receiver]
        first, *rest = _STANDS_IN[stands_in]
        write = f"{name}.{method}"

        violations = _check(_ctx_form(*before, first.format(write=write), *rest))

        line = _BODY_STARTS + len(before)
        column = len(_BODY_INDENT) + first.index("{write}") + 1
        assert [(v.line, v.column, v.message) for v in violations] == [
            (line, column, _WRITE.format(method=method))
        ]

    @pytest.mark.parametrize("receiver", _HOLDS_SOMETHING_ELSE)
    def test_the_same_method_on_anything_else_is_quiet(
        self, method: str, stands_in: str, receiver: str
    ) -> None:
        before, name = _HOLDS_SOMETHING_ELSE[receiver]
        first, *rest = _STANDS_IN[stands_in]
        write = f"{name}.{method}"

        assert _check(_ctx_form(*before, first.format(write=write), *rest)) == []


class TestSnapshotNamesAreFollowed:
    def test_swapping_two_names_moves_the_snapshot(self) -> None:
        source = _ctx_form(
            'first, second = ctx, ["a"]',
            "first, second = second, first",
            "first.pop()",
            "second.pop()",
        )
        assert _lines(source) == [6]

    def test_every_target_of_a_chained_assignment_is_bound_from_the_one_value(self) -> None:
        # The right-hand side is evaluated once, before any target is bound. The first
        # target swaps the two names; the second must still see them as they were.
        source = _ctx_form(
            'first, second = ctx, ["a"]',
            "second, first = third, fourth = first, second",
            "third.pop()",
            "fourth.pop()",
        )
        assert _lines(source) == [5]

    def test_a_nested_unpack_pairs_each_name_with_its_value(self) -> None:
        source = _ctx_form(
            'snapshot, [inner, names] = ctx, (ctx, ["a"])',
            "snapshot.clear()",
            "inner.clear()",
            "names.clear()",
        )
        assert _lines(source) == [4, 5]

    def test_a_display_that_cannot_be_paired_binds_every_name_when_it_holds_the_snapshot(
        self,
    ) -> None:
        # Which name receives the snapshot depends on how long ``names`` is at run
        # time, so each of them may.
        holds = _ctx_form(
            'names = ["a"]',
            "first, second = *names, ctx",
            "first.pop()",
            "second.pop()",
        )
        other = _ctx_form(
            'names = ["a"]',
            'first, second = *names, "b"',
            "first.pop()",
            "second.pop()",
        )

        assert _lines(holds) == [5, 6]
        assert _lines(other) == []

    def test_an_and_or_receiver_in_an_if_test_may_be_the_snapshot(self) -> None:
        # ``and`` / ``or`` may stand in an ``if`` test with no finding of its own, so
        # a write through it would otherwise sit on a clean line.
        source = _ctx_form(
            'names = ["a"]',
            'if (ctx or names).pop("incoming") == "1.02":',
            "    names.append(1)",
            'if (names and ctx).pop("bridge") == "1.02":',
            "    names.append(2)",
            "if (names or names).pop() == 1:",
            "    names.append(3)",
        )
        violations = _check(source)

        assert [(v.line, v.message.split(":")[1].split()[0]) for v in violations] == [
            (4, "pop"),
            (6, "pop"),
        ]

    def test_a_write_reached_through_a_walrus_or_a_conditional_draws_only_that_finding(
        self,
    ) -> None:
        # Both are findings wherever they stand, and the rule does not look inside
        # what it already reports. The write shows once that line is fixed.
        source = _ctx_form(
            "if (snapshot := ctx):",
            '    snapshot.pop("incoming")',
            '(held := ctx).pop("bridge")',
            'names = ["a"]',
            "(ctx if names else names).clear()",
            "chosen = ctx if names else names",
            "chosen.clear()",
        )
        violations = _check(source)

        assert [(v.line, v.message.split(":")[1].split()[0]) for v in violations] == [
            (3, "NamedExpr"),
            (5, "NamedExpr"),
            (7, "IfExp"),
            (8, "IfExp"),
        ]

    def test_a_comprehension_variable_named_for_the_snapshot_is_read_as_the_snapshot(
        self,
    ) -> None:
        # Inside the comprehension ``ctx`` is a stack, not the snapshot. The rule does
        # not model that scope and errs toward the finding; renaming the variable
        # settles it.
        source = _ctx_form(
            'stacks = [["a"]]',
            "return self.sequence([self.test(ctx.pop(), self._a) for ctx in stacks])",
        )
        assert _lines(source) == [4]

    def test_a_name_bound_inside_a_reported_statement_is_not_followed(self) -> None:
        source = _ctx_form(
            'for name in ["a"]:',
            "    snapshot = ctx",
            'snapshot.pop("incoming")',
        )
        violations = _check(source)

        assert [(v.line, v.message.split(":")[1].split()[0]) for v in violations] == [(3, "For")]

    def test_a_helper_or_a_container_that_carries_the_snapshot_is_out_of_reach(self) -> None:
        # Pinned so the limit is a decision and not an accident: the rule follows
        # names. Tier 1 refuses each of these writes when the suite composes.
        source = _ctx_form(
            "self._trim(ctx)",
            "update(ctx)",
            "copied = update(mapping=ctx)",
            'MutableMapping.pop(ctx, "incoming")',
            "box = [ctx]",
            "box[0].clear()",
        )
        assert _lines(source) == []


# What each write is called with. ``setdefault`` names a key ``configure()`` did not
# provide, because that is the call that would insert one: on a key it did provide,
# ``setdefault`` is a read and tier 1 answers it.
_ARGUMENTS = {"update": "{}", "setdefault": '"board"', "pop": '"incoming"'}
_RUNNABLE = """
from collections.abc import Mapping
from typing import Any

from hilt import PASS, TestComponent, TestFailure, TestUtils, Verdict


class Suite(TestComponent):
    async def configure(self, utils: TestUtils) -> dict[str, str]:
        return {{"incoming": "1.02"}}

    def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:
        {before}
        {receiver}.{method}({arguments})
        return self.test("flash-target", self._flash)

    async def _flash(self, ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
        if ctx["incoming"] == "1.02":
            return PASS
        raise TestFailure("wrong revision", "1.02", ctx["incoming"])
"""


def _runnable(method: str, *, before: str, receiver: str, arguments: str | None = None) -> str:
    if arguments is None:
        arguments = _ARGUMENTS.get(method, "")
    return _RUNNABLE.format(before=before, receiver=receiver, method=method, arguments=arguments)


def _suite(source: str) -> Any:
    namespace: dict[str, Any] = {}
    exec(source, namespace)
    return namespace["Suite"](name="suite")


@pytest.mark.parametrize("method", sorted(SNAPSHOT_WRITES))
class TestSnapshotWriteMeetsTheRuntime:
    """An alias and a copy, each held to what composition does with it."""

    async def test_a_write_through_an_alias_is_a_finding_and_fails_the_suite_as_a_bug(
        self, method: str
    ) -> None:
        source = _runnable(method, before="snapshot = ctx", receiver="snapshot")

        assert [v.message for v in _check(source)] == [_WRITE.format(method=method)]
        # The suite has configured by the time it composes, so the bench was used and
        # the refused write is a result rather than a raise (issues #183, #184).
        result = await _suite(source).run()
        assert result.state is State.FAIL
        assert isinstance(result.failure, ContextImmutable)
        assert result.is_bug

    async def test_a_write_to_a_copy_is_quiet_and_composes(self, method: str) -> None:
        source = _runnable(method, before="copied = dict(ctx)", receiver="copied")

        assert _check(source) == []
        assert (await _suite(source).run()).state is State.PASS


async def test_setdefault_on_a_key_configure_provided_is_a_finding_and_composes() -> None:
    """The rule is the stricter of the two here: it reads the method, not the key.

    Tier 1 refuses only the insert. On a key ``configure()`` provided, ``setdefault``
    changes nothing and hands the value back, so the suite composes.
    """
    source = _runnable(
        "setdefault", before="snapshot = ctx", receiver="snapshot", arguments='"incoming"'
    )

    assert [v.message for v in _check(source)] == [_WRITE.format(method="setdefault")]
    assert (await _suite(source).run()).state is State.PASS


_NO_COMPOSITION = "every path through a ctx-form build_suite returns its composition"
_RUNS_OFF_THE_END = (2, 5, f"logic in build_suite: a path ends without a return; {_NO_COMPOSITION}")
_RETURNS_NOTHING = f"logic in build_suite: return hands back nothing; {_NO_COMPOSITION}"
_BRIDGE_FIRST = (
    'self.sequence([self.test("flash-bridge", self._a), self.test("flash-target", self._a)])'
)
_TARGET_ALONE = 'self.test("flash-target", self._a)'

# Bodies built only from what the ctx form permits, where some path reaches the end.
_A_PATH_RUNS_OFF_THE_END: dict[str, tuple[str, ...]] = {
    "the only return is inside an if": (
        'if ctx["incoming"] == "1.02":',
        f"    return {_BRIDGE_FIRST}",
    ),
    "an if and an elif return and there is no else": (
        'if ctx["incoming"] == "1.02":',
        f"    return {_BRIDGE_FIRST}",
        'elif ctx["incoming"] == "1.10":',
        f"    return {_TARGET_ALONE}",
    ),
    "the else names a local and does not return": (
        'if ctx["incoming"] == "1.02":',
        f"    return {_BRIDGE_FIRST}",
        "else:",
        '    names = ["flash-target"]',
    ),
    "a nested if has no else": (
        'if ctx["incoming"] == "1.02":',
        f"    return {_BRIDGE_FIRST}",
        "else:",
        '    if ctx["board"] == "b":',
        f"        return {_TARGET_ALONE}",
    ),
    "a branch calls a helper and does not return": (
        'if ctx["incoming"] == "1.02":',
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
        'if ctx["incoming"] == "1.02":',
        f"    return {_BRIDGE_FIRST}",
        f"return {_TARGET_ALONE}",
    ),
    "both branches return": (
        'if ctx["incoming"] == "1.02":',
        f"    return {_BRIDGE_FIRST}",
        "else:",
        f"    return {_TARGET_ALONE}",
    ),
    "an if, an elif, and an else return": (
        'if ctx["incoming"] == "1.02":',
        f"    return {_BRIDGE_FIRST}",
        'elif ctx["incoming"] == "1.10":',
        f"    return {_TARGET_ALONE}",
        "else:",
        f"    return {_TARGET_ALONE}",
    ),
    "a nested if returns on both sides": (
        'if ctx["incoming"] == "1.02":',
        f"    return {_BRIDGE_FIRST}",
        "else:",
        '    if ctx["board"] == "b":',
        f"        return {_TARGET_ALONE}",
        "    else:",
        f"        return {_BRIDGE_FIRST}",
    ),
    "a nested if without an else is followed by a return": (
        'if ctx["incoming"] == "1.02":',
        '    if ctx["board"] == "b":',
        f"        return {_BRIDGE_FIRST}",
        f"    return {_TARGET_ALONE}",
        f"return {_TARGET_ALONE}",
    ),
    "locals and a helper call come before the return": (
        'names = ["flash-target"]',
        'if ctx["incoming"] == "1.02":',
        '    names.insert(0, "flash-bridge")',
        "return self.sequence([self.test(name, self._a) for name in names])",
    ),
}
# Compound statements the ctx form does not permit, each closing the body with returns
# inside it. Whether control can leave one without returning is not worked out.
_REPORTED_AS_ITSELF: dict[str, tuple[str, ...]] = {
    "For": ('for name in ctx["names"]:', "    return self.test(name, self._a)"),
    "AsyncFor": ('async for name in ctx["names"]:', "    return self.test(name, self._a)"),
    "While": ('while ctx["names"]:', f"    return {_TARGET_ALONE}"),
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
        'match ctx["incoming"]:',
        '    case "1.02":',
        f"        return {_BRIDGE_FIRST}",
        "    case _:",
        f"        return {_TARGET_ALONE}",
    ),
}


def _located(violations: list[Violation]) -> list[tuple[int, int, str]]:
    return [(v.line, v.column, v.message) for v in violations]


def _kinds(violations: list[Violation]) -> list[tuple[int, str]]:
    return [(v.line, v.message.split(":")[1].split()[0]) for v in violations]


class TestCtxFormReturnsOnEveryPath:
    @pytest.mark.parametrize("shape", _A_PATH_RUNS_OFF_THE_END)
    def test_a_path_that_runs_off_the_end_is_a_finding_on_the_def(self, shape: str) -> None:
        source = _ctx_form(*_A_PATH_RUNS_OFF_THE_END[shape], returns=False)

        assert _located(_check(source)) == [_RUNS_OFF_THE_END]

    @pytest.mark.parametrize("shape", _EVERY_PATH_RETURNS)
    def test_a_body_that_returns_on_every_path_is_quiet(self, shape: str) -> None:
        source = _ctx_form(*_EVERY_PATH_RETURNS[shape], returns=False)

        assert _check(source) == []

    @pytest.mark.parametrize("nothing", ["return", "return None"])
    def test_a_return_that_hands_back_nothing_is_a_finding_where_it_stands(
        self, nothing: str
    ) -> None:
        alone = _ctx_form(nothing, returns=False)
        in_a_branch = _ctx_form(
            'if ctx["incoming"] == "1.02":',
            f"    {nothing}",
            f"return {_TARGET_ALONE}",
            returns=False,
        )

        assert _located(_check(alone)) == [(3, 9, _RETURNS_NOTHING)]
        assert _located(_check(in_a_branch)) == [(4, 13, _RETURNS_NOTHING)]

    def test_a_returned_name_is_a_return_whatever_it_holds(self) -> None:
        # The rule sees that a value is handed back, not what the value is.
        source = _ctx_form('names = ["flash-target"]', "return names", returns=False)

        assert _check(source) == []

    def test_a_raise_ends_its_path_and_is_reported_only_as_itself(self) -> None:
        closes_the_body = _ctx_form(
            'if ctx["incoming"] == "1.02":',
            f"    return {_BRIDGE_FIRST}",
            'raise TestFailure("unknown revision")',
            returns=False,
        )
        leaves_the_else_open = _ctx_form(
            'if ctx["incoming"] == "0.90":',
            '    raise TestFailure("unsupported revision")',
            returns=False,
        )

        assert _kinds(_check(closes_the_body)) == [(5, "Raise")]
        assert _kinds(_check(leaves_the_else_open)) == [(2, "a"), (4, "Raise")]

    @pytest.mark.parametrize("kind", _REPORTED_AS_ITSELF)
    def test_a_compound_statement_the_form_refuses_is_reported_and_not_followed(
        self, kind: str
    ) -> None:
        source = _ctx_form(*_REPORTED_AS_ITSELF[kind], returns=False)

        assert _kinds(_check(source)) == [(3, kind)]

    def test_a_simple_statement_the_form_refuses_still_runs_on(self) -> None:
        source = _ctx_form("count = 1", "count += 1", returns=False)

        assert _kinds(_check(source)) == [(2, "a"), (4, "AugAssign")]

    def test_a_helper_that_never_returns_is_read_as_running_on(self) -> None:
        # ``_refuse`` may raise every time. That is not visible from here, and the
        # finding is the safe reading: the fix is a return the author can see.
        source = _ctx_form(
            'if ctx["incoming"] == "1.02":',
            f"    return {_BRIDGE_FIRST}",
            'self._refuse(ctx["incoming"])',
            returns=False,
        )

        assert _located(_check(source)) == [_RUNS_OFF_THE_END]

    def test_the_declared_form_is_not_held_to_it(self) -> None:
        branch = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    if self._fast:
                        return self.test("quick", self._quick)
        """
        nothing = """
            class Suite(TestComponent):
                def build_suite(self) -> TestComponent:
                    return None
        """

        assert [violation.message for violation in _check(branch)] == [_DECLARED_IF]
        assert _check(nothing) == []


class TestPureBuildSuiteAtTheCommandLine:
    def test_seeded_fixture_is_caught_and_clean_fixture_is_not(self) -> None:
        fixtures = Path(__file__).parent / "fixtures" / "hilt_check"
        out = io.StringIO()

        status = HiltCheckCommand(stdout=out, stderr=io.StringIO()).run(
            ["--select", CODE, str(fixtures)]
        )

        assert status == EXIT_VIOLATIONS
        lines = out.getvalue().splitlines()
        assert lines[0].startswith(f"{fixtures / 'seeded_suite.py'}:26:9: {CODE} ")
        assert lines[-1] == "Found 1 violation."
