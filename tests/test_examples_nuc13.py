"""The nuc13 example suite, held to the framework with no unit on the bench."""

from __future__ import annotations

import importlib
import io
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from hilt import TestComponent, TestFailure, TestUtils
from hilt.base import declared_tree
from hilt.cli import EXIT_FAIL, HiltCommand
from hilt.executor import ExecResult
from hilt.lifecycle import State
from hilt.mock import MockTransport
from hilt.remote import RemoteInterface
from hilt.results import NodeType, RunResult, SummaryTreeNode
from hilt.routing import ShellOpenRequest, SshConnector

_EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
_PACKAGE = _EXAMPLES / "nuc13"
_SYSTEM_PART_NUMBER = "NUC13ANKi50WC"
# A station's answer to "which unit": names no real host, and a port that is not the
# default, so a suite that ignored DUT_PORT would show.
_TARGET = {"DUT_HOST": "unit.lab", "DUT_USER": "tech", "DUT_PORT": "2222"}


@pytest.fixture(autouse=True)
def nuc13_from_the_directory_that_holds_it(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Make ``nuc13`` importable the way a station does, for this test only.

    The package imports itself as ``nuc13``, never ``examples.nuc13``: it is run with
    the directory that holds it on ``PYTHONPATH``. That path entry leaves with the
    test, so what was loaded through it leaves too. Left in ``sys.modules``, the
    package would import in a later test only because this one ran first, and a
    module of it not yet loaded would not import at all. ``hilt run`` also registers
    the suite file under its bare stem, so the modules are found by where they came
    from, not by name.
    """
    monkeypatch.setattr(sys, "path", [str(_EXAMPLES), *sys.path])
    yield
    for name, module in list(sys.modules.items()):
        origin = getattr(module, "__file__", None)
        if isinstance(origin, str) and _PACKAGE in Path(origin).parents:
            del sys.modules[name]


def _nuc13(module: str = "") -> Any:
    """Import the package, or one module of it.

    Untyped on purpose: pyright has no path to ``nuc13`` from ``tests/``, because the
    package is importable only from the directory that holds it.
    """
    return importlib.import_module(f"nuc13.{module}" if module else "nuc13")


def _suite() -> TestComponent:
    """Construct the suite as ``hilt run`` does: the class, and a name."""
    system = cast("type[TestComponent]", _nuc13("Nuc13AnKi50Wc").Nuc13AnKi50Wc)
    return system(name="nuc13")


def _declared_by(node: SummaryTreeNode) -> tuple[SummaryTreeNode, ...]:
    """What a node declares beneath it, as the suite's author wrote it.

    An authored component is one row and the composition its ``build_suite`` returned
    is the row under it, usually of the same name. A reader of the suite thinks of
    the part and its claims, so the lookup steps through that row.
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


def _below(node: SummaryTreeNode) -> Iterator[SummaryTreeNode]:
    """Every node under ``node``, at any depth."""
    for child in node.children:
        yield child
        yield from _below(child)


def _claims(node: SummaryTreeNode) -> list[SummaryTreeNode]:
    return [below for below in _below(node) if below.type is NodeType.TEST]


def _stand_in_for_the_unit(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[MockTransport, list[ShellOpenRequest]]:
    """Put a transport where the unit would be, and keep what the suite asked to open.

    Nothing is scripted, so the transport answers every command with the command's
    own text and exit status 0: a unit that is reached and says nothing a claim
    expects. That is enough to run every claim that reads no further than the first
    answer, with no reading invented for it.
    """
    transport = MockTransport()
    requests: list[ShellOpenRequest] = []

    async def open_mock(_self: SshConnector, request: ShellOpenRequest) -> RemoteInterface:
        requests.append(request)
        await transport.connect()
        return transport

    monkeypatch.setattr(SshConnector, "open", open_mock)
    return transport, requests


async def _run(artifact_root: Path, **target: str) -> RunResult:
    return await _suite().run(env={"HILT_ARTIFACT_ROOT": str(artifact_root), **target})


def _place(node: SummaryTreeNode, *names: str) -> tuple[int, ...]:
    """Where a node sits, as the child positions ``run(subtree=)`` takes.

    The same walk as ``_find``, kept as positions: the Inspector's Re-Run names the
    row to run by its place, and a claim re-run alone is addressed the same way here.
    """
    place: list[int] = []
    for name in names:
        if node.type is NodeType.SUITE:
            (node,) = node.children
            place.append(0)
        (position,) = [at for at, child in enumerate(node.children) if child.name == name]
        place.append(position)
        node = node.children[position]
    return tuple(place)


async def _run_alone(
    artifact_root: Path, monkeypatch: pytest.MonkeyPatch, answer: ExecResult, *names: str
) -> SummaryTreeNode:
    """Re-run one claim by itself, with the unit giving ``answer`` to what it asks.

    The claim is first run against a unit that answers nothing useful, only to learn
    the one command it sends. Repeating that command here would pin the reader's
    spelling instead of what the claim concludes from the answer.
    """
    transport, _ = _stand_in_for_the_unit(monkeypatch)
    place = _place(declared_tree(_suite()), *names)
    env = {"HILT_ARTIFACT_ROOT": str(artifact_root), **_TARGET}
    await _suite().run(env=env, subtree=place)
    (command,) = transport.commands
    transport.script(command, answer)

    result = await _suite().run(env=env, subtree=place)

    return _find(result.summary_tree, *names)


def _redirect_shopfloor(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **changed: object) -> None:
    """Answer for the shopfloor with the shipped bill of materials, some lines changed.

    ``Bom`` has no public way to be pointed at another file: the answer is read from
    beside the module. The class attribute that names that file is the one seam, so
    the test sets it, and the example's own reader still does all of the reading.
    """
    shipped = json.loads((_PACKAGE / "shopfloor_bom.json").read_text(encoding="utf-8"))
    answer = tmp_path / "shopfloor_bom.json"
    answer.write_text(json.dumps({**shipped, **changed}), encoding="utf-8")
    monkeypatch.setattr(_nuc13("Bom").Bom, "_SHOPFLOOR_ANSWER", answer)


class TestNuc13DeclaredTree:
    """The suite composes with no unit, and the tree a reader relies on is the one declared.

    ``declared_tree`` is the walk ``run()`` and ``hilt run`` make at entry, before any
    ``configure``: a composition they would refuse raises here.
    """

    def test_the_product_declares_its_identity_then_one_node_per_part(self) -> None:
        declared = declared_tree(_suite())

        assert (declared.name, declared.type) == ("nuc13", NodeType.SUITE)
        (composition,) = declared.children
        assert (composition.name, composition.type) == ("nuc13", NodeType.PARALLEL)
        assert _names(declared) == [
            "identity",
            "motherboard",
            "firmware",
            "cpu",
            "memory",
            "drive",
        ]
        assert all(node.state is None for node in _below(declared))

    def test_firmware_that_must_boot_through_uefi_claims_the_boot_path(self) -> None:
        firmware = _find(declared_tree(_suite()), "firmware")

        assert "uefi-boot" in _names(firmware)
        assert _find(firmware, "uefi-boot").type is NodeType.TEST

    def test_a_module_has_an_identity_eeprom_only_in_the_slot_that_exposes_one(self) -> None:
        memory = _find(declared_tree(_suite()), "memory")

        # The board gives the first slot's EEPROM to an ordinary user and not the
        # second's, so the same module part number declares the node once.
        assert _find(memory, "bank-0", "module", "identity-eeprom").type is NodeType.SUITE
        assert "identity-eeprom" not in _names(_find(memory, "bank-1", "module"))

    @pytest.mark.parametrize("volume", ["efi", "recovery", "root"])
    def test_a_mounted_volume_claims_its_mountpoint(self, volume: str) -> None:
        partitions = _find(declared_tree(_suite()), "drive", "details", "partitions")

        mount = _find(partitions, volume, "details", "mount")
        assert mount.type is NodeType.SEQUENCE
        assert _names(mount) == ["mountpoint", "read-write"]

    def test_the_swap_volume_is_not_mounted_and_has_no_mount_claims(self) -> None:
        partitions = _find(declared_tree(_suite()), "drive", "details", "partitions")

        swap = _find(partitions, "swap")
        assert _names(_find(swap, "details")) == ["size", "filesystem"]
        assert not {"mount", "mountpoint", "read-write"} & {node.name for node in _below(swap)}

    def test_the_wired_interface_has_a_link_and_the_wireless_one_has_none(self) -> None:
        network = _find(declared_tree(_suite()), "motherboard", "network")

        assert _find(network, "ethernet", "details", "link").type is NodeType.SUITE
        assert "link" not in _names(_find(network, "wifi", "details"))


class TestNuc13Target:
    """Which unit is the station's to say: the target comes from the run's environment."""

    async def test_missing_host_from_env_fails_in_configure(self, tmp_path: Path) -> None:
        result = await _run(tmp_path)

        assert result.state is State.FAIL
        assert isinstance(result.failure, TestFailure)
        assert "did not reach a testable state" in result.failure.fail_message
        assert "DUT_HOST" in result.failure.fail_message
        assert all(node.state is None for node in _below(result.summary_tree))

    async def test_missing_user_from_env_fails_in_configure(self, tmp_path: Path) -> None:
        result = await _run(tmp_path, DUT_HOST="unit.lab")

        assert result.state is State.FAIL
        assert isinstance(result.failure, TestFailure)
        assert "did not reach a testable state" in result.failure.fail_message
        assert "DUT_USER" in result.failure.fail_message
        assert all(node.state is None for node in _below(result.summary_tree))

    async def test_garbage_port_from_env_fails_in_configure(self, tmp_path: Path) -> None:
        result = await _run(tmp_path, DUT_HOST="unit.lab", DUT_USER="tech", DUT_PORT="nope")

        assert result.state is State.FAIL
        assert isinstance(result.failure, TestFailure)
        assert "did not reach a testable state" in result.failure.fail_message
        assert "DUT_PORT" in result.failure.fail_message

    async def test_an_unreachable_unit_fails_in_configure_and_no_claim_runs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        transport, _ = _stand_in_for_the_unit(monkeypatch)
        transport.fail_next_connect(ConnectionError("peer unreachable"))

        result = await _run(tmp_path, **_TARGET)

        assert result.state is State.FAIL
        assert isinstance(result.failure, TestFailure)
        assert result.failure.is_bug is False
        assert "SSH connect to tech@unit.lab:2222 failed" in result.failure.fail_message
        assert "peer unreachable" in result.failure.fail_message
        assert transport.commands == ()
        assert all(node.state is None for node in _below(result.summary_tree))

    async def test_the_hop_is_opened_once_for_the_unit_the_environment_names(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        transport, requests = _stand_in_for_the_unit(monkeypatch)

        await _run(tmp_path, **_TARGET)

        (request,) = requests
        assert (request.host, request.username, request.port) == ("unit.lab", "tech", 2222)
        # The suite fans out wider than the ten sessions an sshd grants a connection by
        # default, and a command past the grant is refused, not queued. The hop has to
        # state a bound within it.
        assert request.max_sessions is not None
        assert request.max_sessions <= 10
        # Authentication and host verification are the transport's own: the suite
        # holds no credential and does not switch the host key check off.
        assert (request.password, request.private_key, request.private_key_path) == (
            None,
            None,
            None,
        )
        assert request.skip_host_verification is False
        assert transport.connect_count == 1
        assert transport.connected is False

    def test_the_documented_command_reaches_configure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``hilt run nuc13/Nuc13AnKi50Wc.py`` loads, constructs, and composes the suite.

        A suite the runner could not bring to a run exits 3. With no target in the
        environment this one exits 1, from ``configure``: everything before it held.
        """
        for variable in _TARGET:
            monkeypatch.delenv(variable, raising=False)
        err = io.StringIO()

        status = HiltCommand(stdout=io.StringIO(), stderr=err).run(
            ["run", str(_PACKAGE / "Nuc13AnKi50Wc.py"), "--artifact-root", str(tmp_path)]
        )

        assert status == EXIT_FAIL
        assert "hilt run: Nuc13AnKi50Wc: Fail" in err.getvalue()
        assert "DUT_HOST" in err.getvalue()


class TestNuc13ClaimsOnAUnitThatAnswersNonsense:
    """A reading no claim expects is that claim's Fail, never the suite's own fault."""

    async def test_every_claim_that_ran_passed_or_failed_and_no_failure_is_a_bug(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stand_in_for_the_unit(monkeypatch)

        result = await _run(tmp_path, **_TARGET)

        assert result.state is State.FAIL
        ran = [claim for claim in _claims(result.summary_tree) if claim.state is not None]
        # Claims ran under the identity and under every part: a run that stopped at the
        # root would pass the checks below over nothing.
        for part in _names(result.summary_tree):
            settled = [claim.state for claim in _claims(_find(result.summary_tree, part))]
            assert any(state is not None for state in settled), part
        assert {claim.state for claim in ran} == {State.PASS, State.FAIL}
        # A claim that raised anything but a TestFailure on a bad reading is recorded
        # as a contract violation: still a Fail, with bug set.
        suite_faults = [
            claim.name
            for claim in ran
            if claim.state is State.FAIL
            and not (isinstance(claim.failure, TestFailure) and not claim.failure.is_bug)
        ]
        assert suite_faults == []

    async def test_the_shipped_bill_of_materials_passes_every_bom_check_that_ran(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stand_in_for_the_unit(monkeypatch)

        result = await _run(tmp_path, **_TARGET)

        # The drive's check is declared behind the controller's state, which this
        # stand-in does not report, so it is the one that did not run.
        checked = {
            part: _find(result.summary_tree, *path, "bom-check").state
            for part, path in {
                "system": ("identity",),
                "motherboard": ("motherboard",),
                "firmware": ("firmware",),
                "cpu": ("cpu", "package"),
                "memory": ("memory",),
            }.items()
        }
        assert checked == dict.fromkeys(checked, State.PASS)


# The two claims in the suite whose expected answer is an absence: nothing bound to a
# PCI function, and no radio behind a wired interface.
_ABSENCE_CLAIMS = pytest.mark.parametrize(
    "claim",
    [
        ("motherboard", "pci", "isa-bridge", "details", "driver"),
        ("motherboard", "network", "ethernet", "details", "kind"),
    ],
    ids=["no-driver-bound", "no-radio-behind-a-wired-interface"],
)


class TestNuc13AnAbsenceIsAReadingOnlyOnWhatWasReached:
    """A claim that expects nothing to be there must not pass because nothing answered.

    Both claims sit behind ``present`` in a sequence, which is what made a missing
    link safe to read as "nothing bound". Re-run alone there is no ``present`` first,
    so each claim has to tell an empty answer from no answer by itself.
    """

    @_ABSENCE_CLAIMS
    async def test_re_run_alone_on_something_not_reached_it_fails_as_not_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, claim: tuple[str, ...]
    ) -> None:
        not_reached = ExecResult(stdout="", stderr="", exit_code=1)

        settled = await _run_alone(tmp_path, monkeypatch, not_reached, *claim)

        assert settled.state is State.FAIL
        assert isinstance(settled.failure, TestFailure)
        assert settled.failure.is_bug is False
        assert "could not be read" in settled.failure.fail_message
        assert settled.failure.received == "(not read)"

    @_ABSENCE_CLAIMS
    async def test_re_run_alone_on_something_reached_the_absence_passes_as_a_reading(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, claim: tuple[str, ...]
    ) -> None:
        reached_and_empty = ExecResult(stdout="", stderr="", exit_code=0)

        settled = await _run_alone(tmp_path, monkeypatch, reached_and_empty, *claim)

        assert settled.state is State.PASS
        assert settled.evidence is not None
        # The absence is on the record as the reading that was judged.
        assert None in settled.evidence.values()


class TestNuc13TruncatedReadings:
    """The same bytes can earn a Pass only when the unit's answer is complete."""

    @pytest.mark.parametrize(
        ("claim", "prefix"),
        [
            (("motherboard", "usb", "bus-1", "details", "ports"), "1"),
            (("drive", "details", "partitions", "partition-table"), "gpt"),
            (
                ("drive", "details", "partitions", "partition-count"),
                "nvme0n1 disk\nnvme0n1p1 part\nnvme0n1p2 part\nnvme0n1p3 part\nnvme0n1p4 part",
            ),
            (("memory", "usable-size"), "MemTotal: 8000000"),
            (
                ("cpu", "p_cores", "core-0", "checks", "cpu-0-compute"),
                "30e14955ebf1352266dc2ff8067e68104607e750abb9d3b36582b8af909fcb58",
            ),
            (("motherboard", "pci", "isa-bridge", "details", "driver"), "../drivers/"),
            (("motherboard", "usb", "bus-1", "details", "controller"), "../0000:00:0d.0/usb"),
            (("motherboard", "usb", "bus-count"), "usb1\nusb2\nusb3\nusb4"),
            (
                ("memory", "correctable-errors"),
                "==> /sys/devices/system/edac/mc/mc0/ce_count <==\n0\n\n"
                "==> /sys/devices/system/edac/mc/mc1/ce_count <==\n0",
            ),
        ],
    )
    async def test_a_prefix_that_would_pass_is_reported_as_unread(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, claim: tuple[str, ...], prefix: str
    ) -> None:
        complete = await _run_alone(tmp_path, monkeypatch, ExecResult(prefix, "", 0), *claim)
        assert complete.state is State.PASS

        clipped = ExecResult(prefix, "", 0, truncated=True)
        row = await _run_alone(tmp_path, monkeypatch, clipped, *claim)

        assert row.state is State.FAIL
        assert isinstance(row.failure, TestFailure)
        assert row.failure.received == "(not read)"
        assert row.evidence is None

    async def test_an_unmatched_pattern_preserves_the_files_read_in_full(
        self, tmp_path: Path
    ) -> None:
        present = tmp_path / "ce_count"
        present.write_text("7\n", encoding="utf-8")
        files = await _nuc13("kernel").read_files(TestUtils(), str(present), str(tmp_path / "mc*"))
        assert files == {str(present): "7"}


class TestNuc13OptionalLinkReader:
    """Exercise the station's shell command against the entries the kernel can expose."""

    async def test_only_a_missing_entry_in_a_reached_directory_is_empty(
        self, tmp_path: Path
    ) -> None:
        read = _nuc13("kernel").read_optional_link_name
        utils = TestUtils()
        directory = tmp_path / "station's device"
        assert await read(utils, str(directory), "driver") is None
        directory.mkdir()
        assert await read(utils, str(directory), "driver") == ""

        entry = directory / "driver"
        entry.touch()
        assert await read(utils, str(directory), "driver") is None
        entry.unlink()
        entry.symlink_to("../../drivers/igc")
        assert await read(utils, str(directory), "driver") == "igc"

    async def test_a_driver_hidden_by_directory_permissions_never_reads_as_absent(
        self, tmp_path: Path
    ) -> None:
        directory = tmp_path / "device"
        directory.mkdir()
        (directory / "driver").symlink_to("../../drivers/igc")
        directory.chmod(0o600)
        try:
            # A privileged test runner can still search this directory and read the link.
            expected = "igc" if os.access(directory, os.X_OK) else None
            read = _nuc13("kernel").read_optional_link_name
            assert await read(TestUtils(), str(directory), "driver") == expected
        finally:
            directory.chmod(0o700)

    async def test_a_failed_read_of_an_existing_link_never_reads_as_absent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        (tmp_path / "driver").symlink_to("../../drivers/igc")
        monkeypatch.setenv("PATH", str(tmp_path))

        read = _nuc13("kernel").read_optional_link_name
        assert await read(TestUtils(), str(tmp_path), "driver") is None


class TestNuc13Package:
    """Where a harness looks a unit's system line up."""

    def test_mpns_maps_the_system_part_number_to_its_class(self) -> None:
        package = _nuc13()

        assert package.mpns[_SYSTEM_PART_NUMBER] is _nuc13("Nuc13AnKi50Wc").Nuc13AnKi50Wc

    def test_the_shipped_bill_of_materials_names_a_system_the_package_can_judge(self) -> None:
        system = _nuc13("Bom").Bom.read().system

        assert issubclass(_nuc13().mpns[system], TestComponent)


class TestNuc13Bom:
    """The shopfloor's answer: read whole, shape checked, held to the parts by the suite."""

    def test_the_shipped_answer_reads_as_a_system_and_a_list_of_part_numbers_per_part(
        self,
    ) -> None:
        bom = _nuc13("Bom").Bom.read()

        assert bom.system == _SYSTEM_PART_NUMBER
        # A lone part number is a list of one; a list keeps the shopfloor's order.
        assert {part: bom.line(part) for part in bom.parts} == {
            "motherboard": ["NUC13ANBi5"],
            "firmware": ["ANRPL357.0036.2024.1225.1724"],
            "cpu": ["i5-1340P"],
            "memory": ["4ATF51264HZ-3G2R1", "4ATF51264HZ-3G2R1"],
            "drive": ["MZVL2512HCJQ-00B00"],
        }

    def test_a_part_the_answer_does_not_list_has_no_part_numbers(self) -> None:
        assert _nuc13("Bom").Bom.read().line("graphics-card") == []

    async def test_an_answer_for_another_system_fails_the_identity_bom_check_alone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _redirect_shopfloor(monkeypatch, tmp_path, system="NUC13ANKi70WC")
        _stand_in_for_the_unit(monkeypatch)

        result = await _run(tmp_path / "artifacts", **_TARGET)

        claim = _find(result.summary_tree, "identity", "bom-check")
        assert claim.state is State.FAIL
        assert isinstance(claim.failure, TestFailure)
        assert claim.failure.is_bug is False
        assert "another system part number" in claim.failure.fail_message
        assert claim.failure.expected == _SYSTEM_PART_NUMBER
        assert claim.failure.received == "NUC13ANKi70WC"
        # The parts are still held to their own lines: the wrong system line hides none.
        assert _find(result.summary_tree, "firmware", "bom-check").state is State.PASS
        assert _find(result.summary_tree, "memory", "bom-check").state is State.PASS

    async def test_an_answer_listing_another_firmware_fails_that_part_s_bom_check_alone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _redirect_shopfloor(monkeypatch, tmp_path, firmware="ANRPL357.0099.2026.0101.0000")
        _stand_in_for_the_unit(monkeypatch)

        result = await _run(tmp_path / "artifacts", **_TARGET)

        claim = _find(result.summary_tree, "firmware", "bom-check")
        assert claim.state is State.FAIL
        assert isinstance(claim.failure, TestFailure)
        assert claim.failure.expected == ["ANRPL357.0036.2024.1225.1724"]
        assert claim.failure.received == ["ANRPL357.0099.2026.0101.0000"]
        assert _find(result.summary_tree, "identity", "bom-check").state is State.PASS

    @pytest.mark.parametrize(
        ("answer", "complaint"),
        [
            ("not json", "could not be read"),
            ('["NUC13ANKi50WC"]', "is a JSON object"),
            ('{"cpu": "i5-1340P"}', "system must be one part number"),
            ('{"system": "  ", "cpu": "i5-1340P"}', "system must be one part number"),
            ('{"system": "NUC13ANKi50WC", "cpu": 1340}', "cpu must be a part number"),
            ('{"system": "NUC13ANKi50WC", "memory": ["a", ""]}', "memory must be a part number"),
        ],
    )
    def test_an_answer_that_is_not_a_bill_of_materials_is_refused_at_construction(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str, complaint: str
    ) -> None:
        """No suite exists for it, so ``hilt run`` reports a unit that was not tested."""
        malformed = tmp_path / "shopfloor_bom.json"
        malformed.write_text(answer, encoding="utf-8")
        monkeypatch.setattr(_nuc13("Bom").Bom, "_SHOPFLOOR_ANSWER", malformed)

        with pytest.raises(ValueError, match=complaint) as refusal:
            _suite()

        assert str(malformed) in str(refusal.value)

    def test_an_answer_that_is_missing_is_refused_at_construction(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        missing = tmp_path / "no-such-answer.json"
        monkeypatch.setattr(_nuc13("Bom").Bom, "_SHOPFLOOR_ANSWER", missing)

        with pytest.raises(ValueError, match="could not be read"):
            _suite()
