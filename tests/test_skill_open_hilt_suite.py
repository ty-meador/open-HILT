"""The suite-author skill, held to the framework with no unit on the bench.

``skills/open-hilt-suite/`` is two Markdown files a suite author copies into the agent
they write with. Nothing imports them, so nothing but this module notices when the
framework moves under them: a rule renamed, a tree that composes differently, a claim
in the worked example that would pass on a unit that never answered. The worked
example is therefore assembled out of ``worked-example.md`` exactly as its reader
would assemble it, and run. What ``SKILL.md`` itself gives its reader to paste is
taken from the page too: every command of its last step is run as printed, and each
fragment the kiosk has no use for is completed and held: the owner run, the protocol typed.
"""

from __future__ import annotations

import asyncio
import importlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NamedTuple, cast

import pytest
from markdown_it import MarkdownIt
from tools.attribution_check import (
    _TRAILER_ASSISTANTS,  # pyright: ignore[reportPrivateUsage]
    offending_lines,
)

from hilt import ExecResult, TestComponent, TestFailure, TestUtils
from hilt.base import declared_tree
from hilt.cli import EXIT_FAIL, EXIT_PASS, EXIT_USAGE, HiltCommand
from hilt.lifecycle import State
from hilt.mock import MockTransport
from hilt.remote import RemoteInterface
from hilt.results import NodeType, RunResult, SummaryTreeNode
from hilt.routing import ShellOpenRequest, SshConnector
from hilt_check import RuleRegistry, SuiteChecker

_ROOT = Path(__file__).resolve().parents[1]
# Read where it is used, never at import, so the checks below can be pointed at a
# broken copy of the directory to prove that each of them fails.
_SKILL = _ROOT / "skills" / "open-hilt-suite"
_PACKAGE = "kiosk"
# A station's answer to "which unit": names no real host, and a port that is not the
# default, so a suite that ignored DUT_PORT would show.
_TARGET = {"DUT_HOST": "kiosk.lab", "DUT_USER": "operator", "DUT_PORT": "2222"}
# What SKILL.md tells the author a claim reports for a reading it did not take.
_NOT_READ = "(not read)"
# The worked example reads the unit through sysfs alone, so this prefix is all a
# stand-in has to move to put its own files where the unit's would be.
_SYSFS = "/sys/"
# Each run can only reveal the commands behind the next gate of a sequence, and the
# example has one gate. Past this many runs the suite is inventing commands.
_MOST_RUNS_TO_LEARN_A_SUITE = 6

_PATH = r"[\w./-]+"
_PATH_HEADING = re.compile(rf"`({_PATH})`")
# The break between the path and the words is the page's to wrap: Markdown reads a line
# end there as the space a reader sees.
_EMPTY_FILE = re.compile(rf"`({_PATH})`\s+is\s+empty")
_RULE = re.compile(r"`(hilt/[a-z-]+)`")
_SUBTREE = re.compile(r"subtree=\(([\d, ]+)\)")
_SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
# The commit gate keeps its wider list to trailers, because a commit subject may use one
# of those names as an ordinary word. These two files are ours to word, so the wider
# list is held on every line here, at a stated price: neither file may say "cursor",
# even of the Inspector's.
_ANY_ASSISTANT = re.compile(
    rf"\b(?:{'|'.join(map(re.escape, _TRAILER_ASSISTANTS))})\b", re.IGNORECASE
)
# Step 7 hands its reader two programs as the quoted argument of `python -c`. Neither
# may hold a single quote, or the shell would end the argument there.
_PYTHON_C = re.compile(r"python -c '(.+?)'", re.DOTALL)
# Stands where a program was while the block is split into lines: one word, no quotes.
_SNIPPET = "SNIPPET"
# A word of a command that sets a variable for its program, as `DUT_HOST=kiosk.lab` does.
_ASSIGNMENT = re.compile(r"([A-Z_]+)=(.*)")
# The comment the docs gate reads to exempt a fence that cannot stand alone. The same
# name finds the fence here, so each fragment is completed and held, not only excused.
_MARKER = "<!-- hilt-check: fragment {} -->"
# Every name a page marks a fragment with, so one this gate never completes is found.
_MARKED = re.compile(_MARKER.format("(.+?)"))
# What a line of a docstring's drawing starts with; any other line is prose around it.
_BRANCH = "├└│"


def _text(file: str) -> str:
    return (_SKILL / file).read_text(encoding="utf-8")


def _headings(file: str) -> Iterator[str]:
    """The text of every heading of a skill file."""
    tokens = MarkdownIt().parse(_text(file))
    for at, token in enumerate(tokens):
        if token.type == "heading_open":
            yield tokens[at + 1].content


def _fences(file: str) -> Iterator[tuple[str, str, str]]:
    """Every fence of a skill file: the heading it sits under, its language, its text."""
    heading = ""
    tokens = MarkdownIt().parse(_text(file))
    for at, token in enumerate(tokens):
        if token.type == "heading_open":
            heading = tokens[at + 1].content
        elif token.type == "fence":
            yield heading, token.info.strip(), token.content


def _worked_package() -> dict[str, str]:
    """The worked example's files by path from the holding directory, as its reader gets them.

    A fence under a heading that is a path is that file, whole. A file the prose calls
    empty is created empty. Nothing else is supplied here: a file the package needs
    and the page does not give is a file its reader does not have either.
    """
    files: dict[str, str] = {}
    for heading, _, source in _fences("worked-example.md"):
        path = _PATH_HEADING.fullmatch(heading)
        if path is not None:
            assert path[1] not in files, f"{path[1]} is given twice"
            files[path[1]] = source
    for path in _EMPTY_FILE.findall(_text("worked-example.md")):
        assert path not in files, f"{path} is called empty and given a fence"
        files[path] = ""
    return files


def _layout() -> set[str]:
    """The files SKILL.md step 2 draws, by path from the holding directory."""
    (drawing,) = [
        source
        for heading, language, source in _fences("SKILL.md")
        if heading.startswith("2. ") and language == "text"
    ]
    files: set[str] = set()
    directories: list[str] = []
    for row in drawing.splitlines():
        entry = row.split()[0]
        # Two spaces a level. The first level is the holding directory, which is not
        # part of any path the package is imported or run by.
        del directories[(len(row) - len(row.lstrip())) // 2 :]
        if entry.endswith("/"):
            directories.append(entry)
        else:
            files.add("".join(directories[1:]) + entry)
    return files


def _front_matter() -> list[tuple[str, str]]:
    """The fields SKILL.md opens with, in order, each a one-line ``key: value``."""
    lines = _text("SKILL.md").splitlines()
    assert lines[0] == "---", "front matter opens the file, on line 1"
    fields = lines[1 : lines.index("---", 1)]
    return [(key, value) for key, _, value in (field.partition(": ") for field in fields)]


def _printed_subtree() -> tuple[int, ...]:
    """The one ``subtree=`` SKILL.md prints for its reader to copy."""
    (printed,) = _SUBTREE.findall(_text("SKILL.md"))
    return tuple(int(position) for position in re.findall(r"\d+", printed))


def _naming_lines(text: str) -> list[str]:
    """The lines of a skill file that name an assistant or a vendor."""
    return [
        line for line in text.splitlines() if offending_lines(line) or _ANY_ASSISTANT.search(line)
    ]


def _fragment(name: str) -> str:
    """A fence of SKILL.md that cannot stand alone, found by the marker that names it."""
    lines = _text("SKILL.md").splitlines()
    (fragment,) = [
        token.content
        for token in MarkdownIt().parse(_text("SKILL.md"))
        if token.type == "fence"
        and token.map is not None
        and lines[token.map[0] - 1].strip() == _MARKER.format(name)
    ]
    return fragment


def _verify_block() -> str:
    """The shell block SKILL.md step 7 gives its reader to run, whole."""
    (block,) = [
        source
        for heading, language, source in _fences("SKILL.md")
        if heading.startswith("7. ") and language == "sh"
    ]
    return block


def _printed_commands() -> list[list[str]]:
    """Step 7's commands, each as the words the reader's shell would make of it.

    Read from the page, never retyped here. A flag the runner does not take, or a
    program that reads a key the record lacks, is then a failure of this gate and not
    of the first author to paste the line.
    """
    block = _verify_block()
    programs = iter(_PYTHON_C.findall(block))
    # A program spans lines inside its quotes, so each is set aside while the lines are
    # split. A line continued with a backslash is one line to the shell.
    lines = _PYTHON_C.sub(f"python -c {_SNIPPET}", block).replace("\\\n", " ").splitlines()
    commands = [shlex.split(line, comments=True) for line in lines]
    return [
        [next(programs) if word == _SNIPPET else word for word in words]
        for words in commands
        if words
    ]


def _printed_command(holds: str, *, lacks: str = "") -> list[str]:
    """The one command of step 7 that holds a word, told from its like by a word it lacks."""
    (command,) = [words for words in _printed_commands() if holds in words and lacks not in words]
    return command


def _enter(command: Sequence[str], monkeypatch: pytest.MonkeyPatch, holding: Path) -> list[str]:
    """Put this process where a printed command puts its program; return the program's words.

    The step runs every command from the holding directory. A command's leading words
    are its environment: ``env -u NAME`` leaves one variable unset, ``NAME=value``
    sets one. They are applied, not assumed, so a command that lost one runs without it.
    """
    monkeypatch.chdir(holding)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    words = list(command)
    if words[0] == "env":
        del words[0]
    while True:
        if words[0] == "-u":
            monkeypatch.delenv(words[1], raising=False)
            del words[:2]
        elif assignment := _ASSIGNMENT.fullmatch(words[0]):
            monkeypatch.setenv(assignment[1], assignment[2])
            del words[0]
        else:
            return words


def _stated_type_check_configuration() -> dict[str, object]:
    """The ``pyrightconfig.json`` step 7 says its type check reads, out of its comment."""
    comment = " ".join(
        line.removeprefix("#").strip()
        for line in _verify_block().splitlines()
        if line.startswith("#")
    )
    (stated,) = re.findall(r"\{.*?\}", comment)
    return cast("dict[str, object]", json.loads(stated))


def _type_check(holding: Path, *targets: str) -> subprocess.CompletedProcess[str]:
    """Run step 7's type check from a holding directory, under what the step states.

    The configuration is the step's and nothing is added to it, so a setting a package
    needs and the step leaves out shows here. The interpreter is named because the
    step says to run in the environment open-hilt is installed in, and this is that one.
    """
    (holding / "pyrightconfig.json").write_text(
        json.dumps(_stated_type_check_configuration()), encoding="utf-8"
    )
    return subprocess.run(
        [sys.executable, "-m", "pyright", "--pythonpath", sys.executable, *targets],
        cwd=holding,
        check=False,
        capture_output=True,
        text=True,
    )


@contextmanager
def _on_the_import_path(holding: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[None]:
    """Make the packages in a holding directory importable, and unload them afterwards.

    The path entry leaves with the test, so what was loaded through it leaves too:
    left in ``sys.modules``, another test's copy of a package would be this one's
    modules. ``hilt run`` also registers a suite file under its bare stem, so the
    modules are found by where they came from, not by name.
    """
    monkeypatch.setattr(sys, "path", [str(holding), *sys.path])
    yield
    for name, module in list(sys.modules.items()):
        origin = getattr(module, "__file__", None)
        if isinstance(origin, str) and holding in Path(origin).parents:
            del sys.modules[name]


@pytest.fixture(autouse=True)
def kiosk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Assemble the worked package and make it importable the way a station does.

    The package imports itself as ``kiosk`` and is run with the directory that holds
    it on ``PYTHONPATH``, as SKILL.md step 7 runs it.
    """
    holding = tmp_path / "suites"
    for path, source in _worked_package().items():
        file = holding / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(source, encoding="utf-8")
    with _on_the_import_path(holding, monkeypatch):
        yield holding / _PACKAGE


def _kiosk(module: str = "") -> Any:
    """Import the package, or one module of it.

    Untyped on purpose: the package exists only in this test's temporary directory,
    so pyright has no path to it from ``tests/``.
    """
    return importlib.import_module(f"{_PACKAGE}.{module}" if module else _PACKAGE)


def _suite() -> TestComponent:
    """Construct the suite as ``hilt run`` does: the class, and the class's name."""
    system = cast("type[TestComponent]", _kiosk("Kiosk24Printer").Kiosk24Printer)
    return system(name=system.__name__)


def _declared_by(node: SummaryTreeNode) -> tuple[SummaryTreeNode, ...]:
    """What a node declares beneath it, as the suite's author wrote it.

    An authored component is one row and the composition its ``build_suite`` returned
    is the row under it, of the same name. A reader of the suite thinks of the part
    and its claims, so the lookup steps through that row.
    """
    if node.type is NodeType.SUITE:
        (composition,) = node.children
        return composition.children
    return node.children


def _find(node: SummaryTreeNode, *names: str) -> SummaryTreeNode:
    """Follow node names down from ``node``; exactly one sibling carries each name."""
    for name in names:
        (node,) = [child for child in _declared_by(node) if child.name == name]
    return node


def _names(node: SummaryTreeNode) -> list[str]:
    return [child.name for child in _declared_by(node)]


def _outline(node: SummaryTreeNode, depth: int = 0) -> list[tuple[int, str]]:
    """A component's tree as a docstring draws it: each name with how deep it sits."""
    rows = [(depth, node.name)]
    for child in _declared_by(node):
        rows.extend(_outline(child, depth + 1))
    return rows


def _drawn(docstring: str) -> list[tuple[int, str]]:
    """The tree a module docstring draws in box characters, read the same way.

    The root is the line the first branch hangs from, taken whole: a product draws a
    placeholder there, because each system part number gives the root its own name.
    Prose around the drawing is not part of it.
    """
    lines = docstring.splitlines()
    branches = [at for at, line in enumerate(lines) if line.lstrip().startswith(tuple(_BRANCH))]
    if not branches:
        return []
    rows = [(0, lines[branches[0] - 1].strip())]
    for at in branches:
        name = re.search(r"[\w-]+", lines[at])
        if name is not None:
            # Each level of the drawing is three columns: the branch, its dash, a space.
            rows.append((name.start() // 3, name[0]))
    return rows


def _places(
    node: SummaryTreeNode, place: tuple[int, ...] = ()
) -> Iterator[tuple[tuple[int, ...], SummaryTreeNode]]:
    """Every node under ``node`` with where it sits, as the positions ``run(subtree=)`` takes."""
    for at, child in enumerate(node.children):
        yield (*place, at), child
        yield from _places(child, (*place, at))


def _path_to(node: SummaryTreeNode, place: Sequence[int]) -> list[SummaryTreeNode]:
    """The nodes passed on the way to a place, the last being the node that sits there."""
    passed: list[SummaryTreeNode] = []
    for position in place:
        node = node.children[position]
        passed.append(node)
    return passed


def _claims(node: SummaryTreeNode) -> list[SummaryTreeNode]:
    return [below for _, below in _places(node) if below.type is NodeType.TEST]


def _states(tree: SummaryTreeNode) -> dict[str, State | None]:
    """Every claim's state by its path of names, so a wrong one is named in the failure."""
    return {
        "/".join(passed.name for passed in _path_to(tree, place)): claim.state
        for place, claim in _places(tree)
        if claim.type is NodeType.TEST
    }


def _modelled_failure(claim: SummaryTreeNode) -> TestFailure:
    """The failure of a claim that Failed on the unit, never on a fault of the suite's own."""
    assert claim.state is State.FAIL, claim.name
    assert isinstance(claim.failure, TestFailure), claim.name
    assert claim.failure.is_bug is False, claim.name
    return claim.failure


class _Bench:
    """A unit that is a directory of the files it shows, behind the stand-in transport.

    A claim in the worked example is only as good as the shell text its reader sends,
    so that text is not answered from a table of expected commands, which would pin
    its spelling and prove nothing about what it tells apart. Each command is first
    learned from a run, then answered by running it against ``unit``: present, absent,
    and unreachable are then states of a directory, and the reader has to tell them
    apart for real.
    """

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.unit = tmp_path / "unit"
        self.unit.mkdir()
        self.env = {"HILT_ARTIFACT_ROOT": str(tmp_path / "artifacts"), **_TARGET}
        self.transport = MockTransport()
        self.requests: list[ShellOpenRequest] = []
        self.answers: dict[str, int] = {}

        async def open_mock(_self: SshConnector, request: ShellOpenRequest) -> RemoteInterface:
            self.requests.append(request)
            await self.transport.connect()
            return self.transport

        monkeypatch.setattr(SshConnector, "open", open_mock)

    async def run(self, *, subtree: Sequence[int] | None = None) -> RunResult:
        """Run the suite, or one node of it, against the unit.

        The transport answers a command it has no script for with the command's own
        text, so a run that sent one is thrown away: it was a run against nothing.
        The result returned is of the first run in which the unit answered everything.
        An answer is taken once and kept, so the unit is laid out before the first run.
        """
        for _ in range(_MOST_RUNS_TO_LEARN_A_SUITE):
            result = await _suite().run(env=self.env, subtree=subtree)
            if not await self.learn():
                return result
        pytest.fail(f"the suite still sent new commands after {_MOST_RUNS_TO_LEARN_A_SUITE} runs")

    async def learn(self) -> bool:
        """Take the unit's answer to each command sent so far that has none; say if any had none."""
        unanswered = [command for command in self.transport.commands if command not in self.answers]
        for command in dict.fromkeys(unanswered):
            # Anything else in the text would be run on this machine as it stands, and
            # the host would answer for the unit.
            assert _SYSFS in command, f"the stand-in can only move {_SYSFS} paths: {command}"
            # Moved by working directory, so the unit's own path is quoted once and never
            # written into the reader's text.
            moved = command.replace(_SYSFS, f".{_SYSFS}")
            answer = await TestUtils().exec(f"cd {shlex.quote(str(self.unit))} && {moved}")
            self.transport.script(command, answer)
            self.answers[command] = answer.exit_code
        return bool(unanswered)


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Bench:
    """A bench whose unit is reached and shows nothing yet: every read of it fails."""
    return _Bench(tmp_path, monkeypatch)


def _write(directory: Path, **files: str) -> None:
    """Give a unit files, each ending in the newline the kernel ends an attribute with."""
    directory.mkdir(parents=True, exist_ok=True)
    for name, value in files.items():
        (directory / name).write_text(f"{value}\n", encoding="utf-8")


def _usb_bus(unit: Path) -> Path:
    bus = unit / "sys/bus/usb/devices"
    bus.mkdir(parents=True, exist_ok=True)
    return bus


def _fit_the_part_numbers(unit: Path) -> None:
    """Make ``unit`` what KIOSK-24-PRINTER and THERMAL-80MM say a unit shows.

    Laid out as the kernel lays sysfs out: the device and its interface are
    directories elsewhere, and the bus directory holds a link to each, named for its
    port. The example's presence claim asks for that link, not for a directory.
    """
    _write(
        unit / "sys/class/dmi/id", sys_vendor="Example Kiosk Works", product_sku="KIOSK-24-PRINTER"
    )
    device = unit / "sys/devices/usb1/1-2"
    _write(device, idVendor="1234", idProduct="80aa", speed="12")
    # The interface has no ``driver`` link: this printer expects nothing bound.
    (device / "1-2:1.0").mkdir()
    bus = _usb_bus(unit)
    (bus / "1-2").symlink_to("../../../devices/usb1/1-2")
    (bus / "1-2:1.0").symlink_to("../../../devices/usb1/1-2/1-2:1.0")


class TestSkillFormat:
    """What a skill loader requires of the file before it reads a word of the procedure."""

    def test_front_matter_holds_a_name_and_a_description_and_nothing_else(self) -> None:
        assert sorted(key for key, _ in _front_matter()) == ["description", "name"]

    def test_each_front_matter_value_reads_the_same_to_every_yaml_parser(self) -> None:
        # The values are unquoted. A colon before whitespace or the line's end, or a hash
        # after whitespace, is where a strict parser stops the value or refuses the file,
        # and a lenient one does not.
        for key, value in _front_matter():
            assert value == value.strip(), key
            assert not re.search(r":(?:\s|$)", value), key
            assert not re.search(r"\s#", value), key
            assert value[0].isalnum(), key

    def test_the_name_is_the_directory_name_in_lowercase_words_joined_by_hyphens(self) -> None:
        name = dict(_front_matter())["name"]

        assert _SKILL_NAME.fullmatch(name), name
        assert len(name) <= 64
        assert name == _SKILL.name

    def test_the_description_fits_the_length_a_loader_keeps(self) -> None:
        assert 1 <= len(dict(_front_matter())["description"]) <= 1024

    def test_the_procedure_is_short_enough_to_be_read_whole(self) -> None:
        assert len(_text("SKILL.md").splitlines()) < 500

    def test_no_file_names_an_assistant_or_a_vendor(self) -> None:
        """The author's agent is theirs to choose, and the repository's record names none.

        Held to the commit gate's own lists, the wider one on every line, so the two
        cannot disagree about what a name is.
        """
        files = [file for file in sorted(_SKILL.rglob("*")) if file.is_file()]
        assert files
        named = {
            file.name: lines
            for file in files
            if (lines := _naming_lines(file.read_text(encoding="utf-8")))
        }
        assert named == {}


class TestSkillAgreesWithTheFramework:
    """Every name the skill hands its reader is one the framework and the example have."""

    def test_every_rule_it_names_is_a_rule_the_linter_has(self) -> None:
        named = {
            rule
            for file in ("SKILL.md", "worked-example.md")
            for rule in _RULE.findall(_text(file))
        }

        assert named, "SKILL.md names no hilt-check rule"
        assert sorted(named - set(RuleRegistry.discover().codes())) == []

    def test_the_layout_it_draws_is_the_worked_example_file_for_file(self) -> None:
        """An author lays the package out from one file and fills it from the other."""
        drawn = _layout()
        worked = set(_worked_package())

        assert worked == drawn, {
            "in the worked example only": sorted(worked - drawn),
            "in the layout only": sorted(drawn - worked),
        }

    def test_every_path_heading_of_the_worked_example_is_followed_by_its_file(self) -> None:
        headings = [
            heading
            for heading in _headings("worked-example.md")
            if _PATH_HEADING.fullmatch(heading)
        ]
        given = [f"`{path}`" for path, source in _worked_package().items() if source]

        assert headings
        assert sorted(headings) == sorted(given)

    def test_the_subtree_it_prints_is_the_printer_s_driver_claim(self) -> None:
        declared = declared_tree(_suite())

        passed = _path_to(declared, _printed_subtree())

        # A component is passed twice: its own row, then the composition under it,
        # which is the 0 the skill tells its reader to write for each component.
        assert [node.name for node in passed] == [
            "Kiosk24Printer",
            "printer",
            "printer",
            "usb-device",
            "details",
            "driver",
        ]
        assert passed[-1].type is NodeType.TEST


class TestWorkedExampleIsCheckedCode:
    """The assembled package is clean under the two checks step 7 prints, run on what they name."""

    def test_hilt_check_finds_nothing_in_the_package(self, kiosk: Path) -> None:
        program, *targets = _printed_command("hilt-check")
        assert program == "hilt-check"
        assert targets, "the printed command names nothing to check"

        report = SuiteChecker(RuleRegistry.discover()).check(
            [kiosk.parent / target for target in targets]
        )

        assert report.errors == ()
        assert [f"{v.path}:{v.line} {v.code} {v.message}" for v in report.violations] == []

    def test_the_package_passes_the_strict_type_check_under_the_configuration_step_7_states(
        self, kiosk: Path
    ) -> None:
        """SKILL.md sells the example's ``TypedDict`` as a type error before a bench failure.

        That holds only while the package is clean under the checker to begin with.
        """
        program, *targets = _printed_command("pyright")
        assert program == "pyright"
        assert targets, "the printed command names nothing to check"
        # The step and the checklist both call the check strict.
        assert _stated_type_check_configuration()["typeCheckingMode"] == "strict"

        result = _type_check(kiosk.parent, *targets)

        assert result.returncode == 0, result.stdout + result.stderr

    def test_the_misspelt_ctx_key_it_names_lints_clean_and_is_found_by_the_type_check(
        self, kiosk: Path
    ) -> None:
        """Step 7 says which of its two checks finds this, and that no run without a unit will.

        An author who took the linter's word for it would meet the misspelling on a bench.
        """
        (misspelt,) = re.findall(r'`utils\.ctx\["(\w+)"\]`\s+lints\s+clean', _text("SKILL.md"))
        printer = kiosk / "printers" / "ReceiptPrinter.py"
        source = printer.read_text(encoding="utf-8")
        spelt = 'utils.ctx["usb_id"]'
        assert source.count(spelt) == 1
        printer.write_text(source.replace(spelt, f'utils.ctx["{misspelt}"]'), encoding="utf-8")

        report = SuiteChecker(RuleRegistry.discover()).check([kiosk])
        result = _type_check(kiosk.parent, kiosk.name)

        assert (report.errors, report.violations) == ((), ())
        assert result.returncode == 1, result.stdout + result.stderr
        assert misspelt in result.stdout


class TestWorkedExampleDeclaredTree:
    """The suite composes with no unit, and the tree its reader is shown is the one declared."""

    def test_the_product_declares_its_identity_claims_then_its_printer(self) -> None:
        declared = declared_tree(_suite())

        assert (declared.name, declared.type) == ("Kiosk24Printer", NodeType.SUITE)
        (composition,) = declared.children
        assert (composition.name, composition.type) == ("Kiosk24Printer", NodeType.PARALLEL)
        assert _names(declared) == ["bom-check", "vendor", "mpn", "printer"]
        assert all(node.state is None for _, node in _places(declared))

    def test_the_printer_declares_the_tree_its_module_docstring_draws(self) -> None:
        printer = _find(declared_tree(_suite()), "printer")

        drawn = _drawn(_kiosk("printers.ReceiptPrinter").__doc__)

        assert len(drawn) > 1, "the docstring draws no tree"
        assert _outline(printer) == drawn

    def test_the_product_declares_the_first_level_its_module_docstring_draws(self) -> None:
        declared = declared_tree(_suite())

        root, *drawn = _drawn(_kiosk("Kiosk").__doc__)

        # The root takes each system part number's own name, so the drawing cannot give one.
        assert root == (0, "<system part number>")
        assert drawn == [(1, name) for name in _names(declared)]

    def test_presence_gates_the_printer_s_details_and_nothing_else_is_gated(self) -> None:
        printer = _find(declared_tree(_suite()), "printer")

        assert printer.type is NodeType.SUITE
        assert _find(printer, "usb-device").type is NodeType.SEQUENCE
        assert _find(printer, "usb-device", "details").type is NodeType.PARALLEL
        (composition,) = printer.children
        assert composition.type is NodeType.PARALLEL

    def test_a_system_part_number_with_no_printer_declares_no_printer_node(self) -> None:
        # What a ``Kiosk24.py`` would pass, as SKILL.md step 6 describes that module.
        product = cast("type[TestComponent]", _kiosk("Kiosk").Kiosk)
        without = product(
            name="Kiosk24", sys_vendor="Example Kiosk Works", product_sku="KIOSK-24", printer=None
        )

        declared = declared_tree(without)

        assert _names(declared) == ["bom-check", "vendor", "mpn"]
        assert "printer" not in {node.name for _, node in _places(declared)}

    def test_mpns_maps_the_shipped_system_part_number_to_the_suite_to_run(self) -> None:
        system = _kiosk("Bom").Bom.read().system

        assert _kiosk().mpns[system] is _kiosk("Kiosk24Printer").Kiosk24Printer


class TestWorkedExampleOnAUnitOfItsPartNumbers:
    """A unit that is what the part numbers say settles Pass, with the readings on the record."""

    async def test_every_node_passes_and_each_reading_is_its_claim_s_evidence(
        self, bench: _Bench
    ) -> None:
        _fit_the_part_numbers(bench.unit)

        result = await bench.run()

        assert result.state is State.PASS
        assert {node.state for _, node in _places(result.summary_tree)} == {State.PASS}
        # No claim passed on the stand-in's first-contact echo: the unit answered each.
        assert set(bench.answers.values()) == {0}
        tree = result.summary_tree
        printer = _find(tree, "printer", "usb-device")
        assert _find(tree, "vendor").evidence == {"dmi_value": "Example Kiosk Works"}
        assert _find(tree, "mpn").evidence == {"dmi_value": "KIOSK-24-PRINTER"}
        assert _find(printer, "present").evidence == {"enumerated_as": "1-2"}
        assert _find(printer, "details", "usb-id").evidence == {"reported_usb_id": "1234:80aa"}
        assert _find(printer, "details", "speed").evidence == {"negotiated_speed_mbps": 12}
        # The absence is on the record as the reading that was judged.
        assert _find(printer, "details", "driver").evidence == {"bound_driver": None}

    async def test_the_speed_is_also_a_measurement_a_station_can_trend(self, bench: _Bench) -> None:
        _fit_the_part_numbers(bench.unit)

        result = await bench.run()

        speed = _find(result.summary_tree, "printer", "usb-device", "details", "speed")
        assert speed.measurements is not None
        (taken,) = speed.measurements
        assert (taken["name"], taken["value"], taken["unit"]) == (
            "negotiated_speed_mbps",
            12,
            "Mbit/s",
        )

    async def test_the_hop_is_opened_once_by_the_root_for_the_unit_the_environment_names(
        self, bench: _Bench
    ) -> None:
        await _suite().run(env=bench.env)

        # One request for the whole tree: the printer below inherits the root's route.
        (request,) = bench.requests
        assert (request.host, request.username, request.port) == ("kiosk.lab", "operator", 2222)
        # An sshd refuses a session past the ten it grants a connection by default, so
        # the hop has to state a bound within that.
        assert request.max_sessions is not None
        assert request.max_sessions <= 10
        # The suite holds no credential and does not switch the host key check off.
        assert (request.password, request.private_key, request.private_key_path) == (
            None,
            None,
            None,
        )
        assert request.skip_host_verification is False
        assert bench.transport.connected is False

    @pytest.mark.parametrize(
        ("claim", "file", "shows", "received"),
        [
            (("vendor",), "class/dmi/id/sys_vendor", "Another Works", "Another Works"),
            (("mpn",), "class/dmi/id/product_sku", "KIOSK-27", "KIOSK-27"),
            (
                ("printer", "usb-device", "details", "usb-id"),
                "devices/usb1/1-2/idProduct",
                "80ab",
                "1234:80ab",
            ),
            (
                ("printer", "usb-device", "details", "speed"),
                "devices/usb1/1-2/speed",
                "480",
                "480 Mbit/s",
            ),
        ],
        ids=["vendor", "mpn", "usb-id", "speed"],
    )
    async def test_a_unit_that_differs_in_one_reading_fails_that_claim_and_no_other(
        self, bench: _Bench, claim: tuple[str, ...], file: str, shows: str, received: str
    ) -> None:
        """SKILL.md step 7: change one expectation and see that claim alone Fail."""
        _fit_the_part_numbers(bench.unit)
        (bench.unit / "sys" / file).write_text(f"{shows}\n", encoding="utf-8")

        result = await bench.run()

        failed = _find(result.summary_tree, *claim)
        assert _modelled_failure(failed).received == received
        assert [
            other.name
            for other in _claims(result.summary_tree)
            if other is not failed and other.state is not State.PASS
        ] == []

    async def test_a_low_speed_device_fails_the_speed_claim_as_a_mismatch_not_as_unread(
        self, bench: _Bench
    ) -> None:
        """The kernel prints 1.5 for a low-speed device: a rate, so a reading to be judged."""
        _fit_the_part_numbers(bench.unit)
        _write(bench.unit / "sys/devices/usb1/1-2", speed="1.5")

        result = await bench.run()

        speed = _find(result.summary_tree, "printer", "usb-device", "details", "speed")
        failure = _modelled_failure(speed)
        assert (failure.expected, failure.received) == ("12 Mbit/s", "1.5 Mbit/s")
        assert speed.evidence == {"negotiated_speed_mbps": 1.5}

    @pytest.mark.parametrize(("claim", "prefix"), [("speed", "12"), ("driver", "../drivers/")])
    async def test_a_truncated_answer_fails_as_unread_even_when_the_command_exited_zero(
        self, bench: _Bench, claim: str, prefix: str
    ) -> None:
        _fit_the_part_numbers(bench.unit)
        await bench.run()
        (command,) = [command for command in bench.answers if f"/{claim}" in command]
        # The prefix of "120" matches the expected speed. A link cut before its basename
        # looks like an unbound driver. Both would pass if the reader trusted the prefix.
        bench.transport.script(
            command, ExecResult(prefix, "", 0, truncated=True, captured_bytes=len(prefix))
        )

        result = await bench.run()

        row = _find(result.summary_tree, "printer", "usb-device", "details", claim)
        assert _modelled_failure(row).received == _NOT_READ
        assert row.evidence is None

    @pytest.mark.parametrize("shows", ["nan", "inf", "-inf", "full"])
    async def test_a_speed_attribute_that_holds_no_rate_fails_as_not_read(
        self, bench: _Bench, shows: str
    ) -> None:
        """``float`` takes the first three for numbers, and none is a rate a device ran at."""
        _fit_the_part_numbers(bench.unit)
        _write(bench.unit / "sys/devices/usb1/1-2", speed=shows)

        result = await bench.run()

        speed = _find(result.summary_tree, "printer", "usb-device", "details", "speed")
        failure = _modelled_failure(speed)
        assert failure.received == _NOT_READ
        assert "could not be read" in failure.fail_message

    async def test_a_reading_with_one_part_missing_fails_as_not_read(self, bench: _Bench) -> None:
        """SKILL.md: if any part of a reading is missing, the reading is ``None``."""
        _fit_the_part_numbers(bench.unit)
        (bench.unit / "sys/devices/usb1/1-2/idProduct").unlink()

        result = await bench.run()

        usb_id = _find(result.summary_tree, "printer", "usb-device", "details", "usb-id")
        assert _modelled_failure(usb_id).received == _NOT_READ

    async def test_an_empty_port_on_a_bus_that_was_searched_fails_as_empty_not_as_unread(
        self, bench: _Bench
    ) -> None:
        _fit_the_part_numbers(bench.unit)
        (_usb_bus(bench.unit) / "1-2").unlink()

        result = await bench.run()

        device = _find(result.summary_tree, "printer", "usb-device")
        present = _find(device, "present")
        assert _modelled_failure(present).received == "(empty)"
        assert present.evidence == {"enumerated_as": None}
        # The details would be readings of nothing, which is what the sequence is for.
        assert {claim.state for claim in _claims(_find(device, "details"))} == {None}


class TestWorkedExampleReaders:
    """Step 3's rule to quote every path, on a path the kiosk itself never sends."""

    async def test_a_path_the_shell_would_split_is_read_as_one_path(self, tmp_path: Path) -> None:
        directory = tmp_path / "station's unit"
        _write(directory, speed="12")
        (directory / "driver").symlink_to("../drivers/usblp")
        readers = _kiosk("readers")

        assert await readers.read_text(TestUtils(), str(directory / "speed")) == "12"
        assert await readers.read_number(TestUtils(), str(directory / "speed")) == 12
        assert await readers.read_optional_link_name(TestUtils(), str(directory), "driver") == (
            "usblp"
        )


class TestWorkedExampleOnAUnitThatAnswersNothing:
    """A unit that was reached and failed every read passes no claim that takes a reading."""

    async def test_every_reading_that_ran_failed_as_not_read_and_only_bom_checks_passed(
        self, bench: _Bench
    ) -> None:
        result = await bench.run()

        assert result.state is State.FAIL
        assert bench.answers
        assert 0 not in bench.answers.values()
        assert _states(result.summary_tree) == {
            "Kiosk24Printer/bom-check": State.PASS,
            "Kiosk24Printer/vendor": State.FAIL,
            "Kiosk24Printer/mpn": State.FAIL,
            "Kiosk24Printer/printer/printer/bom-check": State.PASS,
            "Kiosk24Printer/printer/printer/usb-device/present": State.FAIL,
            # Behind `present` in the sequence, so not run here; each is re-run alone below.
            "Kiosk24Printer/printer/printer/usb-device/details/usb-id": None,
            "Kiosk24Printer/printer/printer/usb-device/details/speed": None,
            "Kiosk24Printer/printer/printer/usb-device/details/driver": None,
        }
        for claim in _claims(result.summary_tree):
            if claim.state is State.FAIL:
                assert _modelled_failure(claim).received == _NOT_READ, claim.name
            if claim.state is State.PASS:
                # A bom-check holds two things the constructor was given: it reads no unit.
                assert not claim.evidence_declared, claim.name

    async def test_every_reading_claim_re_run_alone_fails_as_not_read(self, bench: _Bench) -> None:
        """Alone, a claim has no gate before it: it has to know by itself that nothing answered."""
        readings = [
            place
            for place, claim in _places(declared_tree(_suite()))
            if claim.type is NodeType.TEST and claim.evidence_declared
        ]
        # Every claim but the two bom-checks: a walk that found none would prove nothing.
        assert len(readings) == 6

        for place in readings:
            result = await bench.run(subtree=place)

            *_, alone = _path_to(result.summary_tree, place)
            assert _modelled_failure(alone).received == _NOT_READ, alone.name
            assert "could not be read" in _modelled_failure(alone).fail_message, alone.name
            ran = [claim for claim in _claims(result.summary_tree) if claim.state is not None]
            assert ran == [alone], alone.name
        assert 0 not in bench.answers.values()


class TestWorkedExampleDriverReRunAlone:
    """The claim whose expected answer is an absence, run at the place SKILL.md prints.

    Nothing bound is what this printer expects, and it is also what an unreachable
    interface looks like to a reader that does not check. Run through the printed
    ``subtree=``, the claim has no ``present`` before it.
    """

    async def _driver_alone(self, bench: _Bench) -> SummaryTreeNode:
        place = _printed_subtree()
        result = await bench.run(subtree=place)
        *_, driver = _path_to(result.summary_tree, place)
        ran = [claim for claim in _claims(result.summary_tree) if claim.state is not None]
        assert ran == [driver]
        return driver

    async def test_an_interface_that_cannot_be_searched_fails_as_not_read(
        self, bench: _Bench
    ) -> None:
        driver = await self._driver_alone(bench)

        failure = _modelled_failure(driver)
        assert "could not be read" in failure.fail_message
        assert (failure.expected, failure.received) == ("(no driver bound)", _NOT_READ)

    async def test_an_entry_that_is_not_a_link_fails_as_not_read(self, bench: _Bench) -> None:
        _write(_usb_bus(bench.unit) / "1-2:1.0", driver="usblp")

        driver = await self._driver_alone(bench)

        assert _modelled_failure(driver).received == _NOT_READ

    async def test_an_interface_reached_and_holding_no_link_passes_with_no_driver_as_the_reading(
        self, bench: _Bench
    ) -> None:
        (_usb_bus(bench.unit) / "1-2:1.0").mkdir()

        driver = await self._driver_alone(bench)

        assert driver.state is State.PASS
        assert driver.evidence == {"bound_driver": None}

    async def test_a_bound_driver_fails_where_none_is_expected(self, bench: _Bench) -> None:
        interface = _usb_bus(bench.unit) / "1-2:1.0"
        interface.mkdir()
        (interface / "driver").symlink_to("../../../../bus/usb/drivers/usblp")

        driver = await self._driver_alone(bench)

        failure = _modelled_failure(driver)
        assert (failure.expected, failure.received) == ("(no driver bound)", "usblp")
        assert driver.evidence == {"bound_driver": "usblp"}


class TestWorkedExampleBom:
    """The shopfloor's answer is read once, and each part holds its own line to what it is."""

    async def test_an_answer_listing_another_printer_fails_the_printer_s_bom_check_alone(
        self, bench: _Bench, kiosk: Path
    ) -> None:
        answer = kiosk / "shopfloor_bom.json"
        shipped = json.loads(answer.read_text(encoding="utf-8"))
        answer.write_text(json.dumps({**shipped, "printer": ["THERMAL-58MM"]}), encoding="utf-8")
        _fit_the_part_numbers(bench.unit)

        result = await bench.run()

        failure = _modelled_failure(_find(result.summary_tree, "printer", "bom-check"))
        assert (failure.expected, failure.received) == (["THERMAL-80MM"], ["THERMAL-58MM"])
        # The BOM does not choose what is judged: the fitted printer still passes as itself.
        assert [
            name for name, state in _states(result.summary_tree).items() if state is not State.PASS
        ] == ["Kiosk24Printer/printer/printer/bom-check"]

    async def test_an_answer_for_another_system_fails_the_system_s_bom_check_alone(
        self, bench: _Bench, kiosk: Path
    ) -> None:
        answer = kiosk / "shopfloor_bom.json"
        shipped = json.loads(answer.read_text(encoding="utf-8"))
        answer.write_text(json.dumps({**shipped, "system": "KIOSK-27"}), encoding="utf-8")
        _fit_the_part_numbers(bench.unit)

        result = await bench.run()

        failure = _modelled_failure(_find(result.summary_tree, "bom-check"))
        assert (failure.expected, failure.received) == ("KIOSK-24-PRINTER", "KIOSK-27")
        # The unit is still judged as the system part number the suite is for.
        assert [
            name for name, state in _states(result.summary_tree).items() if state is not State.PASS
        ] == ["Kiosk24Printer/bom-check"]

    @pytest.mark.parametrize(
        ("answer", "complaint"),
        [
            ("not json", "could not be read"),
            ('["KIOSK-24-PRINTER"]', "is a JSON object"),
            ('{"printer": "THERMAL-80MM"}', "system must be one part number"),
            ('{"system": "KIOSK-24-PRINTER", "printer": 80}', "printer must be a part number"),
        ],
    )
    def test_an_answer_that_is_not_a_bill_of_materials_refuses_construction(
        self, kiosk: Path, answer: str, complaint: str
    ) -> None:
        """No suite exists for it, so ``hilt run`` reports a unit that was not tested."""
        malformed = kiosk / "shopfloor_bom.json"
        malformed.write_text(answer, encoding="utf-8")

        with pytest.raises(ValueError, match=complaint) as refusal:
            _suite()

        assert str(malformed) in str(refusal.value)

    def test_an_answer_that_is_missing_refuses_construction(self, kiosk: Path) -> None:
        missing = kiosk / "shopfloor_bom.json"
        missing.unlink()

        with pytest.raises(ValueError, match="could not be read") as refusal:
            _suite()

        assert str(missing) in str(refusal.value)


class TestWorkedExampleTarget:
    """Which unit is the station's to say: a target it left short is a Fail before any claim.

    Each test has the bench, though none should reach it: a suite that went on with a
    default of its own would then open its hop on the stand-in, not on the network.
    """

    @pytest.mark.parametrize(
        ("target", "named"),
        [
            ({}, "DUT_HOST"),
            ({"DUT_HOST": "kiosk.lab"}, "DUT_USER"),
            ({**_TARGET, "DUT_PORT": "nope"}, "DUT_PORT"),
        ],
        ids=["no-host", "no-user", "garbage-port"],
    )
    async def test_a_target_the_station_left_incomplete_fails_in_configure_naming_the_variable(
        self, bench: _Bench, target: dict[str, str], named: str
    ) -> None:
        env = {"HILT_ARTIFACT_ROOT": bench.env["HILT_ARTIFACT_ROOT"], **target}

        result = await _suite().run(env=env)

        assert result.state is State.FAIL
        assert isinstance(result.failure, TestFailure)
        assert "did not reach a testable state" in result.failure.fail_message
        assert named in result.failure.fail_message
        assert bench.requests == []
        assert {node.state for _, node in _places(result.summary_tree)} == {None}

    async def test_an_unreachable_unit_fails_in_configure_and_no_claim_runs(
        self, bench: _Bench
    ) -> None:
        """Left to escape, the transport's error would be recorded as a fault in the suite."""
        bench.transport.fail_next_connect(ConnectionError("peer unreachable"))

        result = await _suite().run(env=bench.env)

        assert result.state is State.FAIL
        assert isinstance(result.failure, TestFailure)
        assert result.failure.is_bug is False
        assert "SSH connect to operator@kiosk.lab:2222 failed" in result.failure.fail_message
        assert "peer unreachable" in result.failure.fail_message
        assert bench.transport.commands == ()
        assert {node.state for _, node in _places(result.summary_tree)} == {None}


class _Declared(NamedTuple):
    """What step 7's declared-tree command left: its exit status and its two streams."""

    status: int
    record: str
    said: str


class TestTheCommandsStepSevenPrints:
    """Step 7's shell block run as printed: all of it but the two checks of the package.

    An author pastes these lines, so each is taken from the page with its environment
    words and its arguments, and the two programs are run as the text they are.
    """

    @pytest.fixture
    def declared(
        self, bench: _Bench, kiosk: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> _Declared:
        """Run the declared-tree command on a station whose environment names a target.

        Leaving the target unset is then the command's own doing. The bench is here so
        that a command which lost that word would reach the stand-in, not the network.
        """
        for variable, value in _TARGET.items():
            monkeypatch.setenv(variable, value)
        command = _printed_command(">")
        program, *arguments = _enter(command[: command.index(">")], monkeypatch, kiosk.parent)
        assert program == "hilt"
        # Relative to the holding directory the step runs from; without it nothing loads.
        assert os.environ.get("PYTHONPATH") == "."
        # The reader's /tmp is not this gate's to write to.
        arguments[arguments.index("--artifact-root") + 1] = str(tmp_path / "artifacts")
        out, err = io.StringIO(), io.StringIO()

        status = HiltCommand(stdout=out, stderr=err).run(arguments)

        return _Declared(status, out.getvalue(), err.getvalue())

    @pytest.fixture
    def alone(
        self,
        bench: _Bench,
        kiosk: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> Callable[[], list[str]]:
        """Step 7's line for one node with no terminal: call it for the rows it prints.

        Its program is run in this process, where the stand-in is, in the environment
        the line gives. As with ``_Bench.run``, a run that sent a command the unit had
        not answered yet was a run against nothing, and its rows are thrown away.
        """
        # The line names a host and a login and no port. One left in the gate's own
        # environment, as a bench developer's shell has it, would be taken for the line's.
        monkeypatch.delenv("DUT_PORT", raising=False)
        program, flag, snippet = _enter(
            _printed_command("-c", lacks="<"), monkeypatch, kiosk.parent
        )
        assert (program, flag) == ("python", "-c")
        assert os.environ.get("PYTHONPATH") == "."

        def rows() -> list[str]:
            for _ in range(_MOST_RUNS_TO_LEARN_A_SUITE):
                exec(compile(snippet, "SKILL.md step 7", "exec"), {})
                printed = capsys.readouterr().out.splitlines()
                if not asyncio.run(bench.learn()):
                    return printed
            pytest.fail(
                f"the line still sent new commands after {_MOST_RUNS_TO_LEARN_A_SUITE} runs"
            )

        return rows

    def test_the_declared_tree_command_exits_1_naming_the_variable_and_runs_no_node(
        self, declared: _Declared, bench: _Bench
    ) -> None:
        """A suite the runner could not load, construct, or compose exits 3.

        This one exits 1, from ``configure``, with no unit touched.
        """
        assert declared.status == EXIT_FAIL
        assert "hilt run: Kiosk24Printer: Fail" in declared.said
        assert "DUT_HOST" in declared.said
        assert bench.requests == []
        root = json.loads(declared.record)["summary_tree"]
        assert (root["type"], root["name"], root["state"]) == ("suite", "Kiosk24Printer", "Fail")
        # A component is a `suite` row with its composition as the one row under it.
        (composition,) = root["children"]
        assert (composition["type"], composition["name"]) == ("parallel", "Kiosk24Printer")
        below = [composition]
        for node in below:
            below.extend(node["children"])
        assert len(below) == len(list(_places(declared_tree(_suite()))))
        assert {node["state"] for node in below} == {None}

    def test_the_tree_printer_ends_every_row_with_the_place_subtree_takes(
        self, declared: _Declared, kiosk: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reads, writes = _printed_command("<"), _printed_command(">")
        program, flag, printer = _enter(reads[: reads.index("<")], monkeypatch, kiosk.parent)
        assert (program, flag) == ("python", "-c")
        # It is fed the file the declared-tree command wrote.
        assert reads[reads.index("<") + 1] == writes[writes.index(">") + 1]

        shown = subprocess.run(
            [sys.executable, "-c", printer],
            input=declared.record,
            check=False,
            capture_output=True,
            text=True,
        )

        assert shown.returncode == 0, shown.stderr
        tree = declared_tree(_suite())
        rows = [row.split(maxsplit=3) for row in shown.stdout.splitlines()]
        # Only the root ran, and it Failed in `configure`; a place is printed as a tuple.
        assert rows == [
            [str(node.type), node.name, "None" if place else str(State.FAIL), str(place)]
            for place, node in [((), tree), *_places(tree)]
        ]
        # The row an author takes the place from to re-run the driver claim alone.
        (driver,) = [row for row in rows if row[:2] == ["test", "driver"]]
        assert driver[3] == str(_printed_subtree())

    def test_every_command_the_block_prints_is_one_this_gate_takes_from_it(self) -> None:
        """A line added to step 7 is pasted like the rest, so it is taken up here or this fails."""
        assert _printed_commands() == [
            _printed_command("hilt-check"),
            _printed_command("pyright"),
            _printed_command(">"),
            _printed_command("<"),
            _printed_command("run", lacks=">"),
            _printed_command("inspect"),
            _printed_command("-c", lacks="<"),
        ]

    def test_the_command_against_a_unit_exits_0_on_a_unit_of_its_part_numbers(
        self, bench: _Bench, kiosk: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _fit_the_part_numbers(bench.unit)
        program, *arguments = _enter(_printed_command("run", lacks=">"), monkeypatch, kiosk.parent)
        assert program == "hilt"
        assert os.environ.get("PYTHONPATH") == "."

        # As with ``_Bench.run``: a run that sent a command the unit had not answered yet
        # was a run against nothing, and its exit status is thrown away.
        for _ in range(_MOST_RUNS_TO_LEARN_A_SUITE):
            said = io.StringIO()
            status = HiltCommand(stdout=io.StringIO(), stderr=said).run(arguments)
            if not asyncio.run(bench.learn()):
                break
        else:
            pytest.fail(
                f"the command still sent new commands after {_MOST_RUNS_TO_LEARN_A_SUITE} runs"
            )

        assert status == EXIT_PASS, said.getvalue()
        assert "hilt run: Kiosk24Printer: Pass" in said.getvalue()
        assert set(bench.answers.values()) == {0}

    def test_the_inspect_command_with_no_saved_run_exits_3_saying_there_is_none(
        self, kiosk: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Step 7 says so of exit 3; a line the runner could not parse exits 3 in other words."""
        program, *arguments = _enter(_printed_command("inspect"), monkeypatch, kiosk.parent)
        assert program == "hilt"
        # Re-Run loads the suite in the Inspector's own process, from the holding directory.
        assert os.environ.get("PYTHONPATH") == "."
        said = io.StringIO()

        status = HiltCommand(stdout=io.StringIO(), stderr=said).run(arguments)

        assert status == EXIT_USAGE
        assert "no saved run under" in said.getvalue()

    def test_one_node_alone_on_an_interface_with_no_link_prints_the_driver_s_own_row_with_pass(
        self, alone: Callable[[], list[str]], bench: _Bench
    ) -> None:
        (_usb_bus(bench.unit) / "1-2:1.0").mkdir()

        assert alone() == [f"driver {State.PASS} None"]
        # The hop went to the unit the line names; it gives no port, so the default one.
        assert {(request.host, request.username, request.port) for request in bench.requests} == {
            (os.environ["DUT_HOST"], os.environ["DUT_USER"], 22)
        }

    def test_one_node_alone_on_an_interface_that_cannot_be_searched_prints_not_read(
        self, alone: Callable[[], list[str]]
    ) -> None:
        """What step 7 tells the author to look for has to be on the line that is printed."""
        (row,) = alone()

        assert row.startswith(f"driver {State.FAIL} ")
        assert _NOT_READ in row

    def test_one_node_alone_with_the_unit_unreachable_prints_the_root_s_row_and_its_failure(
        self, alone: Callable[[], list[str]], bench: _Bench
    ) -> None:
        """No claim ran, so no row is the claim's. Silence, or a bare state, would not say why."""
        bench.transport.fail_next_connect(ConnectionError("peer unreachable"))

        (row,) = alone()

        assert row.startswith(f"Kiosk24Printer {State.FAIL} ")
        assert "SSH connect" in row
        assert "peer unreachable" in row
        assert bench.transport.commands == ()

    def test_one_node_alone_with_no_target_prints_the_root_s_row_naming_the_variable(
        self, alone: Callable[[], list[str]], bench: _Bench, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("DUT_HOST")

        (row,) = alone()

        assert row.startswith(f"Kiosk24Printer {State.FAIL} ")
        assert "DUT_HOST" in row
        assert bench.requests == []


# The least a reader adds to "the owner of a part fitted more than once" to run it: the
# imports, the fitted part with the property its owner reads, the protocol the owner's
# constructor names, and two part numbers. The fan's one claim is a stand-in so that the
# part composes: what a fan reads off a unit is not what the fragment teaches.
_BEFORE_THE_OWNER = '''\
"""The fans of a product: one owner for their BOM line, one node for each bay."""

from collections.abc import Sequence
from typing import Protocol, TypedDict

from hilt import PASS, TestComponent, TestFailure, TestUtils, Verdict


class Fan(TestComponent):
    """One fitted fan. Its owner reads its part number; it takes no BOM line."""

    def __init__(self, *, name: str, bay: str, part_number: str) -> None:
        super().__init__(name=name)
        self._bay = bay
        self._part_number = part_number

    @property
    def part_number(self) -> str:
        return self._part_number

    def build_suite(self) -> TestComponent:
        return self.parallel([self.test("fitted", self._fitted)])

    async def _fitted(self, utils: TestUtils) -> Verdict:
        if self._bay:
            return PASS
        raise TestFailure("the fan was given no bay")


class FanPartNumber(Protocol):
    def __call__(self, *, name: str, bay: str) -> Fan: ...


'''
_AFTER_THE_OWNER = """


class Fan40mm(Fan):
    def __init__(self, *, name: str, bay: str) -> None:
        super().__init__(name=name, bay=bay, part_number="FAN-40MM")


class Fan60mm(Fan):
    def __init__(self, *, name: str, bay: str) -> None:
        super().__init__(name=name, bay=bay, part_number="FAN-60MM")
"""
_FITTED = ["FAN-40MM", "FAN-60MM"]
# The least a reader adds to "the generic part-number protocol" to use it: the import it
# leaves out, a part that takes only its name and its BOM line, and an owner that builds it.
_BEFORE_THE_PROTOCOL = """\
from typing import Protocol


"""
_A_PART_BUILT_THROUGH_IT = """

class Firmware:
    def __init__(self, *, name: str, bom_mpns: list[str]) -> None:
        self.name = name
        self.bom_mpns = bom_mpns


def build(firmware: PartNumber[Firmware]) -> Firmware:
    return firmware(name="firmware", bom_mpns=["FW-1"])


built = build(Firmware)
"""
# A part its owner must hand a place: step 4 says this one declares a protocol of its own.
_A_PART_THAT_TAKES_A_PLACE = """

class Fan:
    def __init__(self, *, name: str, bom_mpns: list[str], bay: str) -> None:
        self.name = name


refused: PartNumber[Fan] = Fan
"""


class TestTheFragmentsTheSkillMarks:
    """The marker excuses a fence from the docs gate, so here it has to mean the fence is held."""

    def test_every_fragment_either_file_marks_is_one_this_gate_completes(self) -> None:
        """A fragment added to the skill is pasted like these: completed below, or this fails."""
        marked = [
            name
            for file in ("SKILL.md", "worked-example.md")
            for name in _MARKED.findall(_text(file))
        ]

        assert marked == [
            "the generic part-number protocol",
            "the owner of a part fitted more than once",
        ]


class TestTheOwnerOfAPartFittedMoreThanOnce:
    """Step 4's fragment for a repeated part, completed with the least it leaves out, and run.

    The kiosk has no such part, so the worked example cannot hold this text. It is
    taken from SKILL.md by its marker and made a package of its own.
    """

    @pytest.fixture
    def fans(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
        """The completed fragment as ``fans/Fans.py``, importable from its holding directory."""
        holding = tmp_path / "fitted"
        module = holding / "fans" / "Fans.py"
        module.parent.mkdir(parents=True)
        # A package with a file of its own, as the kiosk's are. One without has no origin
        # to be found by when the test ends, and would stay loaded for the tests after it.
        (module.parent / "__init__.py").write_text("", encoding="utf-8")
        owner = _fragment("the owner of a part fitted more than once")
        module.write_text(_BEFORE_THE_OWNER + owner + _AFTER_THE_OWNER, encoding="utf-8")
        with _on_the_import_path(holding, monkeypatch):
            yield module.parent

    def _owner(
        self, bom_mpns: list[str], *, bays: Sequence[str] = ("rear", "top")
    ) -> TestComponent:
        """The owner as a product would build it: the line, a class for each fan, the bays.

        The larger fan is named first, so the order they are fitted in is not the
        order a sorted line lists them in.
        """
        module: Any = importlib.import_module("fans.Fans")
        return cast(
            "TestComponent",
            module.Fans(
                name="chassis-fans",
                bom_mpns=bom_mpns,
                fans=[module.Fan60mm, module.Fan40mm],
                bays=bays,
            ),
        )

    def test_hilt_check_finds_nothing_in_the_completed_fragment(self, fans: Path) -> None:
        report = SuiteChecker(RuleRegistry.discover()).check([fans])

        assert report.errors == ()
        assert [f"{v.path}:{v.line} {v.code} {v.message}" for v in report.violations] == []

    def test_the_completed_fragment_passes_the_strict_type_check(self, fans: Path) -> None:
        result = _type_check(fans.parent, fans.name)

        assert result.returncode == 0, result.stdout + result.stderr

    @pytest.mark.parametrize("bays", [("rear",), ("rear", "top", "side")], ids=["few", "many"])
    def test_a_count_of_fans_that_is_not_the_count_of_bays_refuses_construction_naming_the_owner(
        self, fans: Path, bays: tuple[str, ...]
    ) -> None:
        """In the owner's words, before any unit: ``zip`` alone would not say whose fans."""
        with pytest.raises(ValueError, match="chassis-fans") as refusal:
            self._owner(_FITTED, bays=bays)

        # Both counts are in it, so the author sees which of the two lists is short.
        assert set(re.findall(r"\d+", str(refusal.value))) == {"2", str(len(bays))}

    def test_the_owner_declares_its_one_bom_check_then_a_node_for_each_bay(
        self, fans: Path
    ) -> None:
        declared = declared_tree(self._owner(_FITTED))

        assert _names(declared) == ["bom-check", "bay-0", "bay-1"]
        # A fitted part has no bom-check of its own: a line of two never equals one part.
        assert [claim.name for claim in _claims(declared)].count("bom-check") == 1

    @pytest.mark.parametrize("listed", [_FITTED, _FITTED[::-1]], ids=["sorted", "as-fitted"])
    async def test_a_line_that_lists_the_fitted_fans_passes_in_any_order(
        self, fans: Path, tmp_path: Path, listed: list[str]
    ) -> None:
        owner = self._owner(listed)

        result = await owner.run(env={"HILT_ARTIFACT_ROOT": str(tmp_path / "artifacts")})

        assert result.state is State.PASS
        assert {node.state for _, node in _places(result.summary_tree)} == {State.PASS}

    @pytest.mark.parametrize(
        "listed",
        [
            ["FAN-40MM", "FAN-80MM"],
            ["FAN-40MM", "FAN-60MM", "FAN-60MM"],
            ["FAN-60MM"],
        ],
        ids=["one-wrong", "one-too-many", "one-too-few"],
    )
    async def test_a_line_that_is_not_the_fitted_fans_fails_the_one_bom_check_and_nothing_else(
        self, fans: Path, tmp_path: Path, listed: list[str]
    ) -> None:
        owner = self._owner(listed)

        result = await owner.run(env={"HILT_ARTIFACT_ROOT": str(tmp_path / "artifacts")})

        failure = _modelled_failure(_find(result.summary_tree, "bom-check"))
        assert (failure.expected, failure.received) == (_FITTED, sorted(listed))
        assert [
            name for name, state in _states(result.summary_tree).items() if state is not State.PASS
        ] == ["chassis-fans/bom-check"]


class TestTheGenericPartNumberProtocol:
    """Step 4's other fragment, completed with the least it leaves out and type-checked.

    Two lines, and every part that takes only a name and a BOM line is typed by them.
    """

    def _module(self, tmp_path: Path, *after: str) -> Path:
        """The completed fragment as ``parts/PartNumber.py``; returns its holding directory."""
        holding = tmp_path / "generic"
        module = holding / "parts" / "PartNumber.py"
        module.parent.mkdir(parents=True)
        fragment = _fragment("the generic part-number protocol")
        module.write_text(_BEFORE_THE_PROTOCOL + fragment + "".join(after), encoding="utf-8")
        return holding

    def test_a_part_that_takes_its_name_and_its_bom_line_is_built_through_it(
        self, tmp_path: Path
    ) -> None:
        holding = self._module(tmp_path, _A_PART_BUILT_THROUGH_IT)

        result = _type_check(holding, "parts")

        assert result.returncode == 0, result.stdout + result.stderr

    def test_a_part_that_takes_a_place_as_well_is_refused_by_the_type_check(
        self, tmp_path: Path
    ) -> None:
        holding = self._module(tmp_path, _A_PART_BUILT_THROUGH_IT, _A_PART_THAT_TAKES_A_PLACE)

        result = _type_check(holding, "parts")

        assert result.returncode == 1, result.stdout + result.stderr
        assert "bay" in result.stdout
