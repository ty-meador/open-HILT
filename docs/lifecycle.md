# The lifecycle

Every `TestComponent` has a lifecycle of three methods: `build_suite`, `configure`,
and `cleanup`. HILT calls them in that order on every run and enforces the contract of
each.

```mermaid
flowchart TD
    init(["`**Before the lifecycle**
    The constructor
    describes the test.
    No hardware yet.`"])

    subgraph lifecycle["THE LIFECYCLE: HILT calls these three methods, in this order"]
        direction LR
        build[["`**build_suite**
        Step 1: LIST THE TESTS
        Return the suite.
        HILT keeps it.
        Expanded in the next chart.`"]]
        configure["`**configure**
        Step 2: SET UP
        Get the device ready.
        Return what the tests need.
        HILT then runs the suite.`"]
        cleanup["`**cleanup**
        Step 3: TEAR DOWN
        Put the device back.
        Runs after every configure.`"]

        build ==>|"suite is sound"| configure
        configure ==>|"suite has run"| cleanup
        configure -.->|"device not ready: straight to cleanup"| cleanup
    end

    refused(["`**Error, no result**
    The suite is malformed.
    Nothing was set up.`"])

    result(["`**Result**
    Pass, Fail, Aborted, or Skipped`"])

    init --> lifecycle
    lifecycle --> result
    build -.->|"build_suite raised"| refused

    classDef step fill:#dbeafe,stroke:#1d4ed8,stroke-width:2px,color:#0b1f44
    classDef outside fill:#f3f4f6,stroke:#6b7280,color:#111827
    class configure,build,cleanup step
    class init,result,refused outside
```

If you have written a bench procedure, you know the shape: **write down the checks, set
up, run them, tear down**. The difference is that HILT owns the order. You never call
these methods yourself, and HILT runs the teardown after every `configure`, whatever
the outcome.

Two things you write are *not* lifecycle steps:

- **`__init__`**, the constructor, runs earlier, when the component is created.
- **Test methods** are never called by the lifecycle directly. `build_suite` hands
  them over as part of the suite, which is the next chart.

## What `build_suite` returns

`build_suite` does not run tests. It returns **the suite**: a tree that names each
test and says which method performs it. HILT runs that tree after `configure` and
before `cleanup`.

HILT asks for every `build_suite` in the tree once, before the run starts and before
any `configure`, and keeps what each returns. That is how a mistake in the suite is
caught before the device is set up; see
[When something goes wrong](#when-something-goes-wrong). Each component then runs
its kept suite after its own `configure`, as the chart shows, and `build_suite` is not
called again.

```mermaid
flowchart LR
    build[["`**build_suite**
    Lifecycle step 1
    returns the suite`"]]

    configure["`**configure**
    Lifecycle step 2`"]

    subgraph suite["THE SUITE: the tests HILT runs, in this order"]
        direction LR
        t1["`**Test 1**
        fan reaches minimum speed
        HILT calls your method
        _reaches_minimum_speed`"]
        t2["`**Test 2**
        fan current is within limit
        HILT calls your method
        _current_within_limit`"]
        t1 ==>|"if it passed"| t2
    end

    cleanup["`**cleanup**
    Lifecycle step 3`"]

    build ==>|"kept"| configure
    configure ==>|"device ready"| suite
    suite ==> cleanup

    classDef step fill:#dbeafe,stroke:#1d4ed8,stroke-width:2px,color:#0b1f44
    classDef test fill:#fef3c7,stroke:#b45309,color:#451a03
    class build,configure,cleanup step
    class t1,t2 test
```

Each test in the suite pairs a name, which is what the technician reads in the report,
with one of your test methods. A test method checks one thing and ends with
`return PASS` or `raise TestFailure`. A check that does not apply to the unit on the
bench ends with `return SKIPPED("why")` instead; see
[When a unit does not need a step](#when-a-unit-does-not-need-a-step).

A suite is built from four kinds of block. The one above is a `self.sequence` holding
two `self.test` blocks:

| Block | What HILT does with it |
|-------|------------------------|
| `self.test(name, method)` | Calls `method` once and records its verdict under `name`. |
| `self.sequence([...])` | Runs the children in order and stops at the first failure. A skipped child does not stop it. |
| `self.parallel([...])` | Runs the children at the same time and collects every failure. |
| Another component, such as `FanSuite(name="fan A")` | Runs that component's own lifecycle. See [Components nest](#components-nest). |

The sequence or parallel that `build_suite` returns needs no name. It takes the
component's own, the one given as `FanSuite(name="fan A")`. One placed inside another
block is named first, as a test is: `self.parallel("rails", [...])`. See
[Composition Factories](idioms.md#composition-factories-selftest-selfsequence-selfparallel).

## The same thing in code

A fan test: power it on, check its speed and its current draw, power it off. This is
the component both charts describe.

```python
from typing import Any

from hilt import PASS, TestComponent, TestFailure, TestUtils, Verdict, evidence


class _Fan:
    """A pretend fan so this file runs on any machine. Swap in your real device."""

    def __init__(self) -> None:
        self.powered = False

    def power_on(self) -> None:
        self.powered = True

    def power_off(self) -> None:
        self.powered = False

    def read_rpm(self) -> int:
        return 2000 if self.powered else 0

    def read_current_ma(self) -> int:
        return 180 if self.powered else 0


class FanSuite(TestComponent):
    # Before the lifecycle: describe the test. No hardware yet.
    def __init__(self, *, name: str, min_rpm: int = 1800, max_current_ma: int = 250) -> None:
        super().__init__(name=name)
        self._min_rpm = min_rpm
        self._max_current_ma = max_current_ma

    # LIFECYCLE 1 of 3: return the suite. Name each test and hand over its method.
    # HILT asks for it before configure, so a malformed suite never powers the fan.
    def build_suite(self) -> TestComponent:
        return self.sequence(
            [
                self.test("fan reaches minimum speed", self._reaches_minimum_speed),
                self.test("fan current is within limit", self._current_within_limit),
            ]
        )

    # LIFECYCLE 2 of 3: set up the device, then return what the tests will need.
    async def configure(self, utils: TestUtils) -> dict[str, Any]:
        fan = _Fan()
        fan.power_on()
        try:
            await utils.wait_for(lambda: fan.read_rpm() > 0, looking_for="fan spinning")
        except TestFailure:
            fan.power_off()  # a failed configure hands cleanup nothing, so undo it here
            raise
        return {"fan": fan, "min_rpm": self._min_rpm, "max_current_ma": self._max_current_ma}

    # LIFECYCLE 3 of 3: put the device back. Runs even if configure or a test failed.
    async def cleanup(self, utils: TestUtils) -> None:
        fan = utils.ctx.get("fan")
        if fan is not None:
            fan.power_off()

    # Test methods are not lifecycle steps. build_suite hands each one to self.test(),
    # and HILT calls it when it runs the suite.
    @evidence("rpm")
    async def _reaches_minimum_speed(self, utils: TestUtils) -> Verdict:
        rpm = utils.ctx["fan"].read_rpm()
        minimum = utils.ctx["min_rpm"]
        if rpm >= minimum:
            return PASS({"rpm": rpm})
        raise TestFailure(
            "fan below minimum speed", f">= {minimum} rpm", f"{rpm} rpm", evidence={"rpm": rpm}
        )

    @evidence("current_ma")
    async def _current_within_limit(self, utils: TestUtils) -> Verdict:
        current_ma = utils.ctx["fan"].read_current_ma()
        limit = utils.ctx["max_current_ma"]
        if current_ma <= limit:
            return PASS({"current_ma": current_ma})
        raise TestFailure(
            "fan draws too much current",
            f"<= {limit} mA",
            f"{current_ma} mA",
            evidence={"current_ma": current_ma},
        )
```

Save it as `fan_suite.py` and run `uv run hilt run fan_suite.py`. It ends with
`hilt run: FanSuite: Pass`.

## What goes where

| | Method | Put here | Keep out |
|-|--------|----------|----------|
| Before the lifecycle | `__init__` | Name, limits, addresses. Anything known up front. | Anything that touches the device. |
| Lifecycle 1 | `build_suite` | The tests, by name, in order. | Any work. It is a plain `def`, runs before `configure`, and reads no hardware. |
| Lifecycle 2 | `configure` | Power-up, connections, waiting until ready. Return a dict of what the tests need. | Checks that deserve their own line in the report. |
| Lifecycle 3 | `cleanup` | Power-down, restoring settings. | Raising errors. Reading ctx with `[]`. |
| Used by the suite | Test method | One measurement and the comparison that judges it. | Setup or teardown for other tests. |

Three rules cover most first-week mistakes:

- **`utils.ctx` holds what `configure` returned.** That is how values reach the test
  methods. It is read-only after `configure`; a test hands its readings back with
  `PASS({...})`.
- **`self` is frozen after `__init__`.** Setting `self.something` later raises an
  error. Use ctx instead.
- **`cleanup` reads ctx with `.get()`.** It also runs when `configure` failed, and
  then ctx holds nothing `configure` would have returned. So a `configure` that fails
  partway undoes what it started, the way the example powers the fan back off.

## Components nest

A `TestComponent` is a self-contained block: it knows how to set itself up, what to
run, and how to clean up after itself. Bigger tests are built by putting blocks inside
blocks, the way an assembly is built from subassemblies. A component placed in a suite
runs its own lifecycle there, with one difference in timing: its `build_suite` was
already asked for, with every other `build_suite` in the tree, before the outermost
`configure`. Where the component sits in the suite, it runs `configure`, its kept
suite, and `cleanup`.

```python
class RackSuite(TestComponent):
    def build_suite(self) -> TestComponent:
        return self.sequence([FanSuite(name="fan A"), FanSuite(name="fan B")])
```

```mermaid
flowchart TD
    subgraph walk["BEFORE ANY CONFIGURE: every build_suite in the tree, once"]
        direction LR
        rb[["`**RackSuite: build_suite**
        returns a sequence of two components`"]]
        ab[["fan A: build_suite"]]
        bb[["fan B: build_suite"]]
        rb ==> ab ==> bb
    end
    rc["`**RackSuite: configure**`"]
    subgraph a["Component: FanSuite, fan A"]
        direction LR
        a1["configure"] ==> a2["kept suite"] ==> a3["cleanup"]
    end
    subgraph b["Component: FanSuite, fan B"]
        direction LR
        b1["configure"] ==> b2["kept suite"] ==> b3["cleanup"]
    end
    rk["`**RackSuite: cleanup**`"]

    walk ==>|"every suite is sound"| rc
    rc ==>|"first"| a
    a ==>|"then"| b
    b ==> rk

    classDef step fill:#dbeafe,stroke:#1d4ed8,stroke-width:2px,color:#0b1f44
    classDef test fill:#fef3c7,stroke:#b45309,color:#451a03
    class rc,rb,rk,ab,bb,a1,a3,b1,b3 step
    class a2,b2 test
```

`RackSuite` defines only `build_suite`: `configure` and `cleanup` are optional, for a
component with nothing of its own to set up or put back.

Each component has its own ctx. The tests inside one component share it; a component
nested in another does not see what the outer one's `configure` returned.

## When something goes wrong

For the fan example, whose suite is a sequence:

| What happened | Suite runs? | `cleanup` runs? | Result |
|---------------|-------------|-----------------|--------|
| A test method raises `TestFailure` | Up to the failure | Yes | `Fail`: the claim did not hold |
| `configure` raises `TestFailure` (a `wait_for` timeout does) | No | Yes | `Fail`: the device never became testable |
| `configure` or a test method raises any other exception | Up to the exception | Yes | `Fail`, flagged as a bug in the suite |
| A test method ends without `return PASS` or `return SKIPPED("why")` | Up to that test | Yes | `Aborted`: no verdict was given |

In a `self.parallel`, one test failing does not stop the others.

A mistake in `build_suite` itself, such as a sequence with no tests in it, is not in the
table because it is not a result. The error is raised out of `build_suite`, most often
as a `ContractViolation`, when HILT first asks for the suite, before the run starts. No
`configure` has run anywhere, so there is nothing to tear down: no `cleanup` runs, no
run directory is written, and the run ends with the error instead of a verdict. From
`hilt run` that is exit status `3`, a fault log, and a last line naming the
`build_suite` to fix ([hilt run](hilt-run.md#when-the-suite-cannot-be-brought-to-a-run));
from `run()` in your own code, the error is raised.

`TestFailure` is a verdict: the device did not pass. Whether the cause is the hardware
or the bench around it is for the person at the station to work out. Any other
exception means the suite itself has a bug. Catch what the device can do wrong and
raise `TestFailure` for it.

## When a unit does not need a step

Some steps apply to some units and not others: a bridge firmware image that a unit on
older firmware needs before it can take the latest, and a unit on newer firmware does
not. Declare the step on every unit and let it answer for itself. The technician then
reads the same tree on every unit, and a skipped line carries your reason instead of
being a line that is missing.

```python
async def _flash_bridge_fw(self, utils: TestUtils) -> Verdict:
    version = self._require_version(utils)
    if version.startswith("2."):
        return SKIPPED(f"firmware {version} takes the latest firmware directly")
    ...
```

Skip on an answer the unit gave, never on the lack of one. The skip is what lets the
next step run without this one. `configure` collects the version and leaves it out of
the dict when the read failed; the first test in the sequence, `fw_version_check`,
fails unless the version is there and is one you know, so neither flash step runs on a
unit nobody identified. Written as "not 1.x" alone, an empty answer from a failed
command would skip the bridge and flash the latest firmware anyway.

The Inspector can re-run one step alone, and then the check does not run before it. So
each flash step also asks for the version itself (`_require_version` above) and fails
on its own row, writing nothing, when there is none. Writing the check and those two
refusals is your job as the suite's author; the framework runs the step it is told to
run. `docs/idioms.md` has the whole suite.

`SKIPPED` is imported from `hilt` beside `PASS` and returned the same way. The reason
is required, because it is all the technician has to go on. Only a test method returns
it. `configure` returns the dict and nothing else, so there is no skipping a whole
component from there: put the step in one test method and let that method skip.

| What happened | Suite runs? | `cleanup` runs? | Result |
|---------------|-------------|-----------------|--------|
| A test method returns `SKIPPED("why")` | Yes, and a sequence goes on to the next test | Yes | That test is `Skipped`. The suite is `Pass` if any test passed, and `Skipped` only if every test it ran was skipped |
| A test method returns `SKIPPED` with no reason | Up to that point | Yes | `Fail`, flagged as a bug in the suite; the message shows the fix |
| `configure` returns `SKIPPED("why")` | No. The tests are listed in the report as not run | Yes | `Fail`, flagged as a bug in the suite; the message says to return it from the test method |

A skipped test changes nothing else about the run. The suite ran, so `cleanup` runs and
every survey fires as it does around a test that passed.

Skipped is for a unit that does not need the step. A step that exists for one part
number and not another is known before any unit is on the bench, so `build_suite`
decides it from what `__init__` stored. [Idioms](idioms.md#a-step-some-units-need-skipped)
shows both.

## Going further

- **Watching the device during a run.** Surveys snapshot the device at each lifecycle
  boundary, and audits check it on a timer while the suite runs. Both are registered
  in `__init__`; see `examples/hardware_device_lifecycle.py` and [idioms](idioms.md).
- **The exact guarantees.** [Contracts](contracts.md) is the precise statement of what
  the framework promises, starting with the
  [Lifecycle Contract](contracts.md#lifecycle-contract). This page is the short
  version; where the two differ, the contract is right.
- **Authoring patterns.** [Idioms](idioms.md) covers time budgets, evidence, typed
  ctx, and SSH.
