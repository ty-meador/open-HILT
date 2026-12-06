"""``hilt run``: discovery, selection, construction, exit codes, and the records.

The exit status is the station contract (``docs/hilt-run.md``): 0 Pass, 1 Fail,
2 Aborted, 3 usage error. Every path that can end in 3 is pinned here with the
message the developer reads, so the runner tells them the fix rather than a traceback.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from textwrap import dedent
from xml.etree.ElementTree import fromstring

import pytest

from hilt.cli import (
    EXIT_ABORTED,
    EXIT_FAIL,
    EXIT_PASS,
    EXIT_USAGE,
    HiltCommand,
    SuiteLoader,
    UsageError,
    main,
)
from hilt.errors import FrameworkContractViolation

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"

_PASSING = '''
from hilt import PASS, TestComponent, TestFailure, TestUtils, Verdict


class Passing(TestComponent):
    """One claim that holds."""

    def build_suite(self) -> TestComponent:
        return self.test("claim", self._claim)

    async def _claim(self, ctx: object, utils: TestUtils) -> Verdict:
        utils.logger.info("claim observed")
        if utils.env is not None:
            return PASS
        raise TestFailure("no environment", "a mapping", "(none)")
'''

_FAILING = '''
from hilt import PASS, TestComponent, TestFailure, TestUtils, Verdict


class Failing(TestComponent):
    """One claim that does not hold."""

    def build_suite(self) -> TestComponent:
        return self.test("claim", self._claim)

    async def _claim(self, ctx: object, utils: TestUtils) -> Verdict:
        if utils.env is None:
            return PASS
        raise TestFailure("rail low", ">= 11.5 V", "3.2 V")
'''

_ABORTING = '''
import asyncio

from hilt import PASS, TestComponent, TestFailure, TestUtils, Verdict


class Aborting(TestComponent):
    """A root budget that expires before the claim can settle."""

    def __init__(self, *, name: str) -> None:
        super().__init__(name=name, abort_after=0.05)

    def build_suite(self) -> TestComponent:
        return self.test("claim", self._claim)

    async def _claim(self, ctx: object, utils: TestUtils) -> Verdict:
        await asyncio.sleep(30)
        if utils.env is not None:
            return PASS
        raise TestFailure("unreachable", "", "")
'''

_TWO_SUITES = '''
from hilt import PASS, TestComponent, TestFailure, TestUtils, Verdict


class First(TestComponent):
    """The first of two."""

    def build_suite(self) -> TestComponent:
        return self.test("claim", self._claim)

    async def _claim(self, ctx: object, utils: TestUtils) -> Verdict:
        if utils.env is not None:
            return PASS
        raise TestFailure("no environment", "a mapping", "(none)")


class Second(First):
    """The second of two."""
'''

_TWO_SUITES_WITH_DEFAULT = _TWO_SUITES + "\n__suite__ = Second\n"

_RE_EXPORTING_STATION = """
from station_suites import Second

__suite__ = Second
"""

_NO_SUITES = '''
class NotASuite:
    """A module with nothing to run."""
'''

_REQUIRES_ARGUMENTS = '''
from hilt import PASS, TestComponent, TestFailure, TestUtils, Verdict


class NeedsHost(TestComponent):
    """A constructor the runner cannot satisfy from the name alone."""

    def __init__(self, *, name: str, host: str) -> None:
        super().__init__(name=name)
        self._host = host

    def build_suite(self) -> TestComponent:
        return self.test("claim", self._claim)

    async def _claim(self, ctx: object, utils: TestUtils) -> Verdict:
        if self._host:
            return PASS
        raise TestFailure("no host", "a host", "(empty)")
'''

_MALFORMED_DECLARATION = '''
from pathlib import Path

from hilt import TestComponent, TestUtils


class Malformed(TestComponent):
    """A class that imports and constructs, and declares a stage with no tests in it."""

    async def configure(self, utils: TestUtils) -> dict[str, object]:
        Path(__file__).with_name("configured").touch()
        return {}

    def build_suite(self) -> TestComponent:
        return self.sequence("stage", [])
'''

_RAISING_DECLARATION = '''
from hilt import TestComponent


def table() -> TestComponent:
    raise ValueError("composition table is malformed")


class Raising(TestComponent):
    """A declaration whose helper raises something the framework never named."""

    def build_suite(self) -> TestComponent:
        return table()
'''

_TWO_LINE_REFUSAL = '''
from hilt import TestComponent


class TwoLines(TestComponent):
    """A declaration whose own error text carries a line break."""

    def build_suite(self) -> TestComponent:
        raise ValueError("missing settings\\nexpected a revision")
'''

_UNFINISHED_BRANCH = '''
from collections.abc import Mapping
from pathlib import Path

from hilt import PASS, TestComponent, TestUtils, Verdict


class Unfinished(TestComponent):
    """A suite that composes from ctx, with no ``return`` on the branch this unit takes."""

    async def configure(self, utils: TestUtils) -> dict[str, object]:
        Path(__file__).with_name("configured").touch()
        return {"revision": "b"}

    def build_suite(self, ctx: Mapping[str, object]) -> TestComponent:  # type: ignore[return]
        if ctx["revision"] == "a":
            return self.test("claim", self.claim)

    async def claim(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
        return PASS

    async def cleanup(self, ctx: Mapping[str, object], utils: TestUtils) -> None:
        Path(__file__).with_name("cleaned").touch()
'''

_COUNTED_REFUSAL = '''
from pathlib import Path

from hilt import TestComponent, TestUtils


class Counted(TestComponent):
    """A malformed declaration that records each time it is asked."""

    async def configure(self, utils: TestUtils) -> dict[str, object]:
        Path(__file__).with_name("configured").touch()
        return {}

    def build_suite(self) -> TestComponent:
        with Path(__file__).with_name("asked").open("a", encoding="utf-8") as asked:
            asked.write("asked\\n")
        return self.sequence("stage", [])
'''

_SECOND_ANSWER_DIFFERS = '''
from collections.abc import Mapping
from pathlib import Path

from hilt import PASS, TestComponent, TestUtils, Verdict


class Fickle(TestComponent):
    """A declaration that composes when first asked and raises when asked again."""

    async def configure(self, utils: TestUtils) -> dict[str, object]:
        Path(__file__).with_name("configured").touch()
        return {}

    def build_suite(self) -> TestComponent:
        asked = Path(__file__).with_name("asked")
        if asked.exists():
            raise ValueError("the table changed between calls")
        asked.touch()
        return self.test("claim", self.claim)

    async def claim(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
        return PASS
'''

_RETURNS_NOTHING = '''
from hilt import TestComponent


class Empty(TestComponent):
    """A declaration that hands back nothing."""

    def build_suite(self) -> TestComponent:  # type: ignore[return-value]
        return None
'''

_IMPORTS_A_SUITE = """
from examples.hello_world import HelloWorld

__all__ = ["HelloWorld"]
"""


def _write(tmp_path: Path, name: str, source: str) -> Path:
    path = tmp_path / name
    path.write_text(dedent(source), encoding="utf-8")
    return path


def _run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    status = HiltCommand(stdout=out, stderr=err).run(argv)
    return status, out.getvalue(), err.getvalue()


class TestExitStatus:
    """The three terminal states map onto three exit codes; nothing else does."""

    def test_pass_exits_zero_with_the_verdict_on_stderr(self, tmp_path: Path) -> None:
        suite = _write(tmp_path, "passing.py", _PASSING)

        status, out, err = _run("run", str(suite))

        assert status == EXIT_PASS
        assert out == ""
        assert "hilt run: Passing: Pass" in err

    def test_fail_exits_one_and_names_the_failure(self, tmp_path: Path) -> None:
        suite = _write(tmp_path, "failing.py", _FAILING)

        status, _, err = _run("run", str(suite))

        assert status == EXIT_FAIL
        assert "hilt run: Failing: Fail (TestFailure:" in err
        assert "rail low" in err

    def test_aborted_exits_two(self, tmp_path: Path) -> None:
        suite = _write(tmp_path, "aborting.py", _ABORTING)

        status, _, err = _run("run", str(suite))

        assert status == EXIT_ABORTED
        assert "hilt run: Aborting: Aborted" in err

    def test_exit_codes_are_distinct_and_usage_is_highest(self) -> None:
        assert (EXIT_PASS, EXIT_FAIL, EXIT_ABORTED, EXIT_USAGE) == (0, 1, 2, 3)

    def test_main_raises_system_exit_with_the_status(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        suite = _write(tmp_path, "failing.py", _FAILING)
        monkeypatch.setattr("sys.argv", ["hilt", "run", str(suite)])

        with pytest.raises(SystemExit) as exit_info:
            main()

        assert exit_info.value.code == EXIT_FAIL
        assert "hilt run: Failing: Fail" in capsys.readouterr().err


class TestRefusedComposition:
    """What the station is told depends on whether the bench was used (issues #171, #184).

    A traceback and exit 1 said "this unit Failed" for a unit no step had touched. A
    declaration refused before the run is a usage error. One refused after setup is a
    verdict, because by then there is a unit to account for.
    """

    def test_a_malformed_declared_suite_is_one_error_line_and_exit_three(
        self, tmp_path: Path
    ) -> None:
        suite = _write(tmp_path, "malformed.py", _MALFORMED_DECLARATION)
        root = tmp_path / "evidence"

        status, out, err = _run("run", str(suite), "--artifact-root", str(root))

        assert status == EXIT_USAGE
        assert out == ""
        # One line: which suite, which of its lines, what was wrong, and that nothing ran.
        assert err.count("\n") == 1
        assert err.startswith("hilt run: error: Malformed: ")
        assert f"{suite}:15" in err
        assert "a sequence must contain at least one child" in err
        assert "nothing ran and no evidence was written" in err
        assert "Traceback" not in err
        assert not (tmp_path / "configured").exists()
        assert not root.exists()

    def test_a_plain_exception_from_a_declaration_names_the_exception_and_the_line(
        self, tmp_path: Path
    ) -> None:
        suite = _write(tmp_path, "raising.py", _RAISING_DECLARATION)

        status, _, err = _run("run", str(suite), "--artifact-root", str(tmp_path / "evidence"))

        assert status == EXIT_USAGE
        assert err.count("\n") == 1
        # The line is the one in build_suite, not the helper's line that raised: the
        # declaration is what the author opens first.
        assert f"{suite}:13" in err
        assert "ValueError: composition table is malformed" in err

    def test_a_refusal_whose_text_spans_lines_is_still_one_error_line(self, tmp_path: Path) -> None:
        suite = _write(tmp_path, "two_lines.py", _TWO_LINE_REFUSAL)

        status, _, err = _run("run", str(suite), "--artifact-root", str(tmp_path / "evidence"))

        assert status == EXIT_USAGE
        # The author's text broke the line. A station script would have read the second
        # half as a diagnostic of its own, so the break is folded and both halves stay.
        assert err.count("\n") == 1
        assert "ValueError: missing settings expected a revision. " in err

    def test_a_framework_fault_while_composing_keeps_its_traceback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        suite = _write(tmp_path, "passing.py", _PASSING)

        def broken(_suite: object) -> object:
            raise FrameworkContractViolation("Passing", detail="the walk lost a node")

        monkeypatch.setattr("hilt.base._compose", broken)

        # The author cannot fix this one and the maintainers need the traceback, so it
        # is not folded into a usage line that tells the author to fix build_suite.
        with pytest.raises(FrameworkContractViolation, match="the walk lost a node"):
            _run("run", str(suite), "--artifact-root", str(tmp_path / "evidence"))

    def test_a_refused_declaration_was_composed_once_and_nothing_else_ran(
        self, tmp_path: Path
    ) -> None:
        suite = _write(tmp_path, "counted.py", _COUNTED_REFUSAL)
        root = tmp_path / "evidence"

        status, out, err = _run("run", str(suite), "--artifact-root", str(root))

        assert status == EXIT_USAGE
        assert (out, err.count("\n")) == ("", 1)
        # One walk refuses. A check of the command's own ahead of run() made two, and
        # only the first was translated.
        assert (tmp_path / "asked").read_text(encoding="utf-8") == "asked\n"
        assert not (tmp_path / "configured").exists()
        assert not root.exists()

    def test_a_declaration_that_raises_only_when_asked_again_is_a_verdict(
        self, tmp_path: Path
    ) -> None:
        suite = _write(tmp_path, "fickle.py", _SECOND_ANSWER_DIFFERS)
        root = tmp_path / "evidence"

        status, _, err = _run("run", str(suite), "--artifact-root", str(root))

        # It passed the walk at entry, so configure ran before it raised. The bench was
        # used, and that is a Fail with a record and not a traceback (issue #184).
        assert status == EXIT_FAIL
        assert "Traceback" not in err
        assert (tmp_path / "configured").exists()
        (record,) = root.rglob("result.json")
        assert json.loads(record.read_text(encoding="utf-8"))["failure"]["bug"] is True

    def test_a_declared_wrong_return_names_where_build_suite_is_defined(
        self, tmp_path: Path
    ) -> None:
        suite = _write(tmp_path, "empty.py", _RETURNS_NOTHING)

        status, _, err = _run("run", str(suite), "--artifact-root", str(tmp_path / "evidence"))

        assert status == EXIT_USAGE
        assert err.count("\n") == 1
        assert "build_suite() returned NoneType, not a component" in err
        # No line of the author's is on the stack once build_suite has returned, so
        # the refusal points at the definition instead of at nothing.
        assert f"build_suite is defined at {suite}:8" in err

    def test_a_composition_refused_after_setup_is_a_fail_with_the_record_written(
        self, tmp_path: Path
    ) -> None:
        suite = _write(tmp_path, "unfinished.py", _UNFINISHED_BRANCH)
        root = tmp_path / "evidence"

        status, _, err = _run("run", str(suite), "--artifact-root", str(root))

        assert status == EXIT_FAIL
        assert "hilt run: Unfinished: Fail (ContractViolation:" in err
        assert "build_suite() returned NoneType, not a component" in err
        assert f"build_suite is defined at {suite}:15" in err
        assert (tmp_path / "configured").exists()
        assert (tmp_path / "cleaned").exists()
        (record,) = root.rglob("result.json")
        failure = json.loads(record.read_text(encoding="utf-8"))["failure"]
        assert failure["bug"] is True
        assert failure["node"] == "Unfinished"


class TestUsageErrors:
    """Every way a run cannot start is exit 3 with the fix in the message."""

    def test_no_command_is_a_usage_error(self) -> None:
        status, _, err = _run()

        assert status == EXIT_USAGE
        assert "hilt: error:" in err
        assert "command" in err

    def test_argparse_never_exits_with_two(self) -> None:
        status, _, err = _run("run")

        assert status == EXIT_USAGE
        assert "TARGET" in err

    def test_help_exits_zero_through_argparse(self, capsys: pytest.CaptureFixture[str]) -> None:
        with pytest.raises(SystemExit) as exit_info:
            _run("run", "--help")

        assert exit_info.value.code == 0
        assert "--artifact-root" in capsys.readouterr().out

    def test_missing_file(self, tmp_path: Path) -> None:
        status, _, err = _run("run", str(tmp_path / "absent.py"))

        assert status == EXIT_USAGE
        assert "absent.py: no such file" in err

    def test_file_that_is_not_python(self, tmp_path: Path) -> None:
        path = _write(tmp_path, "notes.txt", "not a suite\n")

        status, _, err = _run("run", str(path))

        assert status == EXIT_USAGE
        assert "not an importable Python file" in err

    def test_file_that_fails_to_import_names_the_exception(self, tmp_path: Path) -> None:
        path = _write(tmp_path, "broken.py", "class Broken(\n")

        status, _, err = _run("run", str(path))

        assert status == EXIT_USAGE
        assert "broken.py: SyntaxError:" in err

    def test_unknown_module_name(self) -> None:
        status, _, err = _run("run", "no_such_module_anywhere")

        assert status == EXIT_USAGE
        assert "no_such_module_anywhere" in err
        assert "importable module name" in err

    def test_module_that_fails_to_import_names_the_exception(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write(tmp_path, "explodes_on_import.py", "raise RuntimeError('boom at import')\n")
        monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])

        status, _, err = _run("run", "explodes_on_import")

        assert status == EXIT_USAGE
        assert "explodes_on_import: RuntimeError: boom at import" in err

    def test_empty_source_before_selector(self) -> None:
        status, _, err = _run("run", "::Passing")

        assert status == EXIT_USAGE
        assert "must precede '::'" in err

    def test_module_with_no_suite(self, tmp_path: Path) -> None:
        path = _write(tmp_path, "empty.py", _NO_SUITES)

        status, _, err = _run("run", str(path))

        assert status == EXIT_USAGE
        assert "defines no TestComponent subclass" in err

    def test_module_with_two_suites_needs_a_selector(self, tmp_path: Path) -> None:
        path = _write(tmp_path, "pair.py", _TWO_SUITES)

        status, _, err = _run("run", str(path))

        assert status == EXIT_USAGE
        assert "defines 2 suites (First, Second)" in err
        assert f"{path}::SuiteClass" in err

    def test_selector_naming_an_absent_class(self, tmp_path: Path) -> None:
        path = _write(tmp_path, "pair.py", _TWO_SUITES)

        status, _, err = _run("run", f"{path}::Third")

        assert status == EXIT_USAGE
        assert "no TestComponent subclass named 'Third'; name one of: First, Second" in err

    def test_suite_needing_constructor_arguments(self, tmp_path: Path) -> None:
        path = _write(tmp_path, "needs_host.py", _REQUIRES_ARGUMENTS)

        status, _, err = _run("run", str(path))

        assert status == EXIT_USAGE
        assert "NeedsHost cannot be constructed from its name alone" in err
        assert "give every other __init__ parameter a default" in err

    def test_contract_violation_at_construction_is_a_usage_error(self, tmp_path: Path) -> None:
        source = _PASSING.replace(
            "class Passing(TestComponent):",
            "class Passing(TestComponent):\n"
            "    def __init__(self, *, name: str) -> None:\n"
            "        super().__init__(name=name, fail_after=1, abort_after=1)\n",
        )
        path = _write(tmp_path, "double_budget.py", source)

        status, _, err = _run("run", str(path))

        assert status == EXIT_USAGE
        assert "hilt run: error: Passing:" in err

    def test_a_usage_error_is_one_line_whatever_text_it_carries(self, tmp_path: Path) -> None:
        # The fold is made where the line is written, so it holds for text no refusal
        # composed: here a constructor's own complaint, with a blank line and an indent.
        source = _PASSING.replace(
            "class Passing(TestComponent):",
            "class Passing(TestComponent):\n"
            "    def __init__(self, *, name: str) -> None:\n"
            '        raise TypeError("rack table missing\\n\\n  give a rack")\n',
        )
        path = _write(tmp_path, "two_line_complaint.py", source)

        status, _, err = _run("run", str(path))

        assert status == EXIT_USAGE
        assert err.count("\n") == 1
        assert "(rack table missing give a rack)" in err


class TestSelection:
    """Which class runs, from the file or module and the optional ``::SuiteClass``."""

    def test_selector_picks_one_of_several(self, tmp_path: Path) -> None:
        path = _write(tmp_path, "pair.py", _TWO_SUITES)

        status, _, err = _run("run", f"{path}::Second")

        assert status == EXIT_PASS
        assert "hilt run: Second: Pass" in err

    def test_module_suite_is_the_default_among_several(self, tmp_path: Path) -> None:
        path = _write(tmp_path, "pair.py", _TWO_SUITES_WITH_DEFAULT)

        status, _, err = _run("run", str(path))

        assert status == EXIT_PASS
        assert "hilt run: Second: Pass" in err

    def test_selector_overrides_module_suite(self, tmp_path: Path) -> None:
        path = _write(tmp_path, "pair.py", _TWO_SUITES_WITH_DEFAULT)

        status, _, err = _run("run", f"{path}::First")

        assert status == EXIT_PASS
        assert "hilt run: First: Pass" in err

    def test_module_suite_may_be_imported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write(tmp_path, "station_suites.py", _TWO_SUITES)
        path = _write(tmp_path, "station.py", _RE_EXPORTING_STATION)
        monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])

        status, _, err = _run("run", str(path))

        assert status == EXIT_PASS
        assert "hilt run: Second: Pass" in err

    def test_module_suite_bound_to_a_non_suite_is_a_usage_error(self, tmp_path: Path) -> None:
        path = _write(tmp_path, "pair.py", _TWO_SUITES + "\n__suite__ = 'Second'\n")

        status, _, err = _run("run", str(path))

        assert status == EXIT_USAGE
        assert "__suite__ is 'Second', not a TestComponent subclass" in err
        assert "bind it to one of: First, Second" in err

    def test_module_suite_is_recorded_as_the_class(self, tmp_path: Path) -> None:
        path = _write(tmp_path, "pair.py", _TWO_SUITES_WITH_DEFAULT)

        loader = SuiteLoader()
        suite = loader.load(str(path))

        assert suite.__name__ == "Second"
        assert loader.canonical(str(path), suite) == f"{path.resolve()}::Second"

    def test_bench_pihole_rack_defaults_to_the_gateway(self) -> None:
        path = Path(__file__).resolve().parent.parent / "bench" / "suites" / "pihole_rack.py"

        suite = SuiteLoader().load(str(path))

        assert suite.__name__ == "PiHole"

    def test_dotted_module_name_is_imported(self) -> None:
        status, _, err = _run("run", "examples.hello_world")

        assert status == EXIT_PASS
        assert "hilt run: HelloWorld: Pass" in err

    def test_imported_suite_counts_only_when_named(self, tmp_path: Path) -> None:
        path = _write(tmp_path, "reexport.py", _IMPORTS_A_SUITE)

        implicit, _, err = _run("run", str(path))
        explicit, _, _ = _run("run", f"{path}::HelloWorld")

        assert implicit == EXIT_USAGE
        assert "defines no TestComponent subclass" in err
        assert explicit == EXIT_PASS

    def test_a_file_stem_already_in_sys_modules_is_not_displaced(self, tmp_path: Path) -> None:
        # ``json`` is imported by this test module; a suite file named json.py must
        # load under another name and leave the standard library alone.
        path = _write(tmp_path, "json.py", _PASSING)

        suite_class = SuiteLoader().load(str(path))

        assert suite_class.__name__ == "Passing"
        assert suite_class.__module__ == "json_1"
        assert json.dumps({"still": "json"}) == '{"still": "json"}'

    def test_loader_raises_usage_error_directly(self, tmp_path: Path) -> None:
        with pytest.raises(UsageError, match="no such file"):
            SuiteLoader().load(str(tmp_path / "absent.py"))


class TestRecords:
    """``--json``, ``--junit``, and ``--artifact-root`` publish the run's evidence."""

    def test_json_and_saved_result_preserve_a_surrogate_in_setup(self, tmp_path: Path) -> None:
        source = (
            _PASSING
            + r"""
class Serial(Passing):
    async def configure(self, utils: TestUtils) -> dict[str, str]:
        return {"banner": "µV " + b"fw\x80".decode("utf-8", "surrogateescape") + r" \udc80"}
"""
        )
        suite = _write(tmp_path, "serial_suite.py", source)
        status, out, _ = _run("run", "--json", "--artifact-root", str(tmp_path), f"{suite}::Serial")

        assert status == EXIT_PASS
        saved = next(tmp_path.glob("*/result.json")).read_text(encoding="utf-8")
        assert out == saved
        assert r"µV fw\udc80 \\udc80" in saved
        assert json.loads(saved)["run_data"]["banner"] == "µV fw\udc80" + r" \udc80"

    def test_json_prints_the_format_version_two_record_to_stdout(self, tmp_path: Path) -> None:
        suite = _write(tmp_path, "passing.py", _PASSING)

        status, out, err = _run("run", "--json", str(suite))
        record = json.loads(out)

        assert status == EXIT_PASS
        assert record["format_version"] == 2
        assert record["test_case"] == "Passing"
        assert record["summary_tree"]["name"] == "Passing"
        assert record["state"] == "Pass"
        # The record names the suite that produced it, absolute and by class, so
        # `hilt inspect` from any directory can offer the same suite for re-running.
        assert record["suite_target"] == f"{suite.resolve()}::Passing"
        assert "hilt run: Passing: Pass" in err

    def test_junit_writes_a_report(self, tmp_path: Path) -> None:
        suite = _write(tmp_path, "failing.py", _FAILING)
        report = tmp_path / "out" / "report.xml"
        report.parent.mkdir()

        status, _, err = _run("run", "--junit", str(report), str(suite))
        text = report.read_text(encoding="utf-8")
        parsed = fromstring(text.split("\n", 1)[1])

        assert status == EXIT_FAIL
        assert parsed.tag == "testsuites"
        assert parsed.get("name") == "Failing"
        assert f"junit report written to {report}" in err

    def test_junit_path_that_cannot_be_written_keeps_the_verdict_status(
        self, tmp_path: Path
    ) -> None:
        # A traceback would exit 1, which the contract reads as Fail; the run settled
        # Pass and the status says so, with the write failure on stderr.
        suite = _write(tmp_path, "passing.py", _PASSING)
        report = tmp_path / "missing-directory" / "report.xml"

        status, out, err = _run("run", "--junit", str(report), str(suite))

        assert status == EXIT_PASS
        assert out == ""
        assert not report.exists()
        assert "hilt run: Passing: Pass" in err
        assert f"hilt run: error: junit report not written to {report}" in err

    def test_artifact_root_overrides_the_environment(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        suite = _write(tmp_path, "passing.py", _PASSING)
        environment_root = tmp_path / "from-environment"
        override_root = tmp_path / "from-flag"
        monkeypatch.setenv("HILT_ARTIFACT_ROOT", str(environment_root))

        status, _, _ = _run("run", "--artifact-root", str(override_root), str(suite))

        assert status == EXIT_PASS
        assert list(override_root.rglob("result.json"))
        assert not environment_root.exists()

    def test_without_the_flag_the_environment_root_is_used(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        suite = _write(tmp_path, "passing.py", _PASSING)
        environment_root = tmp_path / "from-environment"
        monkeypatch.setenv("HILT_ARTIFACT_ROOT", str(environment_root))

        status, _, _ = _run("run", str(suite))

        assert status == EXIT_PASS
        assert list(environment_root.rglob("result.json"))


_SSH_TARGET_VARS = (
    "SSH_HOST",
    "SSH_USER",
    "SSH_PASSWORD",
    "SSH_PORT",
    "JUMP_HOST",
    "JUMP_USER",
    "JUMP_PASSWORD",
    "JUMP_PORT",
    "TARGET_HOST",
    "TARGET_USER",
    "TARGET_PASSWORD",
    "TARGET_PORT",
    "TARGET_ADDRESS",
    "DUT_MAC",
    "GATEWAY_HOST",
    "GATEWAY_USER",
    "GATEWAY_PASSWORD",
    "GATEWAY_PORT",
)

# The README keeps the first run; the getting-started guide carries the examples in
# teaching order, so it is the page that must run every one through `hilt run`.
_GUIDE_HILT_RUN_TARGETS = (
    "examples/hello_world.py",
    "examples/test_composition.py::SequencedDevice",
    "examples/test_composition.py::ParallelDevice",
    "examples/wait_for_patterns.py::ConfigureGatedDevice",
    "examples/wait_for_patterns.py::MainAssertionDevice",
    "examples/hardware_device_lifecycle.py",
    "examples/run_data_evidence.py",
    "examples/remote_device_ssh.py",
    "examples/ssh_tunneling.py",
    "examples/networked_device.py::DutDevice",
    "examples/pi_hole_server.py",
)


class TestExamples:
    """Every example runs under ``hilt run`` as the getting-started guide says."""

    @pytest.mark.parametrize(
        ("target", "expected"),
        [
            ("hello_world.py", EXIT_PASS),
            ("test_composition.py::SequencedDevice", EXIT_PASS),
            ("test_composition.py::ParallelDevice", EXIT_FAIL),
            ("wait_for_patterns.py::ConfigureGatedDevice", EXIT_PASS),
            ("wait_for_patterns.py::MainAssertionDevice", EXIT_PASS),
            ("hardware_device_lifecycle.py", EXIT_PASS),
            ("run_data_evidence.py", EXIT_PASS),
        ],
    )
    def test_example_exit_status(self, target: str, expected: int) -> None:
        file_name, _, suite_class = target.partition("::")
        spec = str(EXAMPLES / file_name)
        if suite_class:
            spec = f"{spec}::{suite_class}"

        status, _, _ = _run("run", spec)

        assert status == expected

    @pytest.mark.parametrize(
        ("target", "missing"),
        [
            ("remote_device_ssh.py", "SSH_HOST"),
            ("ssh_tunneling.py", "JUMP_HOST"),
            ("networked_device.py::DutDevice", "DUT_MAC"),
            ("pi_hole_server.py", "TARGET_ADDRESS"),
        ],
    )
    def test_ssh_example_without_target_fails_in_configure(
        self,
        target: str,
        missing: str,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        for name in _SSH_TARGET_VARS:
            monkeypatch.delenv(name, raising=False)
        file_name, _, suite_class = target.partition("::")
        spec = str(EXAMPLES / file_name)
        if suite_class:
            spec = f"{spec}::{suite_class}"

        status, _, err = _run("run", spec, "--artifact-root", str(tmp_path))

        assert status == EXIT_FAIL
        assert "TestFailure" in err
        assert "did not reach a testable state" in err
        assert missing in err
        assert "cannot be constructed from its name alone" not in err

    def test_getting_started_runs_every_local_example_through_hilt_run(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        guide = (ROOT / "docs" / "getting-started.md").read_text(encoding="utf-8")
        assert "(docs/getting-started.md)" in readme
        for target in _GUIDE_HILT_RUN_TARGETS:
            assert f"uv run hilt run {target}" in guide, target
        assert "uv run python examples/" not in readme + guide
