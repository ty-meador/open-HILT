"""Runtime composition records the setup data that determined the procedure."""

import json
import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any, TypedDict, cast

import pytest

from hilt import PASS, ContractViolation, TestComponent, TestFailure, TestUtils, Verdict
from hilt.base import declared_tree
from hilt.errors import ContextImmutable, ContextInsufficient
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


type _Write = Callable[[dict[str, Any]], object]


def _pop(ctx: dict[str, Any]) -> object:
    return ctx.pop("volts")


def _pop_with_a_default(ctx: dict[str, Any]) -> object:
    return ctx.pop("volts", None)


def _popitem(ctx: dict[str, Any]) -> object:
    return ctx.popitem()


def _clear(ctx: dict[str, Any]) -> None:
    ctx.clear()


def _update(ctx: dict[str, Any]) -> None:
    ctx.update(volts=5.0)


def _setdefault_of_a_new_key(ctx: dict[str, Any]) -> object:
    return ctx.setdefault("amps", 1.0)


def _del(ctx: dict[str, Any]) -> None:
    del ctx["volts"]


def _merge_in_place(ctx: dict[str, Any]) -> None:
    ctx |= {"volts": 5.0}


# Each write an author can make on a dict without a subscript assignment, and the key
# or operation the refusal names for it.
_METHOD_WRITES = [
    pytest.param(_pop, "volts", id="pop"),
    pytest.param(_pop_with_a_default, "volts", id="pop with a default"),
    pytest.param(_popitem, "popitem()", id="popitem"),
    pytest.param(_clear, "clear()", id="clear"),
    pytest.param(_update, "update(...)", id="update"),
    pytest.param(_setdefault_of_a_new_key, "amps", id="setdefault of a new key"),
    pytest.param(_del, "volts", id="del"),
    pytest.param(_merge_in_place, "|=", id="|="),
]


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

        result = await Station(name="station").run()

        assert result.state is State.FAIL
        assert isinstance(result.failure, ContractViolation)
        assert re.search(r"station.*build_suite.*session", str(result.failure))
        assert events == ["cleanup"]

    async def test_snapshot_is_local_detached_and_records_optional_absences(self) -> None:
        data = {"banks": ["left", "right"]}
        secret = 'session"\n42'

        class Station(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                utils.register_secret(secret)
                return {"layout": data, "alias": {"sessions": [secret]}}

            def build_suite(self, ctx: Mapping[str, Any]) -> TestComponent:
                assert 42 not in ctx
                assert "seed" not in ctx
                assert ctx.get("optional", 42) == 42
                assert "alias" in ctx
                assert ctx.get("alias") == {"sessions": [secret]}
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
        assert json.loads(inputs) == {"layout": data, "alias": {"sessions": ["<REDACTED>"]}}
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

        result = await Station(name="station").run()

        assert result.state is State.FAIL
        assert isinstance(result.failure, ContextImmutable if write else ContextInsufficient)
        assert re.search(r"station.*volts", str(result.failure))

    @pytest.mark.parametrize(("write", "named"), _METHOD_WRITES)
    async def test_a_method_write_is_refused_the_way_the_claim_side_ctx_refuses_it(
        self, write: _Write, named: str
    ) -> None:
        class Station(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                return {"volts": 3.3}

            def build_suite(self, ctx: dict[str, Any]) -> TestComponent:
                write(ctx)
                pytest.fail("the write reached the snapshot")

        result = await Station(name="station").run()

        # Before, each of these was an AttributeError about CompositionContext, a
        # class the author never named (issue #183).
        assert result.state is State.FAIL
        assert isinstance(result.failure, ContextImmutable)
        assert result.failure.node == "station"
        assert repr(named) in str(result.failure)

    async def test_setdefault_reads_a_key_configure_provided(self) -> None:
        class Station(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                return {"volts": 3.3}

            def build_suite(self, ctx: dict[str, Any]) -> TestComponent:
                assert ctx.setdefault("volts", 5.0) == 3.3
                return self.test("inspect", self._inspect)

            async def _inspect(self, ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
                return PASS

        result = await Station(name="station").run()

        assert result.state is State.PASS
        # It decided nothing the record does not show: the read is recorded like any other.
        assert result.summary_tree.ctx == {"volts": 3.3}

    @pytest.mark.parametrize("returned", [None, "a table of contents", 3])
    async def test_a_ctx_form_return_that_is_not_a_component_fails_the_node_by_name(
        self, returned: object
    ) -> None:
        events: list[str] = []

        class Station(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                return {"revision": "b"}

            def build_suite(self, ctx: Mapping[str, Any]) -> TestComponent:
                if ctx["revision"] == "a":
                    return self.test("inspect", self._inspect)
                # The branch this unit takes was never finished.
                return cast(TestComponent, returned)

            async def _inspect(self, ctx: Mapping[str, Any], utils: TestUtils) -> Verdict:
                return PASS

            async def cleanup(self, ctx: Mapping[str, Any], utils: TestUtils) -> None:
                events.append("cleanup")

        result = await Station(name="station").run()

        assert result.state is State.FAIL
        assert isinstance(result.failure, ContractViolation)
        assert result.failure.node == "station"
        assert f"build_suite() returned {type(returned).__name__}, not a component" in str(
            result.failure
        )
        assert "on every path" in str(result.failure)
        assert events == ["cleanup"]

    async def test_a_declared_return_that_is_not_a_component_is_refused_at_entry(self) -> None:
        events: list[str] = []

        class Station(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, object]:
                events.append("configure")
                return {}

            def build_suite(self) -> TestComponent:
                return cast(TestComponent, None)

        with pytest.raises(ContractViolation, match=r"station.*build_suite\(\) returned NoneType"):
            await Station(name="station").run()
        assert events == []

    @pytest.mark.parametrize("name", ["_compose", "_composed"])
    async def test_a_suite_method_named_like_the_return_check_does_not_replace_it(
        self, name: str
    ) -> None:
        def takes_over(self: TestComponent, *snapshot: object) -> TestComponent:
            pytest.fail("the suite's own method composed in place of the framework's check")

        def build_suite(self: TestComponent) -> TestComponent:
            return cast(TestComponent, None)

        # The check is a module function, so no attribute of the suite can stand in
        # for it. `_composed` is the name it had while it was a method.
        station = type("Station", (TestComponent,), {"build_suite": build_suite, name: takes_over})

        with pytest.raises(ContractViolation, match=r"build_suite\(\) returned NoneType"):
            await station(name="station").run()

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

    # The node's ctx is the reads with each value redacted as JSON, so a redacted value
    # is a string and the record always parses. The line prints that object through the
    # node's logger, which masks it as text like every other line. Each row registers a
    # secret the JSON text of the reads spells: digits, an escape, JSON's own
    # punctuation, the marker's letters. No row may leave its secret on the timeline.
    #
    # ``line_is_node`` says whether the logger's mask had anything left to find. Where
    # it did, the line hides more than the node and ``result.json`` is the record: a
    # secret used as a key, or one the marker itself spells (#176, #181).
    @pytest.mark.parametrize(
        ("secrets", "redact", "provided", "absent", "recorded", "line_is_node"),
        [
            pytest.param(
                ("200",), (), {"code": 200}, (), {"code": "<REDACTED>"}, True, id="number"
            ),
            pytest.param(
                ("rue",), (), {"armed": True}, (), {"armed": "<REDACTED>"}, True, id="true"
            ),
            pytest.param(
                ("200",),
                (),
                {"incoming": "1\u2009V"},
                (),
                {"incoming": "<REDACTED>"},
                True,
                id="u2009",
            ),
            pytest.param(
                ("001",),
                (),
                {"banner": "\x1b[32mOK"},
                (),
                {"banner": "<REDACTED>"},
                True,
                id="esc-digits",
            ),
            pytest.param(
                ("hunter2",),
                (),
                {"note": "login pw=hunter2", "slots": ["hunter2", "x"]},
                (),
                {"note": "login pw=<REDACTED>", "slots": ["<REDACTED>", "x"]},
                True,
                id="cut-from-a-string",
            ),
            # A credential kept as JSON text and read as the data it parses to. No
            # string in the reads holds it, so the data is redacted whole, however the
            # registered text was spaced or ordered.
            pytest.param(
                ('{"user": "x", "pass": "y"}',),
                (),
                {"creds": {"user": "x", "pass": "y"}},
                (),
                {"creds": "<REDACTED>"},
                True,
                id="container-text",
            ),
            pytest.param(
                ('{\n  "pass": "y",\n  "user": "x"\n}',),
                (),
                {"bundle": [{"user": "x", "pass": "y"}]},
                (),
                {"bundle": ["<REDACTED>"]},
                True,
                id="container-text-respaced",
            ),
            # A key is a name and is recorded as written. The line is text, and the
            # logger masks the secret there.
            pytest.param(
                ("hunter2",),
                (),
                {"slot-hunter2": {"hunter2": 1}},
                (),
                {"slot-hunter2": {"hunter2": 1}},
                False,
                id="keys-are-names",
            ),
            pytest.param(("001",), (), {"k\x1b": "v"}, (), {"k\x1b": "v"}, False, id="key-escape"),
            pytest.param(
                ("RED",),
                (),
                {"lamp": "RED"},
                (),
                {"lamp": "<REDACTED>"},
                False,
                id="marker-letters",
            ),
            # The redacted key registers ``RED``. The node keeps the whole marker and
            # not one a second replacement has cut into.
            pytest.param(
                (),
                ("lamp",),
                {"lamp": "RED"},
                (),
                {"lamp": "<REDACTED>"},
                False,
                id="marker-by-name",
            ),
            pytest.param(
                ("hunter2", "RED"),
                (),
                {"note": "hunter2"},
                (),
                {"note": "<REDACTED>"},
                False,
                id="marker-cut-by-a-second-secret",
            ),
            pytest.param(
                ('"',), (), {"say": 'a"b'}, (), {"say": "<REDACTED>"}, False, id="json-punctuation"
            ),
            pytest.param(
                ("hunter2",), (), {"a": "v"}, ("slot-hunter2",), {"a": "v"}, False, id="absent-key"
            ),
            pytest.param(
                ("001",), (), {"a": "v"}, ("miss\x1b",), {"a": "v"}, False, id="absent-escape"
            ),
        ],
    )
    async def test_the_node_parses_and_the_line_never_carries_the_secret(
        self,
        secrets: tuple[str, ...],
        redact: tuple[str, ...],
        provided: dict[str, Any],
        absent: tuple[str, ...],
        recorded: dict[str, Any],
        line_is_node: bool,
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
        line, result = _persisted(station)
        assert result["summary_tree"]["ctx"] == recorded
        # Whatever is left once the markers are lifted out is text the run recorded.
        shown = line.replace("<REDACTED>", "")
        hidden = (*secrets, *(provided[key] for key in redact))
        assert not [secret for secret in hidden if secret in shown]
        if line_is_node:
            assert json.loads(line.removeprefix("build_suite ctx = ")) == recorded

    async def test_two_keys_that_hold_secrets_keep_both_readings(self) -> None:
        # Masking a key would fold both names into ``sensor-<REDACTED>``, and one
        # reading would overwrite the other on a passing run. A key is a name: the node
        # records both as written, and the line, masked as text, still shows both.
        class Station(TestComponent):
            async def configure(self, utils: TestUtils) -> dict[str, int]:
                utils.register_secret("north")
                utils.register_secret("south")
                return {"sensor-north": 18, "sensor-south": 27}

            def build_suite(self, ctx: Mapping[str, int]) -> TestComponent:
                assert ctx["sensor-north"] + ctx["sensor-south"] == 45
                return self.test("claim", self._claim)

            async def _claim(self, ctx: Mapping[str, int], utils: TestUtils) -> Verdict:
                return PASS

        station = Station(name="station")
        assert (await station.run()).state is State.PASS
        line, result = _persisted(station)
        assert result["summary_tree"]["ctx"] == {"sensor-north": 18, "sensor-south": 27}
        assert line == 'build_suite ctx = {"sensor-<REDACTED>": 18, "sensor-<REDACTED>": 27}'


def _persisted(suite: TestComponent) -> tuple[str, dict[str, Any]]:
    """Read back what the run left on disk: the ``build_suite ctx`` line and result.json."""
    assert suite.log_path is not None
    messages = [json.loads(line)["message"] for line in suite.log_path.read_text().splitlines()]
    (line,) = [message for message in messages if message.startswith("build_suite ctx = ")]
    return line, json.loads((suite.log_path.parent.parent / "result.json").read_text())


@pytest.mark.parametrize("setup_fails", [True, False])
async def test_uncomposed_runtime_suite_is_a_quiet_frontier(setup_fails: bool) -> None:
    class Firmware(TestComponent):
        async def configure(self, utils: TestUtils) -> dict[str, str]:
            raise TestFailure("firmware unavailable")

        def build_suite(self, ctx: Mapping[str, str]) -> TestComponent:
            raise AssertionError("dry composition")

    class Rack(TestComponent):
        def build_suite(self) -> TestComponent:
            return self.sequence([self.test("prepare", self._prepare), Firmware(name="firmware")])

        async def _prepare(self, ctx: Mapping[str, object], utils: TestUtils) -> Verdict:
            if setup_fails:
                return PASS
            raise TestFailure("earlier claim failed")

    rack = Rack(name="rack")
    frontier = declared_tree(rack).children[0].children[1]
    assert frontier.composition == "runtime"
    assert not frontier.children
    result = await rack.run()
    assert result.state is State.FAIL
    node = result.summary_tree.children[0].children[1]
    assert node.state is (State.FAIL if setup_fails else None)
    assert node.to_json()["composition"] == "runtime"
    assert node.children == ()
    # Every other node writes the field too, as null, so that a reader never has to
    # ask whether a missing mark means "composed" or "written by an older form".
    recorded = result.summary_tree.to_json()
    assert recorded["composition"] is None
    assert {
        child["name"]: child["composition"] for child in recorded["children"][0]["children"]
    } == {
        "prepare": None,
        "firmware": "runtime",
    }
    assert rack.log_path is not None
    for path in rack.log_path.parent.parent.rglob("timeline.jsonl"):
        for line in path.read_text().splitlines():
            entry = json.loads(line)
            assert "Could not declare" not in entry["message"]
            assert entry["level"] != "error"
