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
from enum import StrEnum
from pathlib import Path
from typing import Any, cast

import pytest

from hilt import (
    PASS,
    SKIPPED,
    ArpResolutionFailure,
    Artifact,
    ContractViolation,
    DeviceApiOperationFailure,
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
from hilt.hooks import AfterEachContext
from hilt.lifecycle import ChildBoundary, Slot, State
from hilt.redaction import REDACTED, Redactions, compile_redact_ctx, key_is_redacted
from hilt.run_data import snapshot_run_data
from hilt.timeline import ArtifactPointer
from hilt.utils import RunContext, ScopedLogger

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

        async def _blocklist(self, utils: TestUtils) -> Verdict:
            seen.values.append(utils.ctx["sid"])
            utils.logger.info("session %s carries %s", utils.ctx["sid"], utils.ctx["api_token"])
            utils.logger.debug("posture", extra={"session": utils.ctx["sid"]})
            await utils.capture_artifact(
                Artifact(name="posture", type="survey", data={"session": utils.ctx["sid"]})
            )
            return PASS({"note": f"sid {utils.ctx['sid']} ok"})

        async def _login(self, utils: TestUtils) -> Verdict:
            if fail:
                raise TestFailure(
                    f"FTL refused session {utils.ctx['sid']}",
                    "200",
                    utils.ctx["sid"],
                    evidence={"token_seen": utils.ctx["api_token"]},
                )
            return PASS

        async def cleanup(self, utils: TestUtils) -> None:
            seen.values.append(utils.ctx.get("sid"))
            utils.logger.info("ending session %s", utils.ctx.get("sid"))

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

                async def _t(self, utils: TestUtils) -> Verdict:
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

            async def _t(self, utils: TestUtils) -> Verdict:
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

    @pytest.mark.parametrize("spelled_by_the_marker", ["RED", "ACT", "ED>", "<", "REDACTED"])
    def test_a_marker_already_in_the_text_is_left_as_it_stands(
        self, spelled_by_the_marker: str
    ) -> None:
        # The marker is the framework's, whoever wrote this one. Searched, it read
        # ``<<REDACTED>ACTED>`` in any line that reached the mask a second time.
        redactions = Redactions()
        redactions.register("hunter2")
        redactions.register(spelled_by_the_marker)
        once = redactions.mask("pw=hunter2")

        assert once == f"pw={REDACTED}"
        assert redactions.mask(once) is once

    def test_a_secret_beside_a_marker_is_still_masked(self) -> None:
        redactions = Redactions()
        redactions.register("hunter2")
        redactions.register("RED")
        text = f"old={REDACTED} new=hunter2 colour=RED"

        assert redactions.mask(text) == f"old={REDACTED} new={REDACTED} colour={REDACTED}"

    def test_a_marker_bracket_is_not_part_of_a_secret(self) -> None:
        # ``=<`` is spelled here only with the marker's own bracket. The marker is not
        # text, so there is nothing to find, and the marker stays whole.
        redactions = Redactions()
        redactions.register("=<")
        redactions.register("D>.")

        assert redactions.mask(f"pw={REDACTED}. a=<b") == f"pw={REDACTED}. a{REDACTED}b"

    @pytest.mark.parametrize("value", [REDACTED, f"hilt-{REDACTED}-credential"])
    def test_a_value_that_holds_the_marker_is_not_taken_as_a_secret(self, value: str) -> None:
        # The marker is never searched, so such a value could not be found. The
        # registry does not pretend otherwise; the context warns the author.
        redactions = Redactions()
        redactions.register(value)

        assert not redactions
        assert redactions.mask(f"s {value} e") == f"s {value} e"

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

    def test_a_number_true_false_or_null_whose_json_text_holds_a_secret_is_the_string(self) -> None:
        # A redacted value is always a string, so the record still parses. A key is a
        # name and stays as written: masking one could fold two names into one.
        redactions = Redactions()
        redactions.register("200")
        redactions.register("true")
        redactions.register("false")
        redactions.register("null")
        redactions.register('{"user": "x",\n "pass": "y"}')
        payload = {
            "code": 200,
            "ports": 1200,
            "other": 404,
            "ratio": 200.5,
            "ok": True,
            "no": False,
            "empty": None,
            "creds": {"pass": "y", "user": "x"},
            "near": {"user": "x"},
            "sid-200": ["v"],
            "gap": "1\u2009V",
            "note": "port 200 open",
        }

        assert redactions.mask_json(payload) == {
            "code": REDACTED,
            "ports": REDACTED,
            "other": 404,
            "ratio": REDACTED,
            "ok": REDACTED,
            "no": REDACTED,
            "empty": REDACTED,
            "creds": REDACTED,
            "near": {"user": "x"},
            "sid-200": ["v"],
            "gap": REDACTED,
            "note": f"port {REDACTED} open",
        }
        # The record handed in is published as an object, so it stays one even when it
        # is the credential itself. Every value in it is redacted.
        assert redactions.mask_json({"user": "x", "pass": "y"}) == {
            "user": REDACTED,
            "pass": REDACTED,
        }
        assert redactions.mask_json(200) == REDACTED
        assert redactions.mask_json(1200) == REDACTED
        assert redactions.mask_json(200.5) == REDACTED
        assert redactions.mask_json(True) == REDACTED
        assert redactions.mask_json(False) == REDACTED
        assert redactions.mask_json(None) == REDACTED
        # ``1`` equals ``True`` in Python and is a different text in the record.
        assert redactions.mask_json(1) == 1
        handle = _Handle()
        assert redactions.mask_json({"session": handle})["session"] is handle
        # A list is the same rule as a mapping, spacing included. The object handed
        # to the mask stays one; a member of a record does not.
        listed = Redactions()
        listed.register(" [1,  2] ")
        assert listed.mask_json({"seq": [1, 2], "longer": [1, 2, 3]}) == {
            "seq": REDACTED,
            "longer": [1, 2, 3],
        }
        assert listed.mask_json([1, 2]) == [REDACTED, REDACTED]

    def test_a_marker_already_in_json_text_is_not_taken_for_a_secret(self) -> None:
        # The string was masked as it is today. What remains is the marker, and the
        # marker's own letters are not a secret in the JSON text either.
        redactions = Redactions()
        redactions.register("RED")
        marked = f"pw={REDACTED}"

        assert redactions.mask_json(marked) == marked
        assert redactions.mask_json({"line": marked})["line"] == marked

    def test_mask_record_leaves_the_value_the_framework_wrote(self) -> None:
        # A reader opens the record by the fields the framework wrote. The mask is
        # text matching, so a secret that spells one of them would otherwise rewrite
        # it. A field the framework did not claim is redacted like any other value.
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

    def test_the_view_keeps_the_secret_under_a_second_key_without_the_registry(self) -> None:
        # The registry is what hides it. Without one the view is by key name only,
        # which is the defect: this pins that the argument does the work.
        ctx, _ = self._context({"sid": _SID, "copy": _SID})
        assert snapshot_run_data(ctx, redacted=ctx.redacted)["copy"] == _SID

    def test_the_measurements_slot_is_added_outside_the_mask(self) -> None:
        # The slot is the framework's and typed. A ctx entry that borrows its name is
        # dropped as before, and the slot stays the empty list.
        ctx, redactions = self._context({"sid": _SID, "measurements": [_SID]})
        view = snapshot_run_data(ctx, redacted=ctx.redacted, redactions=redactions)
        assert view == {"measurements": [], "sid": REDACTED}

    def test_a_ctx_entry_that_is_a_secrets_data_is_redacted_whole(self) -> None:
        # The entry is a member of the view. ``mask_json`` on the object itself would
        # keep the object and redact its values; the view writes ``<REDACTED>``.
        redactions = Redactions()
        redactions.register('{"user": "x"}')
        redactions.register("200")
        view = snapshot_run_data(
            {"creds": {"user": "x"}, "code": 200, "other": 404},
            redactions=redactions,
        )

        assert view == {
            "measurements": [],
            "creds": REDACTED,
            "code": REDACTED,
            "other": 404,
        }

    def test_the_marker_under_a_redacted_key_is_not_masked_again(self) -> None:
        # ``RED`` is spelled by the marker the view writes for ``sid``. Masked again
        # with the entries that follow, that marker read ``<<REDACTED>ACTED>``.
        ctx, redactions = self._context({"sid": "RED", "note": "RED light"})
        view = snapshot_run_data(ctx, redacted=ctx.redacted, redactions=redactions)
        assert view == {"measurements": [], "sid": REDACTED, "note": f"{REDACTED} light"}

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

    def test_a_pointer_is_left_alone_and_an_author_dict_with_its_keys_is_not(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        # The four keys do not earn the exemption. The framework's pointer does,
        # because those values are the file it just wrote.
        redactions = Redactions()
        redactions.register("200")
        logger = ScopedLogger(logging.getLogger("hilt.pointer"), ("rack",), redactions=redactions)
        pointer = ArtifactPointer(
            name="pin200",
            kind="survey",
            path=Path("/tmp/pin200.artifact"),
            timestamp="2026-12-12T00:00:00.200Z",
        )
        with caplog.at_level(logging.DEBUG, logger="hilt.pointer"):
            logger.info("saved", extra=pointer)
            logger.info("author", extra={"artifact_name": "pin200", "n": 200})

        saved = caplog.records[0]
        author = caplog.records[1]
        assert getattr(saved, "artifact_name", None) == "pin200"
        assert getattr(saved, "artifact_path", None) == "/tmp/pin200.artifact"
        assert getattr(saved, "artifact_timestamp", None) == "2026-12-12T00:00:00.200Z"
        assert getattr(saved, "artifact_type", None) == "survey"
        assert getattr(author, "artifact_name", None) == f"pin{REDACTED}"
        assert getattr(author, "n", None) == REDACTED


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

    def test_a_failures_authored_number_is_the_string(self) -> None:
        redactions = Redactions()
        redactions.register("200")
        failure = TestFailure(
            "port 200 open",
            200,
            200.5,
            evidence={"ports": 1200, "note": "port 200 open", "gap": "1\u2009V"},
        )
        bind_redactions(failure, redactions)

        assert failure.to_json() == {
            "name": "TestFailure",
            "fail_message": f"port {REDACTED} open",
            "state": "Fail",
            "expected": REDACTED,
            "received": REDACTED,
            "evidence": {"ports": REDACTED, "note": f"port {REDACTED} open", "gap": REDACTED},
        }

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
        # The fields a reader branches on are the framework's. A secret that spells
        # one must not rewrite it: here every such value is itself registered.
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


class TestNumericSeal:
    async def test_author_surfaces_seal_a_number_and_the_frameworks_fields_stay(
        self, tmp_path: Path
    ) -> None:
        class Suite(TestComponent):
            redact_ctx = ("pin_text", "bundle", "one", "two")

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                utils.measure("rail", 200, unit="mV")
                return {
                    "pin_text": "200",
                    "bundle": '{"user": "x", "pass": "y"}',
                    "one": "1",
                    "two": "2",
                    "code": 200,
                    "ports": 1200,
                    "ratio": 200.5,
                    "ones": 1,
                    "other": 404,
                    "ok": True,
                    "gap": "1\u2009V",
                    "note": "port 200 open",
                    "creds": {"user": "x", "pass": "y"},
                    "near": {"user": "x"},
                }

            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _claim(self, utils: TestUtils) -> Verdict:
                await utils.capture_artifact(
                    Artifact(
                        name="pin200",
                        type="survey",
                        data={
                            "pin": 200,
                            "creds": {"pass": "y", "user": "x"},
                            "ones": 1,
                        },
                    )
                )
                return PASS(
                    {
                        "seen_code": 200,
                        "seen_ports": 1200,
                        "seen_ratio": 200.5,
                        "seen_ones": 1,
                        "seen_other": 404,
                        "seen_ok": True,
                        "seen_gap": "1\u2009V",
                        "seen_note": "port 200 open",
                        "seen_creds": {"user": "x", "pass": "y"},
                    }
                )

        result = await Suite(name="bench").run(env={"PHYSICAL_LOCATION": "bench-197"})

        assert result.state is State.PASS
        assert result.to_json()["format_version"] == 2
        assert result.run_data["code"] == REDACTED
        assert result.run_data["ports"] == REDACTED
        assert result.run_data["ratio"] == REDACTED
        assert result.run_data["ones"] == REDACTED
        assert result.run_data["other"] == 404
        assert result.run_data["ok"] is True
        assert result.run_data["gap"] == REDACTED
        assert result.run_data["note"] == f"port {REDACTED} open"
        assert result.run_data["creds"] == REDACTED
        assert result.run_data["near"] == {"user": "x"}
        assert result.run_data["pin_text"] == REDACTED
        reading = result.run_data["measurements"][0]
        assert reading == result.summary_tree.measurements[0]
        assert reading["value"] == 200
        assert reading["name"] == "rail"
        assert str(reading["timestamp"]).endswith("Z")
        assert REDACTED not in json.dumps(reading)

        evidence_nodes = [node for node in _walk(result.summary_tree) if node.evidence]
        assert len(evidence_nodes) == 1
        assert evidence_nodes[0].evidence == {
            "seen_code": REDACTED,
            "seen_ports": REDACTED,
            "seen_ratio": REDACTED,
            "seen_ones": REDACTED,
            "seen_other": 404,
            "seen_ok": True,
            "seen_gap": REDACTED,
            "seen_note": f"port {REDACTED} open",
            "seen_creds": REDACTED,
        }

        root = tmp_path / "artifacts"
        saved = json.loads(next(root.rglob("result.json")).read_text(encoding="utf-8"))
        assert saved["format_version"] == 2
        artifact = json.loads(next(root.rglob("*.artifact")).read_text(encoding="utf-8"))
        assert artifact["format_version"] == 1
        assert artifact["name"] == "pin200"
        assert artifact["type"] == "survey"
        assert str(artifact["timestamp"]).endswith("Z")
        assert REDACTED not in artifact["timestamp"]
        assert artifact["data"] == {"pin": REDACTED, "creds": REDACTED, "ones": REDACTED}
        timelines = [
            json.loads(line)
            for path in root.rglob("timeline.jsonl")
            for line in path.read_text(encoding="utf-8").splitlines()
        ]
        pointer = next(record for record in timelines if record.get("artifact_name") == "pin200")
        assert pointer["artifact_type"] == "survey"
        assert "pin200" in pointer["artifact_path"]
        assert str(pointer["artifact_timestamp"]).endswith("Z")
        assert REDACTED not in pointer["artifact_timestamp"]

    async def test_a_timeout_record_stays_typed_while_the_same_number_in_run_data_does_not(
        self, tmp_path: Path
    ) -> None:
        class Suite(TestComponent):
            redact_ctx = ("dwell_text",)

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                utils.measure("rail", 5, unit="V")
                return {"dwell_text": "0.05", "dwell": 0.05}

            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim, fail_after=0.05)

            async def _claim(self, utils: TestUtils) -> Verdict:
                await asyncio.sleep(30)
                return PASS

        result = await asyncio.wait_for(
            Suite(name="bench").run(env={"PHYSICAL_LOCATION": "bench-197"}),
            5,
        )

        assert result.state is State.FAIL
        claim = next(node for node in _walk(result.summary_tree) if node.timeout is not None)
        assert claim.timeout is not None
        assert claim.timeout.budget_seconds == 0.05
        assert isinstance(claim.timeout.elapsed_seconds, float)
        timeout = claim.timeout.to_json()
        assert timeout["reason"] == "timeout"
        assert timeout["declared"] == "fail_after"
        assert timeout["budget_seconds"] == 0.05
        assert isinstance(timeout["elapsed_seconds"], float)
        assert result.run_data["dwell"] == REDACTED
        assert result.run_data["measurements"][0]["value"] == 5
        saved = json.loads(
            next((tmp_path / "artifacts").rglob("result.json")).read_text(encoding="utf-8")
        )
        assert saved["format_version"] == 2
        assert saved["summary_tree"]["children"][0]["timeout"]["budget_seconds"] == 0.05


def _walk(node: SummaryTreeNode) -> list[SummaryTreeNode]:
    found = [node]
    for child in node.children:
        found.extend(_walk(child))
    return found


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

    async def test_run_data_hides_a_secret_returned_under_a_second_key(
        self, tmp_path: Path
    ) -> None:
        # The reproduction of issue #180: ``run_data`` in ``result.json`` published
        # the credential that the log beside it already hid.
        class Suite(TestComponent):
            redact_ctx = ("pw",)

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"pw": "hunter2", "note": "login pw=hunter2"}

            def build_suite(self) -> TestComponent:
                return self.test("claim", self._claim)

            async def _claim(self, utils: TestUtils) -> Verdict:
                utils.logger.info("note: %s", utils.ctx["note"])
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
        timelines = "\n".join(path.read_text() for path in root.rglob("timeline.jsonl"))
        assert f"note: login pw={REDACTED}" in timelines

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

            async def _login(self, utils: TestUtils) -> Verdict:
                raise RuntimeError(f"socket for {utils.ctx['sid']} vanished")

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

    @pytest.mark.parametrize("write", ["setdefault", "ior"])
    async def test_a_secret_inserted_by_setdefault_or_ior_is_masked_run_wide(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture, write: str
    ) -> None:
        # ``dict.setdefault`` and ``dict.__ior__`` insert at C level without passing
        # through ``__setitem__``; each override must register on its own, or the ctx
        # view says REDACTED while the secret sits in the timeline and the failure.
        class Suite(TestComponent):
            redact_ctx = ("sid",)

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                # ``|=`` on the property would rebind it; the write goes to the mapping.
                ctx = utils.ctx
                assert isinstance(ctx, RunContext)
                if write == "setdefault":
                    ctx.setdefault("sid", _SID)
                else:
                    ctx |= {"sid": _SID}
                return {}

            def build_suite(self) -> TestComponent:
                return self.test("login", self._login)

            async def _login(self, utils: TestUtils) -> Verdict:
                utils.logger.info("session %s", utils.ctx["sid"])
                raise TestFailure(
                    f"FTL refused session {utils.ctx['sid']}", "200", utils.ctx["sid"]
                )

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

    async def test_a_marker_just_written_is_not_rewritten_by_a_second_secret(
        self, tmp_path: Path
    ) -> None:
        # The reproduction of issue #181. The marker written over ``hunter2`` spells
        # ``RED``, and a mask that searched what it had written recorded
        # ``pw=<<REDACTED>ACTED>`` in the log and in the failure alike.
        class Suite(TestComponent):
            redact_ctx = ("pw", "tag")

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"pw": "hunter2", "tag": "RED"}

            def build_suite(self) -> TestComponent:
                return self.test("login", self._login)

            async def _login(self, utils: TestUtils) -> Verdict:
                utils.logger.info("pw=hunter2")
                raise TestFailure("pw=hunter2", "200", "401")

        result = await Suite(name="pihole").run()

        assert result.state is State.FAIL
        assert result.run_data == {"measurements": [], "pw": REDACTED, "tag": REDACTED}
        messages = [
            json.loads(line)["message"]
            for path in (tmp_path / "artifacts").rglob("timeline.jsonl")
            for line in path.read_text().splitlines()
        ]
        assert f"pw={REDACTED}" in messages
        assert not any("<<" in message for message in messages)
        login = (
            result.summary_tree.children[0] if result.summary_tree.children else result.summary_tree
        )
        assert login.failure is not None
        assert str(login.failure) == f"pw={REDACTED}"

    async def test_a_nested_suite_secret_is_masked_run_wide(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        class Child(TestComponent):
            redact_ctx = ("child_secret",)

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"child_secret": _TOKEN}

            def build_suite(self) -> TestComponent:
                return self.test("leaf", self._leaf)

            async def _leaf(self, utils: TestUtils) -> Verdict:
                utils.logger.info("child holds %s", utils.ctx["child_secret"])
                return PASS

        class Parent(TestComponent):
            redact_ctx = ("parent_secret",)

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"parent_secret": _SID}

            def build_suite(self) -> TestComponent:
                return self.sequence(
                    "steps", [Child(name="child"), self.test("after", self._after)]
                )

            async def _after(self, utils: TestUtils) -> Verdict:
                # The child's secret is not in this ctx, but it is in the record's
                # registry: a secret is secret wherever it appears.
                utils.logger.info("parent saw %s and %s", utils.ctx["parent_secret"], _TOKEN)
                return PASS

        with caplog.at_level(logging.DEBUG, logger="hilt"):
            result = await Parent(name="rack").run(env={"PHYSICAL_LOCATION": "bench-154"})
        haystack = _evidence(result, tmp_path / "artifacts", caplog)

        assert result.state is State.PASS
        assert _SID.encode() not in haystack
        assert _TOKEN.encode() not in haystack
        assert result.run_data["parent_secret"] == REDACTED


# --- every marker is written once (#181) ---------------------------------------------
#
# A marker that a secret cut into reads ``<<REDACTED>ACTED>``, and a Floor Technician
# cannot tell that from damaged text. Two things keep it off the record. The framework
# masks author text once on its way out, and the mask leaves a marker it is handed as
# it stands, because the framework does not own every line: a hook can log text that
# has been masked already. The channels below are the ways author text reaches the
# record; the test sends the same line down each and reads every surface.

_LINE = "pw=hunter2"


async def _logs_it(utils: TestUtils) -> Verdict:
    utils.logger.info("pw=%s", "hunter2")
    utils.logger.info(_LINE, extra={"note": _LINE})
    return PASS


async def _passes_with_it_as_evidence(utils: TestUtils) -> Verdict:
    return PASS({"note": _LINE})


async def _fails_with_it(utils: TestUtils) -> Verdict:
    raise TestFailure(_LINE, _LINE, _LINE, evidence={"note": _LINE})


async def _skips_with_it(utils: TestUtils) -> Verdict:
    return SKIPPED(f"{_LINE} stays", evidence={"note": _LINE})


async def _skips_with_it_where_a_reason_belongs(utils: TestUtils) -> Verdict:
    return SKIPPED([_LINE])  # pyright: ignore[reportArgumentType]


async def _raises_it_as_a_stray_exception(utils: TestUtils) -> Verdict:
    raise RuntimeError(_LINE)


async def _raises_it_from_a_failure(utils: TestUtils) -> Verdict:
    try:
        raise TestFailure(_LINE, "200", "401")
    except TestFailure as refused:
        raise RuntimeError(_LINE) from refused


# These two framework errors have no ``to_json``, so a record renders them with
# ``str()``. Once the boundary has bound them, that text is already masked when the
# record's own mask reaches it. A ``RuntimeError`` in the same place is raw, which is
# why the stray exception above could never show a second pass.
async def _raises_it_as_a_device_api_failure(utils: TestUtils) -> Verdict:
    raise DeviceApiOperationFailure(
        _LINE, handle="bmc", operation="request", method="GET", path="/login"
    )


async def _raises_it_as_an_arp_failure(utils: TestUtils) -> Verdict:
    raise ArpResolutionFailure(_LINE, mac="00:11:22:33:44:55", host="bench")


async def _fails_holding_a_failure_that_says_it(utils: TestUtils) -> Verdict:
    raise TestFailure(_LINE, "200", TestFailure(_LINE, _LINE, "401"))


async def _fails_holding_an_exception_that_says_it(utils: TestUtils) -> Verdict:
    raise TestFailure(_LINE, "200", RuntimeError(_LINE))


async def _fails_with_evidence_under_a_ctx_key(utils: TestUtils) -> Verdict:
    raise TestFailure(_LINE, "200", _LINE, evidence={"pw": _LINE})


async def _captures_it(utils: TestUtils) -> Verdict:
    await utils.capture_artifact(Artifact(name="note", type="survey", data={"note": _LINE}))
    return PASS


async def _returns_it_in_place_of_a_verdict(utils: TestUtils) -> Verdict:
    return _LINE  # pyright: ignore[reportReturnType]


async def _passes(utils: TestUtils) -> Verdict:
    return PASS


async def _cleanup_fails_with_it(utils: TestUtils) -> None:
    raise TestFailure(_LINE, _LINE, _LINE)


async def _cleanup_raises_it(utils: TestUtils) -> None:
    raise RuntimeError(_LINE)


async def _cleanup_is_quiet(utils: TestUtils) -> None:
    return None


def _causes(record: Any) -> list[Any]:
    """Every ``cause`` entry in a rendered record, at any depth."""
    if isinstance(record, dict):
        fields = cast("dict[str, Any]", record)
        held: list[Any] = [fields["cause"]] if "cause" in fields else []
        return held + [cause for value in fields.values() for cause in _causes(value)]
    if isinstance(record, list):
        return [cause for value in cast("list[Any]", record) for cause in _causes(value)]
    return []


_CHANNELS = [
    (_logs_it, _cleanup_is_quiet),
    (_passes_with_it_as_evidence, _cleanup_is_quiet),
    (_fails_with_it, _cleanup_is_quiet),
    (_skips_with_it, _cleanup_is_quiet),
    (_skips_with_it_where_a_reason_belongs, _cleanup_is_quiet),
    (_raises_it_as_a_stray_exception, _cleanup_is_quiet),
    (_raises_it_from_a_failure, _cleanup_is_quiet),
    (_raises_it_as_a_device_api_failure, _cleanup_is_quiet),
    (_raises_it_as_an_arp_failure, _cleanup_is_quiet),
    (_fails_holding_a_failure_that_says_it, _cleanup_is_quiet),
    (_fails_holding_an_exception_that_says_it, _cleanup_is_quiet),
    (_fails_with_evidence_under_a_ctx_key, _cleanup_is_quiet),
    (_captures_it, _cleanup_is_quiet),
    (_returns_it_in_place_of_a_verdict, _cleanup_is_quiet),
    (_passes, _cleanup_fails_with_it),
    (_passes, _cleanup_raises_it),
    (_fails_with_it, _cleanup_fails_with_it),
]


class TestEveryMarkerIsWrittenOnce:
    @pytest.mark.parametrize(
        ("leaf", "cleanup"),
        _CHANNELS,
        ids=[f"{leaf.__name__}-{cleanup.__name__}" for leaf, cleanup in _CHANNELS],
    )
    @pytest.mark.parametrize("nested", [False, True], ids=["root", "nested"])
    async def test_no_surface_shows_a_cut_marker(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
        leaf: Any,
        cleanup: Any,
        nested: bool,
    ) -> None:
        class Unit(TestComponent):
            redact_ctx = ("pw", "tag")

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"pw": "hunter2", "tag": "RED"}

            def build_suite(self) -> TestComponent:
                return self.sequence("steps", [self.test("leaf", self._leaf)])

            async def _leaf(self, utils: TestUtils) -> Verdict:
                return await leaf(utils)

            async def cleanup(self, utils: TestUtils) -> None:
                await cleanup(utils)

        class Rack(TestComponent):
            def build_suite(self) -> TestComponent:
                return self.sequence("units", [Unit(name="unit")])

        suite = Rack(name="rack") if nested else Unit(name="unit")
        with caplog.at_level(logging.DEBUG, logger="hilt"):
            result = await suite.run(env={"PHYSICAL_LOCATION": "bench-181"})

        # With every whole marker taken out, what is left of a cut one is its tail.
        published = _evidence(result, tmp_path / "artifacts", caplog)
        remainder = published.replace(REDACTED.encode(), b"")
        cut = [found.start() for found in re.finditer(rb"ACTED>", remainder)]
        assert not cut, [remainder[max(0, at - 90) : at + 10] for at in cut[:3]]
        # The stray exception is the author's object and is left as raised, so the
        # secret is looked for where the framework writes: the run directory, the
        # process log, and the result.
        written = b"\n".join(
            [
                _artifact_bytes(tmp_path / "artifacts"),
                "\n".join(record.getMessage() for record in caplog.records).encode(),
                json.dumps(result.to_json(), ensure_ascii=False, default=str).encode(),
            ]
        )
        assert b"hunter2" not in written

    async def test_the_skip_line_in_the_timeline_reads_as_the_node_does(
        self, tmp_path: Path
    ) -> None:
        # Cayde's reproduction on !242. The boundary masked the reason and then logged
        # it, and the logger masked the line again: the node said
        # ``pw=<REDACTED> stays`` and the timeline said ``pw=<<REDACTED>ACTED> stays``.
        class Unit(TestComponent):
            redact_ctx = ("pw", "tag")

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"pw": "hunter2", "tag": "RED"}

            def build_suite(self) -> TestComponent:
                return self.test("rotate", self._rotate)

            async def _rotate(self, utils: TestUtils) -> Verdict:
                return SKIPPED("pw=hunter2 stays")

        result = await Unit(name="unit").run()

        rotate = (
            result.summary_tree.children[0] if result.summary_tree.children else result.summary_tree
        )
        assert rotate.skip_reason == f"pw={REDACTED} stays"
        messages = [
            json.loads(line)["message"]
            for path in (tmp_path / "artifacts").rglob("timeline.jsonl")
            for line in path.read_text().splitlines()
        ]
        assert f"Skipped: pw={REDACTED} stays" in messages

    @pytest.mark.parametrize(
        ("leaf", "raised"),
        [
            (_raises_it_as_a_device_api_failure, "DeviceApiOperationFailure"),
            (_raises_it_as_an_arp_failure, "ArpResolutionFailure"),
        ],
        ids=["device api", "arp"],
    )
    async def test_a_framework_error_with_no_record_of_its_own_reads_whole_in_the_record(
        self, tmp_path: Path, leaf: Any, raised: str
    ) -> None:
        # Cayde's second reproduction on !242. The timeline and ``fail_message`` were
        # whole, and ``cause.message`` beside them read ``pw=<<REDACTED>ACTED>``, in
        # the live failure and in ``result.json``.
        class Unit(TestComponent):
            redact_ctx = ("pw", "tag")

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"pw": "hunter2", "tag": "RED"}

            def build_suite(self) -> TestComponent:
                return self.test("leaf", self._leaf)

            async def _leaf(self, utils: TestUtils) -> Verdict:
                return await leaf(utils)

        result = await Unit(name="unit").run()

        saved = json.loads(next((tmp_path / "artifacts").rglob("result.json")).read_text())
        for record in (result.to_json(), saved):
            assert {"name": raised, "message": f"pw={REDACTED}"} in _causes(record), record
            assert "hunter2" not in json.dumps(record, default=str)

    def test_a_hook_failure_that_holds_such_an_error_reads_whole_too(self) -> None:
        # ``ExternalIntegrationFailure`` keeps the integrator's error on ``cause`` and
        # renders it the same way, so it took the same second pass.
        redactions = Redactions()
        redactions.register("hunter2")
        redactions.register("RED")
        held = DeviceApiOperationFailure(
            _LINE, handle="bmc", operation="request", method="GET", path="/login"
        )
        halted = ExternalIntegrationFailure("after_each", held)
        bind_redactions(halted, redactions)

        assert halted.to_json()["cause"] == {
            "name": "DeviceApiOperationFailure",
            "message": f"pw={REDACTED}",
        }

    @pytest.mark.parametrize(
        "leaf",
        [_fails_with_it, _skips_with_it, _passes_with_it_as_evidence],
        ids=["failure", "skip reason", "evidence"],
    )
    async def test_a_hook_that_logs_the_result_it_was_handed_keeps_the_marker_whole(
        self, tmp_path: Path, leaf: Any
    ) -> None:
        # The result a hook is handed has been masked, and the hook's logger masks
        # the line again. This is the one double pass the framework cannot remove,
        # so the mask itself has to leave the first marker alone.
        class Unit(TestComponent):
            redact_ctx = ("pw", "tag")

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"pw": "hunter2", "tag": "RED"}

            def build_suite(self) -> TestComponent:
                return self.test("leaf", self._leaf)

            async def _leaf(self, utils: TestUtils) -> Verdict:
                return await leaf(utils)

        async def after_each(ctx: AfterEachContext) -> None:
            node = ctx.result.summary_tree
            ctx.logger.info("hook saw failure: %s", ctx.result.failure)
            ctx.logger.info("hook saw skip: %s", node.skip_reason)
            ctx.logger.info("hook saw evidence: %s", node.evidence)

        await Unit(name="unit").run(after_each=after_each)

        seen = [
            message
            for path in (tmp_path / "artifacts").rglob("timeline.jsonl")
            for line in path.read_text().splitlines()
            if (message := json.loads(line)["message"]).startswith("hook saw")
        ]
        assert any(f"pw={REDACTED}" in message for message in seen), seen
        assert not any("<<" in message or "hunter2" in message for message in seen), seen

    @pytest.mark.parametrize("value", [REDACTED, f"hilt-{REDACTED}-credential"])
    async def test_the_author_is_warned_that_the_marker_cannot_be_redacted(
        self, tmp_path: Path, value: str
    ) -> None:
        # Ty's ruling of 2026-12-10: the marker is the framework's, and an author who
        # puts it under a redacted key is told so once, by key and never by value.
        class Unit(TestComponent):
            redact_ctx = ("pw", "sid")

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return {"pw": value, "sid": "hunter2"}

            def build_suite(self) -> TestComponent:
                return self.sequence(
                    "steps", [self.test("one", self._passes), self.test("two", self._passes)]
                )

            async def _passes(self, utils: TestUtils) -> Verdict:
                utils.logger.info("sid=hunter2")
                return PASS

        result = await Unit(name="unit").run()

        assert result.state is State.PASS
        assert result.run_data["pw"] == REDACTED
        timelines = [
            [json.loads(line) for line in path.read_text().splitlines()]
            for path in (tmp_path / "artifacts").rglob("timeline.jsonl")
        ]
        records = [record for timeline in timelines for record in timeline]
        warnings = [record for record in records if "cannot be redacted" in record["message"]]
        # Once, though both leaves share the context and close it again.
        assert len(warnings) == 1, warnings
        warning = warnings[0]["message"]
        assert warnings[0]["level"] == "warning"
        assert warning.startswith("ctx key 'pw' is named in redact_ctx")
        assert "credential" not in warning
        assert "'sid'" not in warning
        # The other key is a secret like any other.
        assert f"sid={REDACTED}" in {record["message"] for record in records}

    def test_a_record_built_on_its_parents_is_masked_once(self) -> None:
        # ``ContractViolation.to_json`` starts from ``TestFailure.to_json``. Both are
        # wrapped to mask, and the second pass cut the marker the first had written.
        redactions = Redactions()
        redactions.register("hunter2")
        redactions.register("RED")
        violation = ContractViolation.escaped("login", RuntimeError(_LINE))
        bind_redactions(violation, redactions)

        record = violation.to_json()

        assert f"RuntimeError escaped the node: pw={REDACTED};" in record["fail_message"]
        assert record["cause"] == {"name": "RuntimeError", "message": f"pw={REDACTED}"}

    def test_a_failure_held_by_a_recorded_one_is_masked_once(self) -> None:
        redactions = Redactions()
        redactions.register("hunter2")
        redactions.register("RED")
        held = TestFailure(_LINE, "200", "401")
        holder = ContractViolation("login", "the claim raised", cause=held)
        bind_redactions(holder, redactions)

        assert holder.to_json()["cause"]["fail_message"] == f"pw={REDACTED}"
        assert held.to_json()["fail_message"] == f"pw={REDACTED}"

    def test_an_unrecorded_failure_that_holds_a_recorded_one_still_hides_the_secret(
        self,
    ) -> None:
        # The holder was never bound. The failure it holds was, and that rendering
        # masks its own record. The holder borrows the same registry for its own
        # fields, so the secret stays off both.
        redactions = Redactions()
        redactions.register("hunter2")
        recorded = TestFailure(_LINE, "200", "401")
        bind_redactions(recorded, redactions)
        unrecorded = TestFailure("wrapped", "200", recorded)

        record = unrecorded.to_json()

        assert "hunter2" not in json.dumps(record)
        assert record["received"]["fail_message"] == f"pw={REDACTED}"

    def test_a_nested_contract_violation_keeps_its_bug_flag(self) -> None:
        # Line 5 has no depth. ``true`` registered used to blank the inner ``bug``.
        redactions = Redactions()
        redactions.register("true")
        inner = ContractViolation("inner", "bug is true in the cause")
        holder = ContractViolation("login", "the holder", cause=inner)
        bind_redactions(holder, redactions)

        record = holder.to_json()
        cause = record["cause"]

        assert record["bug"] is True
        assert cause["bug"] is True
        assert cause["name"] == "ContractViolation"
        assert cause["state"] == "Fail"
        assert cause["fail_message"] == (
            f"CONTRACT VIOLATION IN inner: bug is {REDACTED} in the cause"
        )

    def test_a_nested_test_failure_keeps_its_name_and_state(self) -> None:
        redactions = Redactions()
        redactions.register("Fail")
        inner = TestFailure("state Fail")
        holder = ContractViolation("login", "the holder", cause=inner)
        bind_redactions(holder, redactions)

        record = holder.to_json()
        cause = record["cause"]

        assert record["name"] == "ContractViolation"
        assert record["state"] == "Fail"
        assert cause["name"] == "TestFailure"
        assert cause["state"] == "Fail"
        assert cause["fail_message"] == f"state {REDACTED}"

    def test_a_nested_plain_exception_keeps_its_class_name(self) -> None:
        redactions = Redactions()
        redactions.register("Error")
        holder = ContractViolation("login", "the holder", cause=ValueError("Error in the message"))
        bind_redactions(holder, redactions)

        cause = holder.to_json()["cause"]

        assert cause["name"] == "ValueError"
        assert cause["message"] == f"{REDACTED} in the message"

    def test_an_integration_failure_keeps_the_framework_fields_of_its_cause(self) -> None:
        # ``ExternalIntegrationFailure.cause`` is the same rendering path.
        redactions = Redactions()
        redactions.register("Fail")
        held = TestFailure("state Fail")
        halted = ExternalIntegrationFailure("before_each", held)
        bind_redactions(halted, redactions)
        record = halted.to_json()
        cause = record["cause"]
        assert record["name"] == "ExternalIntegrationFailure"
        assert record["state"] == "Aborted"
        assert record["hook"] == "before_each"
        assert cause["name"] == "TestFailure"
        assert cause["state"] == "Fail"
        assert cause["fail_message"] == f"state {REDACTED}"

        redactions = Redactions()
        redactions.register("Error")
        halted = ExternalIntegrationFailure("after_each", ValueError("Error from the hook"))
        bind_redactions(halted, redactions)
        cause = halted.to_json()["cause"]
        assert cause["name"] == "ValueError"
        assert cause["message"] == f"{REDACTED} from the hook"
        assert halted.to_json()["hook"] == "after_each"
        assert halted.to_json()["name"] == "ExternalIntegrationFailure"
