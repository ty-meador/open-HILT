# hilt run — the runner

`hilt run` is the one command the developer documents and the Floor Technician
types. It loads a suite, runs it through the sealed lifecycle, and exits with a code
the station script branches on without parsing output.

```sh
uv run hilt run examples/hello_world.py
uv run hilt run examples/test_composition.py::ParallelDevice
uv run hilt run station.suites.psu --artifact-root /var/lib/hilt/psu-0042
uv run hilt run suite.py --json > result.json
```

## What is public

Two things are promised (`docs/api-stability.md`): the **exit status contract** below,
and the **`--json` record**, which is the same `format_version` 2 result the framework
writes as `result.json`, governed by the policy in `docs/inspector-json.md`. The
Python module behind the command is private.

The record names the suite that produced it. `hilt run` resolves `TARGET` to an
absolute file or module name and the class it selected, and writes that as
`suite_target`, so `hilt inspect` can offer the same suite on its Re-Run tab without
being told again (`docs/inspector.md`).

## Exit status

| Status | Meaning |
|---|---|
| `0` | The root settled **Pass**. |
| `1` | The root settled **Fail**. |
| `2` | The root settled **Aborted**. |
| `3` | **Usage error.** The invocation was wrong, or the suite could not be loaded, selected, constructed, or composed (a `build_suite` in its tree was refused). No run took place and no run directory was written. A suite that could not be brought to a run leaves one fault log under the evidence root. |
| `4` | The root settled **Skipped**. The suite said this unit does not need it; the verdict line carries the reason. |

Each of the four terminal states has its own code, and `3` is the only code that is not
a state. A station script treats `0` as ship, `1` as reject, `2` as re-run after the
operator looks, `3` as a suite-authoring or configuration fault that never reached
hardware, and `4` as a run that claimed nothing about the unit.

### When the suite cannot be brought to a run

Once `hilt run` has been given a `TARGET`, a suite it cannot load, select, construct,
or compose is reported in three parts on `stderr`:

```text
{
  "exception": { ... },
  "location": "/srv/station/suites/psu.py:42",
  "message": "Psu: the suite's declared composition was refused at ...",
  "stage": "compose",
  "suite": "Psu",
  ...
}
^^ Detailed log file /var/lib/hilt/psu-0042/usage-error-20261212T163000.123456Z.json ^^
    -> The suite failed to compose, so the unit was not tested: Psu: the suite's declared composition was refused at /srv/station/suites/psu.py:42: ...
```

The summary is the **last** line so that it is still on the screen when the log above
it has scrolled. It says first that the unit was not tested, because that is what the
technician acts on: this run says nothing about the unit. The rest of the line is for
the developer it is handed to. At a terminal the summary is white on red; when
`stderr` is captured to a file it carries no colour codes.

The line above the summary gives the absolute path of the **fault log**, and what is
printed above that is the file itself. The log is written under the evidence root
(`--artifact-root`, then `HILT_ARTIFACT_ROOT`, then `./artifacts`, with a leading `~`
read as the home directory exactly as a run reads it), beside the run directories and
named with the same timestamp. It appears under that name only once it is complete: a
write cut short leaves no partial log. It holds this fault and nothing else:

| Field | Meaning |
|---|---|
| `type` | Always `usage-error`. |
| `timestamp` | When the fault was reported, UTC. |
| `target` | `TARGET` as it was typed. |
| `stage` | The step that refused: `load` (the import, and the choice of one class), `construct`, or `compose`. |
| `suite` | The class that was selected, or null when the fault came before one was. |
| `summary` | The summary line, as printed. |
| `message` | The same fault as it was raised, with its own line breaks. |
| `location` | The `file:line` of the `build_suite` to open, when a composition was refused; otherwise null. |
| `exception` | What the suite's code raised: `type`, `message`, and `traceback` as a list of lines. Null when nothing was raised, as for a file that is not there. |

The log is there to be read by a person. It is not one of the promised records
(`docs/api-stability.md`): it has no schema and no `format_version`, and a station
script should branch on the exit status, not on its fields. If the evidence root
cannot be written, the report is the same and the line that would name the file says
why it could not be written.

A command line `hilt` cannot parse is different, `--junit` included. It is one
line, `hilt: error: ...`, and no file is written, whether or not the line names a
suite. `hilt run suite.py --junit report.xml` is one of these. A fault inside HILT
itself while composing keeps its traceback, because it is for the maintainers and
not for the suite's author.

Skipped has its own code so that it reads as neither `0` nor `1`. Nothing passed, so a
script that ships on `0` does not ship the unit; nothing failed, so a script that
rejects on `1` does not reject it. A root settles Skipped only when every claim it ran
returned `SKIPPED("why")`. A whole run that skips is not an expected result, and it is not outlawed either: the code and the reason
on the verdict line make it obvious to whoever runs the station.

```sh
uv run hilt run suites/psu.py --artifact-root "$RUN_DIR"
case $? in
  0) echo ship ;;
  1) echo reject ;;
  2) echo "aborted; see $RUN_DIR" ;;
  4) echo "skipped: nothing was claimed; see $RUN_DIR" ;;
  *) echo "suite could not run" >&2 ;;
esac
```

## Selecting the suite

`TARGET` is `<path-or-module>[::SuiteClass]`.

- A source ending in `.py`, or naming an existing file, is **loaded from disk**,
  standalone. Anything else is **imported by dotted name** through the normal import
  path (`examples.hello_world`, `station.suites.psu`).
- With `::SuiteClass`, the named attribute may be **any** `TestComponent` subclass bound
  in the module, imported or defined. A station module may therefore re-export the
  suite it runs.
- Without `::SuiteClass`, a module-level **`__suite__`** bound to a `TestComponent`
  subclass is the default: a file that holds a gateway and the device behind it
  (`examples/networked_device.py`) can say `__suite__ = Gateway` and be run by path
  alone. `::SuiteClass` still overrides it. A `__suite__` bound to anything else is a
  usage error naming what it found.
- Without either, the module must **define exactly one** `TestComponent` subclass. A
  module that defines none, or more than one, is a usage error whose message lists
  what it found.

The run record always names the class (`<file>::SuiteClass`), whichever rule picked
it, so `hilt inspect --rerun` selects the same suite after another is added beside
it.

The runner constructs the selected class as `SuiteClass(name=SuiteClass.__name__)`.
Every other `__init__` parameter must carry a default; a constructor that needs more
is a usage error naming the parameter. A suite that reads its target from the
environment does so in `configure()` through `utils.env`, where the value is
published as evidence in the same motion (`docs/idioms.md`, TestUtils Injection).

## Evidence

- **`--artifact-root DIR`** sets the evidence root for this run and overrides
  `HILT_ARTIFACT_ROOT`. Without it, the variable applies, then `./artifacts`.
  The run directory, the per-node timelines, and `result.json` land beneath it as
  `docs/inspector-json.md` describes.
- **`--json`** prints the `format_version` 2 result record to **stdout** and nothing
  else goes there, so `> result.json` captures exactly the record.
- The **verdict line** and the **run log** go to **stderr**:
  `hilt run: <node>: <state>` with the failure class and message when there is one,
  or the author's reason when the root is Skipped:
  `hilt run: <node>: Skipped (<reason>)`.
  The log is the scoped logger at `INFO`, the same lines the per-node `timeline.log`
  records, so the person at the station watches the run as it happens. Python
  warnings, including `DeprecationWarning`, are routed through the same log.

## Operator interrupt

`SIGINT` or `SIGTERM` during a run is an operator run-abort (`docs/contracts.md`,
Operator Interrupt): transports close hard, every unsettled node records the
operator's name, `result.json` is still written, and the exit status is `2`.
