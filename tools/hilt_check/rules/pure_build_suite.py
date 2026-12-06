"""``hilt/pure-build-suite`` — ``build_suite`` is a table of contents, not a program.

A declared ``build_suite(self)`` declares its composition the way a document declares
its outline: one ``return`` of nested ``self.test`` / ``self.sequence`` /
``self.parallel`` calls. That declarativeness is a defended convention, not something
the language makes impossible to violate, which is exactly why a rule exists for it.
Logic in the declared form hides which claims a run will make until the run happens;
the Floor Technician reading the summary tree, and the reviewer reading the source,
both deserve to see the same list.

``build_suite(self, ctx)`` composes the procedure from the setup snapshot. It may name
locals, call a helper, and branch with ``if`` before it returns. The claims it calls
are still this class's methods. The snapshot is read-only.

Flagged on the declared form:

- any statement other than the docstring and a single ``return``;
- inside the returned expression: conditionals (``x if c else y``, ``and``/``or``,
  comparisons), comprehensions that carry an ``if`` filter, lambdas, ``await``,
  ``yield``, and walrus assignments.

Flagged on the ctx form:

- a loop, a ``raise``, an assignment to ``self`` or a subscript, an augmented
  assignment, an assignment after the ``return``, and a second top-level ``return``;
- a call that writes the snapshot (``update``, ``setdefault``, ``pop``, ``popitem``,
  ``clear`` on the snapshot parameter), including one nested in an assignment, an
  argument, or an ``if`` test. The same method on a local list is not that call;
- inside an assigned or returned expression: the same conditionals, filters, lambdas,
  ``await``, ``yield``, and walrus assignments. The ``if`` test may compare the
  snapshot. It may not hide one of those.

Not flagged: calls (composition factories, child-suite constructors, name helpers),
f-strings, literals, attribute and subscript reads, unary/binary operators on them,
and an unfiltered comprehension. The enumeration idiom (issue #110) stamps one leaf per
core, rail, or channel from a single method:
``[self.test(f"cpu{i}", self._cpu, cpu=i) for i in range(n)]``.
That maps a known population onto leaves; it does not choose among them. A comprehension
with an ``if`` clause chooses, and is flagged. On the declared form the rule polices
control flow, not vocabulary.

Tier-2 counterpart: ``__init_subclass__`` requires ``build_suite`` to exist with the
right shape; tier 1 refuses anything but a ``TestComponent`` from it.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from typing import cast

from hilt_check.calling_convention import takes_composition_ctx
from hilt_check.model import Rule, SuiteModule, Violation

_BUILD_SUITE = "build_suite"
_DECLARED_STATEMENT = "build_suite is a table of contents — declare the composition in one return"
_CTX_STATEMENT = (
    "a ctx-form build_suite may name a local, call a helper, or branch on ctx, "
    "and it declares the composition in its returns"
)
_SNAPSHOT_WRITES = frozenset({"update", "setdefault", "pop", "popitem", "clear"})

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
# An ``if`` test may compare the snapshot. The rest of the logic set still decides
# the composition and stays flagged there.
_CONDITION_ALLOWED: tuple[type[ast.AST], ...] = (ast.Compare, ast.BoolOp)

_COMPREHENSIONS = (
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
)

type _Function = ast.FunctionDef | ast.AsyncFunctionDef


class PureBuildSuiteRule(Rule):
    """Flag statements and control-flow expressions inside ``build_suite``."""

    code = "hilt/pure-build-suite"
    summary = "build_suite(self) is one return; build_suite(self, ctx) may name locals and branch"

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
        if takes_composition_ctx(function):
            yield from self._check_ctx_statements(
                module,
                function.body,
                leading_docstring=True,
                snapshot=_snapshot_name(function),
            )
            return
        statements = list(function.body)
        if statements and _is_docstring(statements[0]):
            statements = statements[1:]
        returns = [s for s in statements if isinstance(s, ast.Return)]
        for statement in statements:
            if isinstance(statement, ast.Return):
                continue
            yield module.violation(
                statement,
                self.code,
                "logic in build_suite: "
                f"{type(statement).__name__} statement; {_DECLARED_STATEMENT}",
            )
        for statement in returns[1:]:
            yield module.violation(
                statement, self.code, "logic in build_suite: more than one return"
            )
        for statement in returns[:1]:
            if statement.value is not None:
                yield from self._check_expression(module, statement.value)

    def _check_ctx_statements(
        self,
        module: SuiteModule,
        statements: list[ast.stmt],
        *,
        leading_docstring: bool,
        snapshot: str,
    ) -> Iterable[Violation]:
        body = list(statements)
        if leading_docstring and body and _is_docstring(body[0]):
            body = body[1:]
        returns = [statement for statement in body if isinstance(statement, ast.Return)]
        first_return = body.index(returns[0]) if returns else len(body)
        for index, statement in enumerate(body):
            if isinstance(statement, ast.Return):
                continue
            if index >= first_return:
                yield self._statement(module, statement)
                continue
            allowed, inner = self._ctx_statement(module, statement, snapshot)
            if allowed:
                yield from inner
            else:
                yield self._statement(module, statement)
        for statement in returns[1:]:
            yield module.violation(
                statement, self.code, "logic in build_suite: more than one return"
            )
        for statement in returns[:1]:
            if statement.value is not None:
                yield from self._check_expression(module, statement.value, snapshot=snapshot)

    def _ctx_statement(
        self, module: SuiteModule, statement: ast.stmt, snapshot: str
    ) -> tuple[bool, list[Violation]]:
        """Whether ``statement`` may stand in a ctx-form body, and findings inside it.

        A local name, a helper call, and an ``if`` may stand. Anything else is the
        finding itself, reported by the caller.
        """
        if isinstance(statement, ast.If):
            return True, [
                *self._check_ctx_condition(module, statement.test, snapshot=snapshot),
                *self._check_ctx_statements(
                    module, statement.body, leading_docstring=False, snapshot=snapshot
                ),
                *self._check_ctx_statements(
                    module, statement.orelse, leading_docstring=False, snapshot=snapshot
                ),
            ]
        named = _local_assignment_value(statement)
        if named is not None:
            return True, list(self._check_expression(module, named, snapshot=snapshot))
        call = _expression_call(statement)
        if call is not None and not _writes_snapshot(call, snapshot):
            return True, list(self._check_expression(module, call, snapshot=snapshot))
        return False, []

    def _statement(self, module: SuiteModule, statement: ast.stmt) -> Violation:
        return module.violation(
            statement,
            self.code,
            f"logic in build_suite: {type(statement).__name__} statement; {_CTX_STATEMENT}",
        )

    def _check_expression(
        self, module: SuiteModule, expression: ast.expr, *, snapshot: str | None = None
    ) -> Iterable[Violation]:
        yield from _logic_in(
            module, self.code, expression, allow_comparison=False, snapshot=snapshot
        )

    def _check_ctx_condition(
        self, module: SuiteModule, expression: ast.expr, *, snapshot: str
    ) -> Iterable[Violation]:
        yield from _logic_in(
            module, self.code, expression, allow_comparison=True, snapshot=snapshot
        )


def _logic_in(
    module: SuiteModule,
    code: str,
    expression: ast.expr,
    *,
    allow_comparison: bool,
    snapshot: str | None,
) -> Iterable[Violation]:
    for node in ast.walk(expression):
        if isinstance(node, ast.Call) and snapshot is not None and _writes_snapshot(node, snapshot):
            yield module.violation(
                node,
                code,
                f"logic in build_suite: call to {_called_name(node)} writes the snapshot; "
                "build_suite reads ctx and does not write it",
            )
            continue
        if isinstance(node, _COMPREHENSIONS) and any(
            generator.ifs for generator in node.generators
        ):
            yield module.violation(
                node,
                code,
                f"logic in build_suite: {type(node).__name__} filters the composition "
                "at build time; enumerate a known population, do not choose among it",
            )
            continue
        if allow_comparison and isinstance(node, _CONDITION_ALLOWED):
            continue
        if isinstance(node, _LOGIC_EXPRESSIONS):
            yield module.violation(
                node,
                code,
                f"logic in build_suite: {type(node).__name__} decides the composition "
                "at build time; the suite must declare its claims, not compute them",
            )


def _local_assignment_value(statement: ast.stmt) -> ast.expr | None:
    """The expression a plain local assignment names, or ``None``.

    ``x = ...``, ``x: T = ...``, and ``a, b = ...`` name locals. An assignment to an
    attribute or a subscript changes something that already exists, and a bare
    annotation names nothing.
    """
    if isinstance(statement, ast.Assign) and all(
        _is_local_target(target) for target in statement.targets
    ):
        return statement.value
    if (
        isinstance(statement, ast.AnnAssign)
        and isinstance(statement.target, ast.Name)
        and statement.value is not None
    ):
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


def _snapshot_name(function: _Function) -> str:
    """The second positional parameter: the snapshot ``build_suite`` reads."""
    return (function.args.posonlyargs + function.args.args)[1].arg


def _writes_snapshot(call: ast.Call, snapshot: str) -> bool:
    """True when ``call`` writes the setup snapshot, not some other mapping.

    ``ctx.pop(...)`` and ``update(ctx)`` write it. ``names.pop()`` pops a local
    list the suite just built, and that call may stand.
    """
    func = call.func
    if isinstance(func, ast.Attribute) and func.attr in _SNAPSHOT_WRITES:
        return _mentions(func.value, snapshot)
    if isinstance(func, ast.Name) and func.id in _SNAPSHOT_WRITES:
        return any(_mentions(node, snapshot) for node in _call_arguments(call))
    return False


def _call_arguments(call: ast.Call) -> Iterable[ast.expr]:
    yield from call.args
    yield from (keyword.value for keyword in call.keywords)


def _called_name(call: ast.Call) -> str:
    """The method or function name of a call ``_writes_snapshot`` already accepted."""
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return cast(ast.Name, func).id


def _mentions(node: ast.AST, name: str) -> bool:
    return any(isinstance(child, ast.Name) and child.id == name for child in ast.walk(node))


def _is_docstring(statement: ast.stmt) -> bool:
    return (
        isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Constant)
        and isinstance(statement.value.value, str)
    )
