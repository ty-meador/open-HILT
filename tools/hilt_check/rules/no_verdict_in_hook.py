"""``hilt/no-verdict-in-hook`` — a hook observes or prepares; it does not verdict.

A verdict is returned from a test method and nowhere else (issue #186). A survey, an
audit, and the root's ``before_each``/``after_each`` are not test methods, and each
does something different with a verdict it is handed, none of it what the author
meant:

- **A survey** returns the observation the framework publishes, or ``None``. A verdict
  is refused at run time, the refusal is logged, and the run's verdict stands. The
  author who wrote ``return PASS`` there believes they checked something.
- **An audit** returns ``None`` while the unit is healthy and raises ``TestFailure``
  when it is not. A returned verdict fails the run as a bug in the suite, on a unit
  that may be good.
- **``before_each`` / ``after_each``** return nothing that is read. ``return SKIPPED``
  there skips nothing.

Ty asked for this rule on !241 (2026-12-07): the runtime said only that a ``Verdict``
"is not JSON serializable", and a developer should meet the mistake in the editor,
named, with the shape that is right for the slot.

Flagged: ``return PASS``, ``return PASS({...})``, ``return SKIPPED``, and
``return SKIPPED("why")``, bare or module-qualified, in

- a method a statically known ``TestComponent`` subclass registers with
  ``self.use_survey`` or ``self.use_audit``;
- a function named ``before_each`` or ``after_each``, or one passed under either
  keyword to a call, including a lambda whose body is the sentinel.

Not flagged: ``raise TestFailure`` in any of them (it is how an audit fails the run);
a return inside a function nested in the hook, which is that function's own return;
``cleanup``, which ``hilt/no-verdict-in-cleanup`` covers; and a hook the rule cannot
see registered. Tier 3 is skippable by design and tier 1 is the guard.

Tier-1 counterpart: a verdict returned from a survey or an audit raises
``ContractViolation`` naming the hook, the word returned, and what the hook returns
instead; what ``before_each`` and ``after_each`` return is not read.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator

from hilt_check.model import FunctionNode, Rule, SuiteModule, Violation
from hilt_check.rules.measurement_in_node import is_named_hook, run_hooks
from hilt_check.rules.no_verdict_in_cleanup import returns_sentinel

_SENTINELS = ("PASS", "SKIPPED")
_SURVEY = "use_survey"
_AUDIT = "use_audit"

_MESSAGES = {
    _SURVEY: (
        "a survey does not return a verdict: `return {word}` is refused at run time and "
        "only logged, so the run's verdict is unaffected. Return the observation to "
        "publish, or None; move the check into a test method"
    ),
    _AUDIT: (
        "an audit does not return a verdict: `return {word}` fails the run as a bug in "
        "the suite. Return None while the unit is healthy and raise TestFailure when it "
        "is not"
    ),
    "hook": (
        "a before_each/after_each hook does not return a verdict: its return is not "
        "read, so `return {word}` does nothing. Raise to halt the run; a verdict is "
        "returned from a test method"
    ),
}


class NoVerdictInHookRule(Rule):
    """Flag a verdict returned from a survey, an audit, or a run hook."""

    code = "hilt/no-verdict-in-hook"
    summary = "a survey, an audit, and before_each/after_each do not return a verdict"

    def check(self, module: SuiteModule) -> Iterable[Violation]:
        """Report each ``return PASS`` / ``return SKIPPED`` in a hook, naming its slot.

        See the ``hilt/no-verdict-in-hook`` row in ``docs/hilt-check.md``.
        """
        for function, slot in _hooks(module):
            for site, word in _verdicts_returned(module, function):
                yield module.violation(site, self.code, _MESSAGES[slot].format(word=word))


def _hooks(module: SuiteModule) -> Iterator[tuple[FunctionNode, str]]:
    """Every hook the module shows, each with the slot whose message it gets.

    A method registered both ways is reported as an audit: that is the registration
    under which the mistake fails a run.
    """
    for klass in module.hilt_classes():
        surveys = module.registered_methods(klass, (_SURVEY,))
        audits = module.registered_methods(klass, (_AUDIT,))
        for member in klass.body:
            if not isinstance(member, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if member.name in audits:
                yield member, _AUDIT
            elif member.name in surveys:
                yield member, _SURVEY
    passed = run_hooks(module)
    for node in ast.walk(module.tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) and (
            node in passed or is_named_hook(node)
        ):
            yield node, "hook"


def _verdicts_returned(
    module: SuiteModule, function: FunctionNode
) -> Iterator[tuple[ast.AST, str]]:
    """Where ``function`` itself returns a verdict sentinel, and which word it is."""
    if isinstance(function, ast.Lambda):
        # A lambda's body is its return.
        word = _sentinel(ast.Return(value=function.body))
        if word is not None:
            yield function.body, word
        return
    for node in ast.walk(function):
        if not isinstance(node, ast.Return) or module.enclosing_function(node) is not function:
            continue
        word = _sentinel(node)
        if word is not None:
            yield node, word


def _sentinel(node: ast.Return) -> str | None:
    for word in _SENTINELS:
        if returns_sentinel(node, word):
            return word
    return None
