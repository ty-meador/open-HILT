"""``hilt/retired-names`` — a name the framework removed is reported with its replacement.

Two retirements are covered: the composition names ``case`` and ``group``, and the
``utils.ctx`` attribute.

Issue #110 settled the composition vocabulary at ``self.test`` (leaf), ``self.sequence``
(dependent children, in order) and ``self.parallel`` (independent children, concurrent).
``self.case`` and ``self.group`` were removed outright rather than deprecated: the
framework is pre-1.0 and one spelling per idea keeps the suite readable aloud.

Flagged: a call to ``.case(...)`` or ``.group(...)`` on the receiver (``self``) inside a
method of a statically known ``TestComponent`` subclass.

Not flagged: the same attribute on any other object (``match.group(1)`` is a regular
expression, not a composition), calls outside a ``TestComponent`` class, or the live names.

2.0.0 passes ctx as an argument, ``fn(ctx, utils)``, and the services object no longer
carries it (issue #173). A suite ported halfway still reads ``utils.ctx``, and the
provenance rule cannot vouch for that read, because it follows the ctx parameter.

Flagged: ``<services>.ctx`` in any method of a statically known ``TestComponent``
subclass, read or written, where ``<services>`` is a parameter that holds the services
object (see ``hilt_check.calling_convention``). In ``configure``, which receives no ctx,
the message says so instead of pointing at a parameter the method does not have.

Not flagged: ``.ctx`` on any other object, and ``ctx`` used as a plain name.

Tier-1 counterpart: none of these attributes exists any more. ``build_suite`` raises
``AttributeError`` at composition time for ``case`` and ``group``, which for a declared
``build_suite(self)`` is before any hardware is touched; a ``utils.ctx`` read raises it
when the method runs, with the fixture already powered. The rule turns either traceback
into a message that names the replacement.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator

from hilt_check.calling_convention import services_parameters
from hilt_check.model import Rule, SuiteModule, Violation

type FunctionDef = ast.FunctionDef | ast.AsyncFunctionDef

_REPLACEMENTS: dict[str, str] = {"case": "test", "group": "parallel"}
_CTX = "ctx"
_SETUP = "configure"
_CTX_REPLACEMENT = (
    "the runtime passes ctx as its own argument, (self, ctx, utils): read it from that parameter"
)
_SETUP_REPLACEMENT = "configure() receives no ctx, it returns the dict that becomes ctx"


class RetiredNamesRule(Rule):
    """Flag ``self.case``, ``self.group``, and ``utils.ctx`` inside a ``TestComponent`` subclass."""

    code = "hilt/retired-names"
    summary = (
        "compose with test(), sequence(), and parallel(), and read the ctx argument; "
        "case(), group(), and utils.ctx are retired"
    )

    def check(self, module: SuiteModule) -> Iterable[Violation]:
        """Report ``self.case`` and ``self.group`` calls, and every ``utils.ctx``.

        See the ``hilt/retired-names`` row in ``docs/hilt-check.md``.
        """
        for klass in module.hilt_classes():
            yield from self._retired_compositions(module, klass)
            yield from self._retired_ctx_attributes(module, klass)

    def _retired_compositions(
        self, module: SuiteModule, klass: ast.ClassDef
    ) -> Iterator[Violation]:
        for node in ast.walk(klass):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            replacement = _REPLACEMENTS.get(node.func.attr)
            if replacement is None:
                continue
            method = module.enclosing_method(node)
            if method is None:
                continue
            receiver = _first_parameter(method)
            if receiver is None or not _is_receiver(node.func.value, receiver):
                continue
            yield module.violation(
                node,
                self.code,
                f"{node.func.attr}() was retired on issue #110; "
                f"compose with {replacement}() instead",
            )

    def _retired_ctx_attributes(
        self, module: SuiteModule, klass: ast.ClassDef
    ) -> Iterator[Violation]:
        for method, services in services_parameters(module, klass).items():
            replacement = _SETUP_REPLACEMENT if method.name == _SETUP else _CTX_REPLACEMENT
            for node in ast.walk(method):
                if (
                    isinstance(node, ast.Attribute)
                    and node.attr == _CTX
                    and isinstance(node.value, ast.Name)
                    and node.value.id in services
                ):
                    yield module.violation(
                        node,
                        self.code,
                        f"{node.value.id}.ctx was retired in 2.0.0 (issue #173); {replacement}",
                    )


def _first_parameter(function: FunctionDef) -> str | None:
    positional = function.args.posonlyargs + function.args.args
    if not positional:
        return None
    return positional[0].arg


def _is_receiver(node: ast.expr, receiver: str) -> bool:
    return isinstance(node, ast.Name) and node.id == receiver
