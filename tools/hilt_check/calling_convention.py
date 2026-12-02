"""The 2.0.0 calling convention, read statically: which parameter holds which argument.

The runtime passes the framework arguments by position and never by name
(``hilt.callbacks.validate_callback``). Setup is called ``configure(utils)``; a claim,
a survey or audit hook, and ``cleanup`` are called ``fn(ctx, utils, *args, **kwargs)``.
A rule that found ``ctx`` or ``utils`` by its conventional name would go silent on a
suite that renames a parameter, so the queries here read a signature the way the
runtime binds it. Every rule that needs either argument asks here, so the convention
is stated once.
"""

from __future__ import annotations

import ast

from hilt_check.model import SuiteModule

type FunctionDef = ast.FunctionDef | ast.AsyncFunctionDef

_SETUP = "configure"
_CLEANUP = "cleanup"
_LEAF_REGISTRARS = frozenset({"test"})
_HOOK_REGISTRARS = frozenset({"use_survey", "use_audit"})
_VERDICT = "Verdict"
_SERVICES_TYPE = "TestUtils"
_SERVICES_NAME = "utils"
# Positions in a method's own parameter list, where the receiver is slot 0.
_SETUP_SERVICES_SLOT = 1
_CALLBACK_CONTEXT_SLOT = 1
_CALLBACK_SERVICES_SLOT = 2


def context_aware_methods(module: SuiteModule, klass: ast.ClassDef) -> list[FunctionDef]:
    """The members of ``klass`` the runtime calls with ``(ctx, utils)``, in source order.

    ``cleanup`` and a method registered by reference as a leaf or as a survey/audit hook
    are called that way whatever their parameters are named. A claim that another class
    registers is recognised by what it declares: it returns ``Verdict`` and takes the
    services object where the runtime passes it. A ``Verdict`` helper that takes other
    arguments is not a claim, and its first argument is not ctx.
    """
    registered = module.registered_methods(klass, _LEAF_REGISTRARS | _HOOK_REGISTRARS)
    return [
        member
        for member in klass.body
        if isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef)
        and (member.name == _CLEANUP or member.name in registered or _declares_a_claim(member))
    ]


def _declares_a_claim(method: FunctionDef) -> bool:
    positional = _positional(method)
    return (
        _annotation_names(method.returns, _VERDICT)
        and len(positional) > _CALLBACK_SERVICES_SLOT
        and _declares_services(positional[_CALLBACK_SERVICES_SLOT])
    )


def context_parameter(method: FunctionDef) -> str | None:
    """The parameter of a context-aware method that receives ``ctx``.

    ``None`` when the method cannot take both framework arguments: registration refuses
    such a callback, so it never runs and has no ctx to read.
    """
    positional = _positional(method)
    if len(positional) <= _CALLBACK_SERVICES_SLOT:
        return None
    return positional[_CALLBACK_CONTEXT_SLOT].arg


def services_parameters(module: SuiteModule, klass: ast.ClassDef) -> dict[FunctionDef, set[str]]:
    """For each method of ``klass``, the parameters that hold the services object.

    Position decides where the runtime makes the call: the second parameter of
    ``configure`` and the third of a context-aware method, whatever they are named.
    Anywhere else, and in a method still written to the 1.x shape, the author's own
    declaration decides: a parameter annotated ``TestUtils`` or named ``utils``.
    """
    context_aware = context_aware_methods(module, klass)
    found: dict[FunctionDef, set[str]] = {}
    for member in klass.body:
        if not isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        names = _declared_services(member)
        positional = _positional(member)
        slot = _services_slot(member, context_aware)
        if slot is not None and len(positional) > slot:
            names.add(positional[slot].arg)
        found[member] = names
    return found


def _services_slot(method: FunctionDef, context_aware: list[FunctionDef]) -> int | None:
    """Where the runtime passes ``utils`` to ``method``, counting the receiver; else ``None``."""
    if method.name == _SETUP:
        return _SETUP_SERVICES_SLOT
    if method in context_aware:
        return _CALLBACK_SERVICES_SLOT
    return None


def _declared_services(function: FunctionDef) -> set[str]:
    arguments = function.args
    return {
        parameter.arg
        for parameter in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
        if _declares_services(parameter)
    }


def _declares_services(parameter: ast.arg) -> bool:
    return parameter.arg == _SERVICES_NAME or _annotation_names(
        parameter.annotation, _SERVICES_TYPE
    )


def _positional(function: FunctionDef) -> list[ast.arg]:
    return function.args.posonlyargs + function.args.args


def _annotation_names(annotation: ast.expr | None, name: str) -> bool:
    """True when ``annotation`` is ``name``: bare, qualified, subscripted, or quoted."""
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        try:
            annotation = ast.parse(annotation.value, mode="eval").body
        except SyntaxError:
            return False
    if isinstance(annotation, ast.Subscript):
        annotation = annotation.value
    if isinstance(annotation, ast.Name):
        return annotation.id == name
    return isinstance(annotation, ast.Attribute) and annotation.attr == name
