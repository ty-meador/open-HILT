"""Validate context-aware callbacks before a misbound argument can decide a verdict."""

import functools
import inspect
from annotationlib import Format
from collections.abc import Callable
from typing import Any

from hilt.errors import CallbackSignatureError

_CONTEXT = object()
_SERVICES = object()


def _parameter_for(bound: inspect.BoundArguments, marker: object) -> inspect.Parameter:
    """Find the framework argument without inspecting or comparing an author's values."""
    for name, value in bound.arguments.items():
        parameter = bound.signature.parameters[name]
        if value is marker or (
            parameter.kind is inspect.Parameter.VAR_POSITIONAL
            and any(item is marker for item in value)
        ):
            return parameter
    raise AssertionError("a bound positional framework argument must have a parameter")


def _overlap_remedy(
    fn: Callable[..., Any],
    old: inspect.BoundArguments,
    new: inspect.BoundArguments,
    services: inspect.Parameter,
    positional_inputs: int,
) -> str:
    parameters = new.signature.parameters.values()
    if tuple(p.kind for p in parameters) == (
        inspect.Parameter.VAR_POSITIONAL,
        inspect.Parameter.VAR_KEYWORD,
    ):
        return "preserve the wrapped callback's signature with functools.wraps"

    if services.default is not inspect.Parameter.empty and services.name not in {"ctx", "utils"}:
        # A legacy readiness flag can land here even with zero author arguments.
        # Never print an arbitrary default: it may itself be a credential.
        default = repr(services.default) if isinstance(services.default, bool) else "..."
        method = getattr(fn, "__name__", "claim")
        receiver = "self, " if inspect.ismethod(fn) else ""
        return (
            "require ctx and utils and declare the optional input keyword-only, as "
            f"def {method}({receiver}ctx, utils, *, {services.name}={default})"
        )
    if positional_inputs:
        for p in parameters:
            if p.kind is inspect.Parameter.VAR_POSITIONAL and p.name in new.arguments:
                return (
                    f"replace *{p.name} with a keyword-only input and pass it by keyword, "
                    f"as fn(ctx, utils, *, {p.name}=())"
                )
        # Every optional positional author input must move. Moving just one can
        # leave the preceding input free to fill the 1.x services slot.
        optional = [
            p
            for p in list(parameters)[2 : 2 + positional_inputs]
            if p.default is not inspect.Parameter.empty
        ]
        if optional:
            names = ", ".join(f"`{p.name}`" for p in optional)
            example = ", ".join(f"{p.name}=value" for p in optional)
            if any(p.kind is inspect.Parameter.POSITIONAL_ONLY for p in optional):
                return f"declare {names} keyword-only and pass by keyword, as {example}"
            return f"pass {names} by keyword, as {example}, or declare the inputs keyword-only"

    old_names = ", ".join(old.arguments)
    new_names = ", ".join(new.arguments)
    return (
        f"both calls bind: 1.x fills ({old_names}) and 2.0.0 fills ({new_names}). "
        "Require two positional framework arguments before any author input"
    )


def _callback_name(fn: Callable[..., Any]) -> str:
    target = fn.func if isinstance(fn, functools.partial) else fn
    return getattr(target, "__qualname__", type(target).__qualname__)


def validate_callback(
    fn: Callable[..., Any],
    registration: str,
    *,
    node: str,
    args: tuple[object, ...] = (),
    kwargs: dict[str, object] | None = None,
) -> None:
    """Require the 2.0.0 call to bind and the 1.x call with identical author inputs to fail."""
    location = f"{registration} callback {_callback_name(fn)}"
    keywords = kwargs or {}
    signature = inspect.signature(fn, annotation_format=Format.STRING)
    try:
        current = signature.bind(_CONTEXT, _SERVICES, *args, **keywords)
    except TypeError as error:
        try:
            signature.bind(_SERVICES, *args, **keywords)
        except TypeError:
            remedy = f"match the arguments to fn(ctx, utils, *args, **kwargs): {error}"
        else:
            remedy = (
                "with the supplied arguments the callback accepts one framework argument "
                f"where 2.0.0 passes two ({error}). Add ctx as the first framework parameter "
                "of a 1.x callback"
            )
        raise CallbackSignatureError(node, f"{location}: {remedy}") from error
    try:
        legacy = signature.bind(_SERVICES, *args, **keywords)
    except TypeError:
        return
    services = _parameter_for(current, _SERVICES)
    name = ("*" if services.kind is inspect.Parameter.VAR_POSITIONAL else "") + services.name
    remedy = _overlap_remedy(fn, legacy, current, services, len(args))
    raise CallbackSignatureError(
        node, f"{location}: `{name}` would receive the services object. {remedy}"
    )
