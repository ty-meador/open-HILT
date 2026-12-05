"""Re-run one node of a saved run from the Inspector, through the sealed lifecycle.

Ty's ruling of 2026-09-10 (issue #89) gave the Inspector two tabs with one cut between
them. Inspect is the archive of the production run and executes nothing. Re-Run is the
technician's bench: any node of the same tree can be executed again with the code that
ran in production, so a reseated cable or a replaced part is checked in seconds before
the whole suite is restarted, and nothing the bench produces persists. This module is
the bench.

Three rules keep it honest. The suite is supplied by the operator through ``hilt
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
"""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from hilt.base import SubtreePath, TestComponent, declared_tree
from hilt.errors import SelectionRefused
from hilt.inspector_artifacts import ArtifactDiagnostic
from hilt.inspector_run import SavedRun, SavedRunReader
from hilt.inspector_selection import InspectorSelection, SelectionView
from hilt.inspector_tree import TreeRow
from hilt.results import NodeType, SummaryTreeNode

type SuiteFactory = Callable[[], TestComponent[Any]]
"""Construct a fresh suite instance; a ``TestComponent`` runs once, so every re-run needs one.

The command line supplies it. Loading may fail for the same reasons ``hilt run``
refuses a target, and the message of that failure is what the tab shows.
"""

_ARTIFACT_ROOT_VARIABLE = "HILT_ARTIFACT_ROOT"
_SCRATCH_PREFIX = "hilt-rerun-"


@dataclass(frozen=True, slots=True)
class RerunRecord:
    """One node's state from the latest re-run that executed it.

    ``source`` is the row the technician pressed Enter on; when that row is re-run
    again, every record it produced is dropped together with its evidence. ``row`` is
    the node's row in the scratch tree. Its index can differ from the archive's
    when runtime composition changes another branch.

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
        self._paths = _row_paths(saved.tree.rows)
        self._declared: SummaryTreeNode | None = None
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
        self._declared = declared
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
        """
        if self.running is not None or not self.available or self._factory is None:
            return
        row = self._saved.tree.rows[index]
        self.running = index
        self.diagnostic = None
        self._view = None
        if on_start is not None:
            on_start()
        try:
            node_root = await asyncio.to_thread(self._reset_scratch, index)
            self._forget(index)
            suite = await asyncio.to_thread(self._factory)
            recorded = cast(dict[str, str], self._saved.tree.result.get("env") or {})
            env = {**recorded, **os.environ, _ARTIFACT_ROOT_VARIABLE: str(node_root)}
            result = await suite.run(env=env, subtree=self._paths[index])
            if isinstance(result.failure, SelectionRefused):
                self._records.pop(index, None)
                self.diagnostic = f"Aborted: {result.failure}"
            await self._adopt(index, node_root)
        except Exception as error:
            name = "/".join(self._saved.tree.line(row.index).path)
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
        live_paths = {path: index for index, path in enumerate(_row_paths(rerun.tree.rows))}
        matches = {
            saved: live_paths[path] for saved, path in enumerate(self._paths) if path in live_paths
        }
        if len(matches) != len(saved_rows) or len(matches) != len(live_paths):
            # Only a runtime frontier can account for a different scratch tree.
            # A changed declared branch still invalidates the comparison at prepare.
            assert self._declared is not None
            mismatch = first_mismatch(rerun.tree.rows, self._declared)
            if mismatch is not None:
                self.diagnostic = (
                    f"the suite changed shape while the Inspector was open: {mismatch}"
                )
                return
        executed = subtree_indices(saved_rows, source)
        self._selections[source] = InspectorSelection(
            rerun.tree, rerun.run_root, layout=self._saved.tree, layout_indices=matches
        )
        for saved, live in matches.items():
            row = rerun.tree.rows[live]
            if row.state is not None:
                self._records[saved] = RerunRecord(source, row, partial=saved not in executed)


def _row_paths(rows: Sequence[TreeRow]) -> list[SubtreePath]:
    """Identify a row by every child position, name and kind from the root."""
    paths: list[SubtreePath] = []
    counts: dict[int, int] = {}
    for row in rows:
        identity = (row.ancestor_names[-1], NodeType(row.record["type"]))
        parent = row.parent_index
        if parent is None:
            paths.append(SubtreePath((), (identity,)))
        else:
            position = counts.get(parent, 0)
            counts[parent] = position + 1
            path = paths[parent]
            paths.append(SubtreePath((*path.positions, position), (*path.identities, identity)))
    return paths


def subtree_of(rows: Sequence[TreeRow], index: int) -> tuple[int, ...]:
    """The child positions from the root to the saved row."""
    return _row_paths(rows)[index].positions


def subtree_indices(rows: Sequence[TreeRow], index: int) -> range:
    """The preorder range of ``rows[index]`` and its descendants."""
    depth = len(rows[index].ancestor_names)
    end = index + 1
    while end < len(rows) and len(rows[end].ancestor_names) > depth:
        end += 1
    return range(index, end)


def first_mismatch(rows: Sequence[TreeRow], declared: SummaryTreeNode) -> str | None:
    """Why the declared tree is not the saved one, or None when every node lines up.

    Name and type are compared in preorder, the same identity the saved rows carry.
    The first difference is reported by saved path so the technician can see which
    node the supplied suite would have run instead.
    """
    paths = _row_paths(rows)
    saved = {path.positions: row for path, row in zip(paths, rows, strict=True)}
    frontier: list[tuple[tuple[int, ...], SummaryTreeNode]] = [((), declared)]
    declared_count = 0
    extra_position: tuple[int, ...] | None = None
    while frontier:
        positions, node = frontier.pop()
        declared_count += 1
        row = saved.get(positions)
        if row is None:
            extra_position = positions
        elif (row.record["name"], row.record["type"]) != (node.name, node.type):
            path = "/".join(row.ancestor_names)
            return (
                f"the supplied suite differs from the saved run at {path}: saved "
                f"{row.record['name']!r} ({row.record['type']}), suite {node.name!r} "
                f"({node.type}); reopen with --suite naming the suite that produced this run"
            )
        if node.composition == "runtime" and row is not None:
            declared_count += len(subtree_indices(rows, row.index)) - 1
        else:
            frontier.extend(
                ((*positions, i), node.children[i]) for i in reversed(range(len(node.children)))
            )
    if len(rows) != declared_count:
        return (
            f"the supplied suite declares {declared_count} nodes where the saved run has "
            f"{len(rows)}; reopen with --suite naming the suite that produced this run"
        )
    if extra_position is not None:
        return (
            f"the supplied suite differs from the saved run at child positions {extra_position}; "
            "reopen with --suite naming the suite that produced this run"
        )
    return None


def _describe(error: BaseException) -> str:
    message = str(error)
    return f"{type(error).__name__}: {message}" if message else type(error).__name__
