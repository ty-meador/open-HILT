"""The single public test node and its framework-owned lifecycle."""

import asyncio
import contextlib
import functools
import inspect
import math
import os
import re
import signal
import weakref
from annotationlib import Format, ForwardRef
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MethodType, TracebackType
from typing import Any, ClassVar, cast, final, overload

from hilt.artifacts import Artifact
from hilt.callbacks import validate_callback
from hilt.errors import (
    ContractViolation,
    ExternalIntegrationFailure,
    FrameworkContractViolation,
    OperatorInterrupt,
    TestFailure,
)
from hilt.evidence import declared_evidence
from hilt.executor import DEFAULT_EXEC_OUTPUT_BUDGET
from hilt.hooks import (
    AfterEachContext,
    AfterEachHook,
    AuditHook,
    BeforeEachContext,
    BeforeEachHook,
    HookFunction,
    IntegrationHooks,
    SurveyHook,
    invoke_integration_hook,
)
from hilt.lifecycle import (
    AuditSignal,
    ChildBoundary,
    EvidenceContract,
    Outcome,
    Phase,
    RunAbort,
    Slot,
    State,
    TimeBudget,
    TimeBudgetClock,
    TimeoutEvidence,
)
from hilt.measurement import current_utils
from hilt.redaction import compile_redact_ctx
from hilt.results import NodeType, RunResult, SummaryTreeNode
from hilt.run_data import MEASUREMENTS_KEY, CompositionContext, JsonObject, snapshot_run_data
from hilt.utils import NodeRuntime, RunContext, TestUtils, node_runtime
from hilt.verdict import Verdict

type _TestFunction = Callable[..., Awaitable[Verdict]]
type _TimedCall = Callable[[tuple[TimeBudgetClock, ...], object], Awaitable[object]]


def _redact_ctx_patterns_of(base: type) -> tuple[re.Pattern[str], ...]:
    """The compiled ``redact_ctx`` a base class carries, or nothing for a mixin."""
    patterns: object = getattr(base, "_redact_ctx_patterns", ())
    return cast("tuple[re.Pattern[str], ...]", patterns)


_SEALED_METHODS = frozenset(
    {
        "__delattr__",
        "__init_subclass__",
        "__setattr__",
        "test",
        "discrete_log_file",
        "parallel",
        "log_path",
        "main",
        "_execute_run",
        "run",
        "sequence",
        "_run_lifecycle",
        "_run_timed_window",
        "_settle_deadline_cut",
        "_deadline_outcome",
        "_deadline_failure",
        "_run_parallel",
        "_run_sequence",
        "_node_type",
        "_pending_summary_tree",
        "_declared_subtree",
        "_missing_selection",
        "_to_result",
        "_finish_result",
        "_aborted_result",
        "_configure_and_merge_context",
        "_capture_hook_artifact",
        "_capture_hook_result",
        "_run_audit_loop",
        "_run_surveys",
        "_run_suite_with_audits",
        "_run_after_each",
        "_run_cleanup",
        "use_survey",
        "use_audit",
    }
)
_LIFECYCLE_COROUTINES = frozenset({"configure", "cleanup"})
_FINALIZATION_TIMEOUT_SECONDS = 30.0
_OPERATOR_SIGNALS: tuple[signal.Signals, signal.Signals] = (signal.SIGINT, signal.SIGTERM)


def _escalate_operator_interrupt(signum: int) -> None:
    """Second operator signal during finalization: leave immediately."""
    os._exit(128 + int(signum))


@final
class _OperatorSignalGuard:
    """SIGINT/SIGTERM for one live run. First signal aborts; second exits.

    Installed on the running loop only while `_execute_run` is in flight. The first
    signal fires the shared `RunAbort` with an `OperatorInterrupt`, hard-closes
    every registered transport, and cancels the lifecycle task. A second signal
    inside that window calls `_escalate_operator_interrupt`.
    """

    def __init__(
        self,
        run_abort: RunAbort,
        seed: NodeRuntime,
        lifecycle: asyncio.Task[RunResult | None],
    ) -> None:
        self._run_abort = run_abort
        self._seed = seed
        self._lifecycle = lifecycle
        self._signals_seen = 0
        self._installed: tuple[signal.Signals, ...] = ()
        self._close_task: asyncio.Task[None] | None = None

    def install(self, loop: asyncio.AbstractEventLoop) -> None:
        """Bind SIGINT and SIGTERM on `loop`. Records each bind as it succeeds.

        A later bind that fails still leaves the earlier handlers on `_installed`
        so `remove` can drop a partial install.
        """
        for sig in _OPERATOR_SIGNALS:
            loop.add_signal_handler(sig, self.handle, sig)
            self._installed = (*self._installed, sig)

    def remove(self, loop: asyncio.AbstractEventLoop) -> None:
        """Drop this run's handlers so library callers never leak them."""
        for sig in self._installed:
            loop.remove_signal_handler(sig)
        self._installed = ()

    def handle(self, signum: int) -> None:
        """Route one operator signal. First aborts the run; later signals exit."""
        self._signals_seen += 1
        if self._signals_seen > 1:
            _escalate_operator_interrupt(signum)
            return
        reason = OperatorInterrupt(signum)
        self._run_abort.fire(reason)
        if not self._lifecycle.done():
            self._lifecycle.cancel()
        loop = asyncio.get_running_loop()
        self._close_task = loop.create_task(self._seed.cancel_in_flight())

    async def drain_close(self) -> None:
        """Wait for the hard-close scheduled by the first signal, if any."""
        close = self._close_task
        if close is not None:
            with contextlib.suppress(Exception):
                await close


_DEADLINE_CANCELLATION = object()
_DEADLINE_CANCEL_COUNTS: weakref.WeakKeyDictionary[asyncio.Task[Any], int] = (
    weakref.WeakKeyDictionary()
)


def _time_budget(
    node: str,
    *,
    fail_after: float | None,
    abort_after: float | None,
) -> TimeBudget | None:
    """Validate one public deadline declaration before it can touch hardware."""
    if fail_after is not None and abort_after is not None:
        raise ContractViolation(
            node,
            "fail_after and abort_after are mutually exclusive; declare exactly one or neither",
        )
    raw = fail_after if fail_after is not None else abort_after
    if raw is None:
        return None
    name = "fail_after" if fail_after is not None else "abort_after"
    value = cast("object", raw)
    duration = (
        f"{name} must be a positive finite number of seconds; "
        "pass a number of seconds greater than zero"
    )
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ContractViolation(node, duration)
    try:
        seconds = float(value)
    except Exception as error:
        raise ContractViolation(node, duration, cause=error) from error
    if not math.isfinite(seconds) or seconds <= 0:
        raise ContractViolation(node, duration)
    if fail_after is not None:
        return TimeBudget(name="fail_after", seconds=seconds)
    return TimeBudget(name="abort_after", seconds=seconds)


@contextlib.asynccontextmanager
async def _active_time_budgets(
    clocks: tuple[TimeBudgetClock, ...],
    lineage: object,
) -> AsyncGenerator[None]:
    """Charge time while at least one descendant lineage is inside its window."""
    for clock in clocks:
        clock.activate(lineage)
    try:
        yield
    finally:
        for clock in reversed(clocks):
            clock.deactivate(lineage)


def _cancel_for_deadline(task: asyncio.Task[Any], *, requests: int = 1) -> None:
    """Cancel a task with a marker and remember how many requests are framework-owned."""
    _DEADLINE_CANCEL_COUNTS[task] = _DEADLINE_CANCEL_COUNTS.get(task, 0) + requests
    task.cancel(_DEADLINE_CANCELLATION)


def _consume_deadline_cancellation(error: asyncio.CancelledError) -> bool:
    """Consume only requests emitted by this deadline engine, preserving collisions."""
    if not error.args or error.args[0] is not _DEADLINE_CANCELLATION:
        return False
    task = asyncio.current_task()
    if task is None:
        return False
    owned = _DEADLINE_CANCEL_COUNTS.pop(task, 0)
    for _ in range(owned):
        task.uncancel()
    # Any count left after the framework-owned requests are removed belongs to a
    # caller or harness collision and must keep travelling as cancellation.
    return owned > 0 and not task.cancelling()


def _consume_finalization_exception(future: asyncio.Future[object]) -> None:
    """Retrieve a late exception from a timed-out finalizer without masking its log."""
    if not future.cancelled():
        future.exception()


async def _bounded_finalization(call: Awaitable[object], *, node: str, operation: str) -> object:
    """Run shielded user finalization within the framework's evidence budget."""

    async def await_call() -> object:
        return await call

    task = asyncio.create_task(await_call())
    try:
        async with asyncio.timeout(_FINALIZATION_TIMEOUT_SECONDS):
            return await asyncio.shield(task)
    except TimeoutError as error:
        detail = (
            f"{operation} exceeded its {_FINALIZATION_TIMEOUT_SECONDS:g}-second "
            f"finalization timeout; return from {operation} within the evidence budget"
        )
        raise ContractViolation(node, detail=detail, cause=error) from error
    finally:
        if not task.done():
            task.cancel()
            task.add_done_callback(_consume_finalization_exception)


def _bind_test_arguments(
    fn: _TestFunction, args: tuple[object, ...], kwargs: dict[str, object]
) -> _TestFunction:
    """Close the developer's arguments over ``fn`` so the leaf is called as ``fn(ctx, utils)``.

    The context and utilities precede every argument the suite supplied,
    so a plain ``functools.partial`` would put it in the wrong slot.
    """
    if not args and not kwargs:
        return fn

    @functools.wraps(fn)
    async def bound(ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
        return await fn(ctx, utils, *args, **kwargs)

    return bound


@dataclass(frozen=True, slots=True)
class SubtreePath:
    """One node chosen for ``run(subtree=)``: its child positions, and what the caller chose.

    Positions are enough in a declared tree, which is the same on every run. Below a
    suite that composes from ctx they are not: another unit may put a different
    procedure in the same slot, and running whatever now sits there would execute
    something nobody chose. ``selected`` is the name and kind of the one chosen node,
    so that once the suite has composed the framework can ask whether that node is
    still there (``TestComponent._missing_selection``).

    Nothing else about an earlier run travels with a selection. What a suite composes
    is decided by its ctx alone, and a node chosen at or above such a suite runs
    whatever the unit composes (Ty's ruling of 2026-12-05, issue #177).
    """

    positions: tuple[int, ...]
    selected: tuple[str, NodeType] | None = None

    def below(self) -> SubtreePath:
        """The selection as the child at the first position receives it."""
        return SubtreePath(self.positions[1:], self.selected)


def _child_subtree(subtree: SubtreePath | None, position: int) -> tuple[bool, SubtreePath | None]:
    """Whether the child at ``position`` runs under ``subtree``, and what it passes down.

    ``None`` means no selection is in force, and an exhausted path means the current
    node is the selected one: both run every child unselected. Otherwise only the child
    at the path's head runs, carrying the rest of the path.
    """
    if subtree is None or not subtree.positions:
        return True, None
    if position != subtree.positions[0]:
        return False, None
    return True, subtree.below()


def nothing_ran_sentence(
    selected: str | None, position: int, parent: str, contains: Sequence[str]
) -> str:
    """Tell the person who chose a node that this unit's suite no longer has it.

    Written for a floor technician, not for the author: no positions as tuples, no
    class names (Ty's ruling of 2026-12-05, "log what happened in plain, easy to
    understand language"). The node's log and the Inspector's Re-Run tab both call
    this, so the technician reads one sentence in both places.

    ``position`` is spoken only when the caller gave positions and no name, where a
    count from one is the only way left to say which entry was meant.
    """
    listed = ", ".join(contains) if contains else "nothing"
    now = f"{parent} now contains: {listed}."
    if selected is None:
        entry = f"entry {position + 1}"
        return (
            f"You selected {entry} of {parent}. On this unit, {parent} has no {entry}, "
            f"so nothing was run. {now}"
        )
    return (
        f"You selected {selected}. On this unit, {parent} has changed and no longer has "
        f"{selected} in the same place, so nothing was run. {now}"
    )


def declared_tree(suite: TestComponent[Any]) -> SummaryTreeNode:
    """The tree ``suite`` declares, every node pending, without running anything.

    Package-internal: the Inspector's Re-Run adapter compares this against a saved
    run before it offers to execute any of it, so a suite that no longer matches the
    evidence is refused instead of running the wrong node under a familiar name.
    """
    return suite._pending_summary_tree()  # pyright: ignore[reportPrivateUsage]


def refused_at_entry(error: BaseException) -> TracebackType | None:
    """The traceback from the walk at run entry down, when ``error`` came out of that walk.

    Package-internal: ``hilt run`` asks, so that a suite that could not be put together
    is reported as that and not as a unit that Failed (issue #184). ``run`` and
    ``main`` make the walk through ``_declared_subtree`` and nothing else calls it, and
    it returns before any ``configure`` starts. An error whose traceback passes through
    it was therefore raised with the bench untouched, and a fault from later in the run
    cannot be mistaken for one. The error itself is left as the author raised it, so a
    developer's own harness still catches the class it always did.
    """
    walk = TestComponent._declared_subtree.__code__  # pyright: ignore[reportPrivateUsage]
    step = error.__traceback__
    while step is not None:
        if step.tb_frame.f_code is walk:
            return step
        step = step.tb_next
    return None


def _compose(component: TestComponent[Any], *snapshot: CompositionContext) -> TestComponent[Any]:
    """Call ``component.build_suite`` and refuse a return that is not a component.

    Every composition goes through here, the walk at entry and the lifecycle alike. A
    branch that falls off the end of ``build_suite`` returns ``None``, and the first use
    of that value used to raise an ``AttributeError`` about a framework attribute the
    author has never seen. The check names the node and the fix instead (issue #183). A
    suite that branches on ctx is where a missing ``return`` is likeliest, and it shows
    only on the unit that takes that branch.

    This is a function and not a method so that no suite can replace it: a method of
    the same name on an authored class would have taken over the check it is.
    """
    # The annotation is the author's promise, and this is the check of it, so the
    # value is taken as untyped before it is tested.
    composed = cast(object, component.build_suite(*snapshot))
    if not isinstance(composed, TestComponent):
        # Nothing the author wrote is on the stack by now, so no traceback can name
        # the place. The definition is the nearest line that can be opened.
        code = getattr(type(component).build_suite, "__code__", None)
        defined = (
            ""
            if code is None
            else f" (build_suite is defined at {code.co_filename}:{code.co_firstlineno})"
        )
        raise ContractViolation(
            component.name,
            f"build_suite() returned {type(composed).__name__}, not a component; "
            "return self.test(...), self.sequence(...), or self.parallel(...) "
            f"on every path through it{defined}",
        )
    return cast("TestComponent[Any]", composed)


def _function(member: object) -> object:
    """Return an instance function; class/static descriptors are not authored methods."""
    if isinstance(member, (classmethod, staticmethod)):
        return None
    return member


def _returns_verdict(member: object) -> bool:
    """Recognize the mandatory test-method return contract without resolving hints."""
    function = _function(member)
    if not inspect.isfunction(function):
        return False
    annotation = inspect.signature(function, annotation_format=Format.FORWARDREF).return_annotation
    if isinstance(annotation, ForwardRef):
        annotation = annotation.__forward_arg__
    return (
        annotation is Verdict
        or getattr(annotation, "__name__", None) == "Verdict"
        or (
            isinstance(annotation, str)
            and annotation.split("[", 1)[0].rsplit(".", maxsplit=1)[-1] == "Verdict"
        )
    )


def _is_declared_test_method(cls: type[object], name: str, member: object) -> bool:
    """Find a Verdict method, including a specialization that omits its annotation."""
    if _returns_verdict(member):
        return True
    return any(_returns_verdict(base.__dict__.get(name)) for base in cls.__mro__[1:])


class _TestComponentMeta(type):
    """Freeze an instance only after its most-derived constructor has returned."""

    def __call__(cls, *args: Any, **kwargs: Any) -> Any:
        instance = super().__call__(*args, **kwargs)
        object.__setattr__(instance, "_frozen", True)
        return instance


class TestComponent[CtxT: Mapping[str, Any] = Mapping[str, Any]](metaclass=_TestComponentMeta):
    """A claim about hardware and the procedure that produces its evidence.

    Instances accept configuration during construction and are immutable afterwards.
    Calling :meth:`main` consumes the instance: a second call raises
    :class:`ContractViolation`, preserving the first run as evidence.

    ``CtxT`` is opt-in sugar (issue #75): a suite that narrows ``configure``'s return
    to a local ``TypedDict`` and declares ``class MySuite(TestComponent[MyCtx])`` gets
    a typed ``ctx: MyCtx`` argument in cleanup, hooks, and claims. Composition and internal
    plumbing (sequence/parallel children, the
    leaf/sequence/parallel specializations) hold ``TestComponent[Any]`` instead of the
    bare, defaulted alias: they compose nodes of any ``CtxT`` and must not force every
    child onto one suite's context shape.
    """

    # pytest collects any ``Test*`` class bound in a test module, including an import;
    # the opt-out keeps every suite file that imports the atom free of collection warnings.
    __test__ = False

    __slots__ = (
        "_audits",
        "_children",
        "_ctx",
        "_discrete_log_file",
        "_evidence_declared",
        "_fn",
        "_frozen",
        "_inherits_name",
        "_log_path",
        "_name",
        "_recorded_ctx",
        "_run_position",
        "_summary_tree",
        "_surveys",
        "_time_budget",
    )

    redact_ctx: ClassVar[Sequence[str | re.Pattern[str]]] = ()
    """Ctx keys whose values are not for the record (issue #154).

    Each entry names a key ``configure()`` returns, exactly or as a regular expression
    that the key matches whole; a compiled pattern is taken as written. A subclass
    adds to its bases' entries and never replaces them. The claims read the real
    value from ``ctx`` as
    usual; the record does not carry it. ``run_data`` shows the key with the value
    ``<REDACTED>``, and a string under a redacted key is masked wherever it appears:
    the scoped log, a failure's message and comparison, evidence on a verdict,
    ``RunResult.to_json()``, and every file in the run directory. This is the same
    standard the framework holds an SSH credential to (``docs/contracts.md``,
    Evidence Contract). An invalid declaration is a ``TypeError`` at class definition.
    """

    _runtime_composition: ClassVar[bool] = False
    _redact_ctx_patterns: ClassVar[tuple[re.Pattern[str], ...]] = ()

    def __init__(
        self,
        *,
        name: str,
        discrete_log_file: bool = True,
        fail_after: float | None = None,
        abort_after: float | None = None,
    ) -> None:
        """Create a named, not-yet-run test node.

        Args:
            name: Stable node name used by logs, artifacts, and failures.
            discrete_log_file: Own a per-node timeline. Set false only when this
                composed node should roll its records into its parent.
            fail_after: Positive finite seconds before this subtree renders Fail.
            abort_after: Positive finite seconds before this subtree renders Aborted.
        """
        self._frozen = False
        # Each root gets a fresh marker. A child's position pairs its parent's marker
        # with the declared index, so a reused object cannot lend evidence to another row.
        self._run_position: object | None = None
        self._name = name
        # True only for a composition built without a name, which is a root by contract.
        self._inherits_name = False
        self._discrete_log_file = discrete_log_file
        self._time_budget = _time_budget(
            name,
            fail_after=fail_after,
            abort_after=abort_after,
        )
        self._log_path: Path | None = None
        self._surveys: list[SurveyHook] = []
        self._audits: list[AuditHook] = []
        self._fn: _TestFunction | None = None
        self._evidence_declared: tuple[str, ...] | None = None
        self._children: tuple[TestComponent[Any], ...] | None = None
        self._ctx: Mapping[str, Any] = {}
        self._recorded_ctx: JsonObject = {}
        self._summary_tree: SummaryTreeNode | None = None

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Reject malformed authored classes before an instance can touch hardware."""
        super().__init_subclass__(**kwargs)

        if "redact_ctx" in cls.__dict__:
            inherited = [rule for base in cls.__bases__ for rule in _redact_ctx_patterns_of(base)]
            cls._redact_ctx_patterns = compile_redact_ctx(
                cls.__name__, cls.redact_ctx, inherited=inherited
            )

        for name in cls.__dict__:
            if name in _SEALED_METHODS or name.startswith("_safe_"):
                msg = (
                    f"TestComponent.{name} is framework-owned and cannot be overridden; "
                    "rename the method or call the public API instead of replacing it"
                )
                raise TypeError(msg)

        for name in _LIFECYCLE_COROUTINES:
            member = cls.__dict__.get(name)
            if member is not None and not inspect.iscoroutinefunction(_function(member)):
                parameters = "self, ctx, utils" if name == "cleanup" else "self, utils"
                msg = (
                    f"{cls.__name__}.{name} must be defined with async def; "
                    f"write it as async def {name}({parameters})"
                )
                raise TypeError(msg)

        # Model the instance call without constructing a suite or touching a fixture.
        cleanup = cls.cleanup
        if inspect.isfunction(inspect.getattr_static(cls, "cleanup")):
            cleanup = MethodType(cleanup, object())
        validate_callback(cleanup, "cleanup at class definition", node=cls.__name__)

        for name, member in cls.__dict__.items():
            function = _function(member)
            if (
                inspect.isfunction(function)
                and _is_declared_test_method(cls, name, function)
                and not inspect.iscoroutinefunction(function)
            ):
                msg = (
                    f"{cls.__name__}.{name} must be defined with async def; "
                    f"write it as async def {name}(self, ctx, utils)"
                )
                raise TypeError(msg)

        build_suite = inspect.getattr_static(cls, "build_suite")
        if build_suite is TestComponent.build_suite:
            msg = (
                f"{cls.__name__}.build_suite must be overridden; "
                "define def build_suite(self) -> TestComponent on the subclass"
            )
            raise TypeError(msg)
        build_suite_function = _function(build_suite)
        if not inspect.isfunction(build_suite_function):
            msg = (
                f"{cls.__name__}.build_suite must be defined with def; "
                "assign a method, not a data attribute"
            )
            raise TypeError(msg)
        if inspect.iscoroutinefunction(build_suite_function):
            msg = (
                f"{cls.__name__}.build_suite must be defined with def, not async def; "
                "build_suite is a pure table of contents and must not await"
            )
            raise TypeError(msg)

        parameters = inspect.signature(
            build_suite_function, annotation_format=Format.STRING
        ).parameters.values()
        if len(parameters) not in (1, 2) or any(
            p.kind not in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD) or p.default is not p.empty
            for p in parameters
        ):
            raise TypeError(
                f"{cls.__name__}.build_suite must take (self) or (self, ctx) "
                "as required positional parameters"
            )
        cls._runtime_composition = len(parameters) == 2

    def __setattr__(self, name: str, value: object) -> None:
        """Permit author state only while the most-derived constructor is running."""
        if getattr(self, "_frozen", False):
            msg = f"{type(self).__name__} is immutable after construction"
            raise AttributeError(msg)
        object.__setattr__(self, name, value)

    def __delattr__(self, name: str) -> None:
        """Apply the immutable-self contract to deletion as well as assignment."""
        if getattr(self, "_frozen", False):
            msg = f"{type(self).__name__} is immutable after construction"
            raise AttributeError(msg)
        object.__delattr__(self, name)

    @property
    def name(self) -> str:
        """The stable node name used by logs, artifacts, and failures."""
        return self._name

    @property
    def discrete_log_file(self) -> bool:
        """Whether this node owns a timeline instead of rolling into its parent."""
        return self._discrete_log_file

    @property
    def log_path(self) -> Path | None:
        """Authoritative JSON Lines path, or ``None`` for a rolled-up/pending node."""
        return self._log_path

    @property
    def run_data(self) -> JsonObject:
        """A detached JSON-safe snapshot of this node's serializable context.

        This is the ctx view: what ``configure()`` provided, minus anything that is
        not JSON. A leaf's ``RunResult.run_data`` is this view plus the evidence its
        verdict carried; the merge happens when the leaf settles, so an override here
        sees only the context (issue #118). A key the suite's ``redact_ctx`` claims
        appears as ``<REDACTED>`` (issue #154), and the secret under it is redacted
        from every other entry as well (issue #180).
        """
        ctx = self._ctx
        if not isinstance(ctx, RunContext):
            return snapshot_run_data(ctx)
        return snapshot_run_data(
            ctx,
            redacted=ctx.redacted,
            redactions=ctx._redactions,  # pyright: ignore[reportPrivateUsage]
        )

    def test(
        self,
        name: str,
        fn: _TestFunction,
        /,
        *args: object,
        fail_after: float | None = None,
        abort_after: float | None = None,
        **kwargs: object,
    ) -> TestComponent[Any]:
        """Create the leaf node: a name, a verdict method, and that method's arguments.

        The framework calls ``fn(ctx, utils, *args, **kwargs)``. A suite stamps out one leaf
        per core, rail, or channel from a single method by naming each leaf and passing
        the value that varies. ``fail_after`` and ``abort_after`` are the leaf's budget
        and never reach ``fn``; a test method cannot take parameters of those names.

        The arguments are checked against ``fn``'s signature here, at composition time,
        so a leaf that could never be called fails ``build_suite``. A declared suite
        reachable in the run-entry walk is composed before the run starts, so there
        the failure comes before any hardware is touched. A suite that composes from
        ctx, and a declared suite it places, fails when the ctx-form suite composes,
        before its first test. Static checkers cannot see through this call (PEP 612
        forbids keyword parameters between ``*args`` and ``**kwargs`` of a
        ``ParamSpec``).
        """
        if not inspect.iscoroutinefunction(fn):
            method = getattr(fn, "__qualname__", repr(fn))
            msg = (
                f"test method {method} must be defined with async def; "
                "write it as async def and return PASS or raise TestFailure"
            )
            raise TypeError(msg)
        validate_callback(fn, "self.test", node=name, args=args, kwargs=kwargs)
        return _Test(
            name=name,
            fn=_bind_test_arguments(fn, args, kwargs),
            fail_after=fail_after,
            abort_after=abort_after,
            evidence_declared=declared_evidence(fn),
        )

    @overload
    def parallel(
        self,
        children: Sequence[TestComponent[Any]],
        /,
        *,
        discrete_log_file: bool = True,
        fail_after: float | None = None,
        abort_after: float | None = None,
    ) -> TestComponent[Any]: ...

    @overload
    def parallel(
        self,
        name: str,
        children: Sequence[TestComponent[Any]],
        *,
        discrete_log_file: bool = True,
        fail_after: float | None = None,
        abort_after: float | None = None,
    ) -> TestComponent[Any]: ...

    def parallel(
        self,
        name: str | Sequence[TestComponent[Any]],
        children: Sequence[TestComponent[Any]] | None = None,
        *,
        discrete_log_file: bool = True,
        fail_after: float | None = None,
        abort_after: float | None = None,
    ) -> TestComponent[Any]:
        """Compose independent children under one structured-concurrency owner.

        ``self.parallel(children)`` is the root of ``build_suite()`` and takes this
        component's name; ``self.parallel(name, children)`` names a level of its own.
        See ``sequence`` for the rule the two forms share.
        """
        name, children, inherits_name = self._composition("parallel", name, children)
        if not children:
            raise ContractViolation(
                name,
                "a parallel node must contain at least one child; "
                "pass one or more TestComponent instances",
            )
        return _Parallel(
            name=name,
            children=children,
            discrete_log_file=discrete_log_file,
            fail_after=fail_after,
            abort_after=abort_after,
            inherits_name=inherits_name,
        )

    @overload
    def sequence(
        self,
        children: Sequence[TestComponent[Any]],
        /,
        *,
        discrete_log_file: bool = True,
        fail_after: float | None = None,
        abort_after: float | None = None,
    ) -> TestComponent[Any]: ...

    @overload
    def sequence(
        self,
        name: str,
        children: Sequence[TestComponent[Any]],
        *,
        discrete_log_file: bool = True,
        fail_after: float | None = None,
        abort_after: float | None = None,
    ) -> TestComponent[Any]: ...

    def sequence(
        self,
        name: str | Sequence[TestComponent[Any]],
        children: Sequence[TestComponent[Any]] | None = None,
        *,
        discrete_log_file: bool = True,
        fail_after: float | None = None,
        abort_after: float | None = None,
    ) -> TestComponent[Any]:
        """Compose dependent children that stop at the first non-pass verdict.

        Two call forms. ``self.sequence(children)`` is the root of ``build_suite()``:
        the component already has a name, and its root takes that name instead of being
        given it a second time. ``self.sequence(name, children)`` names a level of its
        own, at the root or below it. A nameless composition is the root only: placing
        one inside another composition is a ``ContractViolation`` where it is nested,
        because two levels would then carry one name and siblings could share it.
        """
        name, children, inherits_name = self._composition("sequence", name, children)
        if not children:
            raise ContractViolation(
                name,
                "a sequence must contain at least one child; "
                "pass one or more TestComponent instances",
            )
        return _Sequence(
            name=name,
            children=children,
            discrete_log_file=discrete_log_file,
            fail_after=fail_after,
            abort_after=abort_after,
            inherits_name=inherits_name,
        )

    def _composition(
        self,
        kind: str,
        name: str | Sequence[TestComponent[Any]],
        children: Sequence[TestComponent[Any]] | None,
    ) -> tuple[str, Sequence[TestComponent[Any]], bool]:
        """Resolve either call form to a name, the children, and whether the name is inherited."""
        forms = (
            f"call self.{kind}(children) at the root of build_suite(), "
            f"or self.{kind}(name, children) for a named level"
        )
        if isinstance(name, str):
            if children is None:
                raise ContractViolation(
                    name, f"self.{kind}() was given a name and no children; {forms}"
                )
            inherits_name = False
        else:
            if children is not None:
                raise ContractViolation(
                    self.name,
                    f"self.{kind}() was given two child lists and no name; {forms}",
                )
            name, children, inherits_name = self.name, name, True
        for child in children:
            # Only the framework can tell a root from a nested node, and it can tell
            # here: the root is returned from build_suite(), never passed as a child.
            if child._inherits_name:
                raise ContractViolation(
                    name,
                    f"a nameless composition is nested under {name!r}; only the root of "
                    "build_suite() may omit its name, so give the nested one a name of "
                    "its own, such as self.sequence(name, children)",
                )
        return name, children, inherits_name

    @final
    def use_survey(self, fn: HookFunction, *, phases: Iterable[Phase] | None = None) -> None:
        """Register a survey as immutable test identity during construction.

        ``phases`` names the dispatch points the survey observes; ``None`` means all
        six. An empty selection is a ``ValueError`` here, not a survey that never
        fires. The selection is the schedule, not a guarantee of reach: a boundary the
        lifecycle never arrives at is never dispatched, and a boundary it arrives at
        without a device route still is (see ``Phase``).
        """
        if self._frozen:
            raise ContractViolation(
                self.name,
                "hooks may be registered only during construction; "
                "call use_survey or use_audit from __init__ after super().__init__",
            )
        if phases is None:
            selected = frozenset(Phase)
        else:
            selected_phases: set[Phase] = set()
            for phase in phases:
                try:
                    selected_phases.add(Phase(phase))
                except ValueError:
                    names = ", ".join(member.value for member in Phase)
                    raise ValueError(
                        f"{phase!r} is not a survey phase; pass one of {names}, "
                        "or omit phases to observe every boundary"
                    ) from None
            selected = frozenset(selected_phases)
        self._surveys.append(SurveyHook(fn=fn, phases=selected))

    @final
    def use_audit(self, *, interval: float, fn: HookFunction) -> None:
        """Register an interval audit as immutable test identity during construction."""
        if self._frozen:
            raise ContractViolation(
                self.name,
                "hooks may be registered only during construction; "
                "call use_survey or use_audit from __init__ after super().__init__",
            )
        self._audits.append(AuditHook(interval=interval, fn=fn))

    async def configure(self, utils: TestUtils[CtxT]) -> CtxT:
        """Prepare the test and return context for its suite and cleanup.

        The default returns an empty mapping typed as ``CtxT`` for the unparameterized
        case; the cast is the framework's, not a suite author's — see issue #75.
        """
        return cast(CtxT, {})

    def build_suite(self, *args: Any, **kwargs: Any) -> TestComponent[Any]:
        """Return this node's authored composition.

        Subclasses declare ``build_suite(self)`` or ``build_suite(self, ctx: CtxT)``.
        The second form reads a data-only snapshot of its own setup return.
        Both provide a table of contents assembled with ``self.test()``,
        ``self.sequence()``, and ``self.parallel()``.

        The first form is called ahead of its lifecycle as well as in it: before the
        run starts, or, below a suite that composes from ctx, when that suite composes.
        The early call is how a malformed tree is refused before this component's
        ``configure``. It must therefore return the same tree whenever it is asked,
        from construction inputs alone.
        """
        detail = (
            "build_suite() must return a test, sequence, or parallel composition; "
            "return self.test(...), self.sequence(...), or self.parallel(...)"
        )
        raise ContractViolation(self.name, detail)

    async def cleanup(self, ctx: CtxT, utils: TestUtils[CtxT]) -> None:
        """Restore state after the suite settles, regardless of its outcome."""

    @final
    async def run(
        self,
        *,
        env: Mapping[str, str] | None = None,
        env_allow: Iterable[str] | None = None,
        env_deny: Iterable[str] | None = None,
        before_each: BeforeEachHook | None = None,
        after_each: AfterEachHook | None = None,
        allow_unpaired_hooks: bool = False,
        fail_after: float | None = None,
        abort_after: float | None = None,
        output_budget: int = DEFAULT_EXEC_OUTPUT_BUDGET,
        subtree: Sequence[int] | SubtreePath | None = None,
        suite_target: str | None = None,
    ) -> RunResult:
        """Execute once, fanning root-owned integration hooks across every node.

        ``env_allow`` / ``env_deny`` select which environment variables the run
        publishes; see ``TestUtils`` for the contract. Raises ``ValueError`` when both
        are given. ``output_budget`` is the combined stdout+stderr ceiling for every
        ``exec`` this run issues, local or SSH.

        The declared tree is composed once before the run starts. A malformed
        composition therefore raises from this call what its ``build_suite`` raised,
        before any ``configure`` and before the run directory exists (issue #171). A
        suite that composes from ctx cannot be composed beforehand: its composition is
        checked when its lifecycle reaches it, after its own ``configure`` and before
        any of its tests run, and the declared components it composes are checked
        with it. The bench is in use by then, so that refusal does not raise from this
        call. The suite settles Fail as a failed setup does, and the run returns its
        result (issue #184).

        ``subtree`` confines execution to one declared node: child positions from the
        root, so ``(0, 1)`` is the second child of the root's suite. Every node on the
        path to it still runs its own configure and cleanup, because that is their
        lifecycle and the only way the selected node meets the hop its ancestors own;
        every leaf outside the subtree is left pending, never executed. This is what
        the Inspector's Re-Run tab calls (Ty's ruling of 2026-09-10, ``docs/inspector.md``);
        it is not ancestor-configure replay, which stays prohibited. A position the
        declared tree does not have raises ``ContractViolation`` before anything runs.

        A suite that composes from ctx has no children until its configure has run, so
        positions below one cannot be checked beforehand. A node chosen at or above
        such a suite runs whatever the unit composes: an earlier run never decides
        what runs. A node chosen below one is looked for once the suite has composed.
        Pass a ``SubtreePath`` to name it; the name and kind are then held to the node
        found at those positions. If it is not there, nothing below the suite runs,
        the suite logs one plain sentence saying so, and the run settles Aborted with
        no failure: nothing was judged, and nothing went wrong.

        ``suite_target`` is recorded in ``result.json`` as the loader target that
        produced the run (``path.py::SuiteClass``), so ``hilt inspect`` can offer the
        same suite for re-running without deriving one from evidence. ``hilt run``
        supplies it; a run started from a developer's own harness may leave it unset.
        """
        run_budget = _time_budget(
            self.name,
            fail_after=fail_after,
            abort_after=abort_after,
        )
        if run_budget is not None and self._time_budget is not None:
            raise ContractViolation(
                self.name,
                "a root time budget is already declared; declare exactly one "
                "fail_after or abort_after across construction and run",
            )
        selected = self._declared_subtree(subtree)
        hooks = IntegrationHooks(
            before_each=before_each,
            after_each=after_each,
            allow_unpaired=allow_unpaired_hooks,
        )
        utils = TestUtils(
            env=env,
            env_allow=env_allow,
            env_deny=env_deny,
            output_budget=output_budget,
            _integration_hooks=hooks,
            _suite_target=suite_target,
        )
        return await self._execute_run(utils, run_budget, selected)

    @final
    async def main(self, utils: TestUtils | None = None) -> RunResult:
        """Execute the sealed lifecycle with an optional framework test seed.

        A malformed declared composition raises before the lifecycle starts, as it
        does from ``run``.
        """
        seed = TestUtils() if utils is None else utils
        # There is no selection to check. The call is made for its walk, which is what
        # refuses a malformed declaration before any configure.
        self._declared_subtree(None)
        return await self._execute_run(seed, None, None)

    @final
    def _declared_subtree(self, subtree: Sequence[int] | SubtreePath | None) -> SubtreePath | None:
        """Compose the declared tree before the run directory exists; check ``subtree`` in it.

        Every run composes here, with a selection or without one, because composing is
        the check: a malformed declaration raises out of its ``build_suite``, and at
        this point no ``configure`` has run and no evidence has been written. Left to
        the lifecycle, the same error surfaces only after every ``configure`` above the
        malformed node has touched the bench (issue #171). What is composed here is
        discarded. Each node composes again in its own lifecycle, so a run that is
        not refused proceeds exactly as it would have without this walk.

        The walk stops at a suite that composes from ctx. Its children do not exist
        until its configure has run, so its composition is checked there, and so are
        the positions below it, by ``_missing_selection``, and not here.
        """
        node = self._pending_summary_tree()
        if subtree is None:
            return None
        path = subtree if isinstance(subtree, SubtreePath) else SubtreePath(tuple(subtree))
        for depth, position in enumerate(path.positions):
            if node.composition == "runtime":
                break
            if not 0 <= position < len(node.children):
                raise ContractViolation(
                    self.name,
                    f"subtree {path.positions} names child {position} of {node.name!r}, "
                    f"which declares {len(node.children)} children at depth {depth}; "
                    "give positions from the declared tree",
                )
            node = node.children[position]
        return path

    @final
    def _missing_selection(self, suite: TestComponent[Any], path: SubtreePath) -> str | None:
        """Say that the selected node is not in what this node just composed, or return None.

        ``path`` is the selection below this node, and ``suite`` is what ``build_suite``
        returned for this unit. The walk follows the positions and holds the last node
        to the selected name and kind. Position alone would run whatever now sits in
        the slot. It hands over at a component on the way, whose own composition
        answers for the rest of the path when its turn comes.

        The answer is a sentence and not a failure, because nothing failed: a
        different unit may rightly compose a different procedure. The caller logs it
        and dispatches nothing.
        """
        parent: TestComponent[Any] = self
        children: tuple[TestComponent[Any], ...] = (suite,)
        last = len(path.positions) - 1
        for depth, position in enumerate(path.positions):
            child = children[position] if 0 <= position < len(children) else None
            named = path.selected if depth == last else None
            if child is not None and named not in (None, (child.name, child._node_type())):
                child = None
            if child is None:
                name = None if path.selected is None else path.selected[0]
                return nothing_ran_sentence(
                    name, position, parent.name, [child.name for child in children]
                )
            if child._fn is None and child._children is None:
                return None
            parent = child
            children = child._children or ()
        return None

    @final
    async def _execute_run(
        self,
        seed: TestUtils,
        run_budget: TimeBudget | None,
        subtree: SubtreePath | None,
    ) -> RunResult:
        """Execute one full run with an optional root declaration from ``run()``."""
        runtime = node_runtime(seed)
        await runtime.begin_run()
        run_abort = RunAbort()
        extra = () if run_budget is None else (run_budget,)
        loop = asyncio.get_running_loop()
        lifecycle: asyncio.Task[RunResult | None] | None = None
        guard: _OperatorSignalGuard | None = None
        escaped: BaseException | None = None

        async def execute() -> RunResult | None:
            nonlocal escaped
            try:
                return await self._run_lifecycle(
                    seed,
                    run_abort,
                    isolate_context=False,
                    extra_time_budgets=extra,
                    subtree=subtree,
                )
            except BaseException as exc:
                # Task.__step__ re-raises KeyboardInterrupt/SystemExit into the loop
                # and would skip _execute_run's finally. Swallow here; re-raise after cleanup.
                if type(exc) is KeyboardInterrupt or type(exc) is SystemExit:
                    escaped = exc
                    return None
                raise

        try:
            lifecycle = asyncio.create_task(execute())
            guard = _OperatorSignalGuard(run_abort, runtime, lifecycle)
            guard.install(loop)
            result = await lifecycle
            await guard.drain_close()
            if escaped is not None:
                raise escaped
            if result is None:
                raise FrameworkContractViolation(
                    self.name, detail="the live run settled without a result"
                )
            if run_abort.fired:
                # Sweep once more at the root so a transport that settled open while its
                # task was being cancelled cannot outlive the returned Aborted tree.
                await runtime.cancel_in_flight()
            return result
        finally:
            if lifecycle is not None and not lifecycle.done():
                lifecycle.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await lifecycle
            if guard is not None:
                # Hard-close while the second-signal handler is still installed, then
                # drop it. A SIGINT during drain must escalate, not become KeyboardInterrupt.
                await guard.drain_close()
                guard.remove(loop)
            await runtime.end_run()

    @final
    async def _run_lifecycle(
        self,
        utils: TestUtils,
        run_abort: RunAbort,
        *,
        position: tuple[object, int] | None = None,
        isolate_context: bool = True,
        audit_signal: AuditSignal | None = None,
        time_budget_clocks: tuple[TimeBudgetClock, ...] = (),
        extra_time_budgets: tuple[TimeBudget, ...] = (),
        subtree: SubtreePath | None = None,
    ) -> RunResult:
        """Execute one node while preserving the tree's shared halt signal.

        ``subtree`` is the remaining selection below this node: ``None`` runs everything
        beneath it, a path names the one child that executes while its siblings stay
        pending (see ``run``).
        """
        if self._run_position is not None:
            raise ContractViolation(
                self.name,
                "a TestComponent instance may run only once; construct a new instance for each run",
            )
        object.__setattr__(self, "_run_position", object() if position is None else position)

        children = self._children
        fn = self._fn
        authored_instance = children is None and fn is None
        node_audit_signal = AuditSignal(audit_signal) if self._audits else audit_signal
        runtime = node_runtime(utils).for_node(
            self.name,
            run_abort,
            discrete_log_file=self.discrete_log_file,
            isolate_context=isolate_context and authored_instance,
            audit_signal=node_audit_signal,
        )
        utils = runtime.utils
        object.__setattr__(self, "_ctx", runtime.ctx)
        runtime.own_context(self.name, type(self)._redact_ctx_patterns)
        object.__setattr__(self, "_log_path", runtime.owned_log_path())

        integration_hooks = runtime.integration_hooks
        boundary = ChildBoundary(
            self.name,
            run_abort,
            utils.logger,
            node_audit_signal,
            time_budget_clocks=time_budget_clocks,
            redactions=runtime.redactions,
        )
        after_each_started = False
        summary_children: tuple[SummaryTreeNode, ...] = ()
        suite: TestComponent[Any] | None = None

        def log_declaration_error(node: str, error: Exception) -> None:
            utils.logger.error(
                "Could not declare pending children of %s: %s: %s",
                node,
                type(error).__name__,
                error,
            )
            if not isinstance(error, TestFailure):
                boundary.log_traceback(error)

        def interrupted_children() -> tuple[SummaryTreeNode, ...]:
            if summary_children:
                return summary_children
            composed = (suite,) if suite is not None else children
            if composed is None:
                return self._pending_summary_tree(log_declaration_error).children
            # Only the execution at this exact position can supply its sealed result.
            return tuple(
                child._summary_tree
                if child._run_position == (self._run_position, index)
                and child._summary_tree is not None
                else child._pending_summary_tree(log_declaration_error)
                for index, child in enumerate(composed)
            )

        settled_outcome: Outcome | None = None
        settled_result: RunResult | None = None
        if len(utils.logger.scope) == 1:
            integration_hooks.warn_if_unpaired(utils.logger)
        try:
            if integration_hooks.before_each is not None:
                await boundary.run(
                    Slot.BEFORE_EACH,
                    invoke_integration_hook(
                        "before_each",
                        integration_hooks.before_each,
                        BeforeEachContext(
                            name=self.name,
                            ancestor_names=utils.logger.scope,
                            bread_crumbs=utils.logger.bread_crumbs,
                            logger=utils.logger,
                            env=utils.env,
                        ),
                    ),
                )

            if not authored_instance:
                # A composite or leaf node declares no route of its own, so its topology
                # is final the moment its utils exist.
                runtime.log_exec_routing()

            if children is not None:

                async def run_composite(
                    active_clocks: tuple[TimeBudgetClock, ...],
                    _lineage: object,
                ) -> RunResult:
                    nonlocal boundary
                    boundary = ChildBoundary(
                        self.name,
                        run_abort,
                        utils.logger,
                        node_audit_signal,
                        time_budget_clocks=active_clocks,
                        redactions=runtime.redactions,
                    )
                    if isinstance(self, _Sequence):
                        return await self._run_sequence(
                            utils,
                            run_abort,
                            children,
                            audit_signal=node_audit_signal,
                            time_budget_clocks=active_clocks,
                            subtree=subtree,
                            on_declaration_error=log_declaration_error,
                        )
                    return await self._run_parallel(
                        utils,
                        run_abort,
                        children,
                        audit_signal=node_audit_signal,
                        time_budget_clocks=active_clocks,
                        subtree=subtree,
                    )

                value, timeout = await self._run_timed_window(
                    utils,
                    run_abort,
                    time_budget_clocks,
                    extra_time_budgets,
                    run_composite,
                )
                if timeout is not None:
                    summary_children = interrupted_children()
                    result = self._to_result(
                        self._deadline_outcome(
                            timeout,
                            children=summary_children,
                        ),
                        utils,
                        children=summary_children,
                    )
                elif not isinstance(value, RunResult):
                    raise FrameworkContractViolation(
                        self.name,
                        detail="a composite time window settled without a RunResult",
                    )
                else:
                    result = value
                summary_children = result.summary_tree.children
                settled_result = result
                after_each_started = True
                result = await self._run_after_each(boundary, utils, run_abort, result)
                return await self._finish_result(result, utils)

            if fn is not None:

                async def run_case(
                    active_clocks: tuple[TimeBudgetClock, ...],
                    lineage: object,
                ) -> Outcome:
                    nonlocal boundary
                    boundary = ChildBoundary(
                        self.name,
                        run_abort,
                        utils.logger,
                        node_audit_signal,
                        time_budget_clocks=active_clocks,
                        redactions=runtime.redactions,
                        evidence_contract=EvidenceContract(
                            declared=self._evidence_declared,
                            reserved=frozenset(runtime.ctx),
                        ),
                    )
                    async with _active_time_budgets(active_clocks, lineage):
                        # The test method is one of the two slots that may measure.
                        # Binding the node here, and only here, is what makes
                        # `hilt.measure` find this node and what refuses a call from
                        # cleanup or an audit task, which run outside the binding.
                        measuring = current_utils.set(utils)
                        try:
                            return await boundary.run(Slot.TEST_METHOD, fn(runtime.ctx, utils))
                        finally:
                            current_utils.reset(measuring)

                value, timeout = await self._run_timed_window(
                    utils,
                    run_abort,
                    time_budget_clocks,
                    extra_time_budgets,
                    run_case,
                )
                if timeout is not None:
                    slot = (
                        boundary.outcome.slot
                        if boundary.outcome is not None and boundary.outcome.timeout == timeout
                        else Slot.TEST_METHOD
                    )
                    outcome = self._deadline_outcome(timeout, slot=slot)
                elif not isinstance(value, Outcome):
                    raise FrameworkContractViolation(
                        self.name,
                        detail="a test time window settled without an Outcome",
                    )
                else:
                    outcome = value
                result = self._to_result(outcome, utils)
                settled_result = result
                after_each_started = True
                result = await self._run_after_each(boundary, utils, run_abort, result)
                return await self._finish_result(result, utils)

            ran_test = False
            try:
                # The test budget begins at configure, after the pre-configure
                # survey has read the bench.
                await self._run_surveys(boundary, utils, Phase.PRE_CONFIGURE)

                async def run_authored(
                    active_clocks: tuple[TimeBudgetClock, ...],
                    lineage: object,
                ) -> Outcome:
                    nonlocal boundary, ran_test, suite, summary_children
                    boundary = ChildBoundary(
                        self.name,
                        run_abort,
                        utils.logger,
                        node_audit_signal,
                        time_budget_clocks=active_clocks,
                        redactions=runtime.redactions,
                    )
                    async with _active_time_budgets(active_clocks, lineage):
                        configured = await boundary.run(
                            Slot.CONFIGURE, self._configure_and_merge_context(utils)
                        )
                        if configured.state is not None:
                            return configured
                        runtime.log_exec_routing()
                        await self._run_surveys(boundary, utils, Phase.POST_CONFIGURE)

                        async def compose() -> TestComponent[Any]:
                            if not type(self)._runtime_composition:
                                return _compose(self)
                            snapshot = cast(CompositionContext, configured.value)
                            composed = _compose(self, snapshot)
                            # Taken once, when composition returns: a later read of the
                            # snapshot must not change the record, and the line must
                            # print the object the node carries, not a second rendering.
                            # The line goes through the node's logger like any other,
                            # so the timeline's mask covers it too.
                            recorded, inputs = snapshot.record(runtime.redactions)
                            object.__setattr__(self, "_recorded_ctx", recorded)
                            utils.logger.info("build_suite ctx = %s", inputs)
                            # Every walk above stops at this node, so a declared
                            # component it has just composed has never been walked.
                            # Walked here, a malformed one is refused before any of
                            # this suite's tests run, and not after its own configure
                            # and the siblings ahead of it have used the bench (#171).
                            composed._pending_summary_tree()
                            return composed

                        # Composition is the last act of setup, and by now the bench
                        # is in use. Left to raise, a refusal ended the run with no
                        # verdict and no result.json, and the technician was handed a
                        # traceback for a unit the station had already touched. Run
                        # through the boundary under configure's policy, it settles
                        # this node as a failed setup does: Fail, flagged a developer
                        # bug unless the author raised TestFailure, with cleanup run
                        # and the record written (Ty's ruling on #184).
                        composition = await boundary.run(Slot.CONFIGURE, compose())
                        if composition.state is not None:
                            return composition
                        suite = cast("TestComponent[Any]", composition.value)
                        if subtree is not None and subtree.positions:
                            missing = self._missing_selection(suite, subtree)
                            if missing is not None:
                                # A warning, so the line stands out in the log the
                                # technician is shown. Not an error: nothing went wrong.
                                utils.logger.warning("%s", missing)
                                # The composed tree is recorded pending, so whoever
                                # reads the result sees what this unit offers instead.
                                summary_children = interrupted_children()
                                # Aborted, and no failure with it. Configure and cleanup
                                # ran and no claim did, so there is no verdict to give;
                                # a Pass over nothing would be a lie, and no failure
                                # class applies because nothing failed.
                                return Outcome(Slot.TEST_METHOD, self.name, State.ABORTED)
                        await self._run_surveys(boundary, utils, Phase.PRE_TEST)
                    # The authored suite is this node's only child, position 0. ``run``
                    # checked the selection where the tree is declared, and
                    # ``_missing_selection`` just checked it in what this node composed.
                    _, suite_subtree = _child_subtree(subtree, 0)
                    if self._audits:
                        if node_audit_signal is None:
                            raise FrameworkContractViolation(
                                self.name,
                                detail="registered audits have no cancellation signal",
                            )
                        suite_result, audit_outcome = await self._run_suite_with_audits(
                            suite,
                            utils,
                            run_abort,
                            node_audit_signal,
                            time_budget_clocks=active_clocks,
                            subtree=suite_subtree,
                        )
                    else:
                        suite_result = await suite._run_lifecycle(
                            utils,
                            run_abort,
                            position=(self._run_position, 0),
                            audit_signal=node_audit_signal,
                            time_budget_clocks=active_clocks,
                            subtree=suite_subtree,
                        )
                        audit_outcome = None
                    ran_test = True
                    if audit_outcome is not None:
                        summary_children = interrupted_children()
                        return audit_outcome
                    if suite_result is None:
                        raise FrameworkContractViolation(
                            self.name,
                            detail="suite settled without a result or audit verdict",
                        )
                    summary_children = (suite_result.summary_tree,)
                    return Outcome(
                        Slot.TEST_METHOD,
                        self.name,
                        suite_result.state,
                        failure=suite_result.failure,
                        value=suite_result.value,
                        timeout=suite_result.timeout,
                    )

                value, timeout = await self._run_timed_window(
                    utils,
                    run_abort,
                    time_budget_clocks,
                    extra_time_budgets,
                    run_authored,
                )
                if timeout is not None:
                    if suite is not None:
                        summary_children = interrupted_children()
                    slot = (
                        boundary.outcome.slot
                        if boundary.outcome is not None and boundary.outcome.timeout == timeout
                        else Slot.TEST_METHOD
                    )
                    outcome = self._deadline_outcome(
                        timeout,
                        slot=slot,
                        children=summary_children,
                    )
                elif not isinstance(value, Outcome):
                    raise FrameworkContractViolation(
                        self.name,
                        detail="an authored time window settled without an Outcome",
                    )
                else:
                    outcome = value
                settled_outcome = outcome
            finally:
                try:
                    if ran_test:
                        await self._run_surveys(boundary, utils, Phase.POST_TEST)
                finally:
                    try:
                        await self._run_surveys(boundary, utils, Phase.PRE_CLEANUP)
                    finally:
                        try:
                            await self._run_cleanup(boundary, utils)
                        finally:
                            try:
                                await self._run_surveys(boundary, utils, Phase.POST_CLEANUP)
                            finally:
                                # Owned shells outlive the post-cleanup survey and close
                                # before the parent's hop they may tunnel through, which
                                # the parent closes at this same point of its own
                                # lifecycle (#115).
                                await runtime.disconnect_opened()
            if suite is None:
                # Read a failed or timed-out setup's declaration only after teardown.
                summary_children = interrupted_children()
            result = self._to_result(outcome, utils, children=summary_children)
            settled_result = result
            after_each_started = True
            result = await self._run_after_each(boundary, utils, run_abort, result)
            return await self._finish_result(result, utils)
        except ExternalIntegrationFailure:
            settled = asyncio.create_task(
                self._settle_integration_abort(
                    boundary,
                    utils,
                    run_abort,
                    children=interrupted_children,
                    after_each_started=after_each_started,
                )
            )
            try:
                await asyncio.shield(settled)
            except asyncio.CancelledError:
                # The boundary fired the run abort before raising, so this cancellation
                # is that same halt arriving from a parallel parent, not a caller's.
                # Section 4.2: repeated cancellations must not abandon the wait — the
                # started row this node opened is owed its finished row.
                while not settled.done():
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.shield(settled)
            return settled.result()
        except asyncio.CancelledError as error:
            if run_abort.fired:
                result = self._aborted_result(
                    boundary,
                    utils,
                    run_abort,
                    children=interrupted_children(),
                )
            elif node_audit_signal is not None and node_audit_signal.reason is not None:
                # An audit cancels only its subtree, but each started node still owes
                # the integrator its completion and the Inspector its failure evidence.
                await runtime.cancel_opened()
                if after_each_started:
                    if settled_result is None:
                        raise FrameworkContractViolation(
                            self.name,
                            detail="after_each began without a settled node result",
                        ) from error
                    return await self._finish_result(settled_result, utils)
                slot = Slot.TEST_METHOD if boundary.outcome is None else boundary.outcome.slot
                result = self._to_result(
                    Outcome(slot, self.name, State.FAIL, failure=node_audit_signal.reason),
                    utils,
                    children=interrupted_children(),
                )
                # This is a new lifecycle call, not suite code suppressing the
                # delivered cancellation. Give its boundary a fresh task so a real
                # integration error cannot be mistaken for that stale cancellation.
                completion = asyncio.create_task(
                    self._run_after_each(boundary, utils, run_abort, result)
                )
                return await self._finish_result(await completion, utils)
            elif _consume_deadline_cancellation(error):
                if after_each_started:
                    if settled_result is None:
                        raise FrameworkContractViolation(
                            self.name,
                            detail="after_each began without a settled node result",
                        ) from error
                    return await self._finish_result(settled_result, utils)
                if settled_outcome is not None:
                    result = self._to_result(
                        settled_outcome,
                        utils,
                        children=summary_children,
                    )
                else:
                    fired = [clock for clock in time_budget_clocks if clock.fired]
                    if not fired:
                        raise
                    clock = min(
                        fired,
                        key=lambda candidate: candidate.fired_at or float("inf"),
                    )
                    await runtime.cancel_opened()
                    timeout = clock.evidence()
                    slot = (
                        boundary.outcome.slot
                        if boundary.outcome is not None and boundary.outcome.timeout == timeout
                        else Slot.TEST_METHOD
                    )
                    summary_children = interrupted_children()
                    result = self._to_result(
                        self._deadline_outcome(
                            timeout,
                            slot=slot,
                            children=summary_children,
                        ),
                        utils,
                        children=summary_children,
                    )
            else:
                raise
            if after_each_started:
                return await self._finish_result(result, utils)
            return await self._finish_result(
                await self._run_after_each(boundary, utils, run_abort, result),
                utils,
            )
        except BaseException:
            runtime.close_timeline()
            raise

    @final
    async def _run_timed_window(
        self,
        utils: TestUtils,
        run_abort: RunAbort,
        inherited_clocks: tuple[TimeBudgetClock, ...],
        extra_budgets: tuple[TimeBudget, ...],
        call: _TimedCall,
    ) -> tuple[object | None, TimeoutEvidence | None]:
        """Race one configure-through-test window against every active clock."""
        declarations = (*extra_budgets, *((self._time_budget,) if self._time_budget else ()))
        owned_clocks = tuple(
            TimeBudgetClock(budget, clock=utils.logger.bread_crumbs) for budget in declarations
        )
        active_clocks = (*inherited_clocks, *owned_clocks)
        settled_at: list[float | None] = [None]
        lineage = object()
        escaped: BaseException | None = None

        async def tracked_call() -> object:
            nonlocal escaped
            try:
                return await call(active_clocks, lineage)
            except BaseException as exc:
                if type(exc) is KeyboardInterrupt or type(exc) is SystemExit:
                    escaped = exc
                    return None
                raise
            finally:
                settled_at[0] = asyncio.get_running_loop().time()

        async def result_of_core() -> object:
            value = await core
            if escaped is not None:
                raise escaped
            return value

        core = asyncio.create_task(tracked_call())
        watchers = [asyncio.create_task(clock.event.wait()) for clock in active_clocks]
        try:
            if not watchers:
                return await result_of_core(), None
            await asyncio.wait([core, *watchers], return_when=asyncio.FIRST_COMPLETED)
            if run_abort.fired:
                # A harness halt is run-wide and class-intact. If its settlement and
                # a node clock become observable in the same loop turn, the deadline
                # must not consume the integration failure as a node-local cut.
                if not core.done():
                    core.cancel()
                return await result_of_core(), None
            fired = [
                clock
                for clock in active_clocks
                if clock.fired
                and (
                    settled_at[0] is None
                    or (clock.fired_at is not None and clock.fired_at <= settled_at[0])
                )
            ]
            if not fired:
                return await result_of_core(), None
            clock = min(fired, key=lambda candidate: candidate.fired_at or float("inf"))
            await self._settle_deadline_cut(core, utils)
            evidence = clock.evidence()
            utils.logger.error(
                "time budget expired: reason=%s declared=%s budget=%gs elapsed=%gs clock=%s",
                evidence.reason,
                evidence.declared,
                evidence.budget_seconds,
                evidence.elapsed_seconds,
                evidence.clock,
            )
            return None, evidence
        except asyncio.CancelledError as error:
            if run_abort.fired:
                raise
            if not _consume_deadline_cancellation(error):
                raise
            fired = [clock for clock in active_clocks if clock.fired]
            if not fired:
                raise
            clock = min(fired, key=lambda candidate: candidate.fired_at or float("inf"))
            await self._settle_deadline_cut(core, utils)
            evidence = clock.evidence()
            utils.logger.error(
                "time budget expired: reason=%s declared=%s budget=%gs elapsed=%gs clock=%s",
                evidence.reason,
                evidence.declared,
                evidence.budget_seconds,
                evidence.elapsed_seconds,
                evidence.clock,
            )
            return None, evidence
        finally:
            for watcher in watchers:
                if not watcher.done():
                    watcher.cancel()
            if watchers:
                await asyncio.gather(*watchers, return_exceptions=True)
            for clock in owned_clocks:
                clock.close()

    @final
    async def _settle_deadline_cut(
        self,
        core: asyncio.Task[object],
        utils: TestUtils,
    ) -> None:
        """Cancel the coroutine and the node-owned resources before returning evidence."""
        _cancel_for_deadline(core)

        async def settle() -> None:
            await node_runtime(utils).cancel_opened()
            await asyncio.gather(core, return_exceptions=True)

        settling = asyncio.create_task(settle())
        try:
            await asyncio.shield(settling)
        except asyncio.CancelledError:
            while not settling.done():
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.shield(settling)
            raise

    @final
    def _deadline_outcome(
        self,
        timeout: TimeoutEvidence,
        *,
        slot: Slot = Slot.TEST_METHOD,
        children: tuple[SummaryTreeNode, ...] = (),
    ) -> Outcome:
        """Apply timeout state and ordinary composite precedence to a cut node."""
        aborted = next((child for child in children if child.state is State.ABORTED), None)
        if aborted is not None:
            return Outcome(
                slot,
                self.name,
                State.ABORTED,
                failure=aborted.failure,
                timeout=timeout,
            )
        if timeout.declared == "abort_after":
            return Outcome(
                slot,
                self.name,
                State.ABORTED,
                timeout=timeout,
            )
        return Outcome(
            slot,
            self.name,
            State.FAIL,
            failure=self._deadline_failure(timeout),
            timeout=timeout,
        )

    @final
    def _deadline_failure(self, timeout: TimeoutEvidence) -> TestFailure:
        """Describe a fail-after expiry without introducing another failure class."""
        return TestFailure(
            f"time budget exceeded: {timeout.declared}={timeout.budget_seconds:g}s "
            f"at {timeout.clock}",
            {"budget_seconds": timeout.budget_seconds},
            {
                "reason": timeout.reason,
                "elapsed_seconds": timeout.elapsed_seconds,
                "clock": timeout.clock,
            },
        )

    @final
    async def _run_after_each(
        self,
        boundary: ChildBoundary,
        utils: TestUtils,
        run_abort: RunAbort,
        result: RunResult,
    ) -> RunResult:
        """Dispatch the root-owned completion hook for one settled node."""
        integration_hooks = node_runtime(utils).integration_hooks
        if integration_hooks.after_each is not None:
            try:
                await boundary.run(
                    Slot.AFTER_EACH,
                    invoke_integration_hook(
                        "after_each",
                        integration_hooks.after_each,
                        AfterEachContext(
                            name=self.name,
                            ancestor_names=utils.logger.scope,
                            bread_crumbs=utils.logger.bread_crumbs,
                            logger=utils.logger,
                            env=utils.env,
                            result=result,
                        ),
                    ),
                )
            except ExternalIntegrationFailure:
                await node_runtime(utils).cancel_in_flight()
                return self._aborted_result(
                    boundary,
                    utils,
                    run_abort,
                    children=result.summary_tree.children,
                )
            except asyncio.CancelledError:
                if not run_abort.fired:
                    raise
                return self._aborted_result(
                    boundary,
                    utils,
                    run_abort,
                    children=result.summary_tree.children,
                )
        return result

    @final
    async def _settle_integration_abort(
        self,
        boundary: ChildBoundary,
        utils: TestUtils,
        run_abort: RunAbort,
        *,
        children: Callable[[], tuple[SummaryTreeNode, ...]],
        after_each_started: bool,
    ) -> RunResult:
        """Hard-close this node and pay the completion it already owes the integrator."""
        await node_runtime(utils).cancel_in_flight()
        result = self._aborted_result(boundary, utils, run_abort, children=children())
        if not after_each_started:
            result = await self._run_after_each(boundary, utils, run_abort, result)
        return await self._finish_result(result, utils)

    @final
    def _aborted_result(
        self,
        boundary: ChildBoundary,
        utils: TestUtils,
        run_abort: RunAbort,
        *,
        children: tuple[SummaryTreeNode, ...],
    ) -> RunResult:
        """Seal the shared halt reason at this node without rewrapping it."""
        reason = run_abort.reason
        if reason is None:
            raise FrameworkContractViolation(
                self.name,
                detail="a run abort reached a node without its reason",
            )
        boundary_outcome = boundary.outcome
        slot = Slot.TEST_METHOD if boundary_outcome is None else boundary_outcome.slot
        return self._to_result(
            Outcome(slot, self.name, State.ABORTED, failure=reason),
            utils,
            children=children,
        )

    @final
    async def _run_parallel(
        self,
        utils: TestUtils,
        run_abort: RunAbort,
        children: tuple[TestComponent[Any], ...],
        *,
        audit_signal: AuditSignal | None = None,
        time_budget_clocks: tuple[TimeBudgetClock, ...] = (),
        subtree: SubtreePath | None = None,
    ) -> RunResult:
        """Run every selected child to settlement unless a harness-level halt escapes.

        A child outside ``subtree`` is never scheduled and is recorded pending, so the
        verdict below aggregates only the children that ran.
        """
        # Keyed by declared position so the recorded children keep declaration order
        # with a pending entry where a sibling was left out of the selection.
        executed: dict[int, asyncio.Task[RunResult]] = {}
        try:
            async with asyncio.TaskGroup() as task_group:
                for position, child in enumerate(children):
                    runs, child_subtree = _child_subtree(subtree, position)
                    if not runs:
                        continue
                    executed[position] = task_group.create_task(
                        child._run_lifecycle(
                            utils,
                            run_abort,
                            position=(self._run_position, position),
                            audit_signal=audit_signal,
                            time_budget_clocks=time_budget_clocks,
                            subtree=child_subtree,
                        )
                    )
                tasks = list(executed.values())
                active = set(tasks)
                try:
                    while active:
                        done, _ = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
                        active.difference_update(done)
                        if run_abort.fired:
                            for task in active:
                                task.cancel()
                            break
                except asyncio.CancelledError as error:
                    if error.args and error.args[0] is _DEADLINE_CANCELLATION:
                        for task in active:
                            # TaskGroup issues its own second cancel while unwinding.
                            _cancel_for_deadline(task, requests=2)
                    else:
                        message = error.args[0] if error.args else None
                        for task in active:
                            task.cancel(message)
                    raise
        except* ExternalIntegrationFailure as failures:
            # TaskGroup has already cancelled and joined every sibling. Restore the
            # taxonomy's class-intact halt instead of leaking an ExceptionGroup.
            raise failures.exceptions[0] from None

        outcomes = tuple(task.result() for task in executed.values())
        trees = tuple(
            executed[position].result().summary_tree
            if position in executed
            else child._pending_summary_tree()
            for position, child in enumerate(children)
        )
        if all(outcome.state is State.PASS for outcome in outcomes):
            aggregate = Outcome(Slot.TEST_METHOD, self.name, State.PASS, value=outcomes)
            return self._to_result(aggregate, utils, children=trees)

        # Aborted outranks Fail, and the first child in that state tells the parallel node's story.
        if any(outcome.state is State.ABORTED for outcome in outcomes):
            state = State.ABORTED
            reported = next(outcome for outcome in outcomes if outcome.state is State.ABORTED)
        else:
            state = State.FAIL
            reported = next(outcome for outcome in outcomes if outcome.state is not State.PASS)
        aggregate = Outcome(
            Slot.TEST_METHOD,
            self.name,
            state,
            failure=reported.failure,
            value=outcomes,
            timeout=reported.timeout,
        )
        return self._to_result(aggregate, utils, children=trees)

    @final
    async def _run_sequence(
        self,
        utils: TestUtils,
        run_abort: RunAbort,
        children: tuple[TestComponent[Any], ...],
        *,
        audit_signal: AuditSignal | None = None,
        time_budget_clocks: tuple[TimeBudgetClock, ...] = (),
        subtree: SubtreePath | None = None,
        on_declaration_error: Callable[[str, Exception], None] | None = None,
    ) -> RunResult:
        """Run dependent children in order and stop at the first non-pass verdict.

        A child outside ``subtree`` is recorded pending and skipped without breaking
        the order; fail-fast still applies among the children that run.
        """
        outcomes: list[RunResult] = []
        trees: list[SummaryTreeNode] = []
        skipped = 0
        for index, child in enumerate(children):
            runs, child_subtree = _child_subtree(subtree, index)
            if not runs:
                trees.append(child._pending_summary_tree())
                skipped += 1
                continue
            outcome = await child._run_lifecycle(
                utils,
                run_abort,
                position=(self._run_position, index),
                audit_signal=audit_signal,
                time_budget_clocks=time_budget_clocks,
                subtree=child_subtree,
            )
            outcomes.append(outcome)
            if outcome.state in (State.FAIL, State.ABORTED):
                aggregate = Outcome(
                    Slot.TEST_METHOD,
                    self.name,
                    outcome.state,
                    failure=outcome.failure,
                    value=tuple(outcomes),
                    timeout=outcome.timeout,
                )
                pending = tuple(
                    child._pending_summary_tree(on_declaration_error=on_declaration_error)
                    for child in children[index + 1 :]
                )
                return self._to_result(
                    aggregate, utils, children=(*trees, outcome.summary_tree, *pending)
                )
            if outcome.state is not State.PASS:
                raise FrameworkContractViolation(
                    self.name,
                    detail="a sequence child settled without a terminal state",
                )
            trees.append(outcome.summary_tree)

        all_ran = len(outcomes) + skipped == len(children)
        all_passed = all(outcome.state is State.PASS for outcome in outcomes)
        if not (all_ran and all_passed):
            raise FrameworkContractViolation(
                self.name,
                detail="a sequence reached no explicit terminal verdict",
            )
        aggregate = Outcome(Slot.TEST_METHOD, self.name, State.PASS, value=tuple(outcomes))
        return self._to_result(aggregate, utils, children=tuple(trees))

    @final
    def _node_type(self) -> NodeType:
        """Name the framework-owned node shape for the Inspector contract."""
        if isinstance(self, _Test):
            return NodeType.TEST
        if isinstance(self, _Parallel):
            return NodeType.PARALLEL
        if isinstance(self, _Sequence):
            return NodeType.SEQUENCE
        return NodeType.SUITE

    @final
    def _pending_summary_tree(
        self, on_declaration_error: Callable[[str, Exception], None] | None = None
    ) -> SummaryTreeNode:
        """Describe shape only, even when the author supplies an already-run component.

        A malformed declaration is fatal to a preview. During settlement the caller
        logs which node could not name its children, preserving the verdict and siblings.

        A suite that composes from ctx is marked ``composition="runtime"`` and given no
        children. They do not exist until its configure has run, and an empty list
        left unmarked would read as a suite with no tests (issue #177).
        """
        children = self._children
        if children is not None:
            child_trees = tuple(
                child._pending_summary_tree(on_declaration_error) for child in children
            )
        elif self._fn is not None or type(self)._runtime_composition:
            child_trees = ()
        else:
            try:
                child_trees = (_compose(self)._pending_summary_tree(on_declaration_error),)
            except Exception as error:
                if on_declaration_error is None:
                    raise
                on_declaration_error(self.name, error)
                child_trees = ()
        return SummaryTreeNode(
            name=self.name,
            type=self._node_type(),
            state=None,
            composition="runtime" if type(self)._runtime_composition else None,
            children=child_trees,
            evidence_declared=self._evidence_declared,
        )

    @final
    def _to_result(
        self,
        outcome: Outcome,
        utils: TestUtils,
        *,
        children: tuple[SummaryTreeNode, ...] = (),
    ) -> RunResult:
        """Seal one terminal boundary outcome into self-contained run evidence."""
        if outcome.state is None:
            raise FrameworkContractViolation(
                self.name,
                detail="a completed test node settled without a terminal state",
            )
        node_type = self._node_type()
        run_data = self.run_data
        if outcome.evidence is not None:
            run_data.update(outcome.evidence)
        # Measurements are sealed here, on every terminal state including Aborted, and
        # written into the slot after the author's run_data override ran, so an
        # override that drops or rebuilds the dict cannot lose the readings. The same
        # list goes on the tree node because result.json is the root's record and a
        # leaf's run_data never reaches it (docs/measurements.md).
        measurements = tuple(
            measurement.to_json() for measurement in node_runtime(utils).seal_measurements()
        )
        run_data[MEASUREMENTS_KEY] = list(measurements)
        summary_tree = SummaryTreeNode(
            name=self.name,
            type=node_type,
            state=outcome.state,
            failure=outcome.failure,
            timeout=outcome.timeout,
            log_path=node_runtime(utils).owned_log_reference(),
            # Still marked after settling when configure never got as far as composing.
            # Once the suite has composed, its children are on the record and say so.
            composition="runtime" if type(self)._runtime_composition and not children else None,
            ctx=dict(self._recorded_ctx),
            children=children,
            evidence=outcome.evidence,
            evidence_declared=self._evidence_declared,
            measurements=measurements,
        )
        object.__setattr__(self, "_summary_tree", summary_tree)
        return RunResult(
            slot=outcome.slot,
            node=self.name,
            state=outcome.state,
            failure=outcome.failure,
            timeout=outcome.timeout,
            value=outcome.value,
            swallowed=outcome.swallowed,
            ancestor_names=list(utils.logger.scope),
            bread_crumbs=utils.logger.bread_crumbs,
            summary_tree=summary_tree,
            type=node_type,
            env=utils.env,
            run_data=run_data,
            suite_target=node_runtime(utils).suite_target,
        )

    @final
    async def _finish_result(self, result: RunResult, utils: TestUtils) -> RunResult:
        """Publish the root result, then close this node's durable timeline."""
        runtime = node_runtime(utils)
        try:
            if len(utils.logger.scope) == 1 and runtime.owned_log_path() is not None:
                persistence = asyncio.create_task(
                    _bounded_finalization(
                        runtime.persist_result(result),
                        node=self.name,
                        operation="root result persistence",
                    )
                )
                try:
                    await asyncio.shield(persistence)
                except asyncio.CancelledError:
                    # A terminal result is accepted evidence. Repeated shutdown
                    # requests may not separate its file from the final pointer.
                    while not persistence.done():
                        with contextlib.suppress(asyncio.CancelledError):
                            await asyncio.shield(persistence)
                    persistence.result()
                    raise
        finally:
            runtime.close_timeline()
        return result

    @final
    async def _configure_and_merge_context(self, utils: TestUtils) -> Mapping[str, Any]:
        """Keep configure and its required ctx merge inside one child boundary.

        The route-declaration window shuts when configure
        settles, whether it returned or raised: cleanup after a failed configure reads
        the context and the route and may not write either.
        """
        runtime = node_runtime(utils)
        runtime.enter_configure()
        # configure() is the other slot that may measure (a bring-up reading belongs
        # here); the binding closes with the slot so cleanup after a failed configure
        # cannot record either.
        measuring = current_utils.set(utils)
        try:
            # The framework calls every node's configure() through the same erased
            # TestUtils; CtxT only exists for the suite author's own annotations, so
            # the framework narrows here rather than asking user code to cast (#75).
            configured = await self.configure(cast("TestUtils[CtxT]", utils))
            if type(self)._runtime_composition:
                # Materialize setup's return once. A live Mapping could otherwise
                # choose one procedure and give its claims a different reading.
                provided = dict(configured.items())
                runtime.merge_context(provided)
                return CompositionContext(self.name, provided, runtime.ctx.redacted)
            runtime.merge_context(configured)
        finally:
            current_utils.reset(measuring)
            runtime.exit_configure()
        return configured

    @final
    async def _capture_hook_artifact(
        self,
        utils: TestUtils,
        artifact: Artifact,
        *,
        description: str,
    ) -> None:
        """Finish an accepted observation's publication before cancellation escapes."""
        capture = asyncio.create_task(
            _bounded_finalization(
                utils.capture_artifact(artifact),
                node=self.name,
                operation=f"{description} artifact capture",
            )
        )
        try:
            await asyncio.shield(capture)
        except asyncio.CancelledError:
            # Once a hook has produced an observation, its artifact belongs to the
            # authoritative record. Repeated shutdown requests may not orphan it.
            while not capture.done():
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.shield(capture)
            raise

    @final
    async def _capture_hook_result(
        self,
        hook: SurveyHook | AuditHook,
        utils: TestUtils,
        *,
        artifact_name: str,
        description: str,
    ) -> object:
        """Run one hook and publish every non-``None`` observation it produced."""
        value = await hook.fn(node_runtime(utils).ctx, utils)
        if value is None:
            utils.logger.info("%s returned no value; skipping artifact capture", description)
            return value
        await self._capture_hook_artifact(
            utils,
            Artifact(name=artifact_name, type="survey", data=value),
            description=description,
        )
        return value

    @final
    async def _run_surveys(
        self,
        boundary: ChildBoundary,
        utils: TestUtils,
        phase: Phase,
    ) -> None:
        """Dispatch every survey scheduled at one phase boundary without masking the verdict."""
        for index, hook in enumerate(self._surveys, start=1):
            description = f"survey {phase.value} hook #{index}"
            if phase not in hook.phases:
                utils.logger.debug("%s not scheduled at this phase; skipping", description)
                continue
            utils.logger.debug("dispatching %s", description)
            await boundary.run(
                Slot.SURVEY,
                self._capture_hook_result(
                    hook,
                    utils,
                    artifact_name=f"{phase.value}-{index}",
                    description=description,
                ),
            )
            utils.logger.debug("%s complete", description)

    @final
    async def _run_audit_loop(
        self,
        hook: AuditHook,
        hook_index: int,
        utils: TestUtils,
        run_abort: RunAbort,
        audit_signal: AuditSignal,
    ) -> Outcome:
        """Run one audit on its own interval until it produces a failure verdict."""
        boundary = ChildBoundary(
            self.name,
            run_abort,
            utils.logger,
            audit_signal,
            redactions=node_runtime(utils).redactions,
        )
        count = 0
        while True:
            await asyncio.sleep(hook.interval)
            count += 1
            description = f"audit hook #{hook_index} dispatch #{count}"
            utils.logger.debug("dispatching %s", description)
            outcome = await boundary.run(
                Slot.AUDIT,
                self._capture_hook_result(
                    hook,
                    utils,
                    artifact_name=f"audit-{hook_index}-{count}",
                    description=description,
                ),
            )
            if outcome.state is State.FAIL:
                return outcome
            utils.logger.debug("%s complete", description)

    @final
    async def _run_suite_with_audits(
        self,
        suite: TestComponent[Any],
        utils: TestUtils,
        run_abort: RunAbort,
        audit_signal: AuditSignal,
        *,
        time_budget_clocks: tuple[TimeBudgetClock, ...] = (),
        subtree: SubtreePath | None = None,
    ) -> tuple[RunResult | None, Outcome | None]:
        """Race the authored suite against independent framework-owned audit loops."""
        suite_task = asyncio.create_task(
            suite._run_lifecycle(
                utils,
                run_abort,
                position=(self._run_position, 0),
                audit_signal=audit_signal,
                time_budget_clocks=time_budget_clocks,
                subtree=subtree,
            )
        )
        audit_tasks = [
            asyncio.create_task(self._run_audit_loop(hook, index, utils, run_abort, audit_signal))
            for index, hook in enumerate(self._audits, start=1)
        ]
        try:
            done, _ = await asyncio.wait(
                [suite_task, *audit_tasks],
                return_when=asyncio.FIRST_COMPLETED,
            )
            completed_audits = [task for task in audit_tasks if task in done]
            if completed_audits:
                # An audit verdict cannot be discarded merely because the suite
                # settled in the same event-loop turn. Evidence outranks timing luck.
                outcome = await completed_audits[0]
                failure = outcome.failure
                if not isinstance(failure, TestFailure):
                    raise FrameworkContractViolation(
                        self.name,
                        detail="an audit stopped without a TestFailure verdict",
                    )
                audit_signal.fire(failure)
                suite_task.cancel()
                await asyncio.gather(suite_task, return_exceptions=True)
                # A paired completion hook can fail while the audit's subtree winds
                # down. That run-wide halt must escape the earlier local verdict.
                if isinstance(run_abort.reason, ExternalIntegrationFailure):
                    raise run_abort.reason
                return None, outcome

            result = await suite_task
            audit_signal.stop()
            return result, None
        finally:
            if audit_signal.reason is None:
                audit_signal.stop()
            if not suite_task.done():
                suite_task.cancel()
            for task in audit_tasks:
                if not task.done():
                    task.cancel()

            async def settle_owned_tasks() -> None:
                await asyncio.gather(suite_task, *audit_tasks, return_exceptions=True)

            settled = asyncio.create_task(settle_owned_tasks())
            try:
                await asyncio.shield(settled)
            except asyncio.CancelledError:
                # Cancellation may arrive again while an accepted observation is
                # publishing. Do not release this node until every owned task settles.
                while not settled.done():
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.shield(settled)
                raise

    @final
    async def _run_cleanup(self, boundary: ChildBoundary, utils: TestUtils) -> None:
        """Finish cleanup before allowing cancellation to leave this node.

        Shells this node opened stay connected here: the post-cleanup survey still
        execs through them. The caller disconnects them after that survey; a hop
        this node inherited belongs to its parent and outlives this node entirely.
        """
        cleanup = asyncio.create_task(
            boundary.run(
                Slot.CLEANUP,
                _bounded_finalization(
                    # Same erased-TestUtils narrowing as _configure_and_merge_context (#75).
                    self.cleanup(
                        cast(CtxT, node_runtime(utils).ctx), cast("TestUtils[CtxT]", utils)
                    ),
                    node=self.name,
                    operation="cleanup",
                ),
            )
        )
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            # Section 4.2: repeated cancellations must not abandon the wait —
            # restoration finishes before cancellation may leave this node.
            while not cleanup.done():
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.shield(cleanup)
            raise


@final
class _Test(TestComponent[Any]):
    """Internal leaf specialization created only by :meth:`TestComponent.test`."""

    __slots__ = ()

    def __init__(
        self,
        *,
        name: str,
        fn: _TestFunction,
        fail_after: float | None,
        abort_after: float | None,
        evidence_declared: tuple[str, ...] | None = None,
    ) -> None:
        super().__init__(
            name=name,
            discrete_log_file=False,
            fail_after=fail_after,
            abort_after=abort_after,
        )
        self._fn = fn
        self._evidence_declared = evidence_declared

    def build_suite(self) -> TestComponent[Any]:
        """Satisfy the structural contract; leaf execution never composes a suite."""
        raise FrameworkContractViolation(
            self.name,
            detail="an internal test has no child suite",
        )


@final
class _Parallel(TestComponent[Any]):
    """Internal concurrent specialization created only by :meth:`TestComponent.parallel`."""

    __slots__ = ()

    def __init__(
        self,
        *,
        name: str,
        children: Sequence[TestComponent[Any]],
        discrete_log_file: bool,
        fail_after: float | None,
        abort_after: float | None,
        inherits_name: bool,
    ) -> None:
        super().__init__(
            name=name,
            discrete_log_file=discrete_log_file,
            fail_after=fail_after,
            abort_after=abort_after,
        )
        self._children = tuple(children)
        self._inherits_name = inherits_name

    def build_suite(self) -> TestComponent[Any]:
        """Satisfy the structural contract; parallel execution owns its child tasks."""
        raise FrameworkContractViolation(
            self.name,
            detail="an internal parallel node has no child suite",
        )


@final
class _Sequence(TestComponent[Any]):
    """Internal serial specialization created only by :meth:`TestComponent.sequence`."""

    __slots__ = ()

    def __init__(
        self,
        *,
        name: str,
        children: Sequence[TestComponent[Any]],
        discrete_log_file: bool,
        fail_after: float | None,
        abort_after: float | None,
        inherits_name: bool,
    ) -> None:
        super().__init__(
            name=name,
            discrete_log_file=discrete_log_file,
            fail_after=fail_after,
            abort_after=abort_after,
        )
        self._children = tuple(children)
        self._inherits_name = inherits_name

    def build_suite(self) -> TestComponent[Any]:
        """Satisfy the structural contract; sequence execution owns child order."""
        raise FrameworkContractViolation(
            self.name,
            detail="an internal sequence has no child suite",
        )
