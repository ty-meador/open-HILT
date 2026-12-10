"""The child-boundary wrapper — the kernel of trust.

Every call hilt makes into suite code goes through `ChildBoundary.run()`. It is the
single most important function in the codebase and, by design, the most tested. It is
three things at once:

1. **Verdict enforcer.** For a test method the return path splits exactly two ways:
   a `Verdict` (`PASS`, `PASS(evidence)`, or `SKIPPED(reason)`), or everything else.
   There is no third bucket. A pass's evidence is checked here, entry by entry,
   against the `EvidenceContract` the node declared; a pass without its evidence is
   not a pass. A skip's reason is checked here too; a skip without one is not a skip.
2. **Fail / Contract-violation / Abort classifier.** `TestFailure` becomes Fail (data);
   a non-PASS return becomes node-local Aborted (no verdict exists, so the framework
   forges none); any other exception becomes a `ContractViolation` Fail;
   `ExternalIntegrationFailure` and an abort-driven `CancelledError` become Aborted
   (control flow).
3. **The reason TaskGroup semantics are correct.** Fail and node-local Aborted are
   *returned*, never raised — they cannot escape into the enclosing `asyncio.TaskGroup`
   and cancel seventy healthy siblings. Only a harness-level halt is allowed to
   propagate, and TaskGroup cancelling everything is then exactly right, because that
   is what Aborted means.

The classification is uniform across every lifecycle slot; what varies between slots is
policy — whether a verdict is demanded, whether errors are swallowed to protect the
hardware verdict, whether a throw is a run-halting integration failure. That policy is
declared once, in `SLOT_POLICIES`, and read nowhere else.
"""

import asyncio
import logging
import traceback
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal, cast, final

from hilt.errors import (
    ContextImmutable,
    ContextInsufficient,
    ContractViolation,
    EvidenceViolation,
    ExternalIntegrationFailure,
    Failure,
    FrameworkContractViolation,
    HaltReason,
    HookName,
    MissingVerdict,
    TestFailure,
    bind_redactions,
)
from hilt.redaction import Redactions
from hilt.run_data import MEASUREMENTS_KEY, JsonObject, invalid_evidence_key, json_evidence
from hilt.verdict import Verdict, is_skip

LOGGER = logging.getLogger(__name__)

_FRAMEWORK_SOURCE = f"{Path(__file__).resolve().parent}/"
"""Where the framework's own modules live; a frame from here is not the author's code."""


def _traceback_lines(error: BaseException) -> list[str]:
    """Render where ``error`` was raised, one string per line of the traceback.

    The traceback starts at the first frame outside the framework. The frames before
    it are the boundary and the engine calling into suite code: they are the same for
    every stray exception and say nothing about this one. Frames after it are kept
    whoever owns them, so a framework call the author made stays in view. If every
    frame is the framework's, the bug is the framework's and the whole traceback is
    rendered.

    A chained exception keeps its chain. Blank lines are dropped, because each line
    becomes its own log entry and an empty entry reads as a fault in the log.
    """
    trace = error.__traceback__
    while trace is not None and trace.tb_frame.f_code.co_filename.startswith(_FRAMEWORK_SOURCE):
        trace = trace.tb_next
    if trace is None:
        trace = error.__traceback__
    rendered = "".join(traceback.format_exception(type(error), error, trace))
    return [line for line in rendered.splitlines() if line.strip()]


class State(StrEnum):
    """The four terminal states. Peers — Aborted is not a flavor of failure.

    Nor is Skipped a flavor of pass: nothing was claimed, so nothing was proven.
    Skipped is the only one an author must ask for by name: `SKIPPED("why")` returned
    from a test method. The framework never infers it, so a claim reads Skipped only
    where the developer said it does not apply (issue #186).

    There is no fifth. A call that settles without producing a terminal state (a
    successful `configure`, a completed `cleanup`) reports `Outcome.state is None`,
    which says "nothing terminal happened here" rather than inventing a state to say it.
    """

    PASS = "Pass"
    FAIL = "Fail"
    ABORTED = "Aborted"
    SKIPPED = "Skipped"


type TimeBudgetName = Literal["fail_after", "abort_after"]


@final
@dataclass(frozen=True, slots=True)
class TimeBudget:
    """One already-validated deadline declaration on a test node."""

    name: TimeBudgetName
    seconds: float

    @property
    def state(self) -> State:
        """The terminal state named by this declaration."""
        return State.FAIL if self.name == "fail_after" else State.ABORTED


@final
@dataclass(frozen=True, slots=True)
class TimeoutEvidence:
    """Structured evidence emitted when a time-budget clock cuts a subtree."""

    reason: Literal["timeout"]
    declared: TimeBudgetName
    budget_seconds: float
    elapsed_seconds: float
    clock: str

    def to_json(self) -> JsonObject:
        """Return the stable Inspector representation."""
        return {
            "reason": self.reason,
            "declared": self.declared,
            "budget_seconds": self.budget_seconds,
            "elapsed_seconds": self.elapsed_seconds,
            "clock": self.clock,
        }


@final
class TimeBudgetClock:
    """A lineage-accounted, subtree-shared clock for one declared time budget."""

    __slots__ = (
        "_active_lineages",
        "_active_since",
        "_budget",
        "_clock",
        "_closed",
        "_consumed",
        "_event",
        "_fired_at",
        "_handle",
        "_loop",
    )

    def __init__(self, budget: TimeBudget, *, clock: str) -> None:
        self._budget = budget
        self._clock = clock
        self._closed = False
        self._loop = asyncio.get_running_loop()
        self._event = asyncio.Event()
        self._consumed = 0.0
        self._active_lineages: set[object] = set()
        self._active_since: float | None = None
        self._fired_at: float | None = None
        self._handle: asyncio.TimerHandle | None = None

    @property
    def state(self) -> State:
        """The state the declaring node named for expiry."""
        return self._budget.state

    @property
    def fired(self) -> bool:
        """Whether this clock has expired."""
        return self._fired_at is not None

    @property
    def fired_at(self) -> float | None:
        """Monotonic instant at which this clock expired."""
        return self._fired_at

    @property
    def event(self) -> asyncio.Event:
        """One-way expiry event shared throughout the bounded subtree."""
        return self._event

    def activate(self, lineage: object) -> None:
        """Count one descendant lineage as doing work inside this window."""
        if self.fired or self._closed:
            return
        if lineage in self._active_lineages:
            return
        was_inactive = not self._active_lineages
        self._active_lineages.add(lineage)
        if not was_inactive:
            return
        remaining = self._budget.seconds - self._consumed
        if remaining <= 0:
            self._expire()
            return
        self._active_since = self._loop.time()
        self._handle = self._loop.call_later(remaining, self._expire)

    def deactivate(self, lineage: object) -> None:
        """Stop charging this clock when its last active lineage leaves."""
        if self.fired or lineage not in self._active_lineages:
            return
        self._active_lineages.remove(lineage)
        if self._active_lineages:
            return
        self._consume_active_time()
        handle = self._handle
        if handle is not None:
            handle.cancel()
        self._handle = None

    def close(self) -> None:
        """Stop an unexpired clock after its node's test window settles."""
        self._closed = True
        handle = self._handle
        if handle is not None:
            handle.cancel()
        self._handle = None
        self._active_lineages.clear()
        self._active_since = None

    def evidence(self) -> TimeoutEvidence:
        """Snapshot the expired clock's declared and measured facts."""
        if not self.fired:
            raise RuntimeError("cannot render timeout evidence before the clock fires")
        return TimeoutEvidence(
            reason="timeout",
            declared=self._budget.name,
            budget_seconds=self._budget.seconds,
            elapsed_seconds=max(self._budget.seconds, self._consumed),
            clock=self._clock,
        )

    def _consume_active_time(self) -> None:
        if self._active_since is None:
            return
        self._consumed += max(0.0, self._loop.time() - self._active_since)
        self._active_since = None

    def _expire(self) -> None:
        if self.fired or not self._active_lineages:
            return
        self._consume_active_time()
        self._fired_at = self._loop.time()
        self._handle = None
        self._event.set()


class Slot(StrEnum):
    """The lifecycle positions the framework calls suite code from.

    The slot is what the boundary needs to know to apply the right policy; it is also
    what the FT reads in the log to know which of their functions misbehaved.
    """

    TEST_METHOD = "test method"
    CONFIGURE = "configure"
    CLEANUP = "cleanup"
    SURVEY = "survey"
    AUDIT = "audit"
    BEFORE_EACH = "before_each"
    AFTER_EACH = "after_each"


class Phase(StrEnum):
    """The six survey dispatch points of one node lifecycle, in the order they occur.

    The values are the artifact-name prefixes the Evidence Contract already publishes
    (``pre-configure-1``), so naming a phase in code names it in the run directory.
    Members order by declaration, not by string: ``Phase.PRE_TEST < Phase.POST_TEST``
    holds. Order is not reach. After a failed ``configure`` the engine skips
    post-configure, pre-test, and post-test and still fires pre-cleanup and
    post-cleanup, so a survey scheduled "post-configure onward" guards the device
    with ``utils.exec_route``, not with the phase.
    """

    PRE_CONFIGURE = "pre-configure"
    POST_CONFIGURE = "post-configure"
    PRE_TEST = "pre-test"
    POST_TEST = "post-test"
    PRE_CLEANUP = "pre-cleanup"
    POST_CLEANUP = "post-cleanup"

    def _ordinal(self) -> int:
        return _PHASE_ORDER[self]

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Phase):
            return NotImplemented
        return self._ordinal() < other._ordinal()

    def __le__(self, other: object) -> bool:
        if not isinstance(other, Phase):
            return NotImplemented
        return self._ordinal() <= other._ordinal()

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, Phase):
            return NotImplemented
        return self._ordinal() > other._ordinal()

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, Phase):
            return NotImplemented
        return self._ordinal() >= other._ordinal()


_PHASE_ORDER: dict[Phase, int] = {phase: index for index, phase in enumerate(Phase)}


@final
@dataclass(frozen=True, slots=True)
class SlotPolicy:
    """How one lifecycle slot differs from the others. Declared once, read once."""

    demands_verdict: bool
    """The return value must be a `Verdict`: a pass, or a skip with its reason. True
    for test methods alone — `configure` returns ctx, a survey or an audit returns an
    observation to publish, and cleanup returns nothing that is read. A skip is a
    verdict, so the one slot that owes a verdict is the one slot that may skip
    (issue #186)."""

    swallows_errors: bool
    """Errors are logged and discarded rather than recorded as a verdict. True for
    cleanup and survey: evidence collection must never mask the hardware verdict. An
    `ExternalIntegrationFailure` is exempt — swallowing it would kill the halt signal."""

    halts_run_on_error: bool
    """A throw is an integration failure: wrap it, fire the run abort, propagate. True
    for the `before_each` / `after_each` hooks, whose failure means the shop-floor
    system is broken and no verdict can be trusted."""


SLOT_POLICIES: dict[Slot, SlotPolicy] = {
    # The whole of the per-slot difference. Read only by `ChildBoundary._policy_for`.
    Slot.TEST_METHOD: SlotPolicy(
        demands_verdict=True, swallows_errors=False, halts_run_on_error=False
    ),
    Slot.CONFIGURE: SlotPolicy(
        demands_verdict=False, swallows_errors=False, halts_run_on_error=False
    ),
    Slot.CLEANUP: SlotPolicy(demands_verdict=False, swallows_errors=True, halts_run_on_error=False),
    Slot.SURVEY: SlotPolicy(demands_verdict=False, swallows_errors=True, halts_run_on_error=False),
    Slot.AUDIT: SlotPolicy(demands_verdict=False, swallows_errors=False, halts_run_on_error=False),
    Slot.BEFORE_EACH: SlotPolicy(
        demands_verdict=False, swallows_errors=False, halts_run_on_error=True
    ),
    Slot.AFTER_EACH: SlotPolicy(
        demands_verdict=False, swallows_errors=False, halts_run_on_error=True
    ),
}


@final
@dataclass(frozen=True, slots=True)
class Outcome:
    """What one call through the boundary amounted to.

    `state` is `None` when the call settled without producing a terminal state — a
    `configure` that returned its ctx, a `cleanup` that finished. That is not a fourth
    state; it is the absence of one.
    """

    slot: Slot
    node: str
    state: State | None
    failure: Failure | None = None
    value: object = None
    """The raw return value, kept for slots that do not demand a verdict: configure's
    ctx dict, a survey hook's artifact payload."""

    swallowed: BaseException | None = None
    """An error from cleanup or survey that was logged and discarded so it could not
    mask the hardware verdict."""

    timeout: TimeoutEvidence | None = None
    """Structured time-budget evidence when a clock settled this node."""

    evidence: JsonObject | None = None
    """The detached, validated readings the verdict carried: `PASS(evidence)`,
    `TestFailure(..., evidence=...)`, or `SKIPPED("why", evidence=...)`. `None` when
    the verdict carried none or the node settled without one."""

    skip_reason: str | None = None
    """Why the node is Skipped, already masked against the run's secrets. `None` in
    every other state."""

    @property
    def is_bug(self) -> bool:
        """True if this outcome was caused by broken code rather than broken hardware."""
        return self.failure is not None and self.failure.is_bug


@final
@dataclass(frozen=True, slots=True)
class EvidenceContract:
    """What one leaf's verdict may and must carry (issue #118).

    `declared` is the `@evidence` declaration, `None` for an undecorated method.
    `reserved` is every key the payload may not use: the node's ctx keys, so evidence
    never shadows what `configure()` provided, plus the framework-owned
    `measurements` slot.
    """

    declared: tuple[str, ...] | None = None
    reserved: frozenset[str] = frozenset()

    def violation(
        self, node: str, payload: Mapping[str, object], *, held: bool
    ) -> EvidenceViolation | None:
        """The first way `payload` breaks this contract, or `None`.

        `held` is whether the declaration applies: a `PASS` is held to it, a
        `TestFailure` and a `SKIPPED` are not.
        """
        invalid = invalid_evidence_key(payload)
        if invalid is not None:
            return EvidenceViolation.not_serializable(node, invalid)
        for key in payload:
            if key in self.reserved or key == MEASUREMENTS_KEY:
                return EvidenceViolation.shadows_context(node, key)
        if held and self.declared is not None:
            for key in self.declared:
                if key not in payload:
                    return EvidenceViolation.not_carried(node, key)
        return None


@final
class RunAbort:
    """The run-level halt signal.

    The child boundary writes the first reason from an integration hook; the operator
    signal guard writes it from SIGINT/SIGTERM. Composite execution observes the state
    to cancel sibling work, while every node reads the same reason when it seals its
    Aborted evidence. Transport ownership remains outside this signal.
    """

    def __init__(self) -> None:
        self._reason: HaltReason | None = None

    @property
    def fired(self) -> bool:
        """True once a halt has been signaled. One-way; a run never un-aborts."""
        return self._reason is not None

    @property
    def reason(self) -> HaltReason | None:
        """Why the run was halted, or `None` if it was not."""
        return self._reason

    def fire(self, reason: HaltReason) -> None:
        """Signal the halt. Idempotent: the first reason wins.

        The first failure is the one that explains the run; a later hook failing during
        the resulting teardown, or a later operator signal, must not overwrite it.
        """
        if self._reason is None:
            self._reason = reason


@final
class AuditSignal:
    """A node-local audit cancellation signal inherited by its authored suite.

    Signals form a parent chain: an audit may stop the work beneath its own authored
    node without turning an ordinary Fail into a run-wide harness abort or disturbing
    independent siblings.
    """

    def __init__(self, parent: AuditSignal | None = None) -> None:
        self._parent = parent
        self._reason: TestFailure | None = None
        self._stopped = False

    @property
    def reason(self) -> TestFailure | None:
        """The nearest audit failure affecting this node, if one exists."""
        if self._reason is not None:
            return self._reason
        return None if self._parent is None else self._parent.reason

    @property
    def stopped(self) -> bool:
        """Whether normal suite settlement has stopped this audit scope."""
        return self._stopped or (self._parent is not None and self._parent.stopped)

    def fire(self, reason: TestFailure) -> None:
        """Record the first audit verdict for this scope."""
        if self._reason is None:
            self._reason = reason

    def stop(self) -> None:
        """Mark framework-controlled audit shutdown after the suite settles."""
        self._stopped = True


@final
class ChildBoundary:
    """The wrapper around every call into suite code, for one node.

    Contract:
      - Returns an `Outcome` when the call settled node-locally — Pass, Fail, Skipped,
        node-local Aborted, or nothing terminal. Nothing is raised, so nothing reaches the
        enclosing `TaskGroup` and no sibling is disturbed.
      - Raises when the halt is harness-level. An `ExternalIntegrationFailure` or a
        `CancelledError` is classified first — the outcome is recorded on
        `self.outcome` **before** the exception leaves, so an aborted node still has
        its story in the artifact. A `BaseException` outside the taxonomy
        (`KeyboardInterrupt`, `SystemExit`) passes through untouched and unrecorded:
        the boundary has no business classifying a halt that is not hilt's own.
      - Never swallows a cancellation. Structured concurrency depends on
        `CancelledError` continuing outward; the boundary classifies it and re-raises.
    """

    def __init__(
        self,
        node: str,
        run_abort: RunAbort | None = None,
        logger: logging.Logger | logging.LoggerAdapter[logging.Logger] | None = None,
        audit_signal: AuditSignal | None = None,
        time_budget_clocks: tuple[TimeBudgetClock, ...] = (),
        evidence_contract: EvidenceContract | None = None,
        redactions: Redactions | None = None,
    ) -> None:
        """Bind the boundary to the one node it guards.

        Args:
            node: The node's name, as it appears in logs and contract-violation banners.
            run_abort: The run-level halt signal. A private one is made if omitted,
                which is what a standalone bench run of a single node wants.
            logger: Where swallowed errors and bug banners go. A scoped adapter keeps
                framework signals in the node's evidence trail. Defaults to `hilt`.
            audit_signal: The audit halt this node inherits from its authored suite, so
                a failing audit stops the work beneath that node without becoming a
                run-wide abort. `None` when no audit is registered above it.
            time_budget_clocks: The declared time budgets this node runs under, outermost
                first, consulted to name which deadline fired. Empty when no ancestor
                declared one.
            evidence_contract: What this node's verdict may and must carry. Defaults
                to no declaration and no reserved keys.
            redactions: The run's registry of secret values (issue #154). Every
                failure the boundary records is bound to it, and every evidence
                payload is masked against it, before either reaches the record.
                `None` leaves both as they came, which is what a standalone boundary
                in a self-test wants.
        """
        self._node = node
        self._run_abort = run_abort if run_abort is not None else RunAbort()
        self._logger = logger if logger is not None else LOGGER
        self._audit_signal = audit_signal
        self._time_budget_clocks = time_budget_clocks
        self._evidence_contract = (
            evidence_contract if evidence_contract is not None else EvidenceContract()
        )
        self._redactions = redactions
        self._outcome: Outcome | None = None

    @property
    def node(self) -> str:
        """The name of the node this boundary guards."""
        return self._node

    @property
    def run_abort(self) -> RunAbort:
        """The halt signal this boundary consults and, from a hook slot, fires."""
        return self._run_abort

    @property
    def outcome(self) -> Outcome | None:
        """The last classification, including for calls that raised. `None` before use."""
        return self._outcome

    async def run(self, slot: Slot, call: Awaitable[object]) -> Outcome:
        """Await suite code and classify what came back.

        Args:
            slot: Which lifecycle position `call` occupies. Decides policy.
            call: The awaitable returned by the suite's function.

        Returns:
            The outcome, for every node-local settlement.

        Raises:
            ExternalIntegrationFailure: A hook threw, or one arrived from below.
            asyncio.CancelledError: The run is being torn down.
            BaseException: A halt outside the taxonomy — `KeyboardInterrupt`,
                `SystemExit` — passed through untouched.
        """
        policy = self._policy_for(slot)
        try:
            result = await call
        except ExternalIntegrationFailure as failure:
            # Never rewrapped and never swallowed: the halt signal outranks every slot
            # policy, and the integrator must see their own error class intact.
            self._run_abort.fire(failure)
            self._record(Outcome(slot, self._node, State.ABORTED, failure=failure))
            raise
        except asyncio.CancelledError:
            self._record(self._classify_cancellation(slot))
            raise
        except TestFailure as failure:
            self._raise_if_cancellation_pending(slot)
            if isinstance(failure, ContextInsufficient | ContextImmutable):
                # The context object cannot know whose body touched it; the boundary
                # can. Banner the violation with the test the Floor Technician sees.
                failure = failure.attributed_to(self._node)
                if not policy.swallows_errors:
                    self._logger.error("%s", failure.fail_message)
            if policy.halts_run_on_error:
                raise self._as_integration_failure(slot, failure) from failure
            return self._record(self._classify_thrown(slot, policy, failure))
        except Exception as error:
            self._raise_if_cancellation_pending(slot)
            if policy.halts_run_on_error:
                raise self._as_integration_failure(slot, error) from error
            # Suite code raised something that is not a verdict. It lands in Fail, but
            # banners itself so nobody mistakes a broken test for a broken unit. The
            # banner names the exception: "return PASS" is not the fix for a stray
            # ValueError, and the cause alone is buried in the record.
            violation = ContractViolation.escaped(self._node, error)
            if not policy.swallows_errors:
                # The swallow path logs what it discards; logging here too would
                # report one event as two.
                self._logger.error("%s", violation.fail_message)
            outcome = self._classify_thrown(slot, policy, violation)
            # After the classification, so that the traceback follows whichever of the
            # two lines reported the exception.
            self.log_traceback(error)
            return self._record(outcome)
        else:
            self._raise_if_cancellation_pending(slot)
            return self._record(self._classify_return(slot, policy, result))

    def _raise_if_cancellation_pending(self, slot: Slot) -> None:
        if self._run_abort.fired and slot not in (Slot.CLEANUP, Slot.SURVEY, Slot.AFTER_EACH):
            # A sibling may have fired the run abort while this call was settling.
            # Neither a return nor a transport error may forge a later verdict. The
            # evidence/finalization slots are allowed to settle; an actual task
            # cancellation is still restored below after their work completes.
            self._record(self._classify_cancellation(slot))
            raise asyncio.CancelledError
        current_task = asyncio.current_task()
        if current_task is None or not current_task.cancelling():
            return
        # Suite code can catch BaseException, but it cannot turn a consumed
        # cancellation into a return value or a different exception. The task's
        # cancellation count remains raised until an explicit uncancel(), so restore
        # the control signal before any verdict classification occurs.
        self._record(self._classify_cancellation(slot))
        raise asyncio.CancelledError

    def _policy_for(self, slot: Slot) -> SlotPolicy:
        policy = SLOT_POLICIES.get(slot)
        if policy is None:
            # Second guard layer: a slot with no policy means hilt itself is wrong.
            violation = FrameworkContractViolation(
                self._node, detail=f"no policy declared for slot {slot!r}"
            )
            self._logger.error("%s", violation.fail_message)
            raise violation
        return policy

    def _classify_return(self, slot: Slot, policy: SlotPolicy, result: object) -> Outcome:
        if not policy.demands_verdict:
            return Outcome(slot, self._node, None, value=result)
        # A skip is judged before a pass. A skip with its reason is a `Verdict` and
        # would otherwise settle as Pass; the bare word `SKIPPED` is not one, and read
        # as a missing verdict it would lose the correction it is owed.
        skipped = self._classify_skip(slot, result)
        if skipped is not None:
            return skipped
        if isinstance(result, Verdict):
            verdict = cast("Verdict[Mapping[str, object]]", result)
            payload = verdict.evidence
            violation = self._evidence_contract.violation(
                self._node, {} if payload is None else payload, held=True
            )
            if violation is None:
                evidence = None if payload is None else self._evidence_json(payload)
                return Outcome(slot, self._node, State.PASS, value=verdict, evidence=evidence)
            # A pass without its evidence is not a pass. The verdict is kept as the
            # value for the record; the state is a developer-bug Fail.
            self._logger.error("%s", violation.fail_message)
            return Outcome(slot, self._node, State.FAIL, failure=violation, value=verdict)
        # The split is exactly `Verdict` versus everything else. A `None` fall-through
        # and a forged `"PASS"` string land here together, and neither becomes a Fail:
        # no verdict was produced, so the framework reports none.
        missing = MissingVerdict(self._node, returned=result)
        self._logger.error("%s", missing.fail_message)
        return Outcome(slot, self._node, State.ABORTED, failure=missing, value=result)

    def _classify_skip(self, slot: Slot, result: object) -> Outcome | None:
        """Settle a returned skip, or return `None` when ``result`` is not one.

        Only the author's sentinel reaches Skipped. The reason is what the Floor
        Technician reads in place of a verdict, so a skip without a usable one is the
        developer's bug and lands in Fail under the banner, with the correction: the
        bare word `SKIPPED`, an empty reason, and a reason that is not text all read
        the same to whoever opens the report, which is as nothing.
        """
        if not is_skip(result):
            return None
        # The bare word carries no reason; a minted skip carries whatever was written.
        reason: object = getattr(result, "skip_reason", None)
        if isinstance(reason, str) and reason.strip():
            payload = cast("Verdict[Mapping[str, object]]", result).evidence
            evidence: JsonObject | None = None
            if payload is not None:
                # The declaration says what a pass must carry. A skip did not take
                # those readings, so it is not held to it, as a failure is not. What
                # it does carry is published, and so is held to the rest of the
                # contract like any other evidence.
                violation = self._evidence_contract.violation(self._node, payload, held=False)
                if violation is not None:
                    self._logger.error("%s", violation.fail_message)
                    return Outcome(slot, self._node, State.FAIL, failure=violation, value=result)
                evidence = self._evidence_json(payload)
            # The reason is the record, and it is published like any other line. The
            # logger masks what it is given, so it is given the reason as written: a
            # line masked here and again there has its first marker searched by the
            # second pass, and the timeline would not say what the node does (#181).
            self._logger.info("Skipped: %s", reason)
            masked = reason if self._redactions is None else self._redactions.mask(reason)
            return Outcome(
                slot,
                self._node,
                State.SKIPPED,
                value=result,
                skip_reason=masked,
                evidence=evidence,
            )
        written = "SKIPPED" if reason is None else f"SKIPPED({reason!r})"
        violation = ContractViolation(
            self._node,
            f"{slot.value} returned {written}, a skip with no reason; "
            'say why this unit does not need the step: return SKIPPED("why")',
        )
        self._logger.error("%s", violation.fail_message)
        return Outcome(slot, self._node, State.FAIL, failure=violation, value=result)

    def _classify_thrown(self, slot: Slot, policy: SlotPolicy, failure: TestFailure) -> Outcome:
        """Record a Fail — or discard it, where the slot exists to gather evidence."""
        if policy.swallows_errors:
            self._logger.error(
                "%s failed (verdict unaffected): %s", slot.value, failure.fail_message
            )
            return Outcome(slot, self._node, None, swallowed=failure)
        payload = failure.evidence
        if payload is None or not policy.demands_verdict:
            return Outcome(slot, self._node, State.FAIL, failure=failure)
        violation = self._evidence_contract.violation(self._node, payload, held=False)
        if violation is not None:
            violation.__cause__ = failure
            self._logger.error("%s", violation.fail_message)
            return Outcome(slot, self._node, State.FAIL, failure=violation)
        return Outcome(
            slot, self._node, State.FAIL, failure=failure, evidence=self._evidence_json(payload)
        )

    def _classify_cancellation(self, slot: Slot) -> Outcome:
        reason = self._run_abort.reason
        if reason is not None:
            return Outcome(slot, self._node, State.ABORTED, failure=reason)
        fired = [clock for clock in self._time_budget_clocks if clock.fired]
        if fired:
            clock = min(fired, key=lambda candidate: candidate.fired_at or float("inf"))
            evidence = clock.evidence()
            failure = None
            if clock.state is State.FAIL:
                failure = TestFailure(
                    f"time budget exceeded: {evidence.declared}="
                    f"{evidence.budget_seconds:g}s at {evidence.clock}",
                    {"budget_seconds": evidence.budget_seconds},
                    {
                        "reason": evidence.reason,
                        "elapsed_seconds": evidence.elapsed_seconds,
                        "clock": evidence.clock,
                    },
                )
            return Outcome(
                slot,
                self._node,
                clock.state,
                failure=failure,
                timeout=evidence,
            )
        if self._audit_signal is not None:
            audit_reason = self._audit_signal.reason
            if audit_reason is not None:
                return Outcome(slot, self._node, State.FAIL, failure=audit_reason)
            if self._audit_signal.stopped:
                return Outcome(slot, self._node, None)
        # Cancelled with no halt in flight. The node is still Aborted — it produced no
        # verdict — but nothing in hilt asked for this, so the framework layer of the
        # bug guard fires.
        violation = FrameworkContractViolation(
            self._node, detail=f"cancellation arrived in {slot.value} with no run abort in flight"
        )
        self._logger.error("%s", violation.fail_message)
        return Outcome(slot, self._node, State.ABORTED, failure=violation)

    def _as_integration_failure(
        self, slot: Slot, cause: BaseException
    ) -> ExternalIntegrationFailure:
        hook: HookName = "before_each" if slot is Slot.BEFORE_EACH else "after_each"
        failure = ExternalIntegrationFailure(hook, cause)
        self._logger.error("%s", failure.fail_message)
        self.log_traceback(cause)
        self._run_abort.fire(failure)
        self._record(Outcome(slot, self._node, State.ABORTED, failure=failure))
        return failure

    def log_traceback(self, error: BaseException) -> None:
        """Log where ``error`` was raised, under the line that reported it (issue #167).

        The banner names the exception's type and message, which tell the author that
        a bug exists and not where it is. Each line of the traceback is its own entry,
        at the banner's level: the human timeline holds one line per entry and escapes
        a newline inside a message, so a traceback written as one entry would be one
        unreadable line there. The entries go through the node's logger, so a redacted
        value is masked in them as in any other line.
        """
        for line in _traceback_lines(error):
            self._logger.error("%s", line)

    def _record(self, outcome: Outcome) -> Outcome:
        if self._redactions is not None:
            bind_redactions(outcome.failure, self._redactions)
            bind_redactions(outcome.swallowed, self._redactions)
        self._outcome = outcome
        return outcome

    def _evidence_json(self, payload: Mapping[str, object]) -> JsonObject:
        """Detach a validated evidence payload, masked against the run's secrets."""
        evidence = json_evidence(payload)
        if self._redactions is None:
            return evidence
        return cast("JsonObject", self._redactions.mask_json(evidence))
