# The worked example: a kiosk with an optional receipt printer

The package `SKILL.md` builds in its procedure, whole. Nine files make it, laid out as its
step 2 shows; `kiosk/printers/__init__.py` is empty. Every name, part number, port, and ID
here is the suite's own and made up; the `/sys` paths are the kernel's. Take the shapes, and
take every value from the product's documents or the user. The project's gate assembles these
files and runs them at every release, so each one is whole and correct as written.

## `kiosk/shopfloor_bom.json`

Stands in for the shopfloor's answer about the unit on the bench. A station supplies the real
one for each unit.

```json
{"system": "KIOSK-24-PRINTER", "printer": ["THERMAL-80MM"]}
```

## `kiosk/Bom.py`

```python
"""The unit's bill of materials, as the shopfloor gives it: read once, checked here.

``shopfloor_bom.json`` stands in for the shopfloor's answer about the unit on the bench.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast


@dataclass(frozen=True)
class Bom:
    """The part numbers one unit was built from: its own, then a line per component type."""

    # Found from this module, never the working directory: the suite is run from elsewhere.
    _SHOPFLOOR_ANSWER = Path(__file__).with_name("shopfloor_bom.json")

    system: str
    parts: Mapping[str, tuple[str, ...]]

    def line(self, component: str) -> list[str]:
        """Return the part numbers listed for one component type; none when it is not listed."""
        return list(self.parts.get(component, ()))

    @classmethod
    def read(cls) -> Bom:
        """Ask the shopfloor once. The answer is checked here, so nothing later doubts it.

        Which lines a unit has is not checked: each part holds its own line to what it is.
        """
        path = cls._SHOPFLOOR_ANSWER
        try:
            document: object = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError(f"{path}: the bill of materials could not be read: {error}") from error
        if not isinstance(document, dict):
            raise ValueError(f"{path}: a bill of materials is a JSON object")
        lines = dict(cast("dict[str, object]", document))
        system = lines.pop("system", None)
        if not isinstance(system, str) or not system.strip():
            raise ValueError(f"{path}: system must be one part number")
        parts: dict[str, tuple[str, ...]] = {}
        for component, line in lines.items():
            # A lone part number is a list of one.
            entries = cast("list[object]", line) if isinstance(line, list) else [line]
            if not all(isinstance(entry, str) and entry.strip() for entry in entries):
                raise ValueError(f"{path}: {component} must be a part number or a list of them")
            parts[component] = tuple(cast("list[str]", entries))
        return cls(system=system, parts=parts)
```

## `kiosk/readers.py`

```python
"""The suite's own readers: one read-only command each, parsed to a value or ``None``."""

import math
import shlex

from hilt import TestUtils

# What a claim reports in place of a reading that was not taken.
NOT_READ = "(not read)"
USB_SYSFS = "/sys/bus/usb/devices"


async def read_text(utils: TestUtils, path: str) -> str | None:
    """Read one file on the unit, stripped; ``None`` when it cannot be read."""
    result = await utils.exec(f"cat {shlex.quote(path)}")
    if result.exit_code != 0 or result.truncated:
        return None
    return result.stdout.strip()


async def read_number(utils: TestUtils, path: str) -> float | None:
    """Read one decimal number; ``None`` when it cannot be read or is not one."""
    text = await read_text(utils, path)
    try:
        value = None if text is None else float(text)
    except ValueError:
        return None
    # "nan" and "inf" parse, and neither is a reading.
    return value if value is None or math.isfinite(value) else None


async def read_optional_link_name(utils: TestUtils, directory: str, link: str) -> str | None:
    """Read the last component of a link a directory may lack; ``""`` when it lacks it.

    A missing link and a missing directory both fail a plain ``readlink``. Here the
    absence is a reading only when the directory itself was searched: looking up "."
    inside it proves that, where testing the directory would only stat it.
    """
    path = shlex.quote(f"{directory}/{link}")
    inside = shlex.quote(f"{directory}/.")
    result = await utils.exec(
        f"if test -L {path}; then readlink {path}; else test ! -e {path} && test -d {inside}; fi"
    )
    if result.exit_code != 0 or result.truncated:
        return None
    return result.stdout.strip().rsplit("/", 1)[-1]
```

## `kiosk/printers/ReceiptPrinter.py`

```python
"""A receipt printer on one of the kiosk's USB ports.

printer
├─ bom-check        the unit's bill of materials lists this printer
└─ usb-device
   ├─ present       a device is enumerated at the port
   └─ details
      ├─ usb-id     the device reports this printer's IDs
      ├─ speed      it runs at this printer's rate
      └─ driver     the bound kernel driver, or none where none is expected
"""

from typing import Protocol, TypedDict, Unpack

from hilt import PASS, TestComponent, TestFailure, TestUtils, Verdict, evidence

from kiosk.readers import NOT_READ, USB_SYSFS, read_number, read_optional_link_name, read_text


class PrinterIdentity(TypedDict):
    """What the printer is, where it is fitted, and what it must report."""

    part_number: str
    bom_mpns: list[str]
    usb_port: str
    usb_id: str
    speed_mbps: float
    driver: str | None


class ReceiptPrinter(TestComponent[PrinterIdentity]):
    """Judge one receipt printer. Its port and its BOM line are its owner's to hand in."""

    _NO_DRIVER = "(no driver bound)"

    def __init__(self, *, name: str, **identity: Unpack[PrinterIdentity]) -> None:
        super().__init__(name=name)
        self._identity = identity

    async def configure(self, utils: TestUtils[PrinterIdentity]) -> PrinterIdentity:
        """Provide the identity the claims judge against; nothing is read here."""
        return self._identity

    def build_suite(self) -> TestComponent:
        """Presence first: with no device at the port, the other readings say nothing.

        The details are then independent, so a wrong device still reports what is bound to it.
        """
        details = [
            self.test("usb-id", self._usb_id),
            self.test("speed", self._speed),
            self.test("driver", self._driver),
        ]
        # Neither level merits a timeline of its own: their records roll into the printer's.
        device = self.sequence(
            "usb-device",
            [
                self.test("present", self._present),
                self.parallel("details", details, discrete_log_file=False),
            ],
            discrete_log_file=False,
        )
        return self.parallel([self.test("bom-check", self._bom_check), device])

    async def _bom_check(self, utils: TestUtils[PrinterIdentity]) -> Verdict:
        expected = [utils.ctx["part_number"]]
        listed = utils.ctx["bom_mpns"]
        if listed == expected:
            return PASS
        raise TestFailure("the bill of materials does not list this printer", expected, listed)

    @evidence("enumerated_as")
    async def _present(self, utils: TestUtils[PrinterIdentity]) -> Verdict:
        port = utils.ctx["usb_port"]
        # The bus directory holds one link per enumerated device, named for its port. An
        # empty port is an answer only from a bus directory this claim searched itself.
        entry = await read_optional_link_name(utils, USB_SYSFS, port)
        if entry is None:
            raise TestFailure(f"USB port {port} could not be read", port, NOT_READ)
        reading = {"enumerated_as": entry or None}
        if entry == port:
            return PASS(reading)
        found = entry or "(empty)"
        raise TestFailure(f"no device at USB port {port}", port, found, evidence=reading)

    @evidence("reported_usb_id")
    async def _usb_id(self, utils: TestUtils[PrinterIdentity]) -> Verdict:
        port = utils.ctx["usb_port"]
        expected = utils.ctx["usb_id"]
        vendor = await read_text(utils, f"{USB_SYSFS}/{port}/idVendor")
        product = await read_text(utils, f"{USB_SYSFS}/{port}/idProduct")
        reported = None if vendor is None or product is None else f"{vendor}:{product}"
        reading = {"reported_usb_id": reported}
        if reported == expected:
            return PASS(reading)
        if reported is None:
            raise TestFailure(f"USB IDs at port {port} could not be read", expected, NOT_READ)
        raise TestFailure(f"port {port} holds another device", expected, reported, evidence=reading)

    @evidence("negotiated_speed_mbps")
    async def _speed(self, utils: TestUtils[PrinterIdentity]) -> Verdict:
        expected = f"{utils.ctx['speed_mbps']:g} Mbit/s"
        # A number, not an integer: the kernel prints 1.5 for a low-speed device.
        speed = await read_number(utils, f"{USB_SYSFS}/{utils.ctx['usb_port']}/speed")
        # Measured as well, so a station can trend it, and with no window: a USB speed is one
        # of a few fixed rates. A measurement is not evidence, so the reading is named in both.
        taken = utils.measure("negotiated_speed_mbps", speed, unit="Mbit/s")
        reading = {"negotiated_speed_mbps": taken.value}
        if taken.value == utils.ctx["speed_mbps"]:
            return PASS(reading)
        if taken.value is None:
            raise TestFailure("the printer's speed could not be read", expected, NOT_READ)
        found = f"{taken.value:g} Mbit/s"
        raise TestFailure("the printer runs at another speed", expected, found, evidence=reading)

    @evidence("bound_driver")
    async def _driver(self, utils: TestUtils[PrinterIdentity]) -> Verdict:
        expected = utils.ctx["driver"]
        # USB drivers bind to interfaces. An interface is named <port>:<configuration>.<number>;
        # this printer has one configuration, numbered 1, so its first interface is this one.
        interface = f"{USB_SYSFS}/{utils.ctx['usb_port']}:1.0"
        # No link is the kernel saying nothing is bound, which some printers expect. The claim
        # takes that answer only from an interface it reached itself, and settles "not read"
        # before comparing: re-run alone, it has no `present` before it to lean on.
        link = await read_optional_link_name(utils, interface, "driver")
        wanted = expected or self._NO_DRIVER
        if link is None:
            raise TestFailure("the printer's driver could not be read", wanted, NOT_READ)
        bound = link or None
        reading = {"bound_driver": bound}
        if bound == expected:
            return PASS(reading)
        found = bound or self._NO_DRIVER
        raise TestFailure(
            "the printer's driver is not the expected one", wanted, found, evidence=reading
        )


class PrinterPartNumber(Protocol):
    """A printer part number's class: what the product hands it when it builds the part."""

    def __call__(self, *, name: str, bom_mpns: list[str], usb_port: str) -> ReceiptPrinter: ...
```

## `kiosk/printers/Thermal80mm.py`

```python
"""Printer part number ``THERMAL-80MM``: what that printer is and reports."""

from kiosk.printers.ReceiptPrinter import ReceiptPrinter


class Thermal80mm(ReceiptPrinter):
    def __init__(self, *, name: str, bom_mpns: list[str], usb_port: str) -> None:
        super().__init__(
            name=name,
            bom_mpns=bom_mpns,
            usb_port=usb_port,
            part_number="THERMAL-80MM",
            usb_id="1234:80aa",
            speed_mbps=12,
            # The kiosk application drives it from user space: the kernel must bind nothing.
            driver=None,
        )
```

## `kiosk/Kiosk.py`

```python
"""The kiosk product: reach one unit, then judge what it says it is and every part in it.

<system part number>
├─ bom-check        the unit's bill of materials is for this system part number
├─ vendor           the unit names its maker
├─ mpn              the unit names this system part number
└─ printer          where the system part number has one: kiosk/printers/ReceiptPrinter.py

The suite only reads, as an ordinary user, and carries no credential.
"""

from typing import Literal, TypedDict, Unpack

from hilt import PASS, TestComponent, TestFailure, TestUtils, Verdict, evidence

from kiosk.Bom import Bom
from kiosk.printers.ReceiptPrinter import PrinterPartNumber
from kiosk.readers import NOT_READ, read_text

# The DMI fields the product judges; each is also the ctx key holding its expectation.
type KioskField = Literal["sys_vendor", "product_sku"]


class KioskIdentity(TypedDict):
    """What a unit must report about itself. Nothing here describes one unit."""

    sys_vendor: str
    product_sku: str


class Kiosk(TestComponent[KioskIdentity]):
    """The product. A system part number is a subclass: it names its parts, builds none."""

    # The chassis wires the printer here: the port is the product's, not the printer's. The
    # bus number in front is the kernel's to hand out as buses register. The kiosk has one
    # USB host controller, and an xHCI controller registers its USB 2 bus before its USB 3
    # bus, so this full-speed printer is always on bus 1.
    _PRINTER_PORT = "1-2"
    # An sshd grants 10 sessions per connection by default and refuses the rest. Under this
    # bound the hop runs at most this many commands at once and the others wait their turn;
    # two are left free. Take the grant from the unit's own sshd, not from here.
    _MAX_SESSIONS = 8

    def __init__(
        self, *, name: str, printer: PrinterPartNumber | None, **identity: Unpack[KioskIdentity]
    ) -> None:
        super().__init__(name=name)
        self._identity = identity
        self._printer = printer
        # Read once, here: a malformed answer refuses construction, before any unit is touched.
        self._bom = Bom.read()

    async def configure(self, utils: TestUtils[KioskIdentity]) -> KioskIdentity:
        """Open the one hop to the unit; an unreachable unit is a Fail here, before any claim."""
        host = utils.env.require("DUT_HOST")
        username = utils.env.require("DUT_USER")
        port = utils.env.port("DUT_PORT")
        try:
            await utils.use_shell(
                host=host, username=username, port=port, max_sessions=self._MAX_SESSIONS
            )
        except Exception as error:
            # Broad on purpose: the transport raises several types for "could not connect", and
            # each means the unit is not testable. A verdict is recorded with no traceback, so
            # the message carries what the transport said.
            raise TestFailure(f"SSH connect to {username}@{host}:{port} failed: {error}") from error
        return self._identity

    def build_suite(self) -> TestComponent:
        """Nothing gates anything else: a wrong system part number never hides a wrong printer."""
        claims = [
            self.test("bom-check", self._bom_check, listed=self._bom.system),
            # One method, two leaves: each line's arguments are checked against its signature.
            self.test("vendor", self._dmi_field, field="sys_vendor"),
            self.test("mpn", self._dmi_field, field="product_sku"),
        ]
        # Whether a kiosk has a printer is the system part number's to say, before any unit
        # is on the bench. One without has no printer node, instead of one that could not fail.
        if self._printer is not None:
            listed = self._bom.line("printer")
            printer = self._printer(name="printer", bom_mpns=listed, usb_port=self._PRINTER_PORT)
            return self.parallel([*claims, printer])
        return self.parallel(claims)

    async def _bom_check(self, utils: TestUtils[KioskIdentity], *, listed: str) -> Verdict:
        expected = utils.ctx["product_sku"]
        if listed == expected:
            return PASS
        raise TestFailure("the bill of materials is for another system", expected, listed)

    @evidence("dmi_value")
    async def _dmi_field(self, utils: TestUtils[KioskIdentity], *, field: KioskField) -> Verdict:
        expected = utils.ctx[field]
        value = await read_text(utils, f"/sys/class/dmi/id/{field}")
        reading = {"dmi_value": value}
        if value == expected:
            return PASS(reading)
        if value is None:
            raise TestFailure(f"DMI {field} could not be read", expected, NOT_READ)
        raise TestFailure(f"DMI {field} does not match", expected, value, evidence=reading)
```

## `kiosk/Kiosk24Printer.py`

```python
"""System part number ``KIOSK-24-PRINTER``, and the suite to run for a unit of it."""

from kiosk.Kiosk import Kiosk
from kiosk.printers.Thermal80mm import Thermal80mm


class Kiosk24Printer(Kiosk):
    def __init__(self, *, name: str) -> None:
        super().__init__(
            name=name,
            sys_vendor="Example Kiosk Works",
            product_sku="KIOSK-24-PRINTER",
            # The class, not an instance: the product builds it, with its line of the BOM.
            printer=Thermal80mm,
        )


__suite__ = Kiosk24Printer
```

## `kiosk/__init__.py`

```python
"""The kiosk product, and every system part number the suite can judge."""

from kiosk.Kiosk24Printer import Kiosk24Printer

# A bill of materials names its system as the shopfloor writes it, which is not how a class
# is spelled, so this is where a station's own harness looks that line up to choose the
# suite. `hilt run` does not read it: there the operator names the module to run.
mpns = {"KIOSK-24-PRINTER": Kiosk24Printer}
```
