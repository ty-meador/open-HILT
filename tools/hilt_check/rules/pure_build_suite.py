"""``hilt/pure-build-suite`` — ``build_suite`` declares its composition in its returns.

A suite declares its composition the way a document declares its outline: nested
``self.test`` / ``self.sequence`` / ``self.parallel`` calls. It may name a local, call
a helper, and branch with ``if`` on what ``__init__`` stored, so a claim that exists
for one part number and not another is chosen where the tree is built (issues #185,
#186). The test of that ``if`` reads attributes of ``self`` and literals and nothing
else. ``self`` is frozen after ``__init__``, so one instance declares one tree for as
long as it lives: the preview and the run of that instance agree. A test that called
something, or read a local, the environment, a file, or the clock, could hand those
two callers two different trees.

The rule speaks for one instance and no further. Two instances may declare two trees
when ``__init__`` read something that changed in between, such as the station's part
file, and that is the approved idiom, not a finding. The Inspector's Re-Run builds a
new instance for every re-run, so it looks for the picked node in each one before it
runs (Ty's ruling of 2026-12-07, !241).

"Frozen" holds against the author and not against the framework. ``self.run_data``
is empty until ``configure()`` returns and ``self.log_path`` is ``None`` until the node
runs, so a body that reads either builds one tree for the preview and another for the
run. A ``run(subtree=...)`` selection checked against the first would then execute a
claim from the second (Ikora's review of !241). Those reads are a finding wherever in
the body they stand, the ``if`` test included.

A choice that depends on the unit, and so is not known until the bench is read, is
not made here at all. That claim is declared on every unit and returns
``SKIPPED("why")`` on the units that do not need it.

Declarativeness is a defended convention, not something the language makes impossible
to violate, which is exactly why a rule exists for it: the Floor Technician reading the
summary tree, and the reviewer reading the source, both deserve to see the list.

Flagged:

- any statement other than the docstring, a local assignment, a call, an ``if``, and
  a ``return``: a loop, a ``raise``, an assignment to ``self`` or to a subscript, an
  augmented assignment, a ``with``, a ``try``, a ``match``;
- in an ``if`` test, anything but an attribute or subscript read rooted at ``self``,
  a literal, and the operators that join them. A call, a local name, a module name,
  and a conditional expression are each a finding;
- a read of ``self.run_data`` or ``self.log_path``, or of the framework's own slots
  behind them, anywhere in the body: the run fills those in after the tree has been
  previewed;
- a second top-level ``return`` and any statement after a ``return``;
- a path that hands back no composition: one that can run off the end of the body,
  a bare ``return``, and ``return None``. A branch with no ``return`` composes nothing
  for exactly the part number that takes it, so the suite runs for one and cannot
  run for the next;
- inside an assigned, called, or returned expression: conditionals
  (``x if c else y``, ``and``/``or``, comparisons), comprehensions that carry an
  ``if`` filter, lambdas, ``await``, ``yield``, and walrus assignments. An ``if``
  statement is the one way ``build_suite`` chooses.

Not flagged: calls (composition factories, child-suite constructors, name helpers),
f-strings, literals, attribute and subscript reads, unary/binary operators on them,
and an unfiltered comprehension. The enumeration idiom (issue #110) stamps one leaf per
core, rail, or channel from a single method:
``[self.test(f"cpu{i}", self._cpu, cpu=i) for i in range(n)]``.
That maps a known population onto leaves; it does not choose among them. A comprehension
with an ``if`` clause chooses, and is flagged.

The rule sees that every path returns a value, not what the value is: ``return names``
is a return. A helper that never returns is read as running on to the next statement.
Nor does it look inside a statement it already reports: a loop, a ``with``, a ``try``,
or a ``match`` is the finding, and what it does to control is not worked out.

Tier-2 counterpart: ``__init_subclass__`` requires ``build_suite`` to exist with the
right shape; tier 1 refuses anything but a ``TestComponent`` from it.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable

from hilt_check.model import Rule, SuiteModule, Violation

_BUILD_SUITE = "build_suite"
_ALLOWED_STATEMENTS = (
    "build_suite may name a local, call a helper, or branch on what __init__ stored, "
    "and it declares the composition in its returns"
)
_NO_COMPOSITION = "every path through build_suite returns its composition"

_LOGIC_EXPRESSIONS: tuple[type[ast.AST], ...] = (
    ast.IfExp,
    ast.BoolOp,
    ast.Compare,
    ast.Lambda,
    ast.Await,
    ast.Yield,
    ast.YieldFrom,
    ast.NamedExpr,
)

_COMPREHENSIONS = (
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
)

# What an ``if`` test may combine its reads with. Each hands back a value made only
# from its operands, so it can choose nothing that ``__init__`` did not store.
_IDENTITY_OPERATORS: tuple[type[ast.AST], ...] = (
    ast.Compare,
    ast.BoolOp,
    ast.UnaryOp,
    ast.BinOp,
    ast.Tuple,
    ast.List,
    ast.Set,
    ast.Slice,
)

# What the run writes on the instance. ``self`` is frozen against the author, and the
# framework still fills these in: ``run_data`` when ``configure()`` returns, the rest
# as the node starts and settles. The public names are the ones an author would reach
# for; the slots behind them are listed so the rule cannot be stepped around by one
# underscore.
_LIFECYCLE_STATE = frozenset(
    {"run_data", "log_path", "_ctx", "_log_path", "_run_position", "_summary_tree"}
)

# Compound statements a build_suite body may not hold. Each is reported as itself, and
# what it does to control is not worked out: a loop may run no times, a ``with`` may
# swallow what its body raised, a ``match`` may or may not be exhaustive.
_UNMODELLED_FLOW: tuple[type[ast.stmt], ...] = (
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.With,
    ast.AsyncWith,
    ast.Try,
    ast.TryStar,
    ast.Match,
)

type _Function = ast.FunctionDef | ast.AsyncFunctionDef


class PureBuildSuiteRule(Rule):
    """Flag statements and control-flow expressions inside ``build_suite``."""

    code = "hilt/pure-build-suite"
    summary = (
        "build_suite may branch on what __init__ stored and returns a composition on every path"
    )

    def check(self, module: SuiteModule) -> Iterable[Violation]:
        """Report statements and control flow inside ``build_suite``.

        See the ``hilt/pure-build-suite`` row in ``docs/hilt-check.md``.
        """
        for klass in module.hilt_classes():
            for member in klass.body:
                is_def = isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef)
                if is_def and member.name == _BUILD_SUITE:
                    yield from self._check_body(module, member)

    def _check_body(self, module: SuiteModule, function: _Function) -> Iterable[Violation]:
        receiver = _receiver_name(function)
        yield from self._check_statements(module, function.body, receiver, leading_docstring=True)
        for read in _lifecycle_reads(function, receiver):
            yield module.violation(
                read,
                self.code,
                f"logic in build_suite: {receiver}.{read.attr} is filled in by the run, so "
                "the tree previewed before configure() is not the tree that runs after it; "
                "branch only on what __init__ stored, and let a claim the unit decides "
                'return SKIPPED("why")',
            )
        if _can_end_without_return(function.body):
            # Anchored on the ``def``: the path is a property of the whole body, and
            # the statement it leaves through may be a correct ``if``.
            yield module.violation(
                function,
                self.code,
                f"logic in build_suite: a path ends without a return; {_NO_COMPOSITION}",
            )

    def _check_statements(
        self,
        module: SuiteModule,
        statements: list[ast.stmt],
        receiver: str,
        *,
        leading_docstring: bool,
    ) -> list[Violation]:
        """Findings in one block of a ``build_suite`` body."""
        body = list(statements)
        if leading_docstring and body and _is_docstring(body[0]):
            body = body[1:]
        findings: list[Violation] = []
        returned = False
        for statement in body:
            if isinstance(statement, ast.Return):
                value = statement.value
                if returned:
                    findings.append(
                        module.violation(
                            statement, self.code, "logic in build_suite: more than one return"
                        )
                    )
                elif value is None or _is_none(value):
                    findings.append(
                        module.violation(
                            statement,
                            self.code,
                            f"logic in build_suite: return hands back nothing; {_NO_COMPOSITION}",
                        )
                    )
                else:
                    findings.extend(self._check_expression(module, value))
                returned = True
            elif returned:
                findings.append(self._statement(module, statement))
            else:
                findings.extend(self._body_statement(module, statement, receiver))
        return findings

    def _body_statement(
        self, module: SuiteModule, statement: ast.stmt, receiver: str
    ) -> list[Violation]:
        """Findings in one statement that stands before the block's ``return``.

        A local name, a helper call, and an ``if`` may stand. Anything else is the
        finding itself, and the rule does not look inside a statement it reports.
        """
        if isinstance(statement, ast.If):
            test = [
                module.violation(
                    node,
                    self.code,
                    f"logic in build_suite: {type(node).__name__} in the if test; "
                    "build_suite branches only on what __init__ stored, "
                    f"an attribute of {receiver} or a literal",
                )
                for node in _outside_identity(statement.test, receiver)
            ]
            body = self._check_statements(module, statement.body, receiver, leading_docstring=False)
            orelse = self._check_statements(
                module, statement.orelse, receiver, leading_docstring=False
            )
            return [*test, *body, *orelse]
        value = _local_assignment(statement)
        if value is None:
            value = _expression_call(statement)
        if value is not None:
            return self._check_expression(module, value)
        return [self._statement(module, statement)]

    def _statement(self, module: SuiteModule, statement: ast.stmt) -> Violation:
        return module.violation(
            statement,
            self.code,
            f"logic in build_suite: {type(statement).__name__} statement; {_ALLOWED_STATEMENTS}",
        )

    def _check_expression(self, module: SuiteModule, expression: ast.expr) -> list[Violation]:
        """Findings in an assigned, called, or returned expression."""
        findings: list[Violation] = []
        for node in ast.walk(expression):
            if isinstance(node, _COMPREHENSIONS) and any(g.ifs for g in node.generators):
                findings.append(
                    module.violation(
                        node,
                        self.code,
                        f"logic in build_suite: {type(node).__name__} filters the composition "
                        "at build time; enumerate a known population, do not choose among it",
                    )
                )
                continue
            if isinstance(node, _LOGIC_EXPRESSIONS):
                findings.append(
                    module.violation(
                        node,
                        self.code,
                        f"logic in build_suite: {type(node).__name__} decides the composition "
                        "inside an expression; branch with an if statement on what __init__ "
                        "stored, and return a composition on every path",
                    )
                )
        return findings


def _outside_identity(test: ast.expr, receiver: str) -> Iterable[ast.expr]:
    """The parts of an ``if`` test that read something ``__init__`` did not store.

    An attribute or subscript read rooted at ``receiver`` reads the frozen instance,
    and a literal is the same on every call. ``_IDENTITY_OPERATORS`` only join those.
    Anything else is yielded once, without looking inside it: a call may read the
    clock or a file, a local may hold what a call returned, and a module name may be
    rebound. Each of those could hand two callers two trees from one instance. A
    subscript's index is a read of its own and is held to the same test.
    """
    if isinstance(test, ast.Constant):
        return
    if isinstance(test, ast.Attribute | ast.Subscript):
        if isinstance(test, ast.Subscript):
            yield from _outside_identity(test.slice, receiver)
        base = test.value
        if isinstance(base, ast.Name) and base.id == receiver:
            return
        if isinstance(base, ast.Attribute | ast.Subscript):
            yield from _outside_identity(base, receiver)
            return
        yield base
        return
    if isinstance(test, _IDENTITY_OPERATORS):
        for child in ast.iter_child_nodes(test):
            if isinstance(child, ast.expr):
                yield from _outside_identity(child, receiver)
        return
    yield test


def _lifecycle_reads(function: _Function, receiver: str) -> list[ast.Attribute]:
    """Every read of run-written state on ``receiver`` in the body, in source order.

    The whole body is walked, not only the ``if`` tests. A leaf named from
    ``self.run_data`` or a comprehension sized by it changes the tree as surely as a
    branch does, and an attribute read is otherwise allowed in an expression.
    """
    reads = [
        node
        for node in ast.walk(function)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == receiver
        and node.attr in _LIFECYCLE_STATE
    ]
    return sorted(reads, key=lambda node: (node.lineno, node.col_offset))


def _can_end_without_return(statements: list[ast.stmt]) -> bool:
    """Whether control can run off the end of ``statements`` and hand back ``None``.

    Exact for what the body may hold. A local assignment and a helper call run on to
    the next statement. A ``return`` does not. An ``if`` runs on unless both branches
    end, and a missing ``else`` is an empty branch, which always runs on: that is the
    ``if`` whose only ``return`` sits inside it.

    A ``raise`` ends its path and hands nothing back, so it is not this finding. A
    loop, ``with``, ``try``, or ``match`` is reported in its own right and the path
    into it is left alone: the body is already red, and saying it falls through
    would be a guess. Every other reported statement is simple and runs on.
    """
    for statement in statements:
        if isinstance(statement, (ast.Return, ast.Raise, *_UNMODELLED_FLOW)):
            return False
        if isinstance(statement, ast.If) and not (
            _can_end_without_return(statement.body) or _can_end_without_return(statement.orelse)
        ):
            return False
    return True


def _is_none(value: ast.expr) -> bool:
    return isinstance(value, ast.Constant) and value.value is None


def _local_assignment(statement: ast.stmt) -> ast.expr | None:
    """The value of a plain local assignment, or ``None``.

    ``x = ...``, ``x: T = ...``, and ``a, b = ...`` name locals. An assignment to an
    attribute or a subscript changes something that already exists, and a bare
    annotation names nothing.
    """
    if isinstance(statement, ast.Assign) and all(
        _is_local_target(target) for target in statement.targets
    ):
        return statement.value
    if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
        return statement.value
    return None


def _is_local_target(target: ast.expr) -> bool:
    if isinstance(target, ast.Tuple | ast.List):
        return all(_is_local_target(element) for element in target.elts)
    return isinstance(target, ast.Name)


def _expression_call(statement: ast.stmt) -> ast.Call | None:
    if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
        return statement.value
    return None


def _receiver_name(function: _Function) -> str:
    """The first positional parameter: the instance an ``if`` test may read.

    ``self`` when there is none. Tier 2 refuses such a ``build_suite``, so the name
    only shapes the message.
    """
    positional = function.args.posonlyargs + function.args.args
    return positional[0].arg if positional else "self"


def _is_docstring(statement: ast.stmt) -> bool:
    return (
        isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Constant)
        and isinstance(statement.value.value, str)
    )
