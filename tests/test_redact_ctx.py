"""``redact_ctx``: a ctx value the suite marks not-for-the-record stays off it (#154).

The standard is the one ``test_credential_containment.py`` holds an SSH credential to:
the value never reaches the scoped log, ``run_data``, the env snapshot,
``RunResult.to_json()``, a failure's rendering, or any file in the run directory. Here
the secret is the suite's own, obtained in ``configure()`` and read by the claims, so
the sweep also covers the places an author can put it by hand: a log line, a
``TestFailure`` comparison, evidence on a verdict, and a captured artifact.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

import pytest

from hilt import (
    PASS,
    Artifact,
    ContractViolation,
    ExternalIntegrationFailure,
    Failure,
    MissingVerdict,
    OperatorInterrupt,
    RunResult,
    SummaryTreeNode,
    TestComponent,
    TestFailure,
    TestUtils,
    Verdict,
)
from hilt.errors import bind_redactions
from hilt.inspector_artifacts import ArtifactDiagnostic, ArtifactReader
from hilt.inspector_timeline import TimelineDiagnostic, TimelineReader
from hilt.inspector_tree import TreeReader
from hilt.lifecycle import ChildBoundary, Slot, State
from hilt.redaction import REDACTED, Redactions, compile_redact_ctx, key_is_redacted
from hilt.run_data import snapshot_run_data
from hilt.utils import RunContext, ScopedLogger, node_runtime

_SID = "hilt-154-sid-7c1e9a42b0d8"
_TOKEN = "hilt-154-token-f00dcafe9911"


class _Handle:
    """A live object under a redacted key: shown as redacted, never as a needle."""


# --- the sweep, as #65 defined it ---------------------------------------------------


def _artifact_bytes(root: Path) -> bytes:
    chunks: list[bytes] = []
    if root.exists():
        for path in sorted(root.rglob("*")):
            if path.is_file():
                chunks.append(path.read_bytes())
    return b"\n".join(chunks)


def _failure_texts(failure: Failure | None) -> list[str]:
    texts: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = failure
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        texts.append(str(current))
        texts.append(repr(current))
        nested = getattr(current, "cause", None)
        if isinstance(nested, BaseException):
            current = nested
            continue
        current = current.__cause__ or current.__context__
    if failure is not None:
        texts.append(json.dumps(failure.to_json(), ensure_ascii=False, default=str))
    return texts


def _walk_tree(node: SummaryTreeNode) -> list[str]:
    texts = _failure_texts(node.failure)
    texts.append(json.dumps(node.to_json(), ensure_ascii=False, default=str))
    for child in node.children:
        texts.extend(_walk_tree(child))
    return texts


def _evidence(result: RunResult, artifact_root: Path, caplog: pytest.LogCaptureFixture) -> bytes:
    """Concatenate every surface #65 names, plus the tree's own rendering."""
    parts: list[bytes] = [
        _artifact_bytes(artifact_root),
        "\n".join(record.getMessage() for record in caplog.records).encode(),
        json.dumps(result.run_data, ensure_ascii=False, default=str).encode(),
        json.dumps(dict(result.env), ensure_ascii=False).encode(),
        json.dumps(result.to_json(), ensure_ascii=False, default=str).encode(),
    ]
    parts.extend(text.encode() for text in _failure_texts(result.failure))
    parts.extend(text.encode() for text in _walk_tree(result.summary_tree))
    return b"\n".join(parts)


# --- the suite under test ---------------------------------------------------------


class _Seen:
    """What the claims and cleanup read from ctx, so the test can prove it was real."""

    def __init__(self) -> None:
        self.values: list[object] = []


def _suite(seen: _Seen, *, fail: bool) -> TestComponent:
    class Suite(TestComponent):
        redact_ctx = ("sid", r"api_.*")

        async def configure(self, utils: TestUtils) -> dict[str, Any]:
            utils.logger.info("logging in")
            return {
                "sid": _SID,
                "api_token": _TOKEN,
                "api_handle": _Handle(),
                "sid_expiry_s": 300,
                "domain": "bench.example",
            }

        def build_suite(self) -> TestComponent:
            return self.sequence(
                "claims",
                [
                    self.test("blocklist", self._blocklist),
                    self.test("login", self._login),
                ],
            )

        async def _blocklist(self, ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
            seen.values.append(ctx["sid"])
            utils.logger.info("session %s carries %s", ctx["sid"], ctx["api_token"])
            utils.logger.debug("posture", extra={"session": ctx["sid"]})
            await utils.capture_artifact(
                Artifact(name="posture", type="survey", data={"session": ctx["sid"]})
            )
            return PASS({"note": f"sid {ctx['sid']} ok"})

        async def _login(self, ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
            if fail:
                raise TestFailure(
                    f"FTL refused session {ctx['sid']}",
                    "200",
                    ctx["sid"],
                    evidence={"token_seen": ctx["api_token"]},
                )
            return PASS

        async def cleanup(self, ctx: Mapping[str, Any], utils: TestUtils) -> None:
            seen.values.append(ctx.get("sid"))
            utils.logger.info("ending session %s", ctx.get("sid"))

    return Suite(name="pihole")


async def _run(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, *, fail: bool
) -> tuple[RunResult, bytes, _Seen]:
    seen = _Seen()
    with caplog.at_level(logging.DEBUG, logger="hilt"):
        result = await _suite(seen, fail=fail).run(env={"PHYSICAL_LOCATION": "bench-154"})
    return result, _evidence(result, tmp_path / "artifacts", caplog), seen


# --- declaration --------------------------------------------------------------------


class TestDeclaration:
    def test_a_bare_string_is_refused_at_class_definition(self) -> None:
        with pytest.raises(TypeError, match=r"Suite\.redact_ctx must be a sequence"):

            class Suite(TestComponent):  # pyright: ignore[reportUnusedClass]
                redact_ctx = "sid"

                def build_suite(self) -> TestComponent:
                    return self.test("t", self._t)

                async def _t(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                    return PASS

    def test_a_non_string_entry_is_refused(self) -> None:
        with pytest.raises(TypeError, match=r"entries must be non-empty str, not int"):
            compile_redact_ctx("Suite", ("sid", 3))
        with pytest.raises(TypeError, match=r"entries must be non-empty str, not str"):
            compile_redact_ctx("Suite", ("sid", ""))
        with pytest.raises(TypeError, match=r"entries must be non-empty str, not Pattern"):
            compile_redact_ctx("Suite", (re.compile(b"sid"),))

    def test_a_compiled_pattern_is_taken_as_written(self) -> None:
        patterns = compile_redact_ctx("Suite", (re.compile("pin", re.IGNORECASE),))
        assert key_is_redacted("PIN", patterns)
        assert not key_is_redacted("pinned", patterns)

    def test_an_invalid_regular_expression_is_refused_with_the_escape_hint(self) -> None:
        with pytest.raises(
            TypeError, match=r"'key\[' is not a valid regular expression.*re\.escape"
        ):
            compile_redact_ctx("Suite", ["key["])

    def test_sets_and_lists_are_accepted(self) -> None:
        assert [p.pattern for p in compile_redact_ctx("Suite", ["a", "b"])] == ["a", "b"]
        assert {p.pattern for p in compile_redact_ctx("Suite", {"a"})} == {"a"}
        assert compile_redact_ctx("Suite", ()) == ()

    def test_a_subclass_adds_to_its_parent_declaration_and_never_replaces_it(self) -> None:
        class Parent(TestComponent):
            redact_ctx = ("sid",)

            def build_suite(self) -> TestComponent:
                return self.test("t", self._t)

            async def _t(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                return PASS

        class Child(Parent):
            pass

        class Override(Parent):
            redact_ctx = ("token",)

        assert [p.pattern for p in Child._redact_ctx_patterns] == ["sid"]  # pyright: ignore[reportPrivateUsage]
        assert [p.pattern for p in Override._redact_ctx_patterns] == ["sid", "token"]  # pyright: ignore[reportPrivateUsage]
        assert TestComponent._redact_ctx_patterns == ()  # pyright: ignore[reportPrivateUsage]


class TestKeyMatching:
    def test_an_exact_name_matches_only_itself(self) -> None:
        patterns = compile_redact_ctx("Suite", ("sid",))
        assert key_is_redacted("sid", patterns)
        assert not key_is_redacted("sid_expiry_s", patterns)
        assert not key_is_redacted("xsid", patterns)

    def test_a_regular_expression_matches_the_whole_key(self) -> None:
        patterns = compile_redact_ctx("Suite", (r"api_.*",))
        assert key_is_redacted("api_token", patterns)
        assert key_is_redacted("api_", patterns)
        assert not key_is_redacted("xapi_token", patterns)
        assert not key_is_redacted("api", patterns)

    def test_an_escaped_name_with_metacharacters_matches_exactly(self) -> None:
        patterns = compile_redact_ctx("Suite", (re.escape("key[0]"),))
        assert key_is_redacted("key[0]", patterns)
        assert not key_is_redacted("key0", patterns)

    def test_a_literal_with_metacharacters_still_matches_itself(self) -> None:
        patterns = compile_redact_ctx("Suite", ("ip.v4",))
        assert key_is_redacted("ip.v4", patterns)


# --- the registry and the ctx view ------------------------------------------------


class TestRedactions:
    def test_only_non_empty_strings_become_needles(self) -> None:
        redactions = Redactions()
        redactions.register(300)
        redactions.register("")
        redactions.register(None)
        redactions.register(_Handle())
        assert not redactions
        redactions.register("secret")
        redactions.register("secret")
        assert redactions
        assert redactions.mask("a secret here") == f"a {REDACTED} here"

    def test_the_longer_secret_is_masked_whole(self) -> None:
        redactions = Redactions()
        redactions.register("abc")
        redactions.register("abcdef")
        assert redactions.mask("x abcdef y abc z") == f"x {REDACTED} y {REDACTED} z"

    def test_text_that_holds_no_secret_is_returned_as_the_object_it_was(self) -> None:
        # A ``str`` subclass an author puts in a record is still that type after the
        # mask has looked at it and found nothing.
        class Mode(StrEnum):
            FAST = "fast"

        redactions = Redactions()
        redactions.register("s3cret")
        assert redactions.mask(Mode.FAST) is Mode.FAST
        assert redactions.mask_json({"mode": Mode.FAST})["mode"] is Mode.FAST

    def test_mask_json_reaches_nested_strings_and_leaves_the_rest(self) -> None:
        redactions = Redactions()
        redactions.register("s3cret")
        payload = {"a": "s3cret", "b": ["s3cret", 1, None], "c": {"d": ("x s3cret",)}, "e": 2.5}
        assert redactions.mask_json(payload) == {
            "a": REDACTED,
            "b": [REDACTED, 1, None],
            "c": {"d": [f"x {REDACTED}"]},
            "e": 2.5,
        }
        untouched = {"a": "plain"}
        assert Redactions().mask_json(untouched) is untouched

    def test_mask_json_redacts_a_value_to_a_string_and_leaves_a_key_as_written(self) -> None:
        # A record must still parse once it is redacted, so what replaces a value is
        # always the marker string: half a number is not JSON. A key is a name. Two
        # masked keys could fold into one and lose a reading.
        redactions = Redactions()
        redactions.register("200")
        redactions.register('{"user": "x",\n "pass": "y"}')
        payload = {
            "code": 200,
            "port": 12005,
            "other": 404,
            "ratio": 0.2005,
            "creds": {"pass": "y", "user": "x"},
            "near": {"user": "x"},
            "sid-200": ["v"],
        }
        assert redactions.mask_json(payload) == {
            "code": REDACTED,
            "port": REDACTED,
            "other": 404,
            "ratio": REDACTED,
            "creds": REDACTED,
            "near": {"user": "x"},
            "sid-200": ["v"],
        }
        # The record handed in is published as an object, so it stays one even when it
        # is the credential itself. Every value in it is redacted.
        assert redactions.mask_json({"user": "x", "pass": "y"}) == {
            "user": REDACTED,
            "pass": REDACTED,
        }
        # A record that is one scalar follows the same rule, and an object that is not
        # JSON data has no text to judge.
        assert redactions.mask_json(200) == REDACTED
        assert redactions.mask_json("sid 200 open") == f"sid {REDACTED} open"
        handle = _Handle()
        assert redactions.mask_json({"session": handle})["session"] is handle

    def test_mask_record_redacts_the_authors_values_and_leaves_the_frameworks_fields(self) -> None:
        # A record the framework publishes is opened by the fields it wrote itself.
        # The mask is text matching, so a secret that spells one of them would
        # otherwise rewrite it. A field the framework did not claim is redacted like
        # any value, which is what keeps one a later release adds off the record.
        redactions = Redactions()
        redactions.register("1")
        redactions.register('{"user": "x"}')
        record = {"format_version": 1, "name": "rail-1", "data": {"user": "x"}, "added": 1}
        assert redactions.mask_record(record, framework={"format_version", "name"}) == {
            "format_version": 1,
            "name": "rail-1",
            "data": REDACTED,
            "added": REDACTED,
        }
        copied = Redactions().mask_record(record, framework=())
        assert copied == record
        assert copied is not record


class TestCtxView:
    def _context(self, seed: dict[str, Any]) -> tuple[RunContext, Redactions]:
        redactions = Redactions()
        ctx = RunContext(owner="pihole", redactions=redactions)
        ctx._declare(compile_redact_ctx("Suite", ("sid", r"api_.*")))  # pyright: ignore[reportPrivateUsage]
        ctx._merge(seed)  # pyright: ignore[reportPrivateUsage]
        return ctx, redactions

    def test_a_redacted_key_is_shown_as_redacted_whatever_it_holds(self) -> None:
        ctx, _ = self._context(
            {"sid": _SID, "api_handle": _Handle(), "api_n": 7, "sid_expiry_s": 300, "d": "x"}
        )
        view = snapshot_run_data(ctx, redacted=ctx.redacted)
        assert view == {
            "measurements": [],
            "sid": REDACTED,
            "api_handle": REDACTED,
            "api_n": REDACTED,
            "sid_expiry_s": 300,
            "d": "x",
        }
        assert ctx["sid"] == _SID

    def test_a_secret_under_a_second_key_is_redacted_from_the_view_by_value(self) -> None:
        # ``configure()`` built three more values from the credential and returned
        # them under keys the declaration does not name (issue #180).
        ctx, redactions = self._context(
            {
                "sid": _SID,
                "url": f"https://bench.example/?sid={_SID}",
                "headers": {"X-Session": _SID, "Accept": "text/plain"},
                "copy": _SID,
                "domain": "bench.example",
            }
        )
        view = snapshot_run_data(ctx, redacted=ctx.redacted, redactions=redactions)
        assert view == {
            "measurements": [],
            "sid": REDACTED,
            "url": f"https://bench.example/?sid={REDACTED}",
            "headers": {"X-Session": REDACTED, "Accept": "text/plain"},
            "copy": REDACTED,
            "domain": "bench.example",
        }

    def test_a_number_that_spells_the_secret_is_redacted_from_the_view_to_a_string(self) -> None:
        ctx, redactions = self._context({"sid": "200", "status": 200, "retries": 3})
        view = snapshot_run_data(ctx, redacted=ctx.redacted, redactions=redactions)
        assert view == {"measurements": [], "sid": REDACTED, "status": REDACTED, "retries": 3}

    def test_the_measurements_slot_never_passes_the_mask(self) -> None:
        # A credential kept as JSON text is also learned as the data it parses to.
        # ``[]`` is the empty slot's own value, and the slot is the framework's.
        ctx, redactions = self._context({"sid": "[]", "seen": []})
        view = snapshot_run_data(ctx, redacted=ctx.redacted, redactions=redactions)
        assert view == {"measurements": [], "sid": REDACTED, "seen": REDACTED}

    def test_a_merge_registers_every_string_under_a_redacted_key(self) -> None:
        ctx, redactions = self._context({"sid": _SID, "api_n": 7, "domain": "bench.example"})
        assert redactions.mask(f"{_SID} bench.example 7") == f"{REDACTED} bench.example 7"
        ctx["api_late"] = _TOKEN
        ctx.update(sid2=_TOKEN + "x")
        ctx.update({"api_more": "m0re"})
        assert redactions.mask(f"{_TOKEN} m0re {_TOKEN}x") == f"{REDACTED} {REDACTED} {REDACTED}x"

    def test_a_context_without_a_declaration_redacts_nothing(self) -> None:
        ctx = RunContext({"sid": _SID}, owner="plain", redactions=Redactions())
        assert not ctx.redacted("sid")
        assert snapshot_run_data(ctx, redacted=ctx.redacted)["sid"] == _SID
        assert snapshot_run_data(ctx)["sid"] == _SID


# --- the surfaces -----------------------------------------------------------------


class TestScopedLoggerMasking:
    def test_a_record_is_masked_before_the_process_logger_sees_it(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        redactions = Redactions()
        redactions.register(_SID)
        logger = ScopedLogger(logging.getLogger("hilt"), ("pihole",), redactions=redactions)
        with caplog.at_level(logging.DEBUG, logger="hilt"):
            logger.info("session %s opened", _SID)
            logger.info("plain %d", 3)
            logger.info("tagged", extra={"session": _SID, "n": 1})
        messages = [record.getMessage() for record in caplog.records]
        assert messages == [f"session {REDACTED} opened", "plain 3", "tagged"]
        assert getattr(caplog.records[2], "session", None) == REDACTED
        assert caplog.records[1].args == (3,), "an untouched record keeps its arguments"

    def test_without_redactions_the_record_passes_through_untouched(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        logger = ScopedLogger(logging.getLogger("hilt"), ("pihole",))
        with caplog.at_level(logging.DEBUG, logger="hilt"):
            logger.info("session %s opened", _SID)
        assert caplog.records[0].getMessage() == f"session {_SID} opened"
        assert caplog.records[0].args == (_SID,)


class TestFailureMasking:
    def test_a_recorded_failure_masks_its_message_comparison_and_evidence(self) -> None:
        redactions = Redactions()
        redactions.register(_SID)
        failure = TestFailure(f"refused {_SID}", "200", _SID, evidence={"seen": [_SID]})
        assert _SID in str(failure)
        boundary = ChildBoundary("login", redactions=redactions)

        async def raise_it() -> object:
            raise failure

        outcome = asyncio.run(boundary.run(Slot.TEST_METHOD, raise_it()))
        assert outcome.state is State.FAIL
        assert outcome.failure is failure
        assert str(failure) == f"refused {REDACTED}"
        assert _SID not in repr(failure)
        assert failure.to_json() == {
            "name": "TestFailure",
            "fail_message": f"refused {REDACTED}",
            "state": "Fail",
            "expected": "200",
            "received": REDACTED,
            "evidence": {"seen": [REDACTED]},
        }
        assert outcome.evidence == {"seen": [REDACTED]}

    def test_the_chain_beneath_a_recorded_failure_is_masked_too(self) -> None:
        redactions = Redactions()
        redactions.register(_SID)
        inner = TestFailure(f"inner {_SID}")
        outer = ContractViolation("login", f"outer {_SID}")
        outer.__cause__ = inner
        boundary = ChildBoundary("login", redactions=redactions)

        async def raise_it() -> object:
            raise outer

        asyncio.run(boundary.run(Slot.TEST_METHOD, raise_it()))
        assert _SID not in str(outer)
        assert _SID not in str(inner)

    def test_a_marker_in_a_failures_text_is_not_rewritten_by_a_second_secret(self) -> None:
        # Issue #181 on the other authored text: a failure renders through the same
        # mask as a log line.
        redactions = Redactions()
        redactions.register("hunter2")
        redactions.register("RED")
        failure = TestFailure("login refused pw=hunter2")
        bind_redactions(failure, redactions)
        assert str(failure) == f"login refused pw={REDACTED}"
        assert repr(failure) == f"TestFailure('login refused pw={REDACTED}')"

    def test_an_unbound_failure_renders_as_written(self) -> None:
        failure = TestFailure(f"refused {_SID}")
        assert str(failure) == f"refused {_SID}"
        assert failure.to_json()["fail_message"] == f"refused {_SID}"

    @pytest.mark.parametrize(
        "failure",
        [
            TestFailure("unit refused the login"),
            MissingVerdict("login", 42),
            ContractViolation("login", "returned nothing"),
            ExternalIntegrationFailure("before_each", RuntimeError("fixture down")),
            OperatorInterrupt(2),
        ],
        ids=lambda failure: type(failure).__name__,
    )
    def test_a_failure_keeps_the_fields_the_framework_wrote(self, failure: Failure) -> None:
        # The fields a reader branches on are the framework's, and the result schema
        # holds them to closed sets. A secret that spells one must not rewrite it:
        # here every such value is itself registered, which is the worst case.
        written = failure.to_json()
        owned = ("name", "state", "banner", "node", "bug", "hook", "operator", "signal")
        redactions = Redactions()
        for key in owned:
            if key in written:
                redactions.register(json.dumps(written[key]).strip('"'))
        bind_redactions(failure, redactions)

        masked = failure.to_json()
        assert {key: masked[key] for key in owned if key in masked} == {
            key: written[key] for key in owned if key in written
        }
        # The message is the author's text and is still masked: it names the node.
        if "node" in written:
            assert REDACTED in masked["fail_message"]

    def test_a_field_a_suite_adds_to_its_failure_is_still_redacted(self) -> None:
        class Refused(TestFailure):
            def to_json(self) -> dict[str, Any]:
                return {**super().to_json(), "session": _SID}

        redactions = Redactions()
        redactions.register(_SID)
        failure = Refused("refused")
        bind_redactions(failure, redactions)
        assert failure.to_json() == {
            "name": "Refused",
            "fail_message": "refused",
            "state": "Fail",
            "session": REDACTED,
        }

    @pytest.mark.parametrize("field", ["banner", "node", "signal", "name"])
    def test_a_suite_value_under_a_name_the_framework_uses_is_still_redacted(
        self, field: str
    ) -> None:
        # ``banner``, ``node``, and ``signal`` are the framework's on other failures,
        # and ``name`` is its own on this one until the suite rewrites it. Who wrote
        # the value decides, not what the field is called.
        class Refused(TestFailure):
            def to_json(self) -> dict[str, Any]:
                return {**super().to_json(), field: f"session {_SID}"}

        redactions = Redactions()
        redactions.register(_SID)
        failure = Refused("refused")
        bind_redactions(failure, redactions)
        assert failure.to_json() == {
            "name": "Refused",
            "fail_message": "refused",
            "state": "Fail",
            field: f"session {REDACTED}",
        }

    def test_a_number_that_equals_the_frameworks_flag_is_not_taken_for_it(self) -> None:
        # ``1 == True`` in Python, and ``1`` is a different text in the record.
        class Counted(ContractViolation):
            def to_json(self) -> dict[str, Any]:
                return {**super().to_json(), "bug": 1}

        redactions = Redactions()
        redactions.register("1")
        failure = Counted("login", "returned nothing")
        bind_redactions(failure, redactions)
        assert failure.to_json()["bug"] == REDACTED


class TestRecordContainment:
    async def test_a_passing_run_publishes_neither_secret(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        result, haystack, seen = await _run(tmp_path, caplog, fail=False)

        assert result.state is State.PASS
        assert seen.values == [_SID, _SID], "the claims and cleanup read the real value"
        assert _SID.encode() not in haystack
        assert _TOKEN.encode() not in haystack
        assert result.run_data["sid"] == REDACTED
        assert result.run_data["api_token"] == REDACTED
        assert result.run_data["api_handle"] == REDACTED
        assert result.run_data["sid_expiry_s"] == 300
        assert result.run_data["domain"] == "bench.example"
        assert REDACTED.encode() in haystack

    async def test_run_data_and_the_node_ctx_hide_the_same_secret_in_one_file(
        self, tmp_path: Path
    ) -> None:
        # The reproduction of issue #180. The node's ``ctx`` already hid the note;
        # ``run_data`` in the same ``result.json`` published the credential.
        class Suite(TestComponent):
            redact_ctx = ("pw",)

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"pw": "hunter2", "note": "login pw=hunter2"}

            def build_suite(self, ctx: Mapping[str, Any]) -> TestComponent:
                # Read, so the node records it; not used as a name, which is published.
                assert ctx["note"]
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
                return PASS

        result = await Suite(name="rack").run(env={"PHYSICAL_LOCATION": "bench-180"})

        assert result.state is State.PASS
        root = tmp_path / "artifacts"
        assert b"hunter2" not in _artifact_bytes(root)
        saved = json.loads(next(root.rglob("result.json")).read_text())
        assert saved["run_data"] == {
            "measurements": [],
            "note": f"login pw={REDACTED}",
            "pw": REDACTED,
        }
        assert saved["summary_tree"]["ctx"] == {"note": f"login pw={REDACTED}"}

    async def test_a_failing_run_masks_the_failure_on_every_surface(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        result, haystack, _ = await _run(tmp_path, caplog, fail=True)

        assert result.state is State.FAIL
        assert _SID.encode() not in haystack
        assert _TOKEN.encode() not in haystack
        claims = result.summary_tree.children[0]
        login = next(child for child in claims.children if child.name == "login")
        assert login.failure is not None
        assert str(login.failure) == f"FTL refused session {REDACTED}"
        assert login.failure.to_json()["received"] == REDACTED
        assert login.evidence == {"token_seen": REDACTED}
        blocklist = next(child for child in claims.children if child.name == "blocklist")
        assert blocklist.evidence == {"note": f"sid {REDACTED} ok"}

    async def test_the_run_directory_carries_the_masked_text_not_the_secret(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        await _run(tmp_path, caplog, fail=False)

        root = tmp_path / "artifacts"
        timelines = [path.read_text() for path in root.rglob("timeline.jsonl")]
        assert timelines, "the run wrote a timeline"
        joined = "\n".join(timelines)
        assert f"session {REDACTED} carries {REDACTED}" in joined
        assert f"ending session {REDACTED}" in joined
        artifacts = [path.read_text() for path in root.rglob("*.artifact")]
        assert artifacts
        assert all(REDACTED in text for text in artifacts)
        result_json = json.loads(next(root.rglob("result.json")).read_text())
        assert result_json["run_data"]["sid"] == REDACTED

    async def test_the_traceback_of_a_stray_exception_is_masked_in_the_timeline(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        # The traceback's last line repeats the exception's message, so it is a
        # second place the secret would reach the run directory (issue #167).
        class Suite(TestComponent):
            redact_ctx = ("sid",)

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"sid": _SID}

            def build_suite(self) -> TestComponent:
                return self.sequence([self.test("login", self._login)])

            async def _login(self, ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
                raise RuntimeError(f"socket for {ctx['sid']} vanished")

        with caplog.at_level(logging.DEBUG, logger="hilt"):
            result = await Suite(name="pihole").run(env={"PHYSICAL_LOCATION": "bench-167"})

        assert result.state is State.FAIL
        # The run directory and the process log, which are where a traceback is
        # written. The stray exception object itself is the author's and is left as
        # raised (`bind_redactions`), so it is not part of this haystack.
        assert _SID.encode() not in _artifact_bytes(tmp_path / "artifacts")
        assert _SID not in "\n".join(record.getMessage() for record in caplog.records)
        entries = [
            json.loads(line)
            for path in (tmp_path / "artifacts").rglob("timeline.jsonl")
            for line in path.read_text().splitlines()
        ]
        errors = [entry["message"] for entry in entries if entry["level"] == "error"]
        assert errors[0].startswith("CONTRACT VIOLATION IN login: RuntimeError escaped the node")
        assert errors[1] == "Traceback (most recent call last):"
        assert errors[2].endswith(", in _login")
        assert errors[-1] == f"RuntimeError: socket for {REDACTED} vanished"

    async def test_setup_masks_a_registered_session_even_when_configure_never_returns(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        class Suite(TestComponent):
            redact_ctx = ("sid",)

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                utils.register_secret(_SID)
                utils.logger.info("checking session %s", _SID)
                raise TestFailure(f"setup refused session {_SID}")

            def build_suite(self) -> TestComponent:
                return self.test("login", self._login)

            async def _login(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                raise AssertionError("a failed setup must leave login pending")

        with caplog.at_level(logging.INFO, logger="hilt"):
            suite = Suite(name="pihole")
            result = await suite.run(env={"PHYSICAL_LOCATION": "bench-173"})

        assert result.state is State.FAIL
        assert isinstance(result.failure, TestFailure)
        assert str(result.failure) == f"setup refused session {REDACTED}"
        assert "sid" not in result.run_data
        assert result.summary_tree.children[0].state is None
        assert suite.log_path is not None
        assert f"checking session {REDACTED}" in suite.log_path.read_text()
        assert _SID.encode() not in _evidence(result, tmp_path / "artifacts", caplog)

    async def test_a_secret_that_contains_the_marker_is_masked_whole(self) -> None:
        # A mask that set existing markers aside before it searched would split this
        # credential at the marker, match neither half, and write it back verbatim.
        secret = f"hilt-176-{REDACTED}-credential"

        class Suite(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                utils.register_secret(secret)
                return {}

            def build_suite(self) -> TestComponent:
                return self.test("login", self._login)

            async def _login(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                utils.logger.info("session %s opened", secret)
                return PASS

        suite = Suite(name="pihole")
        assert (await suite.run()).state is State.PASS
        assert suite.log_path is not None
        timeline = suite.log_path.read_text()
        assert f"session {REDACTED} opened" in timeline
        assert secret not in timeline

    async def test_a_marker_just_written_is_not_rewritten_by_a_second_secret(self) -> None:
        # The reproduction of issue #181. The marker written over ``hunter2`` spells
        # ``RED``, and a mask that searched what it had written recorded
        # ``pw=<<REDACTED>ACTED>``.
        class Suite(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                utils.register_secret("hunter2")
                utils.register_secret("RED")
                return {}

            def build_suite(self) -> TestComponent:
                return self.test("login", self._login)

            async def _login(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
                utils.logger.info("pw=hunter2")
                return PASS

        suite = Suite(name="pihole")
        assert (await suite.run()).state is State.PASS
        assert suite.log_path is not None
        entries = [json.loads(line) for line in suite.log_path.read_text().splitlines()]
        assert f"pw={REDACTED}" in [entry["message"] for entry in entries]

    async def test_returned_secret_masks_claims_without_early_registration(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        class Suite(TestComponent):
            redact_ctx = ("sid",)

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"sid": _SID}

            def build_suite(self) -> TestComponent:
                return self.test("login", self._login)

            async def _login(self, ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
                utils.logger.info("session %s", ctx["sid"])
                raise TestFailure(f"FTL refused session {ctx['sid']}", "200", ctx["sid"])

        with caplog.at_level(logging.DEBUG, logger="hilt"):
            result = await Suite(name="pihole").run(env={"PHYSICAL_LOCATION": "bench-154"})
        haystack = _evidence(result, tmp_path / "artifacts", caplog)

        assert result.state is State.FAIL
        assert result.run_data["sid"] == REDACTED
        assert _SID.encode() not in haystack
        login = (
            result.summary_tree.children[0] if result.summary_tree.children else result.summary_tree
        )
        assert login.failure is not None
        assert str(login.failure) == f"FTL refused session {REDACTED}"
        assert login.failure.to_json()["received"] == REDACTED

    async def test_a_nested_suite_secret_is_masked_run_wide(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        class Child(TestComponent):
            redact_ctx = ("child_secret",)

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"child_secret": _TOKEN}

            def build_suite(self) -> TestComponent:
                return self.test("leaf", self._leaf)

            async def _leaf(self, ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
                utils.logger.info("child holds %s", ctx["child_secret"])
                return PASS

        class Parent(TestComponent):
            redact_ctx = ("parent_secret",)

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"parent_secret": _SID}

            def build_suite(self) -> TestComponent:
                return self.sequence(
                    "steps", [Child(name="child"), self.test("after", self._after)]
                )

            async def _after(self, ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
                # The child's secret is not in this ctx, but it is in the record's
                # registry: a secret is secret wherever it appears.
                utils.logger.info("parent saw %s and %s", ctx["parent_secret"], _TOKEN)
                return PASS

        with caplog.at_level(logging.DEBUG, logger="hilt"):
            result = await Parent(name="rack").run(env={"PHYSICAL_LOCATION": "bench-154"})
        haystack = _evidence(result, tmp_path / "artifacts", caplog)

        assert result.state is State.PASS
        assert _SID.encode() not in haystack
        assert _TOKEN.encode() not in haystack
        assert result.run_data["parent_secret"] == REDACTED


def _files(root: Path, pattern: str) -> list[Path]:
    """The run's files matching ``pattern``; listed here so the readers do the only I/O."""
    return sorted(root.rglob(pattern))


def _names_a_file(pointer: object) -> bool:
    return Path(str(pointer)).is_file()


def _recorded_failures(root: Path) -> dict[str, dict[str, Any]]:
    """Each settled node's failure as ``result.json`` holds it, by node name."""
    found: dict[str, dict[str, Any]] = {}

    def walk(node: dict[str, Any]) -> None:
        if node["failure"] is not None:
            found[node["name"]] = node["failure"]
        for child in node["children"]:
            walk(child)

    walk(json.loads(_files(root, "result.json")[0].read_text())["summary_tree"])
    return found


async def _refused_records(root: Path) -> list[str]:
    """Open every record under ``root`` as the Inspector does; name what it refuses."""
    refused: list[str] = []
    opened = await TreeReader().read_selected(_files(root, "result.json")[0])
    if isinstance(opened, ArtifactDiagnostic):
        refused.append(f"result.json: {opened.message}")
    for path in _files(root, "*.artifact"):
        capture = await ArtifactReader(path.parent).read(str(path))
        if isinstance(capture, ArtifactDiagnostic):
            refused.append(f"{path.name}: {capture.message}")
    for path in _files(root, "timeline.jsonl"):
        for row in (await TimelineReader().read(path)).rows:
            if isinstance(row, TimelineDiagnostic):
                refused.append(f"timeline line {row.line_number}: {row.message}")
            elif "artifact_path" in row.data and not _names_a_file(row.data["artifact_path"]):
                refused.append(f"pointer names no file: {row.data['artifact_path']}")
    return refused


class TestTheRecordStillOpens:
    """Redaction hides the suite's values; it never rewrites what a reader opens by.

    Each secret below spells a field the framework writes on some record: a digit of
    every timestamp and of ``format_version``, a state, the constant ``true``, an
    artifact's name and type, a character of every path. Masked as text they made the
    artifact, its pointer, or the whole ``result.json`` unreadable (issue #176).
    """

    @pytest.mark.parametrize("verdict", ["pass", "fail", "missing"])
    @pytest.mark.parametrize(
        "secret",
        [
            datetime.now(UTC).strftime("%Y"),
            "1",
            "0",
            "-",
            "a",
            "true",
            "Fail",
            "Aborted",
            "posture",
            "survey",
        ],
    )
    async def test_every_record_opens_whatever_the_secret_spells(
        self, tmp_path: Path, secret: str, verdict: str
    ) -> None:
        class Suite(TestComponent):
            redact_ctx = ("pin",)

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"pin": secret}

            def build_suite(self) -> TestComponent:
                return self.test("survey", self._survey)

            async def _survey(self, ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
                await utils.capture_artifact(
                    Artifact(name="posture", type="survey", data={"pin": ctx["pin"]})
                )
                if verdict == "fail":
                    raise TestFailure("unit refused the login", "200", ctx["pin"])
                return PASS if verdict == "pass" else 42  # pyright: ignore[reportReturnType]

        await Suite(name="rack").run(env={"PHYSICAL_LOCATION": "bench-176"})

        root = tmp_path / "artifacts"
        assert await _refused_records(root) == []
        # The value the suite put on the record is still hidden.
        capture = json.loads(next(root.rglob("*.artifact")).read_text())
        assert capture["data"] == {"pin": REDACTED}

    async def test_one_field_name_is_the_suites_on_one_failure_and_the_frameworks_on_another(
        self, tmp_path: Path
    ) -> None:
        # The result schema leaves a failure open, so a suite's failure may carry a
        # ``banner`` and a ``node`` of its own. On a missing verdict the framework
        # writes those two fields. One secret here spells the framework's banner, and
        # the suite's fields hold the session id.
        banner = MissingVerdict.BANNER

        class Refused(TestFailure):
            def to_json(self) -> dict[str, Any]:
                return {**super().to_json(), "banner": f"{banner} {_SID}", "node": _SID}

        class Suite(TestComponent):
            redact_ctx = ("sid", "word")

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"sid": _SID, "word": banner}

            def build_suite(self) -> TestComponent:
                # Side by side: a sequence would stop at the first failure and leave
                # the second claim pending.
                return self.parallel(
                    "claims",
                    [
                        self.test("refused", self._refused),
                        self.test("unanswered", self._unanswered),
                    ],
                )

            async def _refused(self, ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
                raise Refused("unit refused the login")

            async def _unanswered(self, ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
                return 42  # pyright: ignore[reportReturnType]

        await Suite(name="rack").run(env={"PHYSICAL_LOCATION": "bench-176"})

        root = tmp_path / "artifacts"
        assert await _refused_records(root) == []
        assert _SID.encode() not in _artifact_bytes(root)
        failures = _recorded_failures(root)
        assert failures["refused"] == {
            "name": "Refused",
            "fail_message": "unit refused the login",
            "state": "Fail",
            "banner": f"{REDACTED} {REDACTED}",
            "node": REDACTED,
        }
        unanswered = failures["unanswered"]
        assert unanswered["name"] == "MissingVerdict"
        assert unanswered["state"] == "Aborted"
        assert unanswered["banner"] == banner
        assert unanswered["node"] == "unanswered"
        assert unanswered["bug"] is True
        # The message is text and spells the banner, so the mask still reaches it.
        assert unanswered["fail_message"].startswith(f"{REDACTED} IN unanswered")

    async def test_a_pointer_an_author_writes_by_hand_is_masked(self, tmp_path: Path) -> None:
        # Only the framework's own pointer is exempt, and by its type. The same four
        # keys in an author's ``extra`` are values like any other.
        class Suite(TestComponent):
            redact_ctx = ("sid",)

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"sid": _SID}

            def build_suite(self) -> TestComponent:
                return self.test("forge", self._forge)

            async def _forge(self, ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
                utils.logger.info(
                    "by hand",
                    extra={
                        "artifact_name": ctx["sid"],
                        "artifact_path": f"/srv/{ctx['sid']}",
                        "artifact_timestamp": ctx["sid"],
                        "artifact_type": ctx["sid"],
                    },
                )
                return PASS

        await Suite(name="rack").run(env={"PHYSICAL_LOCATION": "bench-176"})

        written = _artifact_bytes(tmp_path / "artifacts")
        assert _SID.encode() not in written
        assert f'"artifact_path": "/srv/{REDACTED}"'.encode() in written


class TestEarlyRegistration:
    def test_registration_accepts_only_text_and_never_echoes_a_refused_value(self) -> None:
        with pytest.raises(TypeError, match=r"^register_secret requires a string$"):
            TestUtils().register_secret(12345)  # pyright: ignore[reportArgumentType]

    def test_registration_publishes_no_context_key(self) -> None:
        utils = TestUtils()
        utils.register_secret(_SID)
        assert node_runtime(utils).ctx == {}
        assert node_runtime(utils).redactions.mask(_SID) == REDACTED
