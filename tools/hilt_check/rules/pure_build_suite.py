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
are still this class's methods. The snapshot is read-only, and a suite that writes it
does not compose: the run stops there, after setup has already touched the bench.

Flagged on the declared form:

- any statement other than the docstring and a single ``return``;
- inside the returned expression: conditionals (``x if c else y``, ``and``/``or``,
  comparisons), comprehensions that carry an ``if`` filter, lambdas, ``await``,
  ``yield``, and walrus assignments.

Flagged on the ctx form:

- a loop, a ``raise``, an assignment to ``self`` or a subscript, an augmented
  assignment, an assignment after the ``return``, and a second top-level ``return``;
- a path that hands back no composition: one that can run off the end of the body,
  a bare ``return``, and ``return None``. Branching is what the ctx form is for, and
  a branch with no ``return`` composes nothing on exactly the unit that takes it,
  so the suite passes on one revision and cannot run on the next;
- a snapshot write: ``update``, ``setdefault``, ``pop``, ``popitem``, or ``clear``
  looked up on the snapshot, wherever the expression stands and whether or not it is
  called there. What decides is the object, not the spelling. The snapshot is the
  second parameter and every local name bound to it, so ``snapshot = ctx`` and then
  ``snapshot.pop(...)`` is that write. ``dict(ctx)`` is a copy the suite owns, and
  ``dict(ctx).pop(...)`` is not;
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

The snapshot is followed through names and no further. A helper that receives it
(``self._trim(ctx)``, ``update(ctx)``), a container that carries it (``[ctx][0]``), and
a name bound inside a statement the rule already reports (a loop, a ``with``) are out
of reach. Nothing is guessed from what a helper is called: ``update(ctx)`` may copy and
``refresh(ctx)`` may write. Where the source cannot settle it the rule errs toward the
finding: after an ``if`` a name holds the snapshot when either branch left it there, a
comprehension variable that reuses such a name is read as the snapshot, and a walrus
only ever adds a name.

The rule sees that every path returns a value, not what the value is: ``return names``
is a return. A helper that never returns is read as running on to the next statement.

Tier-2 counterpart: ``__init_subclass__`` requires ``build_suite`` to exist with the
right shape; tier 1 refuses anything but a ``TestComponent`` from it. Tier 1 for the
snapshot: it is a read-only ``Mapping``. ``ctx[k] = v`` raises ``ContextImmutable``
naming the node and the key, and it has none of the mutating methods, so the lookup
raises ``AttributeError`` when the suite composes. That refusal is what stands behind
a write this rule cannot see.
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
_NO_COMPOSITION = "every path through a ctx-form build_suite returns its composition"
# The methods a mapping changes itself through. A plain name: the tests build their
# table from this set, so a method added here is proven against every receiver.
SNAPSHOT_WRITES = frozenset({"update", "setdefault", "pop", "popitem", "clear"})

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

# Compound statements a ctx-form body may not hold. Each is reported as itself, and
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
            findings, _ = self._check_ctx_statements(
                module,
                function.body,
                frozenset({_snapshot_name(function)}),
                leading_docstring=True,
            )
            yield from findings
            if _can_end_without_return(function.body):
                # Anchored on the ``def``: the path is a property of the whole body,
                # and the statement it leaves through may be a correct ``if``.
                yield module.violation(
                    function,
                    self.code,
                    f"logic in build_suite: a path ends without a return; {_NO_COMPOSITION}",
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
                # The declared form has no snapshot, so no name can hold one.
                yield from _logic_in(
                    module,
                    self.code,
                    statement.value,
                    allow_comparison=False,
                    snapshot_names=frozenset(),
                )

    def _check_ctx_statements(
        self,
        module: SuiteModule,
        statements: list[ast.stmt],
        snapshot_names: frozenset[str],
        *,
        leading_docstring: bool,
    ) -> tuple[list[Violation], frozenset[str]]:
        """Findings in one block of a ctx-form body, and the snapshot's names after it.

        ``snapshot_names`` is every name that may hold the snapshot where the block
        starts. The set is carried from statement to statement because one spelling,
        ``saved.pop()``, is a snapshot write or a harmless call depending on what
        ``saved`` was last bound to.
        """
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
                    inner, snapshot_names = self._check_ctx_expression(
                        module, value, snapshot_names
                    )
                    findings.extend(inner)
                returned = True
            elif returned:
                findings.append(self._statement(module, statement))
            else:
                inner, snapshot_names = self._ctx_statement(module, statement, snapshot_names)
                findings.extend(inner)
        return findings, snapshot_names

    def _ctx_statement(
        self, module: SuiteModule, statement: ast.stmt, snapshot_names: frozenset[str]
    ) -> tuple[list[Violation], frozenset[str]]:
        """Findings in one statement of a ctx-form body, and the snapshot's names after it.

        A local name, a helper call, and an ``if`` may stand. Anything else is the
        finding itself. The rule does not look inside a statement it reports, so a
        name bound in there is not followed: the body is already red.
        """
        if isinstance(statement, ast.If):
            test, snapshot_names = self._check_ctx_expression(
                module, statement.test, snapshot_names, condition=True
            )
            body, after_body = self._check_ctx_statements(
                module, statement.body, snapshot_names, leading_docstring=False
            )
            orelse, after_orelse = self._check_ctx_statements(
                module, statement.orelse, snapshot_names, leading_docstring=False
            )
            # Either branch may have run, so a name either one left holding the
            # snapshot may hold it. A missed write stops a run after setup; a finding
            # on a name one branch rebound costs a rename. A branch that returned is
            # joined like any other, although its names reach nothing below: that
            # only ever adds a finding, on a name reused for two different objects.
            return [*test, *body, *orelse], after_body | after_orelse
        assignment = _local_assignment(statement)
        if assignment is not None:
            targets, value = assignment
            findings, held = self._check_ctx_expression(module, value, snapshot_names)
            after = held
            for target in targets:
                after = _bind(target, value, held, after)
            return findings, after
        call = _expression_call(statement)
        if call is not None:
            return self._check_ctx_expression(module, call, snapshot_names)
        return [self._statement(module, statement)], snapshot_names

    def _statement(self, module: SuiteModule, statement: ast.stmt) -> Violation:
        return module.violation(
            statement,
            self.code,
            f"logic in build_suite: {type(statement).__name__} statement; {_CTX_STATEMENT}",
        )

    def _check_ctx_expression(
        self,
        module: SuiteModule,
        expression: ast.expr,
        snapshot_names: frozenset[str],
        *,
        condition: bool = False,
    ) -> tuple[list[Violation], frozenset[str]]:
        """Findings in one expression, and the snapshot's names once it has run.

        ``condition`` marks an ``if`` test, the one place a comparison may stand.
        """
        snapshot_names = _after_walruses(expression, snapshot_names)
        findings = _logic_in(
            module,
            self.code,
            expression,
            allow_comparison=condition,
            snapshot_names=snapshot_names,
        )
        return list(findings), snapshot_names


def _logic_in(
    module: SuiteModule,
    code: str,
    expression: ast.expr,
    *,
    allow_comparison: bool,
    snapshot_names: frozenset[str],
) -> Iterable[Violation]:
    for node in ast.walk(expression):
        # The attribute, not the call: ``drop = ctx.pop`` and ``map(ctx.pop, keys)``
        # reach the same method without calling it where they stand, and the snapshot
        # refuses the lookup itself.
        if (
            isinstance(node, ast.Attribute)
            and node.attr in SNAPSHOT_WRITES
            and _may_be_snapshot(node.value, snapshot_names)
        ):
            yield module.violation(
                node,
                code,
                f"logic in build_suite: {node.attr} writes the snapshot; "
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


def _can_end_without_return(statements: list[ast.stmt]) -> bool:
    """Whether control can run off the end of ``statements`` and hand back ``None``.

    Exact for what a ctx-form body may hold. A local assignment and a helper call run
    on to the next statement. A ``return`` does not. An ``if`` runs on unless both
    branches end, and a missing ``else`` is an empty branch, which always runs on:
    that is the ``if`` whose only ``return`` sits inside it.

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


def _may_be_snapshot(node: ast.expr, snapshot_names: frozenset[str]) -> bool:
    """Whether ``node`` can evaluate to the snapshot object itself.

    Only an expression that hands back one of its operands unchanged can: a name, a
    walrus, either arm of a conditional expression, any operand of ``and`` / ``or``.
    Everything else yields another object. ``dict(ctx)``, ``list(ctx)``, and
    ``{**ctx}`` build a copy the suite owns, and ``ctx["names"]`` reads an entry, which
    the snapshot hands out detached. Changing one of those changes nothing the
    framework holds, so it is not a snapshot write.
    """
    if isinstance(node, ast.Name):
        return node.id in snapshot_names
    if isinstance(node, ast.NamedExpr):
        return _may_be_snapshot(node.value, snapshot_names)
    if isinstance(node, ast.IfExp):
        return _may_be_snapshot(node.body, snapshot_names) or _may_be_snapshot(
            node.orelse, snapshot_names
        )
    if isinstance(node, ast.BoolOp):
        return any(_may_be_snapshot(operand, snapshot_names) for operand in node.values)
    return False


def _bind(
    target: ast.expr, value: ast.expr | None, held: frozenset[str], after: frozenset[str]
) -> frozenset[str]:
    """``after`` once ``target`` is bound to ``value``; ``None`` is a value not shown.

    ``held`` is the snapshot's names while the right-hand side was evaluated, kept
    apart from ``after`` so that ``a, b = b, a`` moves the snapshot instead of
    copying it. Binding is a strong update: a name bound to anything else stops
    holding the snapshot, which is why ``ctx = dict(ctx)`` frees ``ctx`` to be changed.

    Unpacking pairs each target with its value where the source shows both sides as
    displays of one length. Unpacked from anything else, the targets receive that
    object's elements, never the object: ``first, second = ctx`` binds two keys. A
    display the targets cannot be paired with, because it holds a starred element or
    is of another length, binds every target to the snapshot if any element may be
    it. Which target received it is not knowable here.
    """
    if isinstance(target, ast.Name):
        if value is not None and _may_be_snapshot(value, held):
            return after | {target.id}
        return after - {target.id}
    targets = cast(ast.Tuple | ast.List, target).elts
    values: list[ast.expr | None] = [None] * len(targets)
    if isinstance(value, ast.Tuple | ast.List):
        starred = any(isinstance(element, ast.Starred) for element in value.elts)
        if len(value.elts) == len(targets) and not starred:
            values = list(value.elts)
        else:
            snapshot = next(
                (element for element in value.elts if _may_be_snapshot(element, held)), None
            )
            values = [snapshot] * len(targets)
    for element, element_value in zip(targets, values, strict=True):
        after = _bind(element, element_value, held, after)
    return after


def _after_walruses(expression: ast.expr, snapshot_names: frozenset[str]) -> frozenset[str]:
    """``snapshot_names`` plus every name a walrus in ``expression`` binds to the snapshot.

    A walrus is a finding wherever it stands. The name is followed anyway, so a write
    through it is reported in the same pass and not after the walrus is fixed. Names
    are only added, and for the whole statement, because evaluation order inside one
    expression is not modelled. Reading one name too many as the snapshot costs a
    second finding on a line that already has one.
    """
    for node in ast.walk(expression):
        if isinstance(node, ast.NamedExpr) and _may_be_snapshot(node.value, snapshot_names):
            snapshot_names |= {node.target.id}
    return snapshot_names


def _local_assignment(statement: ast.stmt) -> tuple[list[ast.expr], ast.expr] | None:
    """The targets and the value of a plain local assignment, or ``None``.

    ``x = ...``, ``x: T = ...``, and ``a, b = ...`` name locals. An assignment to an
    attribute or a subscript changes something that already exists, and a bare
    annotation names nothing.
    """
    if isinstance(statement, ast.Assign) and all(
        _is_local_target(target) for target in statement.targets
    ):
        return statement.targets, statement.value
    if (
        isinstance(statement, ast.AnnAssign)
        and isinstance(statement.target, ast.Name)
        and statement.value is not None
    ):
        return [statement.target], statement.value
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


def _is_docstring(statement: ast.stmt) -> bool:
    return (
        isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Constant)
        and isinstance(statement.value.value, str)
    )
