"""Re-run one node of a saved run from the Inspector, through the sealed lifecycle.

Ty's ruling of 2026-09-10 (issue #89) gave the Inspector two tabs with one cut between
them. Inspect is the archive of the production run and executes nothing. Re-Run is the
technician's bench: any node of the same tree can be executed again with the code that
ran in production, so a reseated cable or a replaced part is checked in seconds before
the whole suite is restarted, and nothing the bench produces persists. This module is
the bench.

Four rules keep it honest. The suite is supplied by the operator through ``hilt
inspect`` (recorded by ``hilt run`` as ``suite_target``, or named with ``--suite``),
never derived from evidence, and it is loaded only when the tab is first opened so a
saved inspection alone imports nothing. A suite whose declared tree differs from the
saved one is refused before anything runs, because a familiar name on the wrong node is
worse than no bench at all. Execution goes through ``TestComponent.run(subtree=...)``, so the
framework still owns every configure and cleanup on the path to the node; this is the
sealed lifecycle with the other leaves left pending, not the prohibited
ancestor-configure replay. Evidence lands under a scratch directory: a node's previous
re-run is deleted when it is re-run again, and the whole directory goes when the
Inspector closes.

The fourth rule is Ty's of 2026-12-05 (issue #177): the bench runs a node as
production would run it today, and the saved run never decides what runs. A suite that
chooses its tests during setup may choose differently for the unit now on the bench.
The bench does not refuse that. It runs what the unit composes and shows the
difference: the tab draws its own tree, ``RerunSession.tree``, which is the saved
run's until a re-run composes something else, and from then on carries the new branch
in place of the old one, marked as a change from the production run.
"""

from __future__ import annotations

import asyncio
import itertools
import os
import shutil
import signal
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from hilt.base import SubtreePath, TestComponent, declared_tree, nothing_ran_sentence
from hilt.inspector_artifacts import ArtifactDiagnostic
from hilt.inspector_run import SavedRun, SavedRunReader
from hilt.inspector_selection import InspectorSelection, SelectionView
from hilt.inspector_tree import InspectorTree, TreeRow
from hilt.results import NodeType, SummaryTreeNode
from hilt.run_data import JsonObject

type SuiteFactory = Callable[[], TestComponent[Any]]
"""Construct a fresh suite instance; a ``TestComponent`` runs once, so every re-run needs one.

The command line supplies it. Loading may fail for the same reasons ``hilt run``
refuses a target, and the message of that failure is what the tab shows.
"""

type Positions = tuple[int, ...]
"""A node's place in a tree: the child position taken at every level from the root.

Positions, not names, because two siblings may share a name and the technician
pressed Enter on one of them. This is what ``run(subtree=)`` takes, and it survives the
bench tree being redrawn, which a row index does not.
"""

type RowKey = tuple[tuple[int, str, str], ...]
"""A node's place and identity: position, name and kind at every level from the root.

Two trees hold the same node only where every level agrees. Positions alone would
match a re-run's row to whatever the bench now draws in that slot, and a suite that
composed differently in between would lend its verdict to another test.
"""

_ARTIFACT_ROOT_VARIABLE = "HILT_ARTIFACT_ROOT"
_SCRATCH_PREFIX = "hilt-rerun-"


@dataclass(frozen=True, slots=True)
class RerunRecord:
    """One node's state from the latest re-run that executed it.

    ``source`` is the place of the row the technician pressed Enter on; when that
    place is re-run again, every record it produced is dropped together with its
    evidence. ``row`` is the node's row in that re-run's own tree, whose index need not
    be the one the bench draws it at.

    ``partial`` marks a node above the pressed one. Its lifecycle ran, so it has a
    chronology worth reading, but its state was rolled up over only the one child the
    bench was pointed at; the siblings were left pending and contributed nothing. Such
    a state is not a verdict on the node and must never be shown as one: a group whose
    other child failed in production would otherwise read Pass because the branch the
    technician re-ran came back clean (issue #141).
    """

    source: Positions
    row: TreeRow
    partial: bool


class RerunSession:
    """Own the suite adapter, the scratch evidence, the bench tree and its re-run records.

    Construct with the saved run and either a factory or the reason no suite is
    available. ``prepare`` is awaited when the tab is first opened; ``run`` executes one
    node and is awaited by the screen's worker; ``select`` moves the bench cursor and
    loads a re-run node's own chronology the way the saved selection does; ``close``
    removes every byte the bench wrote. All methods run on one event loop.

    ``tree`` is what the Re-Run tab draws and where its cursor lives. Every index this
    class takes or returns is a row of that tree. It is replaced, never edited, when a
    re-run composes a different branch, so hold the session and not the tree.
    ``changed`` names the rows of the current tree that the production run did not have.
    """

    def __init__(
        self,
        saved: SavedRun,
        factory: SuiteFactory | str,
        *,
        scratch_parent: Path | None = None,
    ) -> None:
        self._saved = saved
        # A tree of its own over the same record: the bench cursor must not move the
        # archive's, and the two stop being the same tree once a branch changes.
        self.tree = InspectorTree(saved.tree.result)
        self.changed: frozenset[int] = frozenset()
        self._factory: SuiteFactory | None = None
        self.unavailable: str | None = None
        if callable(factory):
            self._factory = factory
        else:
            self.unavailable = factory
        self._prepared = self._factory is None
        self._scratch_parent = scratch_parent
        self._root: Path | None = None
        self.running: int | None = None
        self.diagnostic: str | None = None
        # Oldest first. Where two re-runs reached one node, the later one is the
        # node's latest state, and ``_reindex`` relies on this order to say so.
        self._runs: dict[Positions, SavedRun] = {}
        self._records: dict[int, RerunRecord] = {}
        self._selections: dict[Positions, InspectorSelection] = {}
        self._view: SelectionView | None = None

    @property
    def available(self) -> bool:
        """Whether Enter can execute anything: a suite loaded and matched to the saved tree."""
        return self._prepared and self.unavailable is None

    @property
    def scratch_root(self) -> Path | None:
        """Where re-run evidence lives until ``close``; None before the first re-run."""
        return self._root

    @property
    def view(self) -> SelectionView | None:
        """The selected node's re-run chronology, or None when it was never re-run."""
        return self._view

    def record(self, index: int) -> RerunRecord | None:
        """The latest re-run state of the bench row at ``index``, if any run reached it."""
        return self._records.get(index)

    def running_indices(self) -> range:
        """The rows executing now: the pressed node and its descendants, else empty."""
        if self.running is None:
            return range(0)
        return subtree_indices(self.tree.rows, self.running)

    async def prepare(self) -> None:
        """Load the suite once, on first entry to the tab, and hold it to the saved tree.

        The import happens off the event loop because a suite module may do arbitrary
        work at import time. Any failure becomes the tab's reason, worded by the
        loader; a shape mismatch names the first row that differs.
        """
        if self._prepared or self._factory is None:
            return
        self._prepared = True
        try:
            suite = await asyncio.to_thread(self._factory)
            declared = declared_tree(suite)
        except Exception as error:
            self.unavailable = _describe(error)
            return
        self.unavailable = first_mismatch(self._saved.tree.rows, declared)

    async def run(self, index: int, *, on_start: Callable[[], None] | None = None) -> None:
        """Execute the bench row at ``index`` afresh, replacing its previous re-run.

        Evidence for this node goes under its own scratch directory, emptied first so
        the ninth re-run leaves nothing of the eighth. The recorded environment seeds
        the run so the station's variables travel with the record; the live environment
        overrides it so the technician can change one deliberately. A lifecycle that
        cannot start, or a result that cannot be read back, is reported on the tab, not
        raised through the screen. ``on_start`` is called once the node is marked
        running, before any I/O, so a screen shows it without waiting for a tick.

        The framework is told where the node is and what it is called, and nothing
        else about the saved run. If this unit's suite no longer has that node, nothing
        is run and ``diagnostic`` holds the sentence the suite logged.
        """
        if self.running is not None or not self.available or self._factory is None:
            return
        row = self.tree.rows[index]
        place = row_positions(self.tree.rows)[index]
        name = "/".join(self.tree.line(index).path)
        chosen = (cast(str, row.record["name"]), NodeType(cast(str, row.record["type"])))
        self.running = index
        self.diagnostic = None
        self._view = None
        if on_start is not None:
            on_start()
        try:
            node_root = await asyncio.to_thread(self._reset_scratch, place)
            self._runs.pop(place, None)
            self._reindex()
            suite = await asyncio.to_thread(self._factory)
            # Every re-run builds the suite afresh, and the file behind it may have
            # been edited since the tab opened. It is held to the saved run again
            # before it touches hardware, because positions chosen on this screen
            # would select other nodes in another tree. What a suite composes during
            # setup is not part of this check and is never refused: see ``first_mismatch``.
            mismatch = first_mismatch(self._saved.tree.rows, declared_tree(suite))
            if mismatch is not None:
                self.diagnostic = (
                    f"the suite changed shape while the Inspector was open: {mismatch}"
                )
                return
            recorded = cast(dict[str, str], self._saved.tree.result.get("env") or {})
            env = {**recorded, **os.environ, _ARTIFACT_ROOT_VARIABLE: str(node_root)}
            await suite.run(env=env, subtree=SubtreePath(place, chosen))
            await self._adopt(place, chosen, node_root)
        except Exception as error:
            self.diagnostic = f"re-run of {name} did not settle: {_describe(error)}"
        finally:
            self.running = None

    def interrupt(self) -> None:
        """Stop the live re-run the way an operator at the station would.

        The framework's own operator-signal path is the termination contract: the
        first signal aborts the run with bounded cleanup and an Aborted record, a
        second one during that cleanup exits at once. Raising the signal here, rather
        than cancelling the task, keeps the re-run on exactly that path.
        """
        if self.running is None:
            return
        signal.raise_signal(signal.SIGINT)

    async def select(self, index: int) -> SelectionView | None:
        """Rest the bench cursor on ``index`` and load its re-run chronology, if it has one."""
        self.tree.select(index)
        record = self._records.get(index)
        if record is None:
            self._view = None
            return None
        selection = self._selections[record.source]
        await selection.select(index)
        self._view = selection.view
        return self._view

    def close(self) -> None:
        """Remove the scratch directory; re-run evidence never outlives the Inspector."""
        if self._root is not None:
            shutil.rmtree(self._root, ignore_errors=True)
        self._root = None
        self._runs.clear()
        self._records.clear()
        self._selections.clear()
        self._view = None

    def _reset_scratch(self, place: Positions) -> Path:
        if self._root is None:
            self._root = Path(tempfile.mkdtemp(prefix=_SCRATCH_PREFIX, dir=self._scratch_parent))
        # Named by place and not by row index: the index of a row changes when a
        # branch above it is redrawn, and its evidence must still be found and emptied.
        node_root = self._root / ("-".join(map(str, place)) or "root")
        shutil.rmtree(node_root, ignore_errors=True)
        node_root.mkdir()
        return node_root

    async def _adopt(self, place: Positions, chosen: tuple[str, NodeType], node_root: Path) -> None:
        """Read the re-run's result back through the saved-run reader and draw what it found."""
        results = await asyncio.to_thread(lambda: sorted(node_root.rglob("result.json")))
        if len(results) != 1:
            self.diagnostic = f"re-run wrote {len(results)} result.json files under {node_root}"
            return
        rerun = await SavedRunReader().read(results[0])
        if isinstance(rerun, ArtifactDiagnostic):
            self.diagnostic = f"re-run result unreadable: {rerun.message}"
            return
        produced = rerun.tree.rows[0].record
        self.diagnostic = _nothing_ran(produced, place, chosen)
        self._runs[place] = rerun
        bench = self.tree.rows[0].record
        merged = _merged(bench, produced, self._saved.tree.rows[0].record)
        if merged is not bench:
            cursor = row_positions(self.tree.rows)[self.tree.selected.index]
            self.tree = InspectorTree({**self._saved.tree.result, "summary_tree": merged})
            self.changed = _changed_rows(merged, self._saved.tree.rows[0].record)
            # The row under the cursor may be the one that just went. Rest on what the
            # bench now has nearest that place, so Enter is never pointed at nothing.
            self.tree.select(nearest_row(self.tree, cursor))
        self._reindex()

    def _reindex(self) -> None:
        """Hang every kept re-run's records on the rows the bench draws now.

        Run after any change to the kept re-runs or to the tree. Records are held by
        row index because that is what the screen asks with, and an index means
        nothing once a branch above it is redrawn, so they are worked out again from
        the re-runs themselves and never carried over.
        """
        drawn = {key: index for index, key in enumerate(_row_keys(self.tree.rows))}
        places = row_positions(self.tree.rows)
        self._records = {}
        self._selections = {}
        for source, rerun in self._runs.items():
            matches = {
                drawn[key]: live
                for live, key in enumerate(_row_keys(rerun.tree.rows))
                if key in drawn
            }
            self._selections[source] = InspectorSelection(
                rerun.tree, rerun.run_root, layout=self.tree, layout_indices=matches
            )
            for index, live in matches.items():
                row = rerun.tree.rows[live]
                if row.state is not None:
                    below = places[index][: len(source)] == source
                    self._records[index] = RerunRecord(source, row, partial=not below)


def row_positions(rows: Sequence[TreeRow]) -> list[Positions]:
    """The place of every row, in row order: what ``run(subtree=)`` takes to select it."""
    return [tuple(position for position, _, _ in key[1:]) for key in _row_keys(rows)]


def _row_keys(rows: Sequence[TreeRow]) -> list[RowKey]:
    keys: list[RowKey] = []
    counts: dict[int, int] = {}
    for row in rows:
        identity = (cast(str, row.record["name"]), cast(str, row.record["type"]))
        parent = row.parent_index
        if parent is None:
            keys.append(((0, *identity),))
        else:
            position = counts.get(parent, 0)
            counts[parent] = position + 1
            keys.append((*keys[parent], (position, *identity)))
    return keys


def nearest_row(tree: InspectorTree, place: Positions) -> int:
    """The line of ``tree`` at ``place``, or the nearest one when the tree has no such row.

    Used to carry a cursor from one tree to another that may lack the row: between
    the two tabs, and across a bench tree redrawn under the cursor. Where a level has
    fewer children than the place asks for, the last child stands in, being the row
    now nearest the one that went. The answer is always a drawn line, so a root folded
    into its component gives the component's.
    """
    children: dict[int, list[int]] = {}
    for row in tree.rows:
        if row.parent_index is not None:
            children.setdefault(row.parent_index, []).append(row.index)
    index = 0
    for position in place:
        below = children.get(index)
        if not below:
            break
        if position >= len(below):
            index = below[-1]
            break
        index = below[position]
    return tree.line(index).index


def subtree_indices(rows: Sequence[TreeRow], index: int) -> range:
    """The preorder range of ``rows[index]`` and its descendants."""
    depth = len(rows[index].ancestor_names)
    end = index + 1
    while end < len(rows) and len(rows[end].ancestor_names) > depth:
        end += 1
    return range(index, end)


def first_mismatch(rows: Sequence[TreeRow], declared: SummaryTreeNode) -> str | None:
    """Why the declared tree is not the recorded one, or None when every node lines up.

    Name, kind and the number of children are compared from the root down, and the
    first difference is reported by path so the technician can see which node the
    supplied suite would have run instead.

    The comparison stops at a suite that chooses its tests during setup. What such a
    suite composed for the recorded unit is not a property of the suite file, and
    this check is about the file: a different list there is the unit's doing, and
    the bench draws it instead of refusing it (Ty's ruling of 2026-12-05).
    """
    reopen = "reopen with --suite naming the suite that produced this run"
    root = rows[0].record
    frontier: list[tuple[JsonObject, SummaryTreeNode, tuple[str, ...]]] = [
        (root, declared, (cast(str, root["name"]),))
    ]
    while frontier:
        recorded, node, path = frontier.pop()
        where = "/".join(path)
        if (recorded["name"], recorded["type"]) != (node.name, node.type.value):
            return (
                f"the supplied suite differs from the saved run at {where}: saved "
                f"{recorded['name']!r} ({recorded['type']}), suite {node.name!r} "
                f"({node.type}); {reopen}"
            )
        if node.composition == "runtime":
            continue
        children = cast(list[JsonObject], recorded["children"])
        if len(children) != len(node.children):
            return (
                f"the supplied suite declares {len(node.children)} nodes under {where} "
                f"where the saved run has {len(children)}; {reopen}"
            )
        frontier.extend(
            (child, twin, (*path, cast(str, child["name"])))
            for child, twin in reversed(list(zip(children, node.children, strict=True)))
        )
    return None


def _same_children(one: JsonObject, other: JsonObject) -> bool:
    """Whether two recorded nodes list the same children, by name and kind, in order."""

    def listed(node: JsonObject) -> list[tuple[object, object]]:
        children = cast(list[JsonObject], node["children"])
        return [(child["name"], child["type"]) for child in children]

    return listed(one) == listed(other)


def _merged(bench: JsonObject, produced: JsonObject, saved: JsonObject | None) -> JsonObject:
    """The bench node after a re-run produced ``produced`` at the same place.

    Where the re-run lists the children the bench already draws, the bench keeps its
    rows and the question passes to each child. Where it lists others, its list
    replaces the bench's: that is the branch the unit composes now. If that list is
    the saved run's own, the saved rows come back as they were, so a unit that
    composes what production ran shows the production rows again.

    A suite marked ``composition: "runtime"`` did not compose in this re-run, being
    off the path that ran or stopped in setup. Its empty list says nothing about what
    it contains, and the bench keeps whatever it drew there.

    ``saved`` is the saved run's node at this place, or None once the walk has left
    the saved tree's shape. The same object comes back when nothing changed, which is
    how the caller knows the tree need not be redrawn. Nothing is edited in place: the
    saved record is shared with the Inspect tab.
    """
    if produced.get("composition") == "runtime":
        return bench
    kids = cast(list[JsonObject], produced["children"])
    twins = (
        cast(list[JsonObject], saved["children"])
        if saved is not None and _same_children(saved, produced)
        else None
    )
    current = cast(list[JsonObject], bench["children"])
    if _same_children(bench, produced):
        base = current
    elif twins is not None:
        base = twins
    else:
        return {**bench, "children": [*map(_structure, kids)]}
    children = [
        _merged(node, kid, None if twins is None else twins[position])
        for position, (node, kid) in enumerate(zip(base, kids, strict=True))
    ]
    if base is current and all(new is old for new, old in zip(children, current, strict=True)):
        return bench
    return {**bench, "children": [*children]}


def _structure(produced: JsonObject) -> JsonObject:
    """A re-run's node as the bench draws it: its name, kind and children, and no verdict.

    The bench tree is the production run's shape, and its rows carry the production
    run's states for the fold and the failure jumps. A row production never had has
    no such state. Left with the re-run's own, it would go stale the next time the
    node was re-run, since the latest state is kept beside the tree and not in it.
    """
    return {
        **produced,
        "state": None,
        "failure": None,
        "timeout": None,
        "log_path": None,
        "ctx": {},
        "evidence": None,
        "measurements": None,
        "children": [*map(_structure, cast(list[JsonObject], produced["children"]))],
    }


def _changed_rows(bench: JsonObject, saved: JsonObject) -> frozenset[int]:
    """The bench rows that belong to a branch the production run did not have.

    A branch is new from the first node whose children the saved run lists
    differently, and everything under that node is part of it. The whole branch is
    marked, and not only the rows whose names are new, because a test that kept its
    name may still have moved or lost a neighbour, and the technician is owed the
    plain statement that this part of the tree is not what production ran.
    """
    changed: set[int] = set()
    counter = itertools.count()

    def walk(node: JsonObject, twin: JsonObject | None, inside: bool) -> None:
        index = next(counter)
        if inside:
            changed.add(index)
        same = twin is not None and _same_children(node, twin)
        twins = cast(list[JsonObject], twin["children"]) if twin is not None and same else None
        for position, child in enumerate(cast(list[JsonObject], node["children"])):
            walk(child, None if twins is None else twins[position], inside or not same)

    walk(bench, saved, False)
    return frozenset(changed)


def _nothing_ran(
    produced: JsonObject, place: Positions, chosen: tuple[str, NodeType]
) -> str | None:
    """The framework's own sentence when the re-run could not find the pressed node, else None.

    The suite logged it; the tab says it too, so the technician is not left to find
    one line in a log. The record has no field for it, by Ty's ruling that the log
    line is the whole mechanism, so the same walk is made here over what the re-run
    recorded and the same function words the answer.

    A suite that never composed in this re-run ends the walk in silence: its setup
    stopped first, which is a different story and already told by its own state.
    """
    node = produced
    for depth, position in enumerate(place):
        if node.get("composition") == "runtime":
            return None
        children = cast(list[JsonObject], node["children"])
        child = children[position] if position < len(children) else None
        named = (chosen[0], chosen[1].value) if depth == len(place) - 1 else None
        if child is not None and named not in (None, (child["name"], child["type"])):
            child = None
        if child is None:
            listed = [cast(str, kid["name"]) for kid in children]
            return nothing_ran_sentence(chosen[0], position, cast(str, node["name"]), listed)
        node = child
    return None


def _describe(error: BaseException) -> str:
    message = str(error)
    return f"{type(error).__name__}: {message}" if message else type(error).__name__
