"""Every Python fence in the authoring docs goes through the same rules as examples/.

An adjacent HTML comment can supply the omitted scope (configure, claim or an async caller),
name a fragment that cannot stand alone, or name the one rule a counterexample teaches.
The page owns that decision. The gate prints each exemption with its source location.
"""

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from textwrap import indent

import pytest
from markdown.extensions.attr_list import get_attrs_and_remainder
from markdown_it import MarkdownIt
from mdit_py_plugins.admon import admon_plugin

from hilt_check import RuleRegistry, SuiteChecker

_DOCS = Path(__file__).resolve().parents[1] / "docs"
_MARKER = re.compile(r"<!-- hilt-check: (.+?) -->")
_CLASS = "class Example(TestComponent):\n"
_METHOD = {
    "configure": "async def configure(self, utils: TestUtils) -> dict[str, Any]:\n",
    "claim": "async def _claim(self, utils: TestUtils) -> Verdict:\n",
}


def _in_scope(source: str, scope: str) -> str:
    """Restore only the enclosing declarations the page omitted."""
    if scope == "async":
        return "async def example() -> None:\n" + indent(source, "    ")
    if scope in _METHOD:
        source = _METHOD[scope] + indent(source, "    ")
    # A method at module scope parses, but a class-specific rule cannot see it there.
    for node in ast.parse(source).body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            positional = node.args.posonlyargs + node.args.args
            if positional and positional[0].arg == "self":
                return _CLASS + indent(source, "    ")
    return source


def _fence_language(info: str) -> str:
    header = info.strip()
    if header.startswith("{") and header.endswith("}"):
        # SuperFences takes the first class as the language. IDs and quoted
        # attribute values can precede it without changing what the reader sees.
        attrs, _ = get_attrs_and_remainder(header[1:-1].expandtabs())
        return next((value.lower() for key, value in attrs if key == "."), "")
    return next(iter(header.split(maxsplit=1)), "").removeprefix(".").lower()


def _examples(docs: Path) -> Iterator[tuple[str, str, str]]:
    markdown = MarkdownIt().use(admon_plugin)
    for page in sorted(docs.rglob("*.md")):
        source = page.read_text(encoding="utf-8")
        lines = source.splitlines()
        for token in markdown.parse(source):
            if token.type != "fence":
                continue
            if _fence_language(token.info) not in {"python", "py", "python3"}:
                continue
            assert token.map is not None
            start = token.map[0]
            where = f"{page.relative_to(docs.parent)}:{start + 1}"
            previous = lines[start - 1].lstrip(" >\t") if start else ""
            marker = _MARKER.fullmatch(previous.rstrip())
            yield where, marker[1] if marker else "", token.content


class TestDocsExamples:
    def test_fence_options_preserve_the_language_the_page_displays(self, tmp_path: Path) -> None:
        page = tmp_path / "station.md"
        page.write_text(
            '``` python\tlinenums="1"\nfirst\n```\n'
            '```{#station title="fixture .sh" .py .example}\nsecond\n```\n'
            "```{#console .sh .python}\nignored\n```\n",
            encoding="utf-8",
        )
        assert [source for _, _, source in _examples(tmp_path)] == ["first\n", "second\n"]

    def test_every_python_fence_meets_its_declared_expectation(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        checker = SuiteChecker(RuleRegistry.discover())
        source_file = tmp_path / "example.py"
        checked = 0
        fragments: list[str] = []
        problems: list[str] = []
        for where, directive, source in _examples(_DOCS):
            if directive.startswith("fragment "):
                name = directive.removeprefix("fragment ").strip()
                assert name, f"{where}: name the fragment beside the block"
                fragments.append(f"{where} {name}")
                continue
            expected: list[str] = []
            if directive.startswith("expect hilt/"):
                expected = [directive.removeprefix("expect ")]
            else:
                assert directive in {"", "async", *_METHOD}, f"{where}: unknown {directive!r}"

            # ast.parse accepts a return outside a method. Compile without executing so
            # an unmarked claim cannot evade a rule that looks for its enclosing method.
            try:
                code = _in_scope(source, directive)
                compile(code, where, "exec")
            except SyntaxError as error:
                problems.append(f"{where}: {error}")
                continue
            source_file.write_text(code, encoding="utf-8")
            report = checker.check([source_file])
            assert not report.errors, f"{where}: {report.errors}"
            if [v.code for v in report.violations] != expected:
                findings = ", ".join(f"{v.code} {v.message}" for v in report.violations)
                problems.append(f"{where}: expected {expected}, found {findings}")
            checked += 1

        assert checked, "no documentation examples reached hilt-check"
        with capsys.disabled():
            print(f"\nDocs examples checked: {checked}. Named fragments: {len(fragments)}.")
            for fragment in fragments:
                print(f"  {fragment}")
        assert not problems, "\n" + "\n".join(problems)
