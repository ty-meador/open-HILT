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

The fourth rule is Ty's of 2026-12-07 (MR !241). Every re-run builds the suite afresh,
and a suite may declare one tree for one part number and another for the next (issue
#185), so the instance that runs is not the instance the tab was opened with. It is
checked again before it touches the bench, and for one thing only: whether the node the
technician picked is still there. A node that is gone is not run and nothing is run in
its place; the tab says so in a plain sentence. A change anywhere else in the tree is
not the technician's question and refuses nothing.
"""

from __future__ import annotations

import asyncio
import itertools
import os
import shutil
import signal
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

from hilt.base import TestComponent, declared_tree
from hilt.inspector_artifacts import ArtifactDiagnostic
from hilt.inspector_run import SavedRun, SavedRunReader
from hilt.inspector_selection import InspectorSelection, SelectionView
from hilt.inspector_tree import TreeRow
from hilt.results import SummaryTreeNode

type SuiteFactory = Callable[[], TestComponent[Any]]
"""Construct a fresh suite instance; a ``TestComponent`` runs once, so every re-run needs one.

The command line supplies it. Loading may fail for the same reasons ``hilt run``
refuses a target, and the message of that failure is what the tab shows.
"""

type RowKey = tuple[tuple[int, str, str], ...]
"""A node's place and identity: position, name and kind at every level from the root.

Two trees hold the same node only where every level agrees. Positions alone would
match a re-run's row to whatever the suite now declares in that slot, and a suite that
declared differently in between would lend its verdict to another test.
"""

_ARTIFACT_ROOT_VARIABLE = "HILT_ARTIFACT_ROOT"
_SCRATCH_PREFIX = "hilt-rerun-"


@dataclass(frozen=True, slots=True)
class RerunRecord:
    """One node's state from the latest re-run that executed it.

    ``source`` is the row the technician pressed Enter on; when that row is re-run
    again, every record it produced is dropped together with its evidence. ``row`` is
    the saved tree's row carrying the record the re-run wrote for the same node: the
    same place, name and kind at every level from the root. The re-run's own tree may
    number its rows differently, so its indices are never handed to the screen.

    ``partial`` marks a node above the pressed one. Its lifecycle ran, so it has a
    chronology worth reading, but its state was rolled up over only the one child the
    bench was pointed at; the siblings were left pending and contributed nothing. Such
    a state is not a verdict on the node and must never be shown as one: a group whose
    other child failed in production would otherwise read Pass because the branch the
    technician re-ran came back clean (issue #141).
    """

    source: int
    row: TreeRow
    partial: bool


class RerunSession:
    """Own the suite adapter, the scratch evidence, and the per-node re-run records.

    Construct with the saved run and either a factory or the reason no suite is
    available. ``prepare`` is awaited when the tab is first opened; ``run`` executes one
    node and is awaited by the screen's worker; ``select`` loads a re-run node's own
    chronology the way the saved selection does; ``close`` removes every byte the bench
    wrote. All methods run on one event loop.
    """

    def __init__(
        self,
        saved: SavedRun,
        factory: SuiteFactory | str,
        *,
        scratch_parent: Path | None = None,
    ) -> None:
        self._saved = saved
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
        self._records: dict[int, RerunRecord] = {}
        self._selections: dict[int, InspectorSelection] = {}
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
        """The latest re-run state of the saved row at ``index``, if any run reached it."""
        return self._records.get(index)

    def running_indices(self) -> range:
        """The rows executing now: the pressed node and its descendants, else empty."""
        if self.running is None:
            return range(0)
        return subtree_indices(self._saved.tree.rows, self.running)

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
        """Execute the saved row at ``index`` afresh, replacing its previous re-run.

        Evidence for this node goes under ``scratch/<index>/``, emptied first so the
        ninth re-run leaves nothing of the eighth. The recorded environment seeds the
        run so the station's variables travel with the record; the live environment
        overrides it so the technician can change one deliberately. A lifecycle that
        cannot start, or a result that cannot be read back, is reported on the tab, not
        raised through the screen. ``on_start`` is called once the node is marked
        running, before any I/O, so a screen shows it without waiting for a tick.

        If the suite built for this re-run no longer has the picked node, nothing is
        run and ``diagnostic`` holds the sentence that says so.
        """
        if self.running is not None or not self.available or self._factory is None:
            return
        row = self._saved.tree.rows[index]
        name = "/".join(self._saved.tree.line(row.index).path)
        self.running = index
        self.diagnostic = None
        self._view = None
        if on_start is not None:
            on_start()
        try:
            node_root = await asyncio.to_thread(self._reset_scratch, index)
            self._forget(index)
            suite = await asyncio.to_thread(self._factory)
            # This instance was built just now, and what its constructor read may have
            # changed since the tab opened. The positions chosen on this screen select
            # whatever stands in those places in the tree it declares, so the picked
            # node is looked for there before the lifecycle starts. Only that node is
            # held to the saved run: a different branch beside it is not refused.
            gone = picked_node_gone(self._saved.tree.rows, index, declared_tree(suite), name)
            if gone is not None:
                self.diagnostic = gone
                return
            recorded = cast(dict[str, str], self._saved.tree.result.get("env") or {})
            env = {**recorded, **os.environ, _ARTIFACT_ROOT_VARIABLE: str(node_root)}
            await suite.run(env=env, subtree=subtree_of(self._saved.tree.rows, index))
            await self._adopt(index, node_root)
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
        """Load the re-run chronology of the saved row at ``index``, if a re-run reached it."""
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
        self._records.clear()
        self._selections.clear()
        self._view = None

    def _reset_scratch(self, index: int) -> Path:
        if self._root is None:
            self._root = Path(tempfile.mkdtemp(prefix=_SCRATCH_PREFIX, dir=self._scratch_parent))
        node_root = self._root / str(index)
        shutil.rmtree(node_root, ignore_errors=True)
        node_root.mkdir()
        return node_root

    def _forget(self, source: int) -> None:
        self._records = {
            index: record for index, record in self._records.items() if record.source != source
        }
        self._selections.pop(source, None)

    async def _adopt(self, source: int, node_root: Path) -> None:
        """Read the re-run's result back through the saved-run reader and keep its rows."""
        results = await asyncio.to_thread(lambda: sorted(node_root.rglob("result.json")))
        if len(results) != 1:
            self.diagnostic = f"re-run wrote {len(results)} result.json files under {node_root}"
            return
        rerun = await SavedRunReader().read(results[0])
        if isinstance(rerun, ArtifactDiagnostic):
            self.diagnostic = f"re-run result unreadable: {rerun.message}"
            return
        saved_rows = self._saved.tree.rows
        # A record is hung on a saved row only where the re-run holds the same node:
        # place, name and kind at every level. The suite may have declared another
        # branch beside the picked one, so the two trees can differ in length and in
        # what any index means, and neither is compared.
        drawn = {key: index for index, key in enumerate(_row_keys(saved_rows))}
        matches = {
            drawn[key]: live for live, key in enumerate(_row_keys(rerun.tree.rows)) if key in drawn
        }
        executed = subtree_indices(saved_rows, source)
        ran = matches.get(source)
        if (
            ran is None
            or any(index not in matches for index in executed)
            or len(subtree_indices(rerun.tree.rows, ran)) != len(executed)
        ):
            # The picked node was found in this suite before it ran, so the record
            # that came back should hold it. One that does not is not read into the
            # tab at all: a state shown here must belong to the row it is shown on.
            name = "/".join(self._saved.tree.line(source).path)
            self.diagnostic = (
                f"re-run of {name} recorded a different tree under it than the suite "
                "declared before it ran; nothing from this re-run is shown"
            )
            return
        # The tab draws the saved run's lines, so the bench folds what the archive folds
        # even when this re-run's own states would have drawn the pair apart.
        self._selections[source] = InspectorSelection(
            rerun.tree, rerun.run_root, layout=self._saved.tree, layout_indices=matches
        )
        saved_of = {live: index for index, live in matches.items()}
        for index, live in matches.items():
            row = rerun.tree.rows[live]
            if row.state is not None:
                owner = row.log_owner_index
                shown = replace(
                    saved_rows[index],
                    record=row.record,
                    # An owner is the row itself or one above it, and a matched row's
                    # ancestors are matched too, so the owner has a saved index.
                    log_owner_index=None if owner is None else saved_of[owner],
                )
                self._records[index] = RerunRecord(source, shown, partial=index not in executed)


def subtree_of(rows: Sequence[TreeRow], index: int) -> tuple[int, ...]:
    """The child positions from the root that select ``rows[index]`` for ``run(subtree=)``.

    Positions, not names, because two siblings may share a name and the technician
    pressed Enter on one of them.
    """
    path: list[int] = []
    row = rows[index]
    while row.parent_index is not None:
        parent = row.parent_index
        path.append(sum(1 for other in rows[: row.index] if other.parent_index == parent))
        row = rows[parent]
    return tuple(reversed(path))


def subtree_indices(rows: Sequence[TreeRow], index: int) -> range:
    """The preorder range of ``rows[index]`` and its descendants."""
    depth = len(rows[index].ancestor_names)
    end = index + 1
    while end < len(rows) and len(rows[end].ancestor_names) > depth:
        end += 1
    return range(index, end)


def picked_node_gone(
    rows: Sequence[TreeRow], index: int, declared: SummaryTreeNode, selected: str
) -> str | None:
    """Why ``rows[index]`` cannot be run in the tree ``declared``, or None when it is there.

    The picked node is there when the same place holds the same name and kind at every
    level from the root down to it, and everything beneath it is declared as it was
    saved. What it holds beneath is part of the node: a re-run of a group runs every
    claim in it, and those results are filed on the saved rows. Nothing outside the
    path to the node and the node itself is looked at (Ty's ruling of 2026-12-07).

    The answer is for the floor technician, not the author: it names what was picked
    as the tab names it (``selected``), says nothing was run, and says what stands
    there now. No positions and no class names (Ty's ruling of 2026-12-05, "log what
    happened in plain, easy to understand language").
    """
    saved = _row_keys(rows)
    now = _declared_keys(declared)
    picked = saved[index]
    if picked[:1] != now[0]:
        return (
            f"You selected {selected}. The suite that loads now is {now[0][-1][1]}, not "
            f"{picked[0][1]}, so nothing was run."
        )
    present = set(now)
    for depth in range(2, len(picked) + 1):
        missing = picked[:depth]
        if missing not in present:
            parent = missing[-2][1]
            return (
                f"You selected {selected}. {parent} has changed since this run was saved "
                f"and no longer has {missing[-1][1]} in the same place, so nothing was "
                f"run. {parent} now contains: {_contents(now, missing[:-1])}."
            )
    wanted = [saved[row] for row in subtree_indices(rows, index)]
    found = [key for key in now if key[: len(picked)] == picked]
    for one, other in itertools.zip_longest(wanted, found):
        if one != other:
            # Whichever tree has a node here, the node above it is in both: every
            # node before this one agreed, and a parent comes before its children.
            changed = cast(RowKey, one if one is not None else other)[:-1]
            parent = changed[-1][1]
            return (
                f"You selected {selected}. {parent} has changed since this run was saved "
                f"and no longer holds the same steps, so nothing was run. {parent} now "
                f"contains: {_contents(now, changed)}."
            )
    return None


def _row_keys(rows: Sequence[TreeRow]) -> list[RowKey]:
    """The key of every recorded row, in row order."""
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


def _declared_keys(declared: SummaryTreeNode) -> list[RowKey]:
    """The key of every declared node, in the order the saved rows are kept: preorder."""
    keys: list[RowKey] = []
    frontier: list[tuple[SummaryTreeNode, RowKey]] = [
        (declared, ((0, declared.name, declared.type.value),))
    ]
    while frontier:
        node, key = frontier.pop()
        keys.append(key)
        frontier.extend(
            (child, (*key, (position, child.name, child.type.value)))
            for position, child in reversed(list(enumerate(node.children)))
        )
    return keys


def _contents(keys: Sequence[RowKey], parent: RowKey) -> str:
    """The names directly under ``parent``, as a technician would read them off the tree."""
    return ", ".join(
        key[-1][1] for key in keys if len(key) == len(parent) + 1 and key[:-1] == parent
    )


def first_mismatch(rows: Sequence[TreeRow], declared: SummaryTreeNode) -> str | None:
    """Why the declared tree is not the saved one, or None when every node lines up.

    Name and type are compared in preorder, the same identity the saved rows carry.
    The first difference is reported by saved path so the technician can see which
    node the supplied suite would have run instead.
    """
    flat: list[tuple[str, str]] = []
    frontier = [declared]
    while frontier:
        node = frontier.pop()
        flat.append((node.name, node.type.value))
        frontier.extend(reversed(node.children))
    for row, (name, node_type) in zip(rows, flat, strict=False):
        saved = (cast(str, row.record["name"]), cast(str, row.record["type"]))
        if saved != (name, node_type):
            path = "/".join(row.ancestor_names)
            return (
                f"the supplied suite differs from the saved run at {path}: saved "
                f"{saved[0]!r} ({saved[1]}), suite {name!r} ({node_type}); reopen with "
                "--suite naming the suite that produced this run"
            )
    if len(rows) != len(flat):
        return (
            f"the supplied suite declares {len(flat)} nodes where the saved run has "
            f"{len(rows)}; reopen with --suite naming the suite that produced this run"
        )
    return None


def _describe(error: BaseException) -> str:
    message = str(error)
    return f"{type(error).__name__}: {message}" if message else type(error).__name__
