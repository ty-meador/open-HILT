"""The 2.0.0 calling convention, read statically: which parameter holds which argument.

The runtime passes the framework arguments by position and never by name
(``hilt.callbacks.validate_callback``). Setup is called ``configure(utils)``; a claim,
a survey or audit hook, and ``cleanup`` are called ``fn(ctx, utils, *args, **kwargs)``.
A rule that found ``ctx`` or ``utils`` by its conventional name would go silent on a
suite that renames a parameter, so the queries here read a signature the way the
runtime binds it. Every rule that needs either argument asks here, so the convention
is stated once.

An instance method binds ``self`` before that call. A ``classmethod`` registered by
reference (``self.method`` or ``Class.method``) is the same kind of bound method:
``cls`` is already bound, and ``fn(ctx, utils)`` lands on the next two parameters.
A ``staticmethod`` is the raw function, so those two arguments are its first two
parameters.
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
# ``configure`` is always an instance method, so its services parameter is slot 1.
# A callback's slots, including a claim this class did not register, come from
# ``_framework_offset``: a staticmethod counts from 0, every other descriptor from 1.
_SETUP_SERVICES_SLOT = 1


def context_aware_methods(module: SuiteModule, klass: ast.ClassDef) -> list[FunctionDef]:
    """The members of ``klass`` the runtime calls with ``(ctx, utils)``, in source order.

    ``cleanup`` and a method registered by reference as the callback of a leaf or a
    survey/audit hook are called that way whatever their parameters are named. An
    author argument (``judge=self._below``, or ``fn=`` on ``test``) is not. A claim
    that another class registers is recognised by what it declares: it returns
    ``Verdict`` and takes the services object where the runtime passes it. On a
    ``staticmethod`` that is the second parameter; on an instance method or a
    ``classmethod`` it is the third. A ``Verdict`` helper that takes other arguments
    is not a claim, and its first argument is not ctx.
    """
    registered = module.registered_methods(klass, _LEAF_REGISTRARS | _HOOK_REGISTRARS)
    return [
        member
        for member in klass.body
        if isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef)
        and (member.name == _CLEANUP or member.name in registered or _declares_a_claim(member))
    ]


def _declares_a_claim(method: FunctionDef) -> bool:
    """A ``-> Verdict`` method this class did not register, shaped like a callback.

    The services object sits where the runtime would pass it. ``_framework_offset``
    is that index for ctx, so utils is the next parameter: slot 1 of a
    ``staticmethod``, slot 2 of an instance method or a ``classmethod``.
    """
    positional = _positional(method)
    services = _framework_offset(method) + 1
    return (
        _annotation_names(method.returns, _VERDICT)
        and len(positional) > services
        and _declares_services(positional[services])
    )


def context_parameter(method: FunctionDef) -> str | None:
    """The parameter of a context-aware method that receives ``ctx``.

    ``None`` when the method cannot take both framework arguments: registration refuses
    such a callback, so it never runs and has no ctx to read. A ``staticmethod`` takes
    ``ctx`` in its first parameter. An instance method and a ``classmethod`` take it
    in the parameter after the receiver.
    """
    positional = _positional(method)
    ctx_slot = _framework_offset(method)
    if len(positional) <= ctx_slot + 1:
        return None
    return positional[ctx_slot].arg


def takes_composition_ctx(method: FunctionDef) -> bool:
    """Whether ``build_suite`` is the ctx form the runtime will call.

    ``TestComponent.__init_subclass__`` treats two required positional parameters as
    ``build_suite(self, ctx)``, whatever the second one is named. A default, a
    keyword-only parameter, ``*args``, or ``**kwargs`` is not that form, and the
    runtime rejects it. This is not ``context_parameter``. That query describes a
    callback, which has a services parameter after ctx and a ``staticmethod`` offset.
    ``build_suite`` is not a callback, so a ``staticmethod`` is counted the same way
    the runtime counts it: two parameters, not ``_framework_offset``.
    """
    arguments = method.args
    if (
        arguments.vararg is not None
        or arguments.kwarg is not None
        or bool(arguments.kwonlyargs)
        or bool(arguments.defaults)
    ):
        return False
    return len(_positional(method)) == 2


def services_parameters(module: SuiteModule, klass: ast.ClassDef) -> dict[FunctionDef, set[str]]:
    """For each method of ``klass``, the parameters that hold the services object.

    Position decides where the runtime makes the call: the second parameter of
    ``configure``, and of a context-aware method the parameter after ``ctx``, whatever
    they are named. On a ``staticmethod`` that is the second parameter; on an instance
    method or a ``classmethod`` it is the third. Anywhere else, and in a method still
    written to the 1.x shape, the author's own declaration decides: a parameter
    annotated ``TestUtils`` or named ``utils``.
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
    """Where the runtime passes ``utils`` to ``method``, else ``None``.

    ``configure`` is always an instance method, so its services parameter is slot 1.
    A context-aware method takes utils in the parameter after ctx, which a
    ``staticmethod`` counts from the start of the list and every other descriptor
    counts after its receiver.
    """
    if method.name == _SETUP:
        return _SETUP_SERVICES_SLOT
    if method in context_aware:
        return _framework_offset(method) + 1
    return None


def _framework_offset(method: FunctionDef) -> int:
    """Index of ``ctx`` in ``method``'s own parameter list.

    A ``staticmethod`` has no receiver. A ``classmethod`` registered by reference is
    a bound method, so ``cls`` occupies slot 0 the way ``self`` does on an instance
    method, and the framework call starts at slot 1.
    """
    if _descriptor(method) == "staticmethod":
        return 0
    return 1


def _descriptor(method: FunctionDef) -> str:
    """``staticmethod``, ``classmethod``, or ``method`` from the decorator list."""
    found = "method"
    for decorator in method.decorator_list:
        name = _decorator_name(decorator)
        if name == "staticmethod":
            return "staticmethod"
        if name == "classmethod":
            found = "classmethod"
    return found


def _decorator_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Call):
        return _decorator_name(node.func)
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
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
