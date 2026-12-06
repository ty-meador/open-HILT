"""``hilt/pure-build-suite`` — ``build_suite`` declares its composition in its returns.

A declared ``build_suite(self)`` declares its composition the way a document declares
its outline: nested ``self.test`` / ``self.sequence`` / ``self.parallel`` calls. It
may name a local and branch with ``if`` on what ``__init__`` stored, so a claim that
exists for one part number and not another is chosen where the tree is built (issue
#185). The test of that ``if`` reads attributes of ``self`` and literals and nothing
else. ``self`` is frozen after ``__init__``, so the preview, the run-entry walk, a
``run(subtree=...)`` check, and the Inspector's Re-Run compare all get the same tree
from one instance. A test that called something, or read a local, the environment, a
file, or the clock, could hand two of those callers two different trees.
Declarativeness is a defended convention, not something the language makes impossible
to violate, which is exactly why a rule exists for it: the Floor Technician reading the
summary tree, and the reviewer reading the source, both deserve to see the list.

``build_suite(self, ctx)`` composes the procedure from the setup snapshot. It may name
locals, call a helper, and branch with ``if`` before it returns. The claims it calls
are still this class's methods. The snapshot is read-only, and a suite that writes it
does not compose: the run stops there, after setup has already touched the bench.

Flagged on the declared form:

- any statement other than the docstring, a local assignment, an ``if``, and a
  ``return``. A bare call is flagged here although the ctx form allows it: it names
  nothing, and on this form it could only change what the next call composes;
- in an ``if`` test, anything but an attribute or subscript read rooted at ``self``,
  a literal, and the operators that join them. A call, a local name, a module name,
  and a conditional expression are each a finding;
- the ctx form's path checks below: a second top-level ``return``, a statement after
  the ``return``, and a path that hands back no composition;
- inside an assigned or returned expression: conditionals (``x if c else y``,
  ``and``/``or``, comparisons), comprehensions that carry an ``if`` filter, lambdas,
  ``await``, ``yield``, and walrus assignments. An ``if`` statement is the one way the
  declared form chooses.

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
  second parameter and every local name an assignment binds to it, so
  ``snapshot = ctx`` and then ``snapshot.pop(...)`` is that write. ``dict(ctx)`` is a
  copy the suite owns, and ``dict(ctx).pop(...)`` is not;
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

The snapshot is followed through assigned names and no further. A helper that
receives it (``self._trim(ctx)``, ``update(ctx)``) and a container that carries it
(``[ctx][0]``) are out of reach. Nothing is guessed from what a helper is called:
``update(ctx)`` may copy and ``refresh(ctx)`` may write. Nor does the rule look inside
what it already reports. A name bound by a loop, a ``with``, or a walrus is not
followed, and a receiver picked by a conditional expression is not resolved: that line
has its finding, and the write shows once it is fixed. Where a clean line cannot settle
it the rule errs toward the finding: after an ``if`` a name holds the snapshot when
either branch left it there, and a comprehension variable that reuses such a name is
read as the snapshot.

The rule sees that every path returns a value, not what the value is: ``return names``
is a return. A helper that never returns is read as running on to the next statement.

Tier-2 counterpart: ``__init_subclass__`` requires ``build_suite`` to exist with the
right shape; tier 1 refuses anything but a ``TestComponent`` from it. Tier 1 for the
snapshot: it is read-only. ``ctx[k] = v``, ``update``, ``pop``, ``popitem``, ``clear``,
and a ``setdefault`` that would insert a key raise ``ContextImmutable`` naming the node
and what was written. The suite has configured by the time it composes, so the write
settles it ``Fail``, flagged as a bug in the suite. ``setdefault`` on a key
``configure()`` provided inserts nothing, and tier 1 answers it as a read. That refusal
is what stands behind a write this rule cannot see.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from typing import cast

from hilt_check.calling_convention import takes_composition_ctx
from hilt_check.model import Rule, SuiteModule, Violation

_BUILD_SUITE = "build_suite"
_DECLARED_STATEMENT = (
    "a declared build_suite may name a local or branch on what __init__ stored, "
    "and it declares the composition in its returns"
)
_CTX_STATEMENT = (
    "a ctx-form build_suite may name a local, call a helper, or branch on ctx, "
    "and it declares the composition in its returns"
)
_NO_COMPOSITION = "every path through build_suite returns its composition"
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

# What a declared ``if`` test may combine its reads with. Each hands back a value made
# only from its operands, so it can choose nothing that ``__init__`` did not store.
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
        "build_suite(self) may branch on what __init__ stored; "
        "build_suite(self, ctx) may also branch on ctx; every path returns a composition"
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
        # Both forms walk the same statements and paths. What differs is what an ``if``
        # may test and whether a bare call may stand, so the declared form carries its
        # receiver's name and the ctx form carries ``None``. The declared form has no
        # snapshot, so no name can hold one.
        if takes_composition_ctx(function):
            receiver, snapshot_names = None, frozenset({_snapshot_name(function)})
        else:
            receiver, snapshot_names = _receiver_name(function), frozenset[str]()
        findings, _ = self._check_statements(
            module, function.body, snapshot_names, receiver=receiver, leading_docstring=True
        )
        yield from findings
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
        snapshot_names: frozenset[str],
        *,
        receiver: str | None,
        leading_docstring: bool,
    ) -> tuple[list[Violation], frozenset[str]]:
        """Findings in one block of a ``build_suite`` body, and the snapshot's names after it.

        ``snapshot_names`` is every name that may hold the snapshot where the block
        starts. The set is carried from statement to statement because one spelling,
        ``saved.pop()``, is a snapshot write or a harmless call depending on what
        ``saved`` was last bound to. ``receiver`` names ``self`` on the declared form
        and is ``None`` on the ctx form.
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
                    findings.extend(self._check_expression(module, value, snapshot_names))
                returned = True
            elif returned:
                findings.append(self._statement(module, statement, receiver))
            else:
                inner, snapshot_names = self._body_statement(
                    module, statement, snapshot_names, receiver
                )
                findings.extend(inner)
        return findings, snapshot_names

    def _body_statement(
        self,
        module: SuiteModule,
        statement: ast.stmt,
        snapshot_names: frozenset[str],
        receiver: str | None,
    ) -> tuple[list[Violation], frozenset[str]]:
        """Findings in one statement of a ``build_suite`` body, and the snapshot's names after it.

        A local name and an ``if`` may stand on both forms, and a helper call on the ctx
        form. Anything else is the finding itself. The rule does not look inside a
        statement it reports, so a name bound in there is not followed: the body is
        already red.
        """
        if isinstance(statement, ast.If):
            if receiver is None:
                test = self._check_expression(
                    module, statement.test, snapshot_names, condition=True
                )
            else:
                test = [
                    module.violation(
                        node,
                        self.code,
                        f"logic in build_suite: {type(node).__name__} in the if test; "
                        "a declared build_suite branches only on what __init__ stored, "
                        f"an attribute of {receiver} or a literal",
                    )
                    for node in _outside_identity(statement.test, receiver)
                ]
            body, after_body = self._check_statements(
                module, statement.body, snapshot_names, receiver=receiver, leading_docstring=False
            )
            orelse, after_orelse = self._check_statements(
                module,
                statement.orelse,
                snapshot_names,
                receiver=receiver,
                leading_docstring=False,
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
            after = snapshot_names
            for target in targets:
                after = _bind(target, value, snapshot_names, after)
            return self._check_expression(module, value, snapshot_names), after
        call = _expression_call(statement)
        if call is not None and receiver is None:
            return self._check_expression(module, call, snapshot_names), snapshot_names
        return [self._statement(module, statement, receiver)], snapshot_names

    def _statement(
        self, module: SuiteModule, statement: ast.stmt, receiver: str | None
    ) -> Violation:
        allowed = _CTX_STATEMENT if receiver is None else _DECLARED_STATEMENT
        return module.violation(
            statement,
            self.code,
            f"logic in build_suite: {type(statement).__name__} statement; {allowed}",
        )

    def _check_expression(
        self,
        module: SuiteModule,
        expression: ast.expr,
        snapshot_names: frozenset[str],
        *,
        condition: bool = False,
    ) -> list[Violation]:
        """Findings in an assigned or returned expression, or in a ctx-form ``if`` test.

        ``condition`` marks a ctx-form ``if`` test, the one place a comparison may stand.
        A declared ``if`` test is held to ``_outside_identity`` instead.
        """
        findings = _logic_in(
            module,
            self.code,
            expression,
            allow_comparison=condition,
            snapshot_names=snapshot_names,
        )
        return list(findings)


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


def _outside_identity(test: ast.expr, receiver: str) -> Iterable[ast.expr]:
    """The parts of a declared ``if`` test that read something ``__init__`` did not store.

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


def _can_end_without_return(statements: list[ast.stmt]) -> bool:
    """Whether control can run off the end of ``statements`` and hand back ``None``.

    Exact for what either form's body may hold. A local assignment and a helper call run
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

    A name can, and so can ``and`` / ``or``, which hands back one of its operands
    unchanged. That one is resolved because it may stand unreported in an ``if`` test:
    ``if (ctx or fallback).pop(...) == ...`` is a write on a line with no other
    finding. A walrus and a conditional expression hand back an operand too, but
    each is a finding wherever it stands, and the rule does not look inside what it
    already reports.

    Everything else yields another object. ``dict(ctx)``, ``list(ctx)``, and
    ``{**ctx}`` build a copy the suite owns, and ``ctx["names"]`` reads an entry, which
    the snapshot hands out detached. Changing one of those changes nothing the
    framework holds, so it is not a snapshot write.
    """
    if isinstance(node, ast.Name):
        return node.id in snapshot_names
    if isinstance(node, ast.BoolOp):
        return any(_may_be_snapshot(operand, snapshot_names) for operand in node.values)
    return False


def _bind(
    target: ast.expr, value: ast.expr | None, held: frozenset[str], after: frozenset[str]
) -> frozenset[str]:
    """``after`` once ``target`` is bound to ``value``; ``None`` is a value not shown.

    ``held`` is the snapshot's names as they stood before the statement, which is what
    the right-hand side was evaluated against. It is kept apart from ``after`` so that
    ``a, b = b, a`` moves the snapshot instead of copying it. Binding is a strong
    update: a name bound to anything else stops holding the snapshot, which is why
    ``ctx = dict(ctx)`` frees ``ctx`` to be changed.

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


def _receiver_name(function: _Function) -> str:
    """The first positional parameter: the instance a declared ``if`` may read.

    ``self`` when there is none. Tier 2 refuses such a ``build_suite``, so the name
    only shapes the message.
    """
    positional = function.args.posonlyargs + function.args.args
    return positional[0].arg if positional else "self"


def _snapshot_name(function: _Function) -> str:
    """The second positional parameter: the snapshot ``build_suite`` reads."""
    return (function.args.posonlyargs + function.args.args)[1].arg


def _is_docstring(statement: ast.stmt) -> bool:
    return (
        isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Constant)
        and isinstance(statement.value.value, str)
    )
