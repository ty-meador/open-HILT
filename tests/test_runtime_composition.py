"""Runtime composition records the setup data that determined the procedure."""

import json
from collections.abc import Callable, Iterator, Mapping
from typing import Any, TypedDict, cast

import pytest

from hilt import PASS, ContractViolation, TestComponent, TestFailure, TestUtils, Verdict
from hilt.lifecycle import State
from hilt.run_data import JsonObject

HANDLE_READS: list[Callable[[Mapping[str, Any]], object]] = [
    lambda ctx: ctx["session"],
    lambda ctx: ctx.get("session"),
    lambda ctx: "session" in ctx,
    lambda ctx: list(ctx),
    lambda ctx: list(ctx.items()),
    lambda ctx: list(ctx.values()),
    lambda ctx: dict(ctx),
]


class FirmwareState(TypedDict):
    incoming: str
    session: object


class TestRuntimeComposition:
    @pytest.mark.parametrize("incoming", ["1.02", "1.10"])
    @pytest.mark.parametrize("secret", [False, True])
    async def test_bridge_procedure_records_only_the_input_that_selected_it(
        self, incoming: str, secret: bool
    ) -> None:
        events: list[str] = []

        class Firmware(TestComponent[FirmwareState]):
            redact_ctx = ("incoming",) if secret else ()

            async def configure(self, utils: TestUtils[FirmwareState]) -> FirmwareState:
                events.append("setup")
                return {"incoming": incoming, "session": object()}

            def build_suite(self, ctx: FirmwareState) -> TestComponent:
                events.append("compose")
                names = ["flash-target"]
                if ctx["incoming"] == "1.02":
                    names.insert(0, "flash-bridge")
                return self.sequence([self.test(name, self._flash, name) for name in names])

            async def _flash(self, ctx: FirmwareState, utils: TestUtils, name: str) -> Verdict:
                events.append(name)
                return PASS

        class Station(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, str]:
                return {"station": "north"}

            def build_suite(self) -> TestComponent:
                return firmware

        firmware = Firmware(name="firmware")
        station = Station(name="station")
        result = await station.run()
        assert result.state is State.PASS
        expected = ["flash-bridge", "flash-target"] if incoming == "1.02" else ["flash-target"]
        assert events == ["setup", "compose", *expected]
        sequence = result.summary_tree.children[0].children[0]
        assert [node.name for node in sequence.children] == expected
        assert firmware.log_path is not None
        messages = [
            json.loads(line)["message"] for line in firmware.log_path.read_text().splitlines()
        ]
        (line,) = [message for message in messages if message.startswith("build_suite ctx = ")]
        logged = json.loads(line.removeprefix("build_suite ctx = "))
        assert logged == {"incoming": "<REDACTED>" if secret else incoming}
        assert station.log_path is not None
        recorded = json.loads((station.log_path.parent.parent / "result.json").read_text())
        assert recorded["format_version"] == 2
        firmware_node = recorded["summary_tree"]["children"][0]
        assert firmware_node["name"] == "firmware"
        assert firmware_node["ctx"] == logged
        assert recorded["summary_tree"]["ctx"] == {}
        assert firmware_node["children"][0]["ctx"] == {}
        assert "build_suite ctx = " not in station.log_path.read_text()
        assert messages.index(line) > next(i for i, m in enumerate(messages) if "exec routing" in m)

    @pytest.mark.parametrize("value", [object(), [object()], {"nested": [object()]}])
    @pytest.mark.parametrize(
        "read",
        HANDLE_READS,
    )
    async def test_any_read_reaching_a_handle_names_the_node_and_key_and_cleans_up(
        self, value: object, read: Callable[[Mapping[str, Any]], object]
    ) -> None:
        events: list[str] = []

        class Station(TestComponent):
            redact_ctx = ("session",)

            async def configure(self, utils: TestUtils) -> dict[str, object]:
                return {"session": value}

            def build_suite(self, ctx: Mapping[str, Any]) -> TestComponent:
                read(ctx)
                pytest.fail("the handle reached suite code")

            async def cleanup(self, ctx: Mapping[str, Any], utils: TestUtils) -> None:
                events.append("cleanup")

        with pytest.raises(ContractViolation, match=r"station.*build_suite.*session"):
            await Station(name="station").run()
        assert events == ["cleanup"]

    async def test_snapshot_is_local_detached_and_records_optional_absences(self) -> None:
        data = {"banks": ["left", "right"]}
        secret = 'session"\n42'

        class Station(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                utils.register_secret(secret)
                return {"layout": data, "alias": {secret: [secret]}}

            def build_suite(self, ctx: Mapping[str, Any]) -> TestComponent:
                assert 42 not in ctx
                assert "seed" not in ctx
                assert ctx.get("optional", 42) == 42
                assert "alias" in ctx
                assert ctx.get("alias") == {secret: [secret]}
                assert len(ctx) == 2
                detached = ctx["layout"]
                detached["banks"].pop()
                assert dict(ctx)["layout"] == {"banks": ["left", "right"]}
                return self.test("inspect", self._inspect)

            async def _inspect(self, ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
                assert ctx["layout"] == {"banks": ["left", "right"]}
                return PASS

        station = Station(name="station")
        assert (await station.main(TestUtils(ctx={"seed": "other"}))).state is State.PASS
        assert station.log_path is not None
        messages = [
            json.loads(line)["message"] for line in station.log_path.read_text().splitlines()
        ]
        (line,) = [message for message in messages if message.startswith("build_suite ctx = ")]
        inputs, absent = line.removeprefix("build_suite ctx = ").split(" (absent keys ")
        assert json.loads(inputs) == {"layout": data, "alias": {"<REDACTED>": ["<REDACTED>"]}}
        assert json.loads(absent.removesuffix(")")) == ["seed", "optional"]
        recorded = json.loads((station.log_path.parent.parent / "result.json").read_text())
        assert recorded["summary_tree"]["ctx"] == json.loads(inputs)

    @pytest.mark.parametrize("write", [False, True])
    async def test_writes_and_missing_required_reads_name_the_node_and_key(
        self, write: bool
    ) -> None:
        class Station(TestComponent):
            def build_suite(self, ctx: dict[str, Any]) -> TestComponent:
                if write:
                    ctx["volts"] = 3.3
                _ = ctx["volts"]
                pytest.fail("the invalid context access reached the suite")

        with pytest.raises(ContractViolation, match=r"station.*volts"):
            await Station(name="station").run()

    def test_extra_optional_and_keyword_only_parameters_are_refused_at_definition(self) -> None:
        def optional(self: TestComponent, ctx: object = None) -> TestComponent:
            return self

        def extra(self: TestComponent, ctx: object, utils: object) -> TestComponent:
            return self

        def keyword_only(self: TestComponent, *, ctx: object) -> TestComponent:
            return self

        def variadic(self: TestComponent, *ctx: object) -> TestComponent:
            return self

        for method in (optional, extra, keyword_only, variadic):
            with pytest.raises(TypeError, match=r"Station.build_suite.*\(self\).*\(self, ctx\)"):
                type("Station", (TestComponent,), {"build_suite": method})

    async def test_missing_module_still_has_a_named_claim_from_the_part_number(self) -> None:
        class Memory(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, list[str]]:
                return {"installed": ["bank-0"]}

            def build_suite(self) -> TestComponent:
                return self.parallel([self.test(name, self._present, name) for name in banks])

            async def _present(
                self, ctx: Mapping[str, Any], utils: TestUtils, name: str
            ) -> Verdict:
                if name in ctx["installed"]:
                    return PASS
                raise TestFailure(f"no module in {name}")

        banks = ("bank-0", "bank-1")
        memory = Memory(name="memory")
        result = await memory.run()
        assert result.state is State.FAIL
        assert [(n.name, n.state) for n in result.summary_tree.children[0].children] == [
            ("bank-0", State.PASS),
            ("bank-1", State.FAIL),
        ]
        assert memory.log_path is not None
        assert "build_suite ctx = " not in memory.log_path.read_text()
        recorded = json.loads((memory.log_path.parent.parent / "result.json").read_text())
        assert recorded["format_version"] == 2

        def empty(node: JsonObject) -> None:
            assert node["ctx"] == {}
            for child in cast(list[JsonObject], node["children"]):
                empty(child)

        empty(cast(JsonObject, recorded["summary_tree"]))

    async def test_failed_setup_never_calls_the_runtime_form_to_name_pending_children(self) -> None:
        class Station(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                raise TestFailure("fixture unavailable")

            def build_suite(self, ctx: Mapping[str, Any]) -> TestComponent:
                pytest.fail("runtime composition entered before setup returned")

        result = await Station(name="station").run()
        assert result.state is State.FAIL
        assert isinstance(result.failure, TestFailure)
        assert result.failure.fail_message == "fixture unavailable"
        assert result.summary_tree.children == ()

    async def test_a_non_string_setup_key_cannot_put_a_handle_in_the_composition(self) -> None:
        class Station(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                return cast("dict[str, Any]", {object(): 1})

            def build_suite(self, ctx: Mapping[str, Any]) -> TestComponent:
                pytest.fail("a handle reached the suite as a key")

        result = await Station(name="station").run()
        assert isinstance(result.failure, ContractViolation)
        assert "build_suite ctx requires plain string keys" in result.failure.fail_message

    async def test_setup_mapping_is_sampled_once_for_composition_and_the_claim(self) -> None:
        readings = iter(["bridge", "direct"])

        class Setup(Mapping[str, str]):
            def __iter__(self) -> Iterator[str]:
                yield "incoming"

            def __len__(self) -> int:
                return 1

            def __getitem__(self, key: str) -> str:
                if key != "incoming":
                    raise KeyError(key)
                return next(readings)

        class Station(TestComponent):
            async def configure(self, utils: TestUtils) -> Mapping[str, str]:
                return Setup()

            def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:
                return self.test(ctx["incoming"], self._claim, ctx["incoming"])

            async def _claim(
                self, ctx: Mapping[str, str], utils: TestUtils, chosen: str
            ) -> Verdict:
                assert chosen == ctx["incoming"]
                return PASS

        result = await Station(name="station").run()
        assert result.state is State.PASS
        assert result.summary_tree.children[0].name == "bridge"

    async def test_the_ctx_line_is_masked_as_a_value_and_an_authored_line_as_text(
        self,
    ) -> None:
        # ``200`` is a credential and ``code`` is an unrelated number. Only a string is
        # a needle, so the node keeps the number, as ``run_data`` does beside it, and
        # the line prints the node. An authored line is text and is masked as text.
        class Station(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, int]:
                utils.register_secret("200")
                return {"code": 200}

            def build_suite(self, ctx: Mapping[str, int]) -> TestComponent:
                assert ctx["code"] == 200
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, int], utils: TestUtils) -> Verdict:
                utils.logger.info("code is %s", ctx["code"])
                return PASS

        station = Station(name="station")
        assert (await station.run()).state is State.PASS
        messages, result = _persisted(station)
        logged, _ = _ctx_line(messages)
        assert logged == {"code": 200}
        assert result["summary_tree"]["ctx"] == logged
        assert result["run_data"]["code"] == 200
        assert "code is <REDACTED>" in messages

    # One object, redacted once as a value, is the node's ctx and the JSON on its log
    # line. Each row registers a secret that matches the JSON text of the reads and not
    # the reads themselves: the digits of an escape, the letters of the marker, JSON's
    # own punctuation. A text mask over the finished line cuts into every one of them,
    # and the line stops parsing to the node (#176).
    @pytest.mark.parametrize(
        ("secrets", "redact", "provided", "absent", "recorded", "recorded_absent"),
        [
            pytest.param(
                ("200",), (), {"incoming": "1\u2009V"}, (), {"incoming": "1\u2009V"}, [], id="u2009"
            ),
            pytest.param(
                ("001",),
                (),
                {"banner": "\x1b[32mOK"},
                (),
                {"banner": "\x1b[32mOK"},
                [],
                id="esc-digits",
            ),
            pytest.param(("n",), (), {"text": "a\nb"}, (), {"text": "a\nb"}, [], id="newline"),
            pytest.param(("001",), (), {"k\x1b": "v"}, (), {"k\x1b": "v"}, [], id="key-escape"),
            pytest.param(
                ("RED",), (), {"lamp": "RED"}, (), {"lamp": "<REDACTED>"}, [], id="marker-letters"
            ),
            # The redacted key registers ``RED``. Its marker is written by name and is
            # not text to search, so it is not rewritten for the secret it stands for.
            pytest.param(
                (), ("lamp",), {"lamp": "RED"}, (), {"lamp": "<REDACTED>"}, [], id="marker-by-name"
            ),
            pytest.param(
                ('"',), (), {"say": 'a"b'}, (), {"say": "a<REDACTED>b"}, [], id="json-punctuation"
            ),
            pytest.param(
                ("hunter2",),
                (),
                {"slot-hunter2": ["hunter2", "x"]},
                (),
                {"slot-<REDACTED>": ["<REDACTED>", "x"]},
                [],
                id="key-and-nested",
            ),
            # The boundary of a value mask, pinned so it is a decision and not a
            # surprise. This secret is the JSON text of a container. No string in the
            # reads holds it, so nothing is masked, here or in ``run_data``.
            pytest.param(
                ('{"user": "x", "pass": "y"}',),
                (),
                {"creds": {"user": "x", "pass": "y"}},
                (),
                {"creds": {"user": "x", "pass": "y"}},
                [],
                id="container-text",
            ),
            pytest.param(
                ("001",),
                (),
                {"a": "v"},
                ("miss\x1b",),
                {"a": "v"},
                ["miss\x1b"],
                id="absent-escape",
            ),
            pytest.param(
                ("hunter2",),
                (),
                {"a": "v"},
                ("slot-hunter2",),
                {"a": "v"},
                ["slot-<REDACTED>"],
                id="absent-secret",
            ),
        ],
    )
    async def test_the_ctx_line_parses_to_the_node_whatever_the_secret_spells(
        self,
        secrets: tuple[str, ...],
        redact: tuple[str, ...],
        provided: dict[str, Any],
        absent: tuple[str, ...],
        recorded: dict[str, Any],
        recorded_absent: list[str],
    ) -> None:
        class Station(TestComponent):
            redact_ctx = redact

            async def configure(self, utils: TestUtils) -> dict[str, Any]:
                for secret in secrets:
                    utils.register_secret(secret)
                return dict(provided)

            def build_suite(self, ctx: Mapping[str, Any]) -> TestComponent:
                for key in provided:
                    ctx[key]
                for key in absent:
                    ctx.get(key)
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
                return PASS

        station = Station(name="station")
        assert (await station.run()).state is State.PASS
        messages, result = _persisted(station)
        logged, logged_absent = _ctx_line(messages)
        assert logged == recorded
        assert result["summary_tree"]["ctx"] == logged
        assert logged_absent == recorded_absent


def _persisted(suite: TestComponent) -> tuple[list[str], dict[str, Any]]:
    """Read back what the run left on disk: the node's timeline messages and result.json."""
    assert suite.log_path is not None
    messages = [json.loads(line)["message"] for line in suite.log_path.read_text().splitlines()]
    return messages, json.loads((suite.log_path.parent.parent / "result.json").read_text())


def _ctx_line(messages: list[str]) -> tuple[dict[str, Any], list[str]]:
    """Parse the one ``build_suite ctx`` line into its object and its absent keys."""
    (line,) = [message for message in messages if message.startswith("build_suite ctx = ")]
    inputs, _, suffix = line.removeprefix("build_suite ctx = ").partition(" (absent keys ")
    return json.loads(inputs), json.loads(suffix.removesuffix(")")) if suffix else []
