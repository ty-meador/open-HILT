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

    async def test_a_short_numeric_credential_keeps_the_log_and_the_node_one_object(
        self,
    ) -> None:
        seen: list[object] = []

        class Station(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, int]:
                utils.register_secret("200")
                return {"code": 200}

            def build_suite(self, ctx: Mapping[str, int]) -> TestComponent:
                seen.append(ctx["code"])
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, int], utils: TestUtils) -> Verdict:
                utils.logger.info("code is %s", ctx["code"])
                return PASS

        station = Station(name="station")
        result = await station.run()
        assert result.state is State.PASS
        assert seen == [200]
        assert station.log_path is not None
        messages = [
            json.loads(line)["message"] for line in station.log_path.read_text().splitlines()
        ]
        (line,) = [message for message in messages if message.startswith("build_suite ctx = ")]
        logged = json.loads(line.removeprefix("build_suite ctx = "))
        recorded = json.loads((station.log_path.parent.parent / "result.json").read_text())
        assert logged == {"code": "<REDACTED>"}
        assert recorded["summary_tree"]["ctx"] == logged
        assert "code is <REDACTED>" in messages
        assert "200" not in line

    async def test_a_thin_space_beside_a_numeric_credential_keeps_one_object(
        self,
    ) -> None:
        incoming = "1\u2009V"
        seen: list[object] = []

        class Station(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, str]:
                utils.register_secret("200")
                return {"incoming": incoming}

            def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:
                seen.append(ctx["incoming"])
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, str], utils: TestUtils) -> Verdict:
                utils.logger.info("incoming is %s", ctx["incoming"])
                return PASS

        station = Station(name="station")
        result = await station.run()
        assert result.state is State.PASS
        assert seen == [incoming]
        assert station.log_path is not None
        timeline = station.log_path.read_text()
        messages = [json.loads(line)["message"] for line in timeline.splitlines()]
        (line,) = [message for message in messages if message.startswith("build_suite ctx = ")]
        logged = json.loads(line.removeprefix("build_suite ctx = "))
        recorded = json.loads((station.log_path.parent.parent / "result.json").read_text())
        assert logged == {"incoming": incoming}
        assert recorded["summary_tree"]["ctx"] == logged
        assert f"incoming is {incoming}" in messages
        assert "200" not in line

    # Each row is a secret that matches the JSON text of a reading and not the reading:
    # an escape, the marker's own spelling, a container's punctuation. The logger masks
    # the line as text, so the reading is sealed by that same mask before either
    # surface is written (#176).
    @pytest.mark.parametrize(
        ("secrets", "provided", "absent", "sealed", "sealed_absent"),
        [
            pytest.param(
                ("200",),
                {"incoming": "1\u2009V"},
                (),
                {"incoming": "1\u2009V"},
                [],
                id="thin-space",
            ),
            pytest.param(
                ("001",),
                {"banner": "\x1b[32mOK"},
                (),
                {"banner": "<REDACTED>"},
                [],
                id="esc-digits",
            ),
            pytest.param(
                ("001b",),
                {"banner": "\x1b[0m ready"},
                (),
                {"banner": "<REDACTED>"},
                [],
                id="esc-whole",
            ),
            pytest.param(
                ("12",), {"banner": "OK\x12"}, (), {"banner": "<REDACTED>"}, [], id="control"
            ),
            pytest.param(("n",), {"text": "a\nb"}, (), {"text": "<REDACTED>"}, [], id="newline"),
            pytest.param(
                ("RED",), {"lamp": "RED"}, (), {"lamp": "<REDACTED>"}, [], id="marker-spelling"
            ),
            pytest.param(
                ("hunter2", "RED"),
                {"pw": "pw=hunter2"},
                (),
                {"pw": "pw=<REDACTED>"},
                [],
                id="two-secrets",
            ),
            pytest.param(("001",), {"k\x1b": "v"}, (), {"<REDACTED>": "v"}, [], id="key-escape"),
            pytest.param(
                ('{"user": "x", "pass": "y"}',),
                {"creds": {"user": "x", "pass": "y"}},
                (),
                {"creds": "<REDACTED>"},
                [],
                id="container",
            ),
            pytest.param(
                ('"a": "x", "b": "y"',),
                {"a": "x", "b": "y"},
                (),
                {"<REDACTED>": "<REDACTED>"},
                [],
                id="whole-object",
            ),
            pytest.param(
                ("001",), {"a": "v"}, ("miss\x1b",), {"a": "v"}, ["<REDACTED>"], id="absent-key"
            ),
        ],
    )
    async def test_a_secret_in_the_json_text_of_a_reading_keeps_one_object(
        self,
        secrets: tuple[str, ...],
        provided: dict[str, Any],
        absent: tuple[str, ...],
        sealed: dict[str, Any],
        sealed_absent: list[str],
    ) -> None:
        class Station(TestComponent):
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
        result = await station.run()
        assert result.state is State.PASS
        assert station.log_path is not None
        timeline = station.log_path.read_text()
        messages = [json.loads(line)["message"] for line in timeline.splitlines()]
        (line,) = [message for message in messages if message.startswith("build_suite ctx = ")]
        inputs, _, suffix = line.removeprefix("build_suite ctx = ").partition(" (absent keys ")
        logged = json.loads(inputs)
        recorded = json.loads((station.log_path.parent.parent / "result.json").read_text())
        assert logged == sealed
        assert recorded["summary_tree"]["ctx"] == logged
        assert (json.loads(suffix.removesuffix(")")) if suffix else []) == sealed_absent
        for secret in secrets:
            assert secret not in line.replace("<REDACTED>", "")
