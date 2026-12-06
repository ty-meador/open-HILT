"""Immutable run evidence and the future Inspector's JSON boundary."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Literal, cast, final

from hilt.errors import Failure
from hilt.lifecycle import Slot, State, TimeoutEvidence
from hilt.run_data import JsonObject, default_run_data

FORMAT_VERSION = 2


def _empty_env() -> Mapping[str, str]:
    return {}


def _empty_ctx() -> JsonObject:
    return {}


class NodeType(StrEnum):
    """Inspector discriminator for each framework-owned node shape.

    The wire values are the composition vocabulary: the word the developer wrote in
    ``build_suite`` is the word the Floor Technician reads in the tree (issue #111).
    """

    SUITE = "suite"
    TEST = "test"
    PARALLEL = "parallel"
    SEQUENCE = "sequence"


def _failure_json(failure: Failure | None) -> JsonObject | None:
    """Render a framework failure through its total, JSON-safe contract."""
    if failure is None:
        return None
    return cast("JsonObject", failure.to_json())


@final
@dataclass(frozen=True, slots=True)
class SummaryTreeNode:
    """Plain recursive snapshot consumed by a future Inspector.

    ``state is None`` means the node was declared but did not run, as can happen to
    later steps in a failed sequence. It is not a fourth terminal state.

    ``log_path`` links this node to its persisted timeline. It is the POSIX path of the
    node's ``timeline.jsonl`` relative to the run directory, so a copied run directory
    keeps every link intact. It is ``None`` for a node that never ran and for a node
    whose records rolled up into an ancestor; an Inspector resolves the latter by
    walking to the nearest ancestor that carries a path.

    ``evidence`` is what a leaf's verdict carried, ``PASS(evidence)`` or
    ``TestFailure(..., evidence=...)``, already validated and detached. ``evidence_declared``
    is the leaf's ``@evidence`` declaration. A declared key absent from ``evidence`` is a
    reading that was not taken; an Inspector shows it by name. Both are ``None`` on a
    node that is not a leaf, that never ran, or that declared nothing (issue #118).

    ``measurements`` is every ``utils.measure`` call this node recorded, in call order,
    as version-1 measurement objects. It sits on the tree node rather than only in the
    node's own ``run_data`` because ``result.json`` is the root's record: a leaf's
    ``run_data`` never reaches the file the Floor Technician and the SPC consumer open
    (issue #86). An empty tuple means the node ran and measured nothing; ``None`` means
    the node never ran, matching ``state``.

    ``ctx`` is the redacted keys ``build_suite(self, ctx)`` read, with the values the
    node's log line printed. A declared-form node, a node that read nothing, and a
    node that never composed write an empty object, so a reader does not ask which
    form produced the node (issue #176). The field is keyword-only, so a positional
    ``children`` argument keeps the place it had before ``ctx`` existed.

    ``composition`` is ``"runtime"`` on a suite whose children are not known until its
    configure has run and that has not composed them: in a preview, when it was never
    reached, or when its setup stopped first. Its empty ``children`` then means "not
    known", never "no tests". Every other node writes ``None``, and every node writes
    the field, as with ``ctx`` (Ty's ruling of 2026-12-05, issue #177).
    """

    name: str
    type: NodeType
    state: State | None
    failure: Failure | None = None
    timeout: TimeoutEvidence | None = None
    log_path: str | None = None
    ctx: JsonObject = field(default_factory=_empty_ctx, kw_only=True)
    composition: Literal["runtime"] | None = field(default=None, kw_only=True)
    children: tuple[SummaryTreeNode, ...] = ()
    evidence: JsonObject | None = None
    evidence_declared: tuple[str, ...] | None = None
    measurements: tuple[JsonObject, ...] | None = None

    def to_json(self) -> JsonObject:
        """Return the version-independent node shape accepted by ``json.dumps``."""
        return {
            "name": self.name,
            "type": self.type.value,
            "state": None if self.state is None else self.state.value,
            "failure": _failure_json(self.failure),
            "timeout": None if self.timeout is None else self.timeout.to_json(),
            "log_path": self.log_path,
            "ctx": dict(self.ctx),
            "composition": self.composition,
            "children": [child.to_json() for child in self.children],
            "evidence": None if self.evidence is None else dict(self.evidence),
            "evidence_declared": (
                None if self.evidence_declared is None else list(self.evidence_declared)
            ),
            "measurements": (
                None
                if self.measurements is None
                else [dict(measurement) for measurement in self.measurements]
            ),
        }


@final
@dataclass(frozen=True, slots=True)
class RunResult:
    """Self-contained evidence produced when one test node reaches a terminal state.

    ``slot``, ``value``, and ``swallowed`` preserve the existing internal ``Outcome``
    navigation surface. They are deliberately absent from :meth:`to_json`: raw return
    values are lifecycle machinery, while the serialized form is an evidence contract.
    """

    slot: Slot
    node: str
    state: State
    ancestor_names: list[str]
    bread_crumbs: str
    summary_tree: SummaryTreeNode
    type: NodeType
    failure: Failure | None = None
    timeout: TimeoutEvidence | None = None
    value: object = None
    swallowed: BaseException | None = None
    env: Mapping[str, str] = field(default_factory=_empty_env)
    run_data: JsonObject = field(default_factory=default_run_data)
    suite_target: str | None = None
    """The loader target that produced the run, ``path.py::SuiteClass``, when known.

    ``hilt run`` records it so ``hilt inspect`` can offer the same suite for the
    Re-Run tab instead of deriving one from evidence; a run started from a developer's
    own harness leaves it ``None`` and the Inspector says so (issue #89, 2026-09-10).
    """

    def __post_init__(self) -> None:
        """Defensively snapshot containers and enforce the navigation invariants."""
        names = list(self.ancestor_names)
        if not names or names[-1] != self.node:
            msg = (
                "ancestor_names must be a non-empty root-to-node path; "
                "pass the lineage ending in this node's name"
            )
            raise ValueError(msg)
        if self.bread_crumbs != "/".join(names):
            msg = (
                "bread_crumbs must equal '/'.join(ancestor_names); "
                "set bread_crumbs to the joined ancestor_names"
            )
            raise ValueError(msg)
        if self.summary_tree.name != self.node or self.summary_tree.state is not self.state:
            msg = (
                "summary_tree root must describe the RunResult node and state; "
                "pass a tree whose name and state match this result"
            )
            raise ValueError(msg)
        object.__setattr__(self, "ancestor_names", names)
        object.__setattr__(self, "env", MappingProxyType(dict(self.env)))

    @property
    def test_case(self) -> str:
        """Machine-facing alias for the node name used by the JSON contract."""
        return self.node

    @property
    def physical_location(self) -> str:
        """Station identity captured with the run environment."""
        return self.env.get("PHYSICAL_LOCATION", "unknown")

    @property
    def is_bug(self) -> bool:
        """Whether broken code, rather than hardware, produced this result."""
        return self.failure is not None and self.failure.is_bug

    def to_json(self) -> JsonObject:
        """Return the complete, versioned Inspector payload accepted by ``json.dumps``."""
        return {
            "format_version": FORMAT_VERSION,
            "state": self.state.value,
            "failure": _failure_json(self.failure),
            "timeout": None if self.timeout is None else self.timeout.to_json(),
            "test_case": self.test_case,
            "type": self.type.value,
            "ancestor_names": list(self.ancestor_names),
            "bread_crumbs": self.bread_crumbs,
            "summary_tree": self.summary_tree.to_json(),
            "physical_location": self.physical_location,
            "env": dict(self.env),
            "suite_target": self.suite_target,
            "run_data": self.run_data,
        }
