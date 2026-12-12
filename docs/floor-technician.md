# Floor Technician guide — reading a result without reading source

This is the station page. You opened a run because something stopped the line.
You do not need the suite source, a Slack thread, or a software engineer to
categorize what happened. You need `result.json`, the scoped log next to it, and
the recovery protocol below.

`hilt inspect` puts both records on one screen; [the section
below](#the-same-records-in-the-inspector) says how that screen is laid out.
Without it you read the same two records the Inspector does: the structural
tree in `result.json`, and the temporal log at each node's `log_path`. Every
field below is the field in `docs/inspector-json.md`, explained from this side
of the bench.

**Clock rule.** A station whose system clock is not on NTP cannot produce
trustworthy evidence. Do not execute tests on it. The log is used as chronology
in customer disputes.

## Where to look

A completed run always writes a timestamped directory under
`HILT_ARTIFACT_ROOT` (or `./artifacts` if that variable was not set). Inside
that directory:

| You want | File |
|---|---|
| The verdict and the tree | `result.json` at the run-directory root |
| What happened, in order, for a node | that node's `timeline.jsonl` (the Inspector record) and `timeline.log` (the same events as readable lines) |
| A captured screenshot, dump, or similar | the path in an artifact-pointer log line |

`result.json` is present for Pass, Fail, Aborted, **and** Skipped. Absence of the file
means the invocation never reached a run (usage error, exit 3) — there is no
hardware story to read. The unit was not tested. When the suite itself was at
fault, the last line on the terminal says so, and the line above it names a
`usage-error-*.json` file under the evidence root to hand to the suite's developer
(`docs/hilt-run.md`).

The last entry in the root node's timeline points at `result.json` with artifact
name `result` and type `run-result`. You do not have to guess the run directory
name from the clock.

## Sixty-second recovery protocol

Open `result.json`. Read `state` at the root, then `failure`. That pair is the
category. Then follow the protocol. A human still makes the final call; the
framework's job is to make the call obvious.

| Root `state` | What `failure` looks like | Category | What you do |
|---|---|---|---|
| `Pass` | `failure` is `null` | The claim held | Ship. You are done. |
| `Fail` | `name` is `TestFailure` (or a suite-authored subclass), `bug` absent or `false` | **Hardware.** The unit did not meet a check the suite named. | Pull the unit. Follow the station protocol for that failure name. The `fail_message` is written in your language; `expected` / `received` are the comparison when there is one. |
| `Fail` | `banner` is `CONTRACT VIOLATION`, or `bug` is `true` | **Author.** The suite broke its contract. This is not the unit. | Do not scrap the unit on this evidence. Escalate to the suite author. The message names the node and the fix. Where an exception escaped the suite's code, the lines under the banner in the node's log are its traceback: send them along, they name the file and line. |
| `Fail` | `banner` is `FRAMEWORK CONTRACT VIOLATION` | **Framework.** Should be unreachable. | Escalate to the framework maintainers with the full run directory. Not the unit, not the suite author. |
| `Aborted` | `name` is `ExternalIntegrationFailure` | **Integration / harness.** The shop-floor DB, the coordinator, the hook around the suite. | Fix the harness. Re-run. The unit was not judged. |
| `Aborted` | `name` is `MissingVerdict`, or `bug` is `true` with `state` `Aborted` | **Author.** The test method returned nothing the framework will accept as a verdict. | Escalate to the suite author. Do not treat this as a hardware Fail. |
| `Aborted` | `name` is `OperatorInterrupt`, `operator` is `true` | **Operator.** Someone sent SIGINT or SIGTERM. | The rack was stopped on purpose. Not a Fail, not a harness outage. Re-run when the line is ready. `signal` names which one. |
| `Aborted` | `timeout.declared` is `abort_after` | **Budget.** The node's abort clock fired. | The framework refused to forge a Fail. Read `timeout.clock` for which node declared the budget, then decide with the log whether the unit hung or the budget was tight. |
| `Skipped` | `failure` is `null`; `skip_reason` is the developer's sentence | **Not needed.** The suite said this unit does not need what it checks. | Read `skip_reason`. Nothing is wrong with the unit and there is nothing to recover. Nothing was proven either: a Skipped root is not a Pass, and the runner exits `4`, not `0`. If the reason does not fit the unit on your bench, take it to the suite author. |

A `TestFailure` raised from `configure()` means **the device did not reach a
testable state**. Hardware vs infrastructure is **not knowable from the file**.
You decide that, using the message, the survey artifacts, and what you can see
on the bench.

Do not collapse Fail and Aborted. A Fail says check the hardware. An Aborted
says no verdict was produced — check the harness, the author, or the operator,
not the unit, unless you have other evidence.

Do not read Skipped as either of them, or as a Pass. A Skipped node ran, and the
developer answered for it: this unit does not need the step, and `skip_reason`
says why. You will mostly meet it on one row inside a run whose root is Pass:
a bridge firmware image this unit's firmware does not need, for example. That
row needs nothing from you. The state is only ever written where the developer
asked for it by name, so it never stands in for a step that broke or a step the
run did not reach.

## How to find the node that matters

The root object is one node. The tree of everything that ran is
`summary_tree`. Walk `children` in declaration order.

Use **`ancestor_names`** as the node's identity. It is the root-to-this path as
an array of names. Names may contain `/`, so the array is the durable form.

Use **`bread_crumbs`** only to display that path. It is exactly
`ancestor_names` joined with `/`. Do not parse it back into names.

A component is two nodes: itself (`type` `suite`) and, as its only child, the
sequence or parallel it built, which usually carries the same name. So a path often
reads `rack`, `rack`, `sata`, `sata`, `present`. That is the record, not a mistake.
The component's `timeline.jsonl` holds its configure and cleanup; its child's holds the
tests. The Inspector draws such a pair as one row and shows both timelines as one log,
merged in time order (`docs/inspector.md`, The fold).

A node whose `summary_tree` `state` is `null` never ran (a sequence stopped
before it). That is not a terminal state, and it is not Skipped. It has no log
and no failure. The declared tree is still complete, so you can see what the
run did not reach.

A node whose `state` is `Skipped` did run, and its `skip_reason` is the
developer's sentence for why this unit did not need it. The Inspector draws the
row as `Skipped: <reason>`. The tree is the same on every unit: a unit that
needs the step shows the row as Pass or Fail, and a unit that does not shows it
as Skipped, so a row is never missing. A component's row reads Skipped only when
every check it ran was skipped, and it shows the first check's reason. Each of
those checks has its own Skipped row with its own reason; none is left pending.

## The same records in the Inspector

`hilt inspect` opens the latest run with the tree above and the highlighted
node's log below. Every key is in the
[Inspector guide](inspector.md#key-bindings-quick-reference). Three things about
the screen are worth knowing before you need them:

- **The log has the bottom quarter of the screen**, and never fewer than six
  lines. Press `l` to give it the whole screen, and `l` again to get the tree
  back. Your node, your errors-only filter, and your place in the log are where
  you left them. The arrows still move through the tree while it is hidden; the
  first line of the log names the node you are on.
- **Parents stay in view.** When a deep tree scrolls, the rows above the first
  one shown stay pinned at the top, above a rule, so you can always see which
  rack, device, and step the highlighted check belongs to. On a short screen
  only the nearest parents are pinned; the first line of the log has the full
  path.
- **`Shift-↑` and `Shift-↓` move between the rows under one parent.** From one
  device they go to the next device, without stepping through its checks. They
  stop at the parent's first and last row and never leave it. `Alt-↑` and `Alt-↓`
  do the same, in a terminal that does not keep those keys for itself.

## Every field, from this side of the bench

### The root result (`result.json`)

| Field | What you do with it |
|---|---|
| `format_version` | Read this first. Version `2` is this page. A number you do not know is not a result you can guess at — refuse it and get a decoder that names the versions it accepts. |
| `state` | The root verdict: `Pass`, `Fail`, `Aborted`, or `Skipped`. This is the first word of the recovery protocol. |
| `skip_reason` | Why the root is `Skipped`, in the developer's words, or `null` in every other state. It is what to read first on a skip. There is no failure beside it. A skipped check may also carry readings, in its own `evidence`, when the developer chose to keep what was read. |
| `failure` | Why this node is not Pass, or `null`. Shape below. |
| `timeout` | `null` unless a time budget determined or contributed to this state. Shape below. |
| `test_case` | Stable name of this node. The root's name is usually the suite class name. |
| `type` | The node's shape in the suite: `suite`, `test`, `parallel`, or `sequence`. A `test` is one claim. A `sequence` stops at the first failure and goes on past a skipped step. A `parallel` runs children together and keeps the worst state. |
| `ancestor_names` | Identity. Root-to-this, inclusive. |
| `bread_crumbs` | Display path only. |
| `summary_tree` | The whole declared tree, rooted here. This is the structural view. |
| `physical_location` | Station / slot name from `PHYSICAL_LOCATION`, or `unknown` if that variable was not in the run environment. |
| `env` | The run environment as the run declared it. Secrets in an unfiltered environment are in this object verbatim — that is an operator obligation, not a framework rewrite. With `environment=DEBUG` the allow/deny list is ignored and a warning is in the log. |
| `run_data` | Suite-authored evidence snapshot: what `configure()` provided, minus anything that is not JSON. It always has a `measurements` array: the numbers this node recorded with `utils.measure`, or empty. Other keys are the suite's. The readings a claim took, and the numbers it measured, are on that claim's node in `summary_tree`, not here. |
| `suite_target` | Which suite produced this run, as `hilt run` was told it: the file or module, `::`, the class. This is what the Inspector's Re-Run tab executes when you press Enter on a node, so the check you run at the bench is the code that ran in production. `null` means the run was not started by `hilt run`; open the Inspector with `--suite` if you need to re-run from it. |

### A summary-tree node

| Field | What you do with it |
|---|---|
| `name` | This node's name. Combine with parent names via `ancestor_names` on the matching `RunResult` when you have one; in the tree, the path is the walk from the root. |
| `type` | Same discriminator as the root: `suite`, `test`, `parallel`, `sequence`. |
| `state` | Terminal state, or `null` if this step did not run. A parent is `Skipped` only when every child it ran was skipped; one child that passed makes it `Pass`, and a Fail or Aborted child still decides it. |
| `skip_reason` | On a `Skipped` node, the developer's sentence for why this unit did not need the step; `null` otherwise. A `Skipped` parent repeats the reason of its first skipped child. Nothing is wrong with the unit: read the reason and move on. |
| `failure` | Failure for **this** node, or `null`. A parent can be Fail because a child is; look at the child that actually failed. |
| `timeout` | Time-budget evidence for **this** node, or `null`. |
| `log_path` | POSIX path of this node's `timeline.jsonl`, relative to the run directory. `null` means the records rolled up into an ancestor, or the node never ran. Resolve it against the run directory you opened. The root always has one. |
| `children` | Ordered children. Groups keep declaration order after settlement. |
| `evidence` | The readings this claim handed back with its verdict, or `null`. Read it beside the failure: a Fail with `evidence` shows you what the unit measured. |
| `evidence_declared` | The readings this claim promised to take on a pass, or `null`. A name listed here that is missing from `evidence` is a reading that was **not taken**: the claim failed, aborted, was skipped, or never ran before it got there. It is not a reading of zero. |
| `measurements` | The numbers this claim recorded, with their windows, or `null` if it never ran. An entry with `in_limits: false` is a reading outside its window. An entry with `value: null` is a reading the claim tried to take and the device did not give; it is **not** a reading of zero. Read `state` beside either: it is not a Fail unless `state` says Fail. The cases are in `docs/measurements.md`, "What the Floor Technician reads". |

### The failure object

Failures keep their framework name so you can tell the cases apart. Unknown
fields are additive; read what you know.

| What you see | Meaning |
|---|---|
| `name` | The failure class: `TestFailure`, a suite subclass (`DimmFailure`, …), `ContractViolation`, `FrameworkContractViolation`, `ExternalIntegrationFailure`, `MissingVerdict`, `OperatorInterrupt`, `ArpResolutionFailure`. |
| `fail_message` | The sentence you read out loud. Hardware copy for a `TestFailure`; a banner plus a fix for a contract break; "operator interrupted…" for a Ctrl-C. |
| `state` | `Fail` or `Aborted`, matching the taxonomy. |
| `expected` / `received` | Present only when the suite supplied a comparison. Omitted, not nulled, when the failure is self-evident. `received` is what the suite observed. |
| `banner` | `CONTRACT VIOLATION` (author) or `FRAMEWORK CONTRACT VIOLATION` (maintainers). |
| `bug` | `true` means broken software, not broken hardware. |
| `node` | Which node broke the contract. |
| `cause` | Nested failure or a `{name, message}` for a plain exception. Follow it; do not stop at the wrapper. |
| `hook` | `before_each` or `after_each` on an `ExternalIntegrationFailure`. That is the harness hook that threw. |
| `operator` | `true` on `OperatorInterrupt`. The operator stopped the rack. |
| `signal` | `SIGINT`, `SIGTERM`, or `signal N`. |
| `returned` | What a `MissingVerdict` node actually returned instead of PASS. |
| `key` / `owner` | On a context contract break: the ctx key that was never published, or that a claim tried to write after `configure()`, and which `configure()` owns it. |
| `key` | On an evidence contract break: the reading a `PASS` did not carry, could not be written as JSON, or that collided with a ctx key. The claim is broken software, not a bad unit. |
| `evidence` | On a `TestFailure`: the readings the claim took before it failed, when it handed them over. |
| `mac` / `host` | On `ArpResolutionFailure`: the MAC that was not in the table, and which host was asked. |

Live handles (an open SSH session, a dict with a weird key) degrade to a
string rather than making the file unreadable. If `received` looks like
`<SshInterface host=dut-12>`, that is the degraded form, not a missing value.

### The timeout object

`timeout` is `null` when no deadline contributed. Otherwise:

| Field | What you do with it |
|---|---|
| `reason` | Always `timeout`. This object exists because a clock fired. |
| `declared` | Which clock won: `fail_after` or `abort_after`. |
| `budget_seconds` | How long that clock was willing to wait. |
| `elapsed_seconds` | How long the node had actually been active when it fired. |
| `clock` | Root-to-declaring-node path of the winning clock. The budget may have been declared on a parent. |

`fail_after` also puts a hardware-facing `TestFailure` in `failure`.
`abort_after` may leave `failure` null — the timeout record **is** the reason
the node is Aborted. Do not report those two the same way.

### The timeline (`timeline.jsonl`)

One complete JSON object per line. You may read it while a run is still live;
keep every complete line after an interrupt. `timeline.log` is the same events
as escaped human lines.

| Field | What you do with it |
|---|---|
| `format_version` | Timeline schema version; currently `1`. Independent of the result's version. |
| `timestamp` | Timezone-aware UTC, ending in `Z`. This is the chronology. |
| `scope` | Root-to-emitting-node path. Same idea as `ancestor_names`. |
| `level` | Logging level (`info`, `warning`, `error`, …). |
| `message` | The line. Newlines stay escaped inside the JSON. |
| `artifact_name` | Present only on pointer lines. The captured artifact's name, or `result` for the root result. |
| `artifact_path` | Absolute path of that file. Open it. |
| `artifact_type` | What kind of capture, or `run-result` for `result.json`. |
| `artifact_timestamp` | When that evidence was taken, UTC. |

Ordinary log lines omit the four `artifact_*` fields rather than setting them
to null. A pointer line has all four.

Pending nodes create no files. Leaves roll their records into the nearest
ancestor that owns a log. If a node has a terminal `state` and `log_path` is
null, read the nearest ancestor that has a `log_path`.

## Operator interrupt, in the file

A Ctrl-C or a SIGTERM during a live run is **not** a Fail and **not** a harness
outage.

In `result.json`:

- root `state` is `Aborted`
- `failure.name` is `OperatorInterrupt`
- `failure.operator` is `true`
- `failure.signal` is `SIGINT` or `SIGTERM`
- `failure.fail_message` contains `operator`

In the timeline: the same story in order, including any artifacts flushed
before the signal. The run directory is still the record; `result.json` is
still written.

If `operator` is missing or false, it was not the operator. Do not guess.

## Two records, two version numbers

`result.json` and `timeline.jsonl` each carry their own `format_version`. They
move independently. The tree points at the log through `log_path`.

The result is at version 2 and the timeline is at version 1. Within a version,
new fields may appear. Ignore fields you do not know; do not fail the read. A
changed meaning, a renamed field, a new state, or a moved file bumps the
number, and that bump is a contract change. Result version 2 is such a bump: it
carries the `Skipped` state and `skip_reason`.

A `result.json` saved by a 1.x release says `format_version` 1. `hilt inspect`
refuses it instead of guessing at it, and says so:
`result format_version 1; reader accepts integer 2`. The run directory is not
changed by the refusal, and a 1.x Inspector still reads it.

The published schemas live next to this guide:

- [`docs/schema/result-v2.schema.json`](schema/result-v2.schema.json)
- [`docs/schema/timeline-v1.schema.json`](schema/timeline-v1.schema.json)

You do not have to validate against them on the station. They exist so a
decoder can refuse a version it was not written for, loudly.

## What this page is not

It is not the authoring guide (`docs/idioms.md`, `docs/contracts.md`). It is
not the runner's exit-code table (`docs/hilt-run.md`) — though exit `0`/`1`/`2`/`4`
match Pass/Fail/Aborted/Skipped, and exit `3` means there is no `result.json` because
no run happened. It is not the Inspector guide (`docs/inspector.md`); the
Inspector consumes exactly these files.
