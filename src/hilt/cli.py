"""The ``hilt`` command line.

``hilt run <path-or-module>[::SuiteClass]`` loads one suite module, selects one
``TestComponent`` subclass defined in it, runs it through the sealed lifecycle, and maps
the terminal state onto the exit status. One command the developer documents and the
Floor Technician types; an exit code the station script branches on without parsing
output.

``hilt new SuiteName`` writes a gated-PASS suite and a matching self-test stub so
the author starts from a shape that already clears ``hilt-check`` and pyright
strict. The files are the single source for that shape (``docs/hilt-new.md``).

``hilt inspect [PATH]`` opens a saved run in the Inspector, the Floor Technician's
surface (``docs/inspector.md``). ``PATH`` is a run directory or its ``result.json``;
without it the most recently modified ``result.json`` under the artifact root opens,
the legacy discovery rule carried over by Ty's ruling of 2026-09-09 (issue #89). No
saved inspection runs suite code: what is not a saved version-2 run is refused with
the reader's diagnostic. The Re-Run tab is the deliberate exception: it executes the
suite ``hilt run`` recorded as ``suite_target``, or the one ``--suite`` names, and
only when the technician presses Enter on a node (Ty's ruling of 2026-09-10).

Exit status is the station contract (``docs/hilt-run.md``):

- ``0`` — the root settled ``Pass``, ``hilt new`` wrote the files, or the Inspector
  was closed.
- ``1`` — the root settled ``Fail``.
- ``2`` — the root settled ``Aborted``.
- ``3`` — usage error: the invocation was wrong, the suite could not be loaded,
  selected, or constructed, its declared composition was refused, ``hilt new``
  could not write, or ``hilt inspect`` found nothing to open. No run took place.
  When ``hilt run`` was given a suite it could not bring to a run, the fault is
  also written as one JSON log under the evidence root, and the last line on
  ``stderr`` is the summary (Ty's ruling of 2026-12-12 on !246).
- ``4`` — the root settled ``Skipped``: the suite said this unit does not need it.
  Nothing passed and nothing failed, so the status is neither 0 nor 1 and a station
  script cannot take a run that claimed nothing for a good unit.

The exit contract and the ``--json`` record are public; this module's path and its
classes are not (``docs/api-stability.md``).
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import importlib.util
import inspect
import logging
import os
import sys
import traceback
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType, TracebackType
from typing import Any, Literal, NoReturn, TextIO, cast, final

from hilt.artifacts import record_json
from hilt.base import TestComponent, declared_tree
from hilt.errors import FrameworkContractViolation, HiltError
from hilt.inspector_app import InspectorApp
from hilt.inspector_artifacts import ArtifactDiagnostic
from hilt.inspector_rerun import RerunSession, SuiteFactory
from hilt.inspector_run import SavedRun, SavedRunReader
from hilt.lifecycle import State
from hilt.results import RunResult
from hilt.scaffold import ScaffoldError, SuiteScaffolder

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_ABORTED = 2
EXIT_USAGE = 3
EXIT_SKIPPED = 4

_EXIT_BY_STATE: Mapping[State, int] = {
    State.PASS: EXIT_PASS,
    State.FAIL: EXIT_FAIL,
    State.ABORTED: EXIT_ABORTED,
    State.SKIPPED: EXIT_SKIPPED,
}
_SELECTOR = "::"
_MODULE_SUITE = "__suite__"
_ARTIFACT_ROOT_VARIABLE = "HILT_ARTIFACT_ROOT"
_DEFAULT_ARTIFACT_ROOT = "artifacts"
_RESULT_FILE = "result.json"
_FAULT_RECORD_TYPE = "usage-error"
# The stamp a run directory is named with, so a fault log sorts beside the runs.
_FAULT_STAMP = "%Y%m%dT%H%M%S.%fZ"
# Bright white on red, and back to the terminal's own colours.
_ALARM, _ALARM_END = "\x1b[97;41m", "\x1b[0m"

type _Stage = Literal["load", "construct", "compose"]


class UsageError(Exception):
    """The invocation cannot reach a run. The message names what to change.

    ``location`` is the ``file:line`` of the author's code to open, when the command
    could tell. It is already in the message for the person; the fault log carries it
    as a field of its own so a reader does not have to pick it out of a sentence.
    """

    def __init__(self, message: str, *, location: str | None = None) -> None:
        super().__init__(message)
        self.location = location


def _one_line(text: str) -> str:
    """Fold ``text`` onto one line, so what the station reads last is one line.

    Much of a usage error is text the command did not write: an exception an author
    raised, a constructor's complaint, the saved-run reader's words. A line break
    inside any of them would split the one line the technician is meant to read, and
    hand a station script half a diagnostic and then a line it cannot place.

    The fold is made where the line is written and not where a message is composed,
    so no message has to be kept to one line by whoever raises it. The fault log
    keeps the text as it was raised.
    """
    lines = (line.strip() for line in text.splitlines())
    return " ".join(line for line in lines if line)


@final
@dataclass(frozen=True, slots=True)
class SuiteFault:
    """One suite ``hilt run`` could not bring to a run, as the station and the log tell it.

    ``stage`` is the step that refused: ``load`` (the import, and the choice of one
    class in the module), ``construct``, or ``compose``. ``suite`` is the class that
    was selected, and is absent when the fault came before one was.
    """

    target: str
    stage: _Stage
    suite: str | None
    error: UsageError
    at: datetime

    @property
    def summary(self) -> str:
        """The one line for the person at the station.

        It leads with the consequence, because that is what the technician acts on: no
        step touched the unit, so this run says nothing about it. What to fix follows
        and is for the developer the line is handed to.
        """
        return (
            f"The suite failed to {self.stage}, so the unit was not tested: "
            f"{_one_line(str(self.error))}"
        )

    def record(self) -> dict[str, object]:
        """The fault log: this failure and nothing else (Ty's ruling of 2026-12-12).

        No environment, no argument vector, no version table: a reader opening the
        file wants the fault, and anything beside it is something to read past. No
        value is masked, because no ``configure`` has run and so no secret has been
        registered with a run yet.
        """
        cause = self.error.__cause__
        raised: dict[str, object] | None = None
        if cause is not None:
            raised = {
                "type": type(cause).__name__,
                "message": str(cause),
                # One string per line. Held as a single string, a traceback is one
                # unbroken row of ``\n`` escapes once the record is pretty-printed.
                "traceback": "".join(traceback.format_exception(cause)).splitlines(),
            }
        return {
            "type": _FAULT_RECORD_TYPE,
            "timestamp": self.at.isoformat().replace("+00:00", "Z"),
            "target": self.target,
            "stage": self.stage,
            "suite": self.suite,
            "summary": self.summary,
            # As raised, line breaks kept; only the summary is folded.
            "message": str(self.error),
            "location": self.error.location,
            "exception": raised,
        }


_COMPOSER = "_compose"
"""The one function in ``hilt.base`` that calls ``build_suite``."""

_COMPOSER_SOURCE = Path(inspect.getfile(TestComponent)).resolve()


def _authored_line(caught: TracebackType | None) -> str | None:
    """Name the line of ``build_suite`` a refusal came through, as ``file:line``, or ``None``.

    The innermost frame is rarely the author's: it is the framework's factory, or a
    library their helper called, and neither says which declaration to open. Nor is
    the first frame outside this package: a callback refused by ``self.test`` is
    refused inside ``inspect.signature``, which the framework called from below the
    declaration, and that line is the standard library's (Ikora's review of !246).

    Every ``build_suite`` is called by ``_compose`` and by nothing else, so the frame
    ``_compose`` entered is the declaration that was being composed, at the line the
    refusal came back through. A parent's ``build_suite`` has returned before its
    children are composed, so the deepest such frame is the node that was refused.
    When ``_compose`` raised the refusal itself, ``build_suite`` had already returned
    and no declaration is on the stack: that case answers ``None`` and its message
    names the definition instead.

    The composer is matched by name within its own file rather than by identity, so
    this module needs no private import from ``hilt.base``.
    """
    entered: tuple[str, int] | None = None
    called_by_composer = False
    for frame, lineno in traceback.walk_tb(caught):
        code = frame.f_code
        if called_by_composer:
            entered = (code.co_filename, lineno)
        called_by_composer = (
            code.co_name == _COMPOSER and Path(code.co_filename).resolve() == _COMPOSER_SOURCE
        )
    return None if entered is None else f"{entered[0]}:{entered[1]}"


class _Parser(argparse.ArgumentParser):
    """``argparse`` that reports a bad invocation through the exit contract.

    ``argparse`` exits with status 2 on its own; 2 means ``Aborted`` here, so every
    parse error is raised instead and rendered by the command as a usage error.
    """

    def error(self, message: str) -> NoReturn:
        raise UsageError(message)


@final
class SuiteLoader:
    """Resolve ``<path-or-module>[::SuiteClass]`` to one ``TestComponent`` subclass.

    A source ending in ``.py``, or naming an existing file, is loaded standalone from
    disk; anything else is imported as a dotted module name. With ``::SuiteClass`` the
    named attribute may be any ``TestComponent`` subclass bound in the module, imported or
    defined. Without it, a module-level ``__suite__`` bound to such a class is the
    default; a module with neither must define exactly one ``TestComponent`` subclass of
    its own. Every failure raises ``UsageError`` with the fix in the message.
    """

    def load(self, target: str) -> type[TestComponent]:
        """Return the suite class ``target`` selects, or raise ``UsageError``."""
        source, _, class_name = target.partition(_SELECTOR)
        if not source:
            raise UsageError(
                f"{target!r}: a suite file or module name must precede '::'; "
                "give a path or module name before the selector"
            )
        module = self._import(source)
        defined = self._defined_suites(module)
        if class_name:
            return self._named(module, defined, class_name)
        if _MODULE_SUITE in vars(module):
            return self._declared(source, module, defined)
        if len(defined) == 1:
            return next(iter(defined.values()))
        if not defined:
            raise UsageError(
                f"{source}: defines no TestComponent subclass; "
                f"define one in that module or name one as {source}{_SELECTOR}SuiteClass"
            )
        names = ", ".join(defined)
        raise UsageError(
            f"{source}: defines {len(defined)} suites ({names}); "
            f"name one as {source}{_SELECTOR}SuiteClass"
        )

    @staticmethod
    def construct(suite_class: type[TestComponent]) -> TestComponent:
        """Construct ``suite_class`` from its name alone, or raise ``UsageError``.

        The station has nothing but the name to give, so a suite the command line can
        run is one whose every other constructor parameter has a default.
        """
        try:
            return suite_class(name=suite_class.__name__)
        except TypeError as exc:
            raise UsageError(
                f"{suite_class.__qualname__} cannot be constructed from its name alone "
                f"({exc}); give every other __init__ parameter a default so a station "
                "can run it"
            ) from exc
        except HiltError as exc:
            raise UsageError(f"{suite_class.__qualname__}: {exc}") from exc
        except Exception as exc:  # whatever the constructor raised is the message
            # Left to leave the command, this was a traceback and exit status 1: a
            # unit read as Failed because a constructor could not finish. It is the
            # fault of issue #184 one step earlier, so it gets the same answer.
            raise UsageError(
                f"{suite_class.__qualname__}: its constructor raised "
                f"{type(exc).__name__}: {exc}; fix that __init__ and run again"
            ) from exc

    @staticmethod
    def compose(suite: TestComponent) -> None:
        """Compose the declared tree of ``suite``, or raise ``UsageError`` naming the fix.

        ``run()`` makes this same walk before it starts anything and raises what it
        finds, which suits a developer's own harness. From the command line that
        exception was a traceback and exit status 1, which a station script reads as a
        unit that Failed, for a unit no step had touched. Composed here first, a
        refusal is what it is: a suite that could not be put together, reported as a
        usage error, with nothing run (issue #184, Ty's ruling of 2026-12-05).

        Walking here costs nothing twice: each instance keeps what its ``build_suite``
        returned, so the walk inside ``run()`` reads this tree and asks no
        ``build_suite`` again. Every exception out of the walk is a refusal before any
        ``configure``, because no ``configure`` has been called yet.

        Only what the suite's own code raised is translated. A framework fault keeps
        its traceback, because the maintainers need it and the author cannot act on it.
        """
        try:
            declared_tree(suite)
        except FrameworkContractViolation:
            raise
        except Exception as exc:  # whatever the declaration raised is the message
            where = _authored_line(exc.__traceback__)
            at = "" if where is None else f" at {where}"
            what = str(exc) if isinstance(exc, HiltError) else f"{type(exc).__name__}: {exc}"
            raise UsageError(
                f"{type(suite).__qualname__}: the suite's declared composition was "
                f"refused{at}: {what}; fix that build_suite and run again",
                location=where,
            ) from exc

    @staticmethod
    def canonical(target: str, suite_class: type[TestComponent]) -> str:
        """The target to record on the run: an absolute file or module name, and the class.

        The class is always named, even when the module defined only one, so the record
        still selects the same suite after a second one is added beside it. A file path
        is made absolute so ``hilt inspect`` from another directory finds it.
        """
        source, _, _ = target.partition(_SELECTOR)
        path = Path(source)
        if source.endswith(".py") or path.exists():
            source = str(path.resolve())
        return f"{source}{_SELECTOR}{suite_class.__name__}"

    def _import(self, source: str) -> ModuleType:
        path = Path(source)
        if source.endswith(".py") or path.exists():
            return self._import_file(source, path)
        try:
            return importlib.import_module(source)
        except ModuleNotFoundError as exc:
            raise UsageError(
                f"{source}: {exc}; give a path to a .py file or an importable module name"
            ) from exc
        except Exception as exc:  # the module's own import-time failure is the message
            raise UsageError(
                f"{source}: {type(exc).__name__}: {exc}; fix the import error in that module"
            ) from exc

    def _import_file(self, source: str, path: Path) -> ModuleType:
        if not path.is_file():
            raise UsageError(f"{source}: no such file; give a path to an existing .py file")
        resolved = path.resolve()
        name = self._free_module_name(resolved.stem)
        spec = importlib.util.spec_from_file_location(name, resolved)
        if spec is None or spec.loader is None:
            raise UsageError(f"{source}: not an importable Python file; give a readable .py file")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except Exception as exc:  # the module's own import-time failure is the message
            del sys.modules[name]
            raise UsageError(
                f"{source}: {type(exc).__name__}: {exc}; fix the import error in that module"
            ) from exc
        return module

    @staticmethod
    def _free_module_name(stem: str) -> str:
        # A suite file is registered under its stem so dataclasses and the failure
        # taxonomy resolve its module; a stem already taken (a test module of the same
        # name under pytest) must not be displaced.
        name = stem
        suffix = 1
        while name in sys.modules:
            name = f"{stem}_{suffix}"
            suffix += 1
        return name

    @staticmethod
    def _defined_suites(module: ModuleType) -> dict[str, type[TestComponent[Any]]]:
        # The CLI loads whatever suite the module defines, so it names the node type
        # without committing to any one suite's context shape (issue #75).
        defined: dict[str, type[TestComponent[Any]]] = {}
        for attribute, value in vars(module).items():
            if (
                not attribute.startswith("_")
                and isinstance(value, type)
                and issubclass(value, TestComponent)
                and value is not TestComponent
                and value.__module__ == module.__name__
            ):
                defined[attribute] = value
        return defined

    @staticmethod
    def _as_suite(value: object) -> type[TestComponent[Any]] | None:
        if (
            isinstance(value, type)
            and issubclass(value, TestComponent)
            and value is not TestComponent
        ):
            # The checks above are what prove the type. Narrowing a generic class
            # leaves its parameter unsolved, so the CLI states what it already knows:
            # a suite class of any context shape (issue #75).
            return cast("type[TestComponent[Any]]", value)
        return None

    def _named(
        self, module: ModuleType, defined: Mapping[str, type[TestComponent[Any]]], class_name: str
    ) -> type[TestComponent[Any]]:
        suite = self._as_suite(getattr(module, class_name, None))
        if suite is not None:
            return suite
        names = ", ".join(defined) or "(none)"
        raise UsageError(
            f"{module.__name__}: no TestComponent subclass named {class_name!r}; "
            f"name one of: {names}"
        )

    def _declared(
        self, source: str, module: ModuleType, defined: Mapping[str, type[TestComponent[Any]]]
    ) -> type[TestComponent[Any]]:
        # ``__suite__`` is the module's own ``::SuiteClass``: the file names its default
        # when it holds more than one suite, and the selector still overrides (#160).
        value = getattr(module, _MODULE_SUITE)
        suite = self._as_suite(value)
        if suite is not None:
            return suite
        names = ", ".join(defined) or "(none)"
        raise UsageError(
            f"{source}: {_MODULE_SUITE} is {value!r}, not a TestComponent subclass; "
            f"bind it to one of: {names}"
        )


@final
class SavedRunLocator:
    """Resolve ``hilt inspect [PATH]`` to the one ``result.json`` it opens.

    ``PATH`` is a run directory or its ``result.json``; a directory selects the
    ``result.json`` inside it. Without ``PATH`` the most recently modified
    ``result.json`` under the artifact root is chosen, the legacy discovery rule (Ty's
    ruling of 2026-09-09 on issue #89). Nothing is validated here: the saved-run reader
    owns that boundary, so an absent or damaged selection becomes its diagnostic rather
    than a guess at some other run. With nothing under the root there is no saved tree
    to inspect, and the answer says so instead of starting a run to manufacture one.
    """

    def locate(self, path: str | None, *, artifact_root: Path) -> Path:
        """Return the ``result.json`` to open, or raise ``UsageError`` naming the root."""
        if path is not None:
            selected = Path(path)
            return selected / _RESULT_FILE if selected.is_dir() else selected
        candidates = [
            candidate for candidate in artifact_root.rglob(_RESULT_FILE) if candidate.is_file()
        ]
        if not candidates:
            raise UsageError(
                f"no saved run under {artifact_root}: nothing to inspect; run a suite first, "
                f"or give a run directory or its {_RESULT_FILE}"
            )
        return max(candidates, key=lambda candidate: candidate.stat().st_mtime)


@final
class HiltCommand:
    """Parse arguments, dispatch ``run``, ``new``, or ``inspect``, return the exit status.

    The command holds no state between runs; construct it with the streams to write
    to and call :meth:`run` with the argument vector. Tests drive it exactly the way
    the console script does. For ``run``, the verdict line and the run log go to
    ``stderr``; only the ``--json`` record goes to ``stdout``, so a station can
    capture it alone. A suite that cannot be brought to a run is reported on
    ``stderr`` too, as its fault log, where that log is, and the summary last.
    For ``new``, the written paths go to ``stdout``. For ``inspect``,
    the terminal belongs to the Inspector until it is closed; a refusal goes to
    ``stderr`` and nothing is opened.
    """

    def __init__(self, stdout: TextIO | None = None, stderr: TextIO | None = None) -> None:
        self._stdout = stdout if stdout is not None else sys.stdout
        self._stderr = stderr if stderr is not None else sys.stderr

    def run(self, argv: Sequence[str]) -> int:
        """Execute one invocation and return its exit status."""
        parser = self._parser()
        prefix = "hilt"
        try:
            args = parser.parse_args(argv)
            prefix = f"hilt {args.command}"
            if args.command == "new":
                return self._new(args)
            if args.command == "inspect":
                return self._inspect(args)
            return self._run_suite(args)
        except UsageError as exc:
            self._stderr.write(f"{prefix}: error: {_one_line(str(exc))}\n")
            return EXIT_USAGE

    def _inspect(self, args: argparse.Namespace) -> int:
        """Open the selected or latest saved run in the Inspector.

        Opening runs no suite code. The Re-Run tab gets a factory for the suite, not
        a suite: an explicit ``--suite`` is loaded now so a wrong target is a usage
        error at the prompt, while the recorded ``suite_target`` is loaded only when
        the technician first opens that tab, so inspection alone still imports nothing.
        """
        root = self._artifact_root(args.artifact_root)
        selected = SavedRunLocator().locate(args.path, artifact_root=root)
        saved = asyncio.run(SavedRunReader().read(selected))
        if isinstance(saved, ArtifactDiagnostic):
            # The reader's words are the refusal: what was selected, and why it is not
            # a saved version-2 run. No other file is opened in its place.
            raise UsageError(f"{saved.reference}: {saved.message}")
        session = RerunSession(saved, self._suite_factory(saved, args.suite))
        try:
            InspectorApp(saved, session).run()
        finally:
            # Re-run evidence is scratch by ruling: nothing the technician produced
            # from that tab outlives the Inspector, however it closed.
            session.close()
        return EXIT_PASS

    @staticmethod
    def _suite_factory(saved: SavedRun, explicit: str | None) -> SuiteFactory | str:
        loader = SuiteLoader()
        if explicit is not None:
            suite_class = loader.load(explicit)
            return lambda: loader.construct(suite_class)
        recorded = saved.tree.result.get("suite_target")
        if not isinstance(recorded, str):
            return (
                "this run did not record the suite that produced it; "
                "reopen with --suite PATH[::SuiteClass] to re-run its nodes"
            )
        return lambda: loader.construct(loader.load(recorded))

    def _run_suite(self, args: argparse.Namespace) -> int:
        """Load, construct, compose, and run the suite ``args.target`` selects."""
        loader = SuiteLoader()
        stage: _Stage = "load"
        selected: str | None = None
        try:
            suite_class = loader.load(args.target)
            stage, selected = "construct", suite_class.__qualname__
            suite = loader.construct(suite_class)
            stage = "compose"
            loader.compose(suite)
        except UsageError as error:
            fault = SuiteFault(args.target, stage, selected, error, datetime.now(UTC))
            return self._report(fault, self._artifact_root(args.artifact_root))
        self._attach_console_log()
        result = asyncio.run(
            suite.run(
                env=self._run_env(args.artifact_root),
                suite_target=loader.canonical(args.target, suite_class),
            )
        )
        self._render(result, json_out=args.json)
        return _EXIT_BY_STATE[result.state]

    def _report(self, fault: SuiteFault, root: Path) -> int:
        """Write the fault log, then tell the station: the log, where it is, the summary.

        The order is Ty's (2026-12-12). The record can be longer than the terminal is
        tall, and what scrolls away is the top. So the summary is the last line, where
        the technician's eye already is, and the path sits directly above it for
        whoever the line is handed to.

        All of it goes to ``stderr``. ``stdout`` is for the ``--json`` result record
        alone, and a run that never started has none.
        """
        text = record_json(fault.record(), indent=2)
        try:
            where = f"Detailed log file {self._write_fault_log(root.resolve(), fault.at, text)}"
        except OSError as exc:
            # An evidence root that cannot be written must not hide the fault it was
            # meant to hold. The record is on the terminal either way.
            where = f"Detailed log file could not be written ({_one_line(str(exc))})"
        summary = f"-> {fault.summary}"
        if self._stderr.isatty():
            # Colour is for a person at a terminal. A station that captures stderr to
            # a file gets the words without escape codes in them.
            summary = f"{_ALARM}{summary}{_ALARM_END}"
        self._stderr.write(f"{text}\n^^ {where} ^^\n    {summary}\n")
        return EXIT_USAGE

    @staticmethod
    def _write_fault_log(root: Path, at: datetime, text: str) -> Path:
        """Write ``text`` as a new file under ``root`` and return where it is.

        A log under its final name is a whole log. The record is written to a hidden
        temporary file first and only then linked to ``usage-error-*.json``, so a write
        cut short (a full disk, a file-size limit) leaves no truncated file that reads
        as the record of this fault. The evidence store publishes artifacts the same way.

        The link is exclusive, never a replace: two stations sharing a root, or two
        faults in the same microsecond, each keep their own log, by the rule the run
        directories beside it are named with.
        """
        root.mkdir(parents=True, exist_ok=True)
        temporary = root / f".{uuid.uuid4().hex}.{_FAULT_RECORD_TYPE}.tmp"
        try:
            with temporary.open("x", encoding="utf-8", newline="\n") as log:
                log.write(f"{text}\n")
                log.flush()
                os.fsync(log.fileno())
            stamp = at.strftime(_FAULT_STAMP)
            collision = 0
            while True:
                suffix = "" if collision == 0 else f".{collision}"
                path = root / f"{_FAULT_RECORD_TYPE}-{stamp}{suffix}.json"
                try:
                    os.link(temporary, path)
                except FileExistsError:
                    collision += 1
                    continue
                return path
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _artifact_root(explicit: str | None) -> Path:
        """The evidence root: the flag, then the variable, then the default.

        A leading ``~`` is expanded here because the run's evidence store expands it.
        Without that, one ``HILT_ARTIFACT_ROOT=~/evidence`` would put a run's records
        under the home directory and a fault log, or the Inspector's search, under a
        literal ``./~/evidence``.
        """
        configured = explicit
        if configured is None:
            configured = os.environ.get(_ARTIFACT_ROOT_VARIABLE, _DEFAULT_ARTIFACT_ROOT)
        return Path(configured).expanduser()

    def _new(self, args: argparse.Namespace) -> int:
        """Write a gated-PASS suite and its self-test into ``args.directory``."""
        scaffolder = SuiteScaffolder()
        try:
            plan = scaffolder.plan(args.name, directory=Path(args.directory))
            scaffolder.write(plan, force=args.force)
        except ScaffoldError as exc:
            raise UsageError(str(exc)) from exc
        self._stdout.write(f"wrote {plan.suite_path}\n")
        self._stdout.write(f"wrote {plan.test_path}\n")
        return 0

    @staticmethod
    def _parser() -> argparse.ArgumentParser:
        parser = _Parser(
            prog="hilt",
            description=(
                "Run a HILT suite, write a gated-PASS suite, or inspect a saved run. "
                "Exit 0 Pass (or files written, or the Inspector closed), 1 Fail, "
                "2 Aborted, 3 usage error, 4 Skipped."
            ),
        )
        commands = parser.add_subparsers(dest="command", required=True, metavar="command")
        run = commands.add_parser(
            "run",
            help="run one suite through the sealed lifecycle",
            description=(
                "Load TARGET, select one TestComponent subclass, run it, and exit with "
                "its terminal state."
            ),
        )
        run.add_argument(
            "target",
            metavar="TARGET",
            help="suite file (.py) or importable module, optionally followed by ::SuiteClass",
        )
        run.add_argument(
            "--artifact-root",
            metavar="DIR",
            help=f"evidence root for this run; overrides {_ARTIFACT_ROOT_VARIABLE}",
        )
        run.add_argument(
            "--json",
            action="store_true",
            help="print the format_version 2 result record to stdout",
        )
        new = commands.add_parser(
            "new",
            help="write a gated-PASS suite and a matching self-test stub",
            description=(
                "Write SUITE.py and test_SUITE.py: annotated constructor, configure "
                "returning a narrowed ctx, a pure build_suite, one gated test method, "
                "and cleanup. The output passes hilt-check and pyright strict."
            ),
        )
        new.add_argument(
            "name",
            metavar="SUITE",
            help="class name of the suite to write, for example WidgetSuite",
        )
        new.add_argument(
            "--directory",
            metavar="DIR",
            default=".",
            help="directory to write into (default: the current directory)",
        )
        new.add_argument(
            "--force",
            action="store_true",
            help="overwrite existing files instead of refusing",
        )
        inspect_parser = commands.add_parser(
            "inspect",
            help="open a saved run in the Inspector",
            description=(
                "Open PATH, a run directory or its result.json, in the Inspector. Without "
                "PATH, open the most recently modified result.json under the artifact "
                "root. Opening runs no suite code; anything that is not a saved version-2 "
                "run is refused with the reader's diagnostic. The Re-Run tab executes "
                "the suite the run recorded, or the one --suite names, only on Enter."
            ),
        )
        inspect_parser.add_argument(
            "path",
            metavar="PATH",
            nargs="?",
            help="run directory or its result.json (default: the latest run under the root)",
        )
        inspect_parser.add_argument(
            "--artifact-root",
            metavar="DIR",
            help=(
                f"where the latest run is looked for; overrides {_ARTIFACT_ROOT_VARIABLE} "
                f"(default: {_DEFAULT_ARTIFACT_ROOT})"
            ),
        )
        inspect_parser.add_argument(
            "--suite",
            metavar="TARGET",
            help=(
                "suite the Re-Run tab executes, as for hilt run "
                "(default: the suite_target the run recorded)"
            ),
        )
        return parser

    @staticmethod
    def _run_env(artifact_root: str | None) -> Mapping[str, str] | None:
        if artifact_root is None:
            return None
        return {**os.environ, _ARTIFACT_ROOT_VARIABLE: artifact_root}

    def _attach_console_log(self) -> None:
        # The per-node timeline is the record; the console is for the person at the
        # station. ``basicConfig`` is a no-op when a handler is already installed, so
        # a harness that owns logging (pytest included) keeps it.
        logging.basicConfig(level=logging.INFO, stream=self._stderr, format="%(message)s")
        logging.captureWarnings(True)

    def _render(self, result: RunResult, *, json_out: bool) -> None:
        verdict = f"hilt run: {result.node}: {result.state.value}"
        if result.failure is not None:
            verdict = f"{verdict} ({type(result.failure).__name__}: {result.failure})"
        elif result.skip_reason is not None:
            # A skipped run has no failure to explain it; the author's reason does.
            verdict = f"{verdict} ({result.skip_reason})"
        self._stderr.write(f"{verdict}\n")
        if json_out:
            # The same serialization as the framework's own ``result.json``.
            record = record_json(result.to_json(), indent=2)
            self._stdout.write(f"{record}\n")


def main() -> None:
    """Console-script entry point."""
    raise SystemExit(HiltCommand().run(sys.argv[1:]))
