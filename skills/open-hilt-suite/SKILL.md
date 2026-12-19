---
name: open-hilt-suite
description: Writes and reviews open-hilt (Python import hilt) hardware-in-the-loop test suites for a product built from a bill of materials, with one TestComponent per part, one module per part number, a system part number class that names its parts, a BOM read once and held to each part by a bom-check claim, and claims that cannot pass on a reading never taken. Use when asked to write, extend, port, or review an open-hilt or hilt suite or HIL suite, to add a part, a part number, a system part number, or a BOM check to one, or to fix hilt-check findings, a suite that hilt run refuses, or a hilt claim that passes when it should not. Not for changing the open-hilt framework or the hilt-check linter themselves.
---

# Author an open-hilt suite for a product

open-hilt (`pip install open-hilt`, import `hilt`, Python 3.14 or later) runs a tree of claims
against one unit on a bench and records a verdict, with its evidence, for every claim. This file
takes a product from its bill of materials (BOM) to a suite that lints clean, declares the right
tree, and runs. Its shapes are those of the NUC suite the project ships. With the repository or
the sdist at hand, read `examples/nuc13/Nuc13.py`, then `examples/nuc13/pci/PciBus.py`; nothing
below depends on them. The project's gate holds this file to the framework at every release, so
take a copy from the tag of the release you run. It carries no version of its own: where it and
the installed package differ, trust the package (`hilt.__all__` for names,
`hilt-check --list-rules` for rules).

Read `worked-example.md`, beside this file, in full before writing the first module. It is the
whole package the procedure builds: a made-up kiosk with an optional receipt printer. Every name
in it is the suite's own, and so is every part number, port, and ID; the `/sys` paths are the
kernel's. The framework's names are what is imported from `hilt`, what `utils` offers, and the
names it looks up on the suite: `configure`, `build_suite`, `cleanup`, the class attribute
`redact_ctx` (not used here), and a module's `__suite__`.

Expected values come from the product's documents or from the user. Ask for them. Never guess
one, and never copy one from the example. Where a value is missing and there is nobody to ask,
write no claim that needs it: leave the claim out, say in the module docstring that it is
unjudged and why, and put it first in the report. Do not stand a marker in for the value: a
claim that fails on every unit judges nothing, and teaches a station to disregard a Fail.

## What the framework gives you

- Import from `hilt` only. The public surface is exactly `hilt.__all__`; a submodule is private
  and may change in any release.
- A node is a `TestComponent` subclass. `__init__` is keyword-only and stores identity, and
  `self` is frozen once it returns, so one instance declares one tree and the preview and the run
  agree. `configure` returns a mapping that becomes the read-only `utils.ctx`. What a claim reads
  with `[]`, `configure` returned; a key that may be absent is read with `.get()`. That ctx is
  the component's own: the `self.test` leaves it composes share it, and a component composed
  beneath it gets its own and never sees its owner's. What a part needs from its owner is handed
  to its constructor, as its BOM line is.
- `build_suite` is a plain `def` that returns a composition on every path. It may name a local,
  call a helper, and branch with an `if` that reads only what `__init__` stored. It may not loop,
  filter a comprehension, `await`, or read the unit, a file, the clock, or the environment: the
  tree is shown to the technician before any unit is touched, and it must be the tree that runs.
  Repeated children come from an unfiltered comprehension.
- Compose with three calls: `self.test(name, method, *args, **kwargs)`, `self.sequence`, and
  `self.parallel`. The last two take `(children)` for the composition `build_suite` returns,
  which takes the component's own name, and `(name, children)` anywhere below it. The framework
  calls `method(utils, *args, **kwargs)` and checks the arguments against the signature at
  composition, so a lambda or a `functools.partial` adds nothing and hides the method. There is
  no test decorator; `@evidence` is the one decorator a test method carries.
- `parallel` is for claims that do not depend on each other: every fault shows in one run.
  `sequence` stops at the first Fail or Aborted child (a Skipped one does not stop it), so use
  it only where a later step depends on an earlier one: it would read nothing, or it must not
  act on the unit, unless the earlier one passed.
- A claim passes with `return PASS` or `return PASS({...})` inside the `if` that earns it, and
  fails with `raise TestFailure(message, expected, received, evidence={...})`. There is no `FAIL`
  name. Any other exception is recorded as the author's bug, and a method that returns no verdict
  is Aborted. `return SKIPPED("why")` is for a claim the unit positively does not need; only a
  test method returns it, and a step the bench could not perform is a `TestFailure`.
- `@evidence("key")` declares what every `PASS` must carry. Evidence is JSON (string keys, lists,
  no tuples or sets). No evidence key repeats a key of that node's own ctx or the reserved
  `measurements`: a leaf's record holds its ctx and its evidence side by side, so the ctx key
  names the target and the evidence key names the reading judged against it.
- `await utils.exec(command)` never raises on the exit status: `exit_code` is data the claim
  judges. `utils.measure(name, value, unit=..., limits=(low, high))` records a number beside the
  verdict and never sets it. The window is inclusive at both ends, with `None` for an open side.
  Gate on the returned record in plain sight: `if taken.in_limits: return PASS({...})`. With no
  window, as in the worked example, `in_limits` is unset and the gate is the claim's own
  comparison. Use a name once per node, in the unit it will always carry: a station keys its
  series on the name, and a second call with it is refused. A reading not taken is
  `value=None`, which is never in limits.
- `fail_after=` on a `test`, `sequence`, or `parallel` line, in seconds, says too long is a
  verdict on the hardware; `abort_after=`, in seconds, says the harness stopped waiting. A node
  takes one or neither, never both. A wait for a session under `max_sessions` counts against
  it. Give one to any claim whose command waits on the hardware (a self-test, a link coming up);
  a plain read of sysfs, which is all the worked example sends, takes none.
- Log with `utils.logger`, never `print`, so the line reaches the record.

## The procedure

Work the steps in order, and lint after each one (`hilt-check kiosk`). The kiosk's code is in
`worked-example.md`, under the path of the file it belongs to. What the kiosk has no use for is
given here, where it is taught: the generic part-number protocol and a part fitted more than
once (step 4), and `SKIPPED`, a measurement window, and the time budgets (above).

### 1. Turn the product's part list into a table of claims

For each line of the product's part list (its design BOM) write down: the component type; the
part number; what a unit holding that part reports, and the read-only command that reads it;
where the part is fitted, and who knows that (the product, a board, the system part number); and
what is optional.

- A thing the part list has no line for is not a part: it has no part number, no module named
  for one, and no `bom-check`. Its claims belong to what it is part of. A controller soldered to
  the mainboard is the product's own (the board's, where the list has a board): leaves of that
  component, or a component of its own that takes no BOM line and is built with literals by its
  owner.
- A claim needs an observation that differs on the wrong part, so every row names a command and
  an answer that would fail it. Where there is none, tell the user. Write no claim that cannot
  fail.
- Sort every "only sometimes" with one question: can it be answered from the part number alone,
  before a unit is on the bench? Then it is identity: a constructor argument and an `if` in
  `build_suite`. If the unit must be read first, declare the claim on every unit and return
  `SKIPPED("why")` on a reading that positively says the step does not apply.
- Keep to what an ordinary user can read without writing to the unit. A suite that only reads
  can be run on any unit at any time and needs no `cleanup`. What needs root is left unjudged,
  and the module docstring says so.

### 2. Lay out the package

```text
suites/                     the holding directory: run from here, with it on PYTHONPATH
  kiosk/
    __init__.py             mpns: each system part number, as the shopfloor writes it, to its class
    Kiosk.py                the product: the root TestComponent
    Kiosk24Printer.py       one system part number; this file is the suite to run
    Bom.py                  reads the unit's BOM once and checks its form
    shopfloor_bom.json      stands in for the shopfloor's answer about the unit on the bench
    readers.py              the suite's own read-only readers
    printers/
      __init__.py
      ReceiptPrinter.py     the component: identity, claims, its part-number protocol
      Thermal80mm.py        one printer part number
```

- One part number per module, the module named for its class, so a part number is found by its
  file name. A component's module is named for it and may also hold the smaller components it is
  made of. Tell the station's linter what the layout intends. For ruff: `line-length = 100`,
  `target-version = "py314"` (the suite relies on 3.14's deferred annotations), and `N999`
  ignored for the package.
- Import absolutely from the package (`from kiosk.Kiosk import Kiosk`), never relatively:
  `hilt run kiosk/Kiosk24Printer.py` loads that file by its path, outside its package, so a
  relative import in it has no package to start from and the run exits 3. The holding directory
  on `PYTHONPATH` is what makes `kiosk` importable.
- Keep the suite out of any directory whose name starts with a dot: `hilt-check` skips those,
  and a suite it did not read lints clean.

### 3. Write the readers before any claim

Every claim reads the same way: one read-only command through `utils.exec`, parsed to a value or
`None`. `None` means the reading was not taken. It is never an empty value and never a default.

- Return `None` before parsing if `result.exit_code != 0` or `result.truncated`. A command
  can exit zero with only a prefix captured. A speed of `120` cut to `12` would pass a 12 Mbit/s
  check, and a link target cut just after a slash would look like an unbound driver.
- Quote every path, and build a command only from identity, never from something the unit said:
  the unit's shell expands whatever it is sent.
- A name the kernel numbers as it boots (`hwmon2`, `i2c-3`, `sda`, `eth0`, the bus number in
  front of a USB port) is not identity: it moves with probe order, and the claim then judges
  whatever took the number. Reach the thing from an address that does not move (a PCI address, a
  `by-path` link), or judge what names the device beside the reading (an hwmon `name` file, the
  PCI function that owns a USB bus) in a claim of its own. Where the user gives a numbered path,
  say so and ask for the fixed one.
- Where the expected answer can be an absence, the reader must tell "looked, and nothing is
  there" from "could not look". `read_optional_link_name` gives `""` for the first and `None`
  for the second. A reader that gives `None` for both lets an unreachable unit pass.
- Try each command by hand with the thing present, absent, and unreachable: three answers.

### 4. Write one part: the component, then one module per part number

- The component holds the claims and takes its identity as keyword arguments. Its `TypedDict`
  serves three times: the constructor's keywords, what `configure` returns, and the ctx type the
  claims read, so a misspelt key is a type error before it is a bench failure.
- Here `configure` returns identity only, and each claim takes its own reading and hands it back
  on the verdict. `configure` may also collect what several claims decide on, or hold a handle
  that manages itself. It never judges, and a reading it could not take is left out of what it
  returns, never seeded with an empty value that a claim could take for an answer.
- A part number is data only: one subclass in one module, a constructor narrowed to what its
  owner hands in, and no claims, no `build_suite`, no `hilt` import. What the part reports it
  states as literals in its one `super().__init__` call. What it wholly knows (a board's PCI
  functions, its USB devices) it builds itself, as component instances handed up in that same
  call. A part is named by its class only where its owner still has something to hand it when
  it builds it: its BOM line, its slot or port.
- A part whose owner must hand it a place (a port, a slot, an address) takes more than a name
  and a BOM line, so its component declares its own part-number protocol beside it
  (`PrinterPartNumber`). Every part that takes only its name and its BOM line (a processor, a
  firmware release) shares one generic protocol, in a module of its own at the package root
  (`PartNumber.py`; the kiosk needs none, so the layout shows none), and the product's
  constructor types the argument as `PartNumber[Firmware]`:

<!-- hilt-check: fragment the generic part-number protocol -->
```python
class PartNumber[Part](Protocol):
    def __call__(self, *, name: str, bom_mpns: list[str]) -> Part: ...
```

- A part fitted more than once has an owner: one component for the whole BOM line (`Fans`),
  which the product builds like any other part and hands that line. Its constructor fits one
  part per place, each node name carrying its place (`bay-0`), and refuses a count that does not
  match, in plain words, before any unit is touched; `zip(..., strict=True)` is only the
  backstop. The owner judges the line once, as sorted lists, so one too many, one too few, and
  one wrong all fail the one `bom-check`. A fitted part takes no BOM line and has no `bom-check`
  of its own: a line of two never equals one part's number. It shows its part number to its
  owner as a read-only property (`part_number`). Repeated children with nothing read off them
  need no constructor: an unfiltered comprehension in `build_suite` builds them.

<!-- hilt-check: fragment the owner of a part fitted more than once -->
```python
class FansIdentity(TypedDict):
    part_numbers: list[str]
    bom_mpns: list[str]


class Fans(TestComponent[FansIdentity]):
    """Every fan the product has, and the one BOM line that lists them."""

    def __init__(
        self,
        *,
        name: str,
        bom_mpns: Sequence[str],
        fans: Sequence[FanPartNumber],
        bays: Sequence[str],
    ) -> None:
        super().__init__(name=name)
        if len(fans) != len(bays):
            raise ValueError(f"{name}: fans named {len(fans)}, bays {len(bays)}; name one per bay")
        # Fitted here, not in build_suite: the BOM line is judged against the fans themselves.
        self._fans = tuple(
            fan(name=f"bay-{index}", bay=bay)
            for index, (fan, bay) in enumerate(zip(fans, bays, strict=True))
        )
        self._identity: FansIdentity = {
            "part_numbers": sorted(fan.part_number for fan in self._fans),
            "bom_mpns": sorted(bom_mpns),
        }

    async def configure(self, utils: TestUtils[FansIdentity]) -> FansIdentity:
        return self._identity

    def build_suite(self) -> TestComponent:
        """Independent: one bad fan never hides another, nor a wrong line."""
        return self.parallel([self.test("bom-check", self._bom_check), *self._fans])

    async def _bom_check(self, utils: TestUtils[FansIdentity]) -> Verdict:
        expected = utils.ctx["part_numbers"]
        listed = utils.ctx["bom_mpns"]
        if listed == expected:
            return PASS
        raise TestFailure("the bill of materials does not list these fans", expected, listed)
```

- Each module docstring draws the component's node tree. Each `build_suite` docstring gives the
  reason for its ordering. Each failure message names the thing and reads plainly at the station.

### 5. Write the product root: the unit's BOM read once, and the one hop

- Two documents are called a BOM. Step 1 used the product's: what a unit should be built from,
  and the part-number classes are written from it. The one read here is the unit's: what the
  shopfloor says the unit on the bench was really built from. `shopfloor_bom.json` only stands
  in for that answer. On a line, `Bom.read()` is the one place that asks the shopfloor: put the
  station's query there and keep its checks. The framework hands a constructor nothing that
  names the unit, so how that query learns which unit is on the bench is the station's to say:
  ask the user. Until a station supplies the answer, the file is written from the product's own
  part numbers and every `bom-check` compares the suite with itself: report those claims as not
  yet verified against a real answer.
- The root's constructor reads it once (`Bom.read()`), so a malformed answer refuses
  construction before any unit is touched. The root hands each part its own line as it builds
  it, and the part judges that line in its own `bom-check`.
- The unit's BOM does not choose what is judged. The system part number does, and a unit built
  with another part fails that part's `bom-check`. A suite that took its parts from the unit's
  BOM would pass every `bom-check` by construction.
- Only the node that owns the hop knows the unit is remote: here, the root. It opens the route
  in `configure()` with `utils.use_shell`. Every node below reaches the unit through `utils.exec`
  and inherits that route, so a part takes no host, login, or transport and is reused on any
  bench. A hop that cannot be opened is caught there and raised as a `TestFailure`: the unit did
  not reach a testable state, and every node below stays pending. Left uncaught, the
  transport's exception is recorded as the author's bug, and an unreachable unit reads as a
  fault in the suite.
- Which unit, and the account it is read as, are the station's to say, so they come from
  `utils.env`, never `os.environ`: what `utils.env` returns is the environment the run recorded.
  `utils.env.require(name)` Fails the run naming a variable that is unset, `utils.env.text(name)`
  gives `None` for one, and `utils.env.port(name)` gives 22 for one (`default=` changes that)
  and Fails on a value that is not a port.
- The suite carries no credential. The login is the station's SSH agent, so no key or password
  is in the suite or on the record.

### 6. Write the system part number

It is a subclass of the product that names the class of each part it is built from and builds
none. It passes classes, not instances: the product builds each part, because the product holds
the BOM. A kiosk with no printer is another module, `Kiosk24.py`, passing `printer=None`.
`hilt run` constructs the suite as `SuiteClass(name=SuiteClass.__name__)`, so this constructor
takes `name` alone. `__suite__` is the class a run takes when the target names none; without it
the module must define exactly one `TestComponent` subclass of its own.

### 7. Verify, in this order

Run from `suites/`, in the environment open-hilt is installed in (in a uv project, write
`uv run hilt-check`, `uv run pyright`, `uv run hilt`, and `uv run python`, after any
`NAME=value`).

```sh
hilt-check kiosk   # exit 0 clean, 1 findings, 2 a file was not checked
# The types, strict: a misspelt ctx key or constructor keyword shows here and not in
# hilt-check. Install the checker into this environment first (pip install pyright; in a
# uv project, uv add --dev pyright), and write suites/pyrightconfig.json to hold
# {"typeCheckingMode": "strict", "pythonVersion": "3.14"}: without that file the check
# is not strict.
pyright kiosk
# The declared tree, with no unit: leave the target unset. Each row ends with its place.
env -u DUT_HOST PYTHONPATH=. hilt run kiosk/Kiosk24Printer.py \
  --artifact-root /tmp/kiosk-declared --json > /tmp/kiosk-declared.json
python -c 'import json, sys
def show(node, place=()):
    print("  " * len(place) + node["type"], node["name"], node["state"], place)
    for at, child in enumerate(node["children"]):
        show(child, (*place, at))
show(json.load(sys.stdin)["summary_tree"])' < /tmp/kiosk-declared.json
# Against a unit. Exit 0 Pass, 1 Fail, 2 Aborted, 3 not run, 4 Skipped.
PYTHONPATH=. DUT_HOST=kiosk.lab DUT_USER=operator hilt run kiosk/Kiosk24Printer.py
# One node alone, at a terminal: Tab to Re-Run, move to the node, Enter.
PYTHONPATH=. DUT_HOST=kiosk.lab DUT_USER=operator hilt inspect
# One node alone, with no terminal: here the printer's driver claim. It prints that claim's
# own row, or the root's when the unit was not reached.
PYTHONPATH=. DUT_HOST=kiosk.lab DUT_USER=operator python -c 'import asyncio
from kiosk.Kiosk24Printer import Kiosk24Printer
def rows(node):
    yield node
    for child in node.children:
        yield from rows(child)
suite = Kiosk24Printer(name="Kiosk24Printer")
tree = asyncio.run(suite.run(subtree=(0, 3, 0, 1, 1, 2))).summary_tree
claims = [node for node in rows(tree) if not node.children and node.state is not None]
for node in claims or [tree]:
    print(node.name, node.state, node.failure and node.failure.to_json())'
```

- The declared-tree run must exit 1 with a Fail in `configure` that names `DUT_HOST`, and print
  every node below the root with state `None`: declared, not run. Read the tree against the
  step 1 table. A component shows as a `suite` row with its composition as the one row under it.
  The tuple that ends a row is the node's place, and is what `subtree=` takes.
- `hilt-check` does not follow a ctx key into its `TypedDict`: `utils.ctx["usb_ident"]` lints
  clean. The strict type check is what finds it, and with no unit no claim body runs, so nothing
  else will.
- Exit 3 means nothing ran and no unit was touched. From `hilt run` the last line says why: the
  suite failed to load, construct, or compose. The fault is never the unit's. It is the suite's,
  the command's (a missing `PYTHONPATH=.` is a load failure), or, because the root's constructor
  reads the BOM, the shopfloor's answer: the message then names the file. A mistyped command
  line, and `hilt inspect` with no saved run under the artifact root, exit 3 as well.
- `subtree=` is child positions from the root, with a `0` for each component's own composition.
  A re-run executes the picked node and everything beneath it. Its ancestors run only their own
  `configure` and `cleanup`, and no earlier sibling runs. The state of the result, and of every
  node above the picked one, covers that one branch only and is not a verdict on the unit: read
  the picked node's own row. A failure that is not the picked claim's own (`did not reach a
  testable state`, `SSH connect ... failed`) came from an ancestor's `configure`: the claim
  never ran.
- Prove each claim can fail. Change one expectation and see that claim alone Fail. Re-run alone
  every claim whose expected answer can be an absence, with the thing it reads taken away (here,
  the printer unplugged): it must Fail with `(not read)`, never Pass.
- Records land under `--artifact-root`, else `HILT_ARTIFACT_ROOT`, else `./artifacts`. A record
  and the `--json` output publish the run's environment unless the operator filters it
  (`env_allow` / `env_deny` on `run()`). That choice and where records go are the operator's:
  the suite rewrites neither. Do not commit a run directory or paste its JSON.
- With no unit on hand, stop at the declared tree and say so. Report which steps were verified
  and which were not. A suite that has never met a unit is not green.

## What makes a Pass false, and what prevents it

`hilt-check` and the runtime hold a suite's form: `hilt/gated-pass` asks only that a `PASS` sits
inside an `if` branch or a `match` arm. Whether that test proves what the node's name says is
the author's alone.

- **An unread value equals an expected absence.** `None == None` passes. Settle "not read" before
  comparing, and take an absence only from something the claim reached itself, as `_driver` does.
  A `sequence` does not excuse this: a re-run executes one claim alone, with no gate before it.
- **`sequence` where nothing gates.** It hides every fault after the first. To stay under an
  sshd's session limit use `max_sessions`, never `sequence`.
- **A claim that cannot fail.** A node for something the part number does not have, or a `PASS`
  under a test that always holds. Leave the node out with an `if` in `build_suite`. What the
  product's documents say must be absent is a different thing (an option port that must be
  empty): that claim can fail, so declare it, and read it as an absence (step 3), where `""`
  passes and `None` fails as not read. Where the documents say nothing, it is unjudged: a BOM
  line no part claims, and hardware no part names, fail nothing.
- **A placeholder in ctx.** A stand-in that `configure` seeded is read by a claim as an answer.
  What the unit said is read by the claim that judges it and leaves on the verdict.
- **A label or a fragment taken as the reading.** Judge the IDs the unit reports, never the name
  a tool looks up for them. If any part of a reading is missing, the reading is `None`.
- **The unit's BOM choosing the parts.** The system part number names the parts, and each part
  holds its own BOM line to what it is.

## When hilt-check objects

`hilt-check --list-rules` prints every rule. Fix the code; a finding is never silenced to reach
exit 0. The ones a new suite meets:

- `hilt/gated-pass`: put `return PASS` under the `if` that states the claim.
- `hilt/ctx-provenance`: return the key from `configure()`, or read it with `.get()`. Nothing
  writes ctx.
- `hilt/pure-build-suite`: decide in `__init__` and store the answer; build repeated children
  with an unfiltered comprehension, not a loop.
- `hilt/immutable-self`: assign to `self` in `__init__` only. A reading leaves on the verdict.
- `hilt/evidence-fulfilled`, `hilt/evidence-shadows-ctx`: carry every declared key on every
  `PASS({...})`, and name the reading differently from the ctx key it is judged against.
- `hilt/method-reference`: hand `self.test` the method and its arguments, not a lambda.
- `hilt/raise-test-failure`, `hilt/shell-in-configure`, `hilt/env-via-utils`,
  `hilt/logger-not-print`, `hilt/unannotated-interface`: each name is its own fix.

## Self-review checklist

- [ ] `hilt-check` finds nothing, and the declared tree matches the step 1 table.
- [ ] A strict type check of the package finds nothing.
- [ ] Every `return PASS` sits under the test its node name states.
- [ ] Every reading claim has three outcomes: pass, "could not be read" (`NOT_READ`), mismatch.
- [ ] Every `@evidence` key is on every `PASS({...})`, and none repeats a ctx key.
- [ ] Each `build_suite` tests only what `__init__` stored; only its root composition is nameless.
- [ ] Only the hop's owner calls `use_shell`, and only in `configure()`. No part names a host.
- [ ] No credential, no `os.environ`, no `print`, no write to the unit, nothing that needs root.
- [ ] One part number per module; a part number's module holds data, no claims.
- [ ] Every expected value came from the product's documents or the user, not from a guess.
- [ ] The report says what ran against a unit and what did not.
