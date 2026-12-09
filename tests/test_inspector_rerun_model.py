"""The Re-Run session held to a model of what the technician is owed, over generated suites.

``test_inspector_rerun.py`` pins named arrangements, and each was found one at a time:
a claim swapped for another, a group that shrank, a row that went from under the
cursor, a group that folded back into its component. Each is the same question asked
of a different tree. This module asks it of every tree a small vocabulary can spell,
in any order: a suite that declares one shape per station file (issue #185), a
technician who presses Enter on any drawn line and may move the cursor while the suite
loads, and a model of what must then be true.

The model is written from the rulings and never from the session's code. It works on
the declared shapes alone, so it knows nothing of row indices, drawn lines or folds,
which is where the session has gone wrong before. What it holds the session to:

- Enter runs the picked node or nothing. The node is there when the suite still
  declares it in the same place with the same steps beneath it (Ty, 2026-12-07).
- An Enter that ran nothing changed nothing but the drawing: no step was called and
  every state on the tab is the one it showed before.
- What an Enter came to is on the line the cursor rests on when it ends, and on the
  pressed line while that is drawn, however often the cursor leaves and returns.
- A log shown under a row was written by the re-run that row's state came from, and
  is never shown under another row.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from hypothesis import example, given, settings
from hypothesis import strategies as st
from tests.inspector_rack import saved_bytes

from hilt import PASS, TestComponent, TestFailure, TestUtils, Verdict
from hilt.inspector_rerun import RerunSession, nearest_row
from hilt.inspector_run import SavedRun, SavedRunReader
from hilt.inspector_timeline import TimelineRecord
from hilt.inspector_tree import InspectorTree, TreeRow

type _Key = tuple[tuple[int, str, str], ...]
"""A node as the rulings name it: its position, name and kind at every level."""

_PROPERTY = settings(max_examples=200, database=None, deadline=None)
_LOAD_SECONDS = 30
"""Long enough for a loaded gate machine; a session that never loads fails the test."""


@dataclass(frozen=True)
class _Node:
    """One node as an author writes it; ``root`` names a component's root sequence."""

    kind: Literal["test", "sequence", "suite"]
    name: str
    children: tuple[_Node, ...] = ()
    root: str = ""


@dataclass(frozen=True)
class _Declared:
    """One node as a result records it: a component and its root are two of these."""

    key: _Key
    children: tuple[_Declared, ...]


def _declare(node: _Node, parent: _Key = (), position: int = 0) -> _Declared:
    key = (*parent, (position, node.name, node.kind))
    inside = key if node.kind != "suite" else (*key, (0, node.root, "sequence"))
    children = tuple(_declare(child, inside, at) for at, child in enumerate(node.children))
    return (
        _Declared(key, children)
        if inside == key
        else _Declared(key, (_Declared(inside, children),))
    )


def _place(key: _Key) -> tuple[int, ...]:
    """Where a node sits: the child position taken at every level below the root."""
    return tuple(position for position, _, _ in key[1:])


def _flat(node: _Declared) -> list[_Key]:
    """The node and everything beneath it, in the order a result lists them."""
    return [node.key, *(key for child in node.children for key in _flat(child))]


def _index(node: _Declared) -> dict[_Key, _Declared]:
    found = {node.key: node}
    for child in node.children:
        found.update(_index(child))
    return found


def _listed(node: _Declared) -> list[tuple[str, str]]:
    return [child.key[-1][1:] for child in node.children]


@dataclass(frozen=True)
class _Run:
    """One Enter that reached the bench: what it pressed, declared, settled and logged."""

    pressed: _Key
    declared: dict[_Key, _Declared]
    states: dict[_Key, str]
    readings: frozenset[int]


class _Model:
    """What the tab owes the technician, worked out from the declared shapes alone."""

    def __init__(self, saved: _Declared) -> None:
        self.saved = saved
        self.drawn = saved
        # Keep the full history so that discarding evidence cannot erase the fact
        # that a more recent run measured a node.
        self.runs: list[_Run] = []

    def enter(self, picked: _Key, now: _Declared, failing: frozenset[str]) -> list[_Key] | None:
        """The claims Enter on ``picked`` must call, in order; None when it must run nothing."""
        before = _index(self.drawn)
        declared = _index(now)
        there = picked in declared and _flat(declared[picked]) == _flat(before[picked])
        # The tab draws what the suite declares now, whether or not anything ran.
        self.drawn = now
        if not there:
            return None
        states: dict[_Key, str] = {}
        called: list[_Key] = []
        state = _settle(declared[picked], failing, states, called)
        # The nodes above ran their lifecycle around the one branch and took its state.
        states.update({picked[:depth]: state for depth in range(1, len(picked))})
        self.runs.append(_Run(picked, declared, states, frozenset()))
        return called

    def logged(self, readings: frozenset[int]) -> None:
        run = self.runs[-1]
        self.runs[-1] = _Run(run.pressed, run.declared, run.states, readings)

    def record(self, key: _Key) -> tuple[str, bool, _Run] | None:
        """The state a drawn node shows, whether it is a part-answer, and the run it is from."""
        latest = next((run for run in reversed(self.runs) if key in run.states), None)
        if latest is None:
            return None
        place = _place(latest.pressed)
        evidence = next(run for run in reversed(self.runs) if _place(run.pressed) == place)
        if evidence is not latest:
            return None
        beneath = key[: len(latest.pressed)] == latest.pressed
        same_steps = _flat(latest.declared[key]) == _flat(_index(self.drawn)[key])
        return latest.states[key], not (beneath and same_steps), latest

    def differs(self) -> set[_Key]:
        """The drawn nodes that sit under a node the production run listed otherwise."""
        saved = _index(self.saved)
        drawn = _index(self.drawn)
        return {
            key
            for key in drawn
            if any(
                key[:depth] not in saved
                or _listed(saved[key[:depth]]) != _listed(drawn[key[:depth]])
                for depth in range(1, len(key))
            )
        }


def _settle(
    node: _Declared, failing: frozenset[str], states: dict[_Key, str], called: list[_Key]
) -> str:
    """Run ``node`` as the engine does: a sequence stops at its first step that fails."""
    _, name, kind = node.key[-1]
    state = "Pass"
    if kind == "test":
        called.append(node.key)
        state = "Fail" if name in failing else "Pass"
    for child in node.children:
        if _settle(child, failing, states, called) == "Fail":
            state = "Fail"
            break
    states[node.key] = state
    return state


class _Rig:
    """The station file a suite reads when it is constructed, and what the bench saw."""

    def __init__(self, shape: _Node, failing: frozenset[str]) -> None:
        self.shape = shape
        self.failing = failing
        self.calls: list[_Key] = []
        # A station file that cannot be read: the suite does not load at all.
        self.unreadable = False
        # Set while a test wants to act between Enter and the suite's arrival.
        self.gate: threading.Event | None = None
        self.loading: asyncio.Event | None = None
        self._loop = asyncio.get_running_loop()

    def suite(self) -> TestComponent:
        if self.gate is not None and self.loading is not None:
            self._loop.call_soon_threadsafe(self.loading.set)
            self.gate.wait(_LOAD_SECONDS)
        if self.unreadable:
            raise RuntimeError("station file unreadable")
        return _Part(self, self.shape, ())


class _Part(TestComponent):
    """A component that declares the shape its constructor was handed, and no other."""

    def __init__(self, rig: _Rig, node: _Node, parent: _Key, position: int = 0) -> None:
        super().__init__(name=node.name)
        self._rig = rig
        self._node = node
        self._key: _Key = (*parent, (position, node.name, "suite"))

    def build_suite(self) -> TestComponent:
        inside = (*self._key, (0, self._node.root, "sequence"))
        return self.sequence(self._node.root, self._steps(self._node, inside))

    def _steps(self, node: _Node, parent: _Key) -> list[TestComponent]:
        return [self._step(child, parent, at) for at, child in enumerate(node.children)]

    def _step(self, node: _Node, parent: _Key, position: int) -> TestComponent:
        key = (*parent, (position, node.name, node.kind))
        if node.kind == "test":
            return self.test(node.name, self._claim, key)
        if node.kind == "sequence":
            return self.sequence(node.name, self._steps(node, key))
        return _Part(self._rig, node, parent, position)

    async def _claim(self, utils: TestUtils, key: _Key) -> Verdict:
        # Every call logs its own number, so a log can be traced to the Enter that wrote it.
        utils.logger.info("reading %d", len(self._rig.calls))
        self._rig.calls.append(key)
        if key[-1][1] in self._rig.failing:
            raise TestFailure("no signal", "present", "absent")
        return PASS


@dataclass(frozen=True)
class _Step:
    """One Enter: the station file then in force, the line pressed, and a cursor move.

    ``press`` and ``wander`` count drawn lines and wrap, so any number names a line of
    whatever tree is on screen. ``wander`` moves the cursor after Enter, while the
    suite is still loading, the way a technician's hand does. ``loads`` is False for
    an Enter that finds the station file unreadable, so that no suite is built.

    ``shape`` is None for an Enter that finds the station file as the last Enter
    left it. Half the generated Enters are like that, so that a scenario often
    presses one tree several times over. Drawn afresh at every Enter, the shape
    almost never stayed long enough for a history of re-runs to build up on it,
    and a reading that returns after a later one was replaced needs three Enters
    on one tree. This test missed that fault for that reason (Ikora's seventh
    review of !241): eight thousand scenarios drawn the old way passed on the
    source that had it.
    """

    shape: _Node | None
    press: int
    wander: int | None = None
    failing: frozenset[str] = frozenset()
    loads: bool = True


def _unit(root: str, *children: _Node) -> _Node:
    return _Node("suite", "unit", children, root=root)


def _unit_of(root: str, body: tuple[_Node, ...]) -> _Node:
    return _unit(root, *body)


_LEFT, _RIGHT, _PROBE = (_Node("test", name) for name in ("left", "right", "probe"))
_BODIES: tuple[tuple[_Node, ...], ...] = (
    (_LEFT, _RIGHT),
    (_LEFT,),
    (_RIGHT, _LEFT),
    (_LEFT, _RIGHT, _PROBE),
    (_LEFT, _LEFT),
    (_Node("sequence", "sides", (_LEFT, _RIGHT)), _PROBE),
    (_Node("sequence", "sides", (_LEFT,)), _PROBE),
    (_Node("suite", "dev", (_LEFT, _RIGHT), root="dev"), _PROBE),
    (_Node("suite", "dev", (_LEFT, _RIGHT), root="checks"), _PROBE),
    (_Node("suite", "dev", (_RIGHT,), root="dev"), _PROBE),
    (_Node("suite", "dev", (_LEFT, _RIGHT), root="dev"),),
    (_Node("sequence", "sides", (_Node("suite", "dev", (_LEFT,), root="dev"),)), _PROBE),
    (_Node("test", "sides"), _PROBE),
    (_PROBE, _LEFT, _RIGHT),
    (_Node("suite", "unit", (_LEFT,), root="unit"), _PROBE),
)
"""Few enough names that two shapes usually share nodes, which is where the tab errs.

The root named ``unit`` folds into its component and the one named ``ports`` is a
level of its own; ``dev`` does the same one level down.
"""

_SHAPES = st.builds(_unit_of, st.sampled_from(("unit", "ports")), st.sampled_from(_BODIES))
_FAILING = st.sampled_from(
    (
        frozenset[str](),
        frozenset[str](),
        frozenset({"left"}),
        frozenset({"right"}),
        frozenset({"probe"}),
    )
)
_STEPS = st.lists(
    st.builds(
        _Step,
        shape=st.none() | _SHAPES,
        press=st.integers(0, 7),
        wander=st.none() | st.integers(0, 7),
        failing=_FAILING,
        loads=st.sampled_from((True, True, True, False)),
    ),
    min_size=1,
    max_size=8,
)


def _keys(rows: tuple[TreeRow, ...]) -> list[_Key]:
    """Each drawn row as the model names it, read off the rows without the session's help."""
    keys: list[_Key] = []
    seen: dict[int, int] = {}
    for row in rows:
        identity = (cast(str, row.record["name"]), cast(str, row.record["type"]))
        if row.parent_index is None:
            keys.append(((0, *identity),))
            continue
        position = seen.get(row.parent_index, 0)
        seen[row.parent_index] = position + 1
        keys.append((*keys[row.parent_index], (position, *identity)))
    return keys


def _readings(session: RerunSession) -> frozenset[int]:
    """The call numbers in the log the pane shows now; empty when it shows none."""
    view = session.view
    if view is None or view.timeline is None:
        return frozenset()
    messages = [
        str(row.data.get("message", ""))
        for row in view.timeline.rows
        if isinstance(row, TimelineRecord)
    ]
    return frozenset(int(text.split()[1]) for text in messages if text.startswith("reading "))


async def _enter(session: RerunSession, rig: _Rig, step: _Step) -> tuple[_Key, str, set[int]]:
    """Press Enter as the screen does; return the pressed node, its path, and where it answers."""
    lines = session.tree.lines
    pressed = lines[step.press % len(lines)]
    await session.select(pressed.index)
    picked = _keys(session.tree.rows)[pressed.index]
    path = "/".join(pressed.path)
    rig.gate, rig.loading = threading.Event(), asyncio.Event()
    running = asyncio.create_task(session.run(pressed.index))
    try:
        await asyncio.wait_for(rig.loading.wait(), _LOAD_SECONDS)
        if step.wander is not None:
            await session.select(lines[step.wander % len(lines)].index)
    finally:
        rig.gate.set()
    await running
    rig.gate = rig.loading = None
    # Before the screen asks again, the pane already reads the session. Whatever it
    # would draw at this moment has to belong to the row the cursor is on.
    view = session.view
    assert view is None or view.selected.index == session.tree.selected.index
    # Two lines answer for an Enter that ran nothing: the one under the cursor now,
    # and the one in the place that was pressed, if the tab still draws a row there.
    answering = {session.tree.line(session.tree.selected.index).index}
    places = [_place(key) for key in _keys(session.tree.rows)]
    if _place(picked) in places:
        answering.add(session.tree.line(places.index(_place(picked))).index)
    await session.select(session.tree.selected.index)
    return picked, path, answering


def _agreed(one: tuple[int, ...], other: tuple[int, ...]) -> int:
    """How many levels two places share, counted down from the root."""
    differ = (at for at, (left, right) in enumerate(zip(one, other, strict=False)) if left != right)
    return next(differ, min(len(one), len(other)))


def _carried(source: InspectorTree, target: InspectorTree) -> None:
    """Tab carries the cursor by place: to the line drawing that place, or the nearest one."""
    places = [_place(key) for key in _keys(target.rows)]
    for place in (_place(key) for key in _keys(source.rows)):
        landed = nearest_row(target, place)
        assert target.line(landed).index == landed, place
        if place in places:
            assert landed == target.line(places.index(place)).index, place
            continue
        # No such row: the cursor may rest only where the two places agree longest.
        shared = [_agreed(place, other) for other in places]
        nearest = {
            target.line(row).index for row, depth in enumerate(shared) if depth == max(shared)
        }
        assert landed in nearest, place


async def _hold(
    session: RerunSession, model: _Model, answering: set[int], archive: InspectorTree
) -> None:
    """Every line of the tab against the model, then the cursor back where it rested."""
    tree = session.tree
    keys = _keys(tree.rows)
    assert keys == _flat(model.drawn)
    _carried(tree, archive)
    _carried(archive, tree)
    assert {keys[index] for index in session.changed} == model.differs()
    for index, key in enumerate(keys):
        record, owed = session.record(index), model.record(key)
        if owed is None:
            assert record is None, key
        else:
            assert record is not None, key
            assert (record.row.state, record.partial) == owed[:2], key
    rested = tree.selected.index
    assert tree.line(rested).index == rested
    for line in (*tree.lines, tree.line(rested)):
        view = await session.select(line.index)
        owed = model.record(keys[line.index])
        if owed is None or line.index in answering:
            # Nothing to read here, or the last Enter is answered first: the pane
            # then shows the session's sentence, and never an older log in its place.
            assert view is None, line.path
            continue
        assert view is not None, line.path
        assert view.status == "ready", line.path
        assert view.selected.index == line.index
        assert _readings(session) <= owed[2].readings, line.path


async def _play(saved_shape: _Node, saved_failing: frozenset[str], steps: list[_Step]) -> None:
    with tempfile.TemporaryDirectory() as scratch:
        rig = _Rig(saved_shape, saved_failing)
        production = rig.suite()
        await production.run(env={**os.environ, "HILT_ARTIFACT_ROOT": f"{scratch}/production"})
        assert production.log_path is not None
        saved = await SavedRunReader().read(production.log_path.parent.parent / "result.json")
        assert isinstance(saved, SavedRun), saved
        archive = saved_bytes(saved.run_root)
        session = RerunSession(saved, rig.suite, scratch_parent=Path(scratch))
        await session.prepare()
        assert session.available, session.unavailable
        model = _Model(_declare(saved_shape))
        await _hold(session, model, set(), saved.tree)

        shape = saved_shape
        for step in steps:
            shape = step.shape or shape
            rig.shape, rig.failing, rig.unreadable = shape, step.failing, not step.loads
            before = len(rig.calls)
            picked, path, answering = await _enter(session, rig, step)
            # A suite that never loaded declared nothing, so the tab draws what it drew.
            called = model.enter(picked, _declare(shape), step.failing) if step.loads else None
            if called is None:
                assert rig.calls[before:] == [], path
                assert session.diagnostic is not None, path
                if step.loads:
                    assert session.diagnostic.startswith(f"You selected {path}. ")
                    assert "so nothing was run" in session.diagnostic
                else:
                    assert session.diagnostic == (
                        f"re-run of {path} did not settle: RuntimeError: station file unreadable"
                    )
                assert session.view is None, path
            else:
                assert session.diagnostic is None, session.diagnostic
                assert rig.calls[before:] == called, path
                model.logged(frozenset(range(before, len(rig.calls))))
                answering = set[int]()
            await _hold(session, model, answering, saved.tree)

        assert saved_bytes(saved.run_root) == archive
        session.close()
        assert session.scratch_root is None


class TestTheReRunTabAgainstItsModel:
    @_PROPERTY
    @given(saved=_SHAPES, failing=_FAILING, steps=_STEPS)
    # Ikora's sixth review of !241: a refused group that folds back into its component.
    @example(
        saved=_unit("unit", _LEFT, _RIGHT),
        failing=frozenset[str](),
        steps=[
            _Step(_unit("unit", _LEFT, _RIGHT), press=0),
            _Step(_unit("ports", _LEFT, _RIGHT), press=1),
            _Step(_unit("unit", _LEFT, _RIGHT), press=1),
        ],
    )
    @example(
        saved=_unit("ports", _LEFT, _PROBE),
        failing=frozenset[str](),
        steps=[
            _Step(_unit("ports", _LEFT, _PROBE), press=0),
            _Step(_unit("ports", _LEFT, _PROBE), press=1, failing=frozenset({"probe"})),
            _Step(_unit("ports", _LEFT, _PROBE), press=1, failing=frozenset({"left"})),
        ],
    )
    async def test_any_enter_on_any_shape_is_answered_truthfully(
        self, saved: _Node, failing: frozenset[str], steps: list[_Step]
    ) -> None:
        await _play(saved, failing, steps)
