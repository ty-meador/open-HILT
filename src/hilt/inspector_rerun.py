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

A change is still shown (Ty, 2026-12-07, bringing the drawing over from !235). The tab
draws its own tree, ``RerunSession.tree``. It is the saved run's until a re-run builds
a suite that declares some branch differently; from then on that branch is drawn as
the suite declares it now, in place of the saved one, and ``RerunSession.changed``
names its rows so the screen can mark each one as differing from the production run.
The saved rows come back when a later re-run declares them again. The Inspect tab is
never redrawn.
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
from hilt.inspector_tree import InspectorTree, TreeRow
from hilt.results import SummaryTreeNode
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
match a re-run's row to whatever the suite now declares in that slot, and a suite that
declared differently in between would lend its verdict to another test.
"""

_ARTIFACT_ROOT_VARIABLE = "HILT_ARTIFACT_ROOT"
_SCRATCH_PREFIX = "hilt-rerun-"


@dataclass(frozen=True, slots=True)
class RerunRecord:
    """One node's state from the latest re-run that executed it.

    ``source`` is the place of the row the technician pressed Enter on; when that
    place is re-run again, every record it produced is dropped together with its
    evidence. ``row`` is the bench tree's row carrying the record the re-run wrote for
    the same node: the same place, name and kind at every level from the root. The
    re-run's own tree may number its rows differently, so its indices are never handed
    to the screen.

    ``partial`` marks a state that does not answer for everything the row now holds.
    Its lifecycle ran, so it has a chronology worth reading, but the state is not a
    verdict on the node and must never be shown as one. There are two ways to it.

    A node above the pressed one rolled its state up over only the one child the bench
    was pointed at; the siblings were left pending and contributed nothing. A group
    whose other child failed in production would otherwise read Pass because the
    branch the technician re-ran came back clean (issue #141).

    A node whose branch has been redrawn since this re-run rolled its state up over
    steps the row no longer holds. The suite declares other steps under it now, and a
    Pass earned by the old ones would be read as a Pass on steps that never ran
    (Ikora's fourth review of !241).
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
    re-run's suite declares a different branch, so hold the session and not the tree.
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
        self._runs: dict[Positions, SavedRun] = {}
        # The re-run that last settled each node, by the node's identity. Only that
        # re-run supplies the node's verdict and log. It is kept as a fact of its own
        # and not worked out from ``_runs``, because pressing a place again discards
        # that place's previous run. Worked out from the runs that are left, "latest"
        # would then name an older one, and a row whose last reading was a Fail would
        # show the Pass before it (Ikora's seventh review of !241). A node whose
        # latest re-run has gone reads not re-run until a re-run reaches it again.
        # Held by identity, so it stands across redraws and for rows not drawn now.
        self._latest_source: dict[RowKey, Positions] = {}
        self._records: dict[int, RerunRecord] = {}
        self._selections: dict[Positions, InspectorSelection] = {}
        # The row whose log the pane last asked for, and the selection it was asked
        # of. ``view`` reads it and checks it against the cursor; see there.
        self._asked: tuple[int, InspectorSelection] | None = None
        # The drawn lines that answer for the last Enter while ``diagnostic`` holds
        # what came of it. See ``select`` and ``_answering_lines``.
        self._answering: frozenset[int] = frozenset()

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
        """The cursor row's re-run chronology, or None when the pane has none to show for it.

        Worked out when it is read, from the cursor and the records as they stand,
        and never kept from an earlier moment. The pane redraws while a re-run is
        live, and a re-run moves the cursor, redraws the tree and replaces records
        after a log was loaded. A view kept from before would be drawn under a row it
        was not loaded for, or would name a row the tree no longer has. So a log is
        shown only while the cursor is on the row it was asked for and that row's
        record still comes from the re-run that wrote it.

        None as well on a line that answers for the last Enter: see ``select``.
        """
        index = self.tree.selected.index
        record = self._records.get(index)
        if record is None or self._asked is None or self._answers(index):
            return None
        row, selection = self._asked
        if row != index or self._selections[record.source] is not selection:
            return None
        return selection.view

    def record(self, index: int) -> RerunRecord | None:
        """The latest re-run state of the bench row at ``index``, or None.

        None when no re-run reached the row, and also when the re-run that last
        settled it has since been replaced: an older reading is never offered.
        """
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

        If the suite built for this re-run no longer has the picked node, nothing is
        run and ``diagnostic`` holds the sentence that says so. Either way the bench
        tree is redrawn to what that suite declares, so a branch that changed is on
        screen and marked, whether or not it was the one picked.

        An Enter that ran nothing leaves the bench as it found it. The node's
        previous re-run is given up only once this one is about to start: a refusal,
        or a suite that will not load, keeps every state and log the tab held.
        """
        if self.running is not None or not self.available or self._factory is None:
            return
        picked = _row_keys(self.tree.rows)[index]
        place = _positions(picked)
        name = "/".join(self.tree.line(index).path)
        self.running = index
        self.diagnostic = None
        self._answering = frozenset()
        self._asked = None
        if on_start is not None:
            on_start()
        try:
            suite = await asyncio.to_thread(self._factory)
            # This instance was built just now, and what its constructor read may have
            # changed since the tab opened. The positions chosen on this screen select
            # whatever stands in those places in the tree it declares, so the picked
            # node is looked for there before the lifecycle starts. Only that node is
            # held to what the tab drew: a different branch beside it is not refused.
            declared = declared_tree(suite)
            gone = picked_node_gone(self.tree.rows, index, declared, name)
            self._redraw(declared)
            if gone is not None:
                self.diagnostic = gone
                return
            # The node is in the new tree under the same key, but a branch drawn above
            # it may have grown or shrunk, so its row is found again, not assumed.
            self.running = _row_keys(self.tree.rows).index(picked)
            # The node will run, so its previous re-run goes now and not before. Had
            # it gone ahead of the check above, a refused Enter would have emptied
            # every row that re-run was the last to settle, under an Enter that ran
            # nothing. The rows are forgotten before the scratch is emptied, so the
            # pane is never asked for a log whose files are being removed.
            self._runs.pop(place, None)
            self._latest_source = {
                key: source for key, source in self._latest_source.items() if source != place
            }
            self._reindex()
            node_root = await asyncio.to_thread(self._reset_scratch, place)
            recorded = cast(dict[str, str], self._saved.tree.result.get("env") or {})
            env = {**recorded, **os.environ, _ARTIFACT_ROOT_VARIABLE: str(node_root)}
            await suite.run(env=env, subtree=place)
            await self._adopt(picked, node_root)
        except Exception as error:
            self.diagnostic = f"re-run of {name} did not settle: {_describe(error)}"
        finally:
            self.running = None
            if self.diagnostic is not None:
                self._answering = self._answering_lines(place)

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
        """Rest the bench cursor on ``index`` and load its re-run chronology, if it has one.

        A line that answers for the last Enter gives no chronology while that Enter's
        ``diagnostic`` stands. An earlier re-run may have left a log on the line, and
        the pane would open that log and say nothing of the re-run that was just
        refused or did not settle. What the technician last asked is answered first;
        the next Enter clears it.

        A load that is overtaken, by a later ``select`` or by a re-run that redraws
        the tree, publishes nothing: ``view`` answers for the cursor as it is then.
        """
        self.tree.select(index)
        self._asked = None
        record = self._records.get(index)
        if record is not None and not self._answers(index):
            selection = self._selections[record.source]
            self._asked = (index, selection)
            await selection.select(index)
        return self.view

    def close(self) -> None:
        """Remove the scratch directory; re-run evidence never outlives the Inspector."""
        if self._root is not None:
            shutil.rmtree(self._root, ignore_errors=True)
        self._root = None
        self._runs.clear()
        self._latest_source.clear()
        self._records.clear()
        self._selections.clear()
        self._asked = None

    def _answers(self, index: int) -> bool:
        """Whether the line that draws ``index`` answers for the last Enter."""
        return self.tree.line(index).index in self._answering

    def _answering_lines(self, pressed: Positions) -> frozenset[int]:
        """The drawn lines that show what came of the Enter pressed at ``pressed``.

        Two lines answer, and they are usually one. The first is the line the cursor
        rests on when the Enter ends, because that is where the technician is
        looking: the redraw may have carried the cursor off a row that went, and a
        hand may have moved it while the suite loaded. The second is the line in the
        pressed place, while the bench draws one, because that is where the question
        was asked.

        Both are lines and not rows. The cursor lives on lines, and a row can be
        drawn inside the line of the component above it. An answer filed under that
        row's own place is one the cursor never reaches, and the log an earlier
        re-run left on the component then opens over an Enter that ran nothing
        (Ikora's fifth and sixth reviews of !241). Taking the cursor's own line, as
        it is, leaves no arrangement of the tree in which the two can part. The
        sentence itself still names the node that was picked.
        """
        rows = [self.tree.selected.index]
        places = row_positions(self.tree.rows)
        if pressed in places:
            rows.append(places.index(pressed))
        return frozenset(self.tree.line(row).index for row in rows)

    def _reset_scratch(self, place: Positions) -> Path:
        if self._root is None:
            self._root = Path(tempfile.mkdtemp(prefix=_SCRATCH_PREFIX, dir=self._scratch_parent))
        # Named by place and not by row index: the index of a row changes when a
        # branch above it is redrawn, and its evidence must still be found and emptied.
        node_root = self._root / ("-".join(map(str, place)) or "root")
        shutil.rmtree(node_root, ignore_errors=True)
        node_root.mkdir()
        return node_root

    def _redraw(self, declared: SummaryTreeNode) -> None:
        """Draw the bench tree as the suite built for this re-run declares it.

        Where the suite declares what the saved run recorded, the saved rows are
        drawn, with their production states. Where it declares a branch differently,
        that branch is drawn as declared, with no states, and marked in ``changed``. A
        suite that is another suite altogether, by its root, redraws nothing: the
        refusal already says so, and a whole tree in the change colour would say less.

        The cursor is carried by place, so it stays on the node it was on, or rests on
        the nearest row where that node went with its branch.
        """
        saved = self._saved.tree.rows[0].record
        now = declared.to_json()
        if (saved["name"], saved["type"]) != (now["name"], now["type"]):
            return
        merged = _merged(saved, now)
        if not _same_shape(merged, self.tree.rows[0].record):
            cursor = _positions(_row_keys(self.tree.rows)[self.tree.selected.index])
            self.tree = InspectorTree({**self._saved.tree.result, "summary_tree": merged})
            self.changed = _changed_rows(merged, saved)
            self.tree.select(nearest_row(self.tree, cursor))
        self._reindex()

    async def _adopt(self, picked: RowKey, node_root: Path) -> None:
        """Read the re-run's result back through the saved-run reader and keep its rows."""
        results = await asyncio.to_thread(lambda: sorted(node_root.rglob("result.json")))
        if len(results) != 1:
            self.diagnostic = f"re-run wrote {len(results)} result.json files under {node_root}"
            return
        rerun = await SavedRunReader().read(results[0])
        if isinstance(rerun, ArtifactDiagnostic):
            self.diagnostic = f"re-run result unreadable: {rerun.message}"
            return
        drawn = _row_keys(self.tree.rows)
        wanted = [key for key in drawn if key[: len(picked)] == picked]
        live_keys = _row_keys(rerun.tree.rows)
        found = [key for key in live_keys if key[: len(picked)] == picked]
        if wanted != found:
            # The picked node was found in this suite before it ran, so the record
            # that came back should hold it. One that does not is not read into the
            # tab at all: a state shown here must belong to the row it is shown on.
            name = "/".join(self.tree.line(drawn.index(picked)).path)
            self.diagnostic = (
                f"re-run of {name} recorded a different tree under it than the suite "
                "declared before it ran; nothing from this re-run is shown"
            )
            return
        source = _positions(picked)
        self._runs[source] = rerun
        for key, row in zip(live_keys, rerun.tree.rows, strict=True):
            if row.state is not None:
                self._latest_source[key] = source
        self._reindex()

    def _reindex(self) -> None:
        """Hang every kept re-run's records on the rows the bench draws now.

        Run after any change to the kept re-runs or to the tree. Records are held by
        row index because that is what the screen asks with, and an index means
        nothing once a branch above it is redrawn, so they are worked out again from
        the re-runs themselves and never carried over.

        A record is hung on a drawn row only where the re-run holds the same node:
        place, name and kind at every level. The two trees can differ in length and in
        what any index means, and neither is compared.

        Of the re-runs that hold a node, only the one that last settled it gives the
        row its record (``_latest_source``). An older one gives nothing, and still
        gives nothing after the later one is replaced.

        The same node may hold other steps now than it did when the re-run settled
        it. Its record is still hung, for the chronology, and marked partial: the
        state was rolled up over steps this row no longer shows.
        """
        rows = self.tree.rows
        keys = _row_keys(rows)
        drawn = {key: index for index, key in enumerate(keys)}
        self._records = {}
        self._selections = {}
        for source, rerun in self._runs.items():
            live_keys = _row_keys(rerun.tree.rows)
            matches = {drawn[key]: live for live, key in enumerate(live_keys) if key in drawn}
            # The tab draws the bench tree's lines, so the bench folds what that tree
            # folds even when this re-run's own states would have drawn the pair apart.
            self._selections[source] = InspectorSelection(
                rerun.tree, rerun.run_root, layout=self.tree, layout_indices=matches
            )
            drawn_of = {live: index for index, live in matches.items()}
            for index, live in matches.items():
                row = rerun.tree.rows[live]
                if self._latest_source.get(live_keys[live]) != source:
                    continue
                owner = row.log_owner_index
                shown = replace(
                    rows[index],
                    record=row.record,
                    # An owner is the row itself or one above it, and a matched row's
                    # ancestors are matched too, so the owner has a drawn index.
                    log_owner_index=None if owner is None else drawn_of[owner],
                )
                below = _positions(keys[index])[: len(source)] == source
                held = [live_keys[at] for at in subtree_indices(rerun.tree.rows, live)]
                holds = [keys[at] for at in subtree_indices(rows, index)]
                self._records[index] = RerunRecord(
                    source, shown, partial=not below or held != holds
                )


def row_positions(rows: Sequence[TreeRow]) -> list[Positions]:
    """The place of every row, in row order: what ``run(subtree=)`` takes to select it."""
    return [_positions(key) for key in _row_keys(rows)]


def _positions(key: RowKey) -> Positions:
    return tuple(position for position, _, _ in key[1:])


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


def subtree_of(rows: Sequence[TreeRow], index: int) -> Positions:
    """The child positions from the root that select ``rows[index]`` for ``run(subtree=)``."""
    return row_positions(rows)[index]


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


def _same_children(one: JsonObject, other: JsonObject) -> bool:
    """Whether two recorded nodes list the same children, by name and kind, in order."""

    def listed(node: JsonObject) -> list[tuple[object, object]]:
        children = cast(list[JsonObject], node["children"])
        return [(child["name"], child["type"]) for child in children]

    return listed(one) == listed(other)


def _same_shape(one: JsonObject, other: JsonObject) -> bool:
    """Whether two recorded trees hold the same nodes in the same places, all the way down."""
    return _same_children(one, other) and all(
        _same_shape(left, right)
        for left, right in zip(
            cast(list[JsonObject], one["children"]),
            cast(list[JsonObject], other["children"]),
            strict=True,
        )
    )


def _merged(saved: JsonObject, declared: JsonObject) -> JsonObject:
    """The bench node for a saved node the suite now declares as ``declared``.

    Where the suite lists the children the saved run recorded, the saved node is
    kept and the question passes to each child. Where it lists others, its list
    replaces the saved one: that is the branch the suite declares now, and it carries
    no states, because nothing in it ran in production. The node above the change
    keeps its own saved record; it is the same node with different contents.

    The same object comes back when nothing under it changed. Nothing is edited in
    place: the saved record is shared with the Inspect tab.
    """
    kids = cast(list[JsonObject], declared["children"])
    if not _same_children(saved, declared):
        return {**saved, "children": [*kids]}
    current = cast(list[JsonObject], saved["children"])
    children = [_merged(node, kid) for node, kid in zip(current, kids, strict=True)]
    if all(new is old for new, old in zip(children, current, strict=True)):
        return saved
    return {**saved, "children": [*children]}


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
