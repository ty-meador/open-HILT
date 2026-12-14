# Upgrading from 1.1.0 to 2.0.0

2.0.0 is the first release that breaks a promise in
[API stability](api-stability.md). A station script written against 1.1.0 parses a
`format_version` 1 record, asks for `--junit`, or knows only the old exit statuses.
After the upgrade it fails, or it misreads a run. Read this page before the upgrade.
Each entry says what changed, how it shows itself, and what to do. Nothing here names
a change `CHANGELOG.md` does not record.

A suite that never returns `SKIPPED` still settles as it did, except where an entry
below says the record, the exit status, or the moment `build_suite` runs has changed
for every suite.

## The result record is format_version 2

**What changed.** `result.json` and the record `hilt run --json` prints are
`format_version` 2. The `state` set gains `Skipped`, and `skip_reason` is required on
the result and on every `summary_tree` node. `Skipped` carries the author's sentence,
with at least one character that is not whitespace. Every other state, a pending node
included, carries `null`.
[`result-v1.schema.json`](schema/result-v1.schema.json) stays published and unchanged.
`timeline.jsonl` and the artifact envelope stay at `format_version` 1.

**How it shows.** A reader written for `Pass`, `Fail`, and `Aborted` misreads a
fourth state, so the number moved. `hilt inspect` and the Inspector read result
version 2 only. A run saved by 1.x is refused as `unsupported-version`, with
`result format_version 1; reader accepts integer 2`. The file is not migrated and not
read on a best effort. The run directory itself is left as it was.

**What to do.** Accept `format_version` 2 and refuse any other number. Validate
against [`result-v2.schema.json`](schema/result-v2.schema.json). The contract for
that reader is [Inspector JSON](inspector-json.md), under Result version 2. Handle
`Skipped` wherever the reader handles a state, and read `skip_reason` beside it.
`Skipped` is not a pass and not a failure: do not count it as either. A harness
that reads `RunResult.state` in Python meets the same fourth member,
`State.SKIPPED`. `hilt inspect` from 2.0.0 will not open a run saved before the
upgrade, so keep a 1.1.0 install to open those. An archived record still follows
[`result-v1.schema.json`](schema/result-v1.schema.json).

## JUnit XML is gone

**What changed.** The `hilt run --junit PATH` option, the `hilt.junit` module and
`JunitXml`, and `docs/junit-xml.md` are removed. There is no replacement. The report
was a second rendering of `result.json` that could say less than the record does.
JUnit has one element, `skipped`, for two things HILT keeps apart: a claim its author
skipped, and a declared node the run never reached.

**How it shows.** `--junit` is an unknown option. `hilt run` exits `3` and runs
nothing. Importing `hilt.junit` fails.

**What to do.** Read `result.json`, or pass `--json` and read that same record. A CI
system that still wants JUnit XML derives it from the record on its own side. HILT
does not write it.

## The root can exit 4

**What changed.** `hilt run` exits `4` when the root settles Skipped. The verdict
line prints the reason: `hilt run: <node>: Skipped (<reason>)`. Nothing passed and
nothing failed, so the status is neither `0` nor `1`. The full contract is the exit
table in [hilt run](hilt-run.md).

**How it shows.** A script that only knows `0`, `1`, `2`, and `3` treats `4` as an
unknown failure. A script that rejects on any status other than `0` rejects a unit
that no claim failed. A root is Skipped only when every claim it ran returned
`SKIPPED("why")`. One skipped child under a sequence that also passed does not exit
`4`; the root is Pass and the status is `0`. The skipped row is on that node in
`result.json`, not in the process status.

**What to do.** Branch on `4` as a run that claimed nothing about the unit. Ship on
`0`, reject on `1`, re-run after the operator looks on `2`, and treat `3` as a suite
that never tested the unit. Do not ship a `4`, and do not reject the unit for it.

## A sequence continues past a Skipped child

**What changed.** A `sequence` continues past a Skipped child. It still stops at the
first Fail or Aborted. Fail and Aborted dominate a `sequence` or a `parallel` as they
did. Otherwise the composition is Pass when any child it ran passed, and Skipped only
when every child it ran was skipped. A Skipped composition carries the first skipped
child's reason. A suite that never returns `SKIPPED` settles as it did.

**How it shows.** Steps after a skipped child still run, and their rows are in the
record. The timeline line is `Skipped: <reason>` at info. The Inspector draws the row
as `Skipped: <reason>`. A station script that reads only the root exit status does
not see a child skip.

**What to do.** Read `skip_reason` on the node when the question is why one step did
not apply. Declare a step some units need on every unit, and return `SKIPPED("why")`
from its test method. The reason is required. `configure()` does not skip a suite: a
`configure()` that returns `SKIPPED`, `PASS`, or anything else that is not a mapping
is Fail, with `bug: true`. The idiom is
[A Step Some Units Need](idioms.md#a-step-some-units-need-skipped).

## `build_suite` takes `self` and runs before `configure`

**What changed.** A class whose `build_suite` takes anything besides `self` is
refused when the class is defined. So is a `build_suite` with no parameter a
positional `self` can fill, such as `def build_suite():` or `def build_suite(*, ctx):`.
The composition is declared before `configure()` runs, so there is nothing to hand
it. A successful `build_suite` is called once for an instance, and what it returned
is kept. If it raises, it has given no answer, and a later request on the same
instance calls it again. It may be called before that instance's `configure()`.
The lifecycle order is `build_suite`, then `configure`, then `cleanup`. `hilt-check`
flags a read of `self.run_data` or `self.log_path` inside `build_suite`.

**How it shows.** The extra parameter used to surface as a bare `TypeError` out of
`run()`, after `configure()` had touched the bench. It is now a `TypeError` at class
definition. The message names the parameters and says where the choice belongs:
`SKIPPED("why")` from the test method. A `build_suite` that read a value `configure()`
had stored now runs before that value exists. A second call after a successful one
no longer builds a second tree: a preview, a `run(subtree=...)` check, and the run
all see the tree from that call. A call that raised is asked again, so a later
preview on the same instance can succeed.

**What to do.** Write `def build_suite(self)`. Do not take a context argument, and do
not decide from `configure()` or from `self.run_data` inside `build_suite`. A claim
that exists for one unit and not another is declared on every unit and returns
`SKIPPED("why")` from its test method. Do not rely on how often `build_suite` is
called.

## `hilt-check` flags suites that were clean

**What changed.** A suite that was clean under 1.1.0 can be flagged under 2.0.0.
`hilt/no-verdict-in-hook` is new. It flags `return PASS` and `return SKIPPED(...)`
in a survey, an audit, or a `before_each`/`after_each` hook. A new rule is MINOR
by the policy in [API stability](api-stability.md), so this is not a break. A
station that gates on `hilt-check` must still act. `hilt/pure-build-suite` now
also flags a read of `self.run_data` or `self.log_path` inside `build_suite`. The
`build_suite` entry above already names that read.

**How it shows.** `hilt-check` exits non-zero on a suite it used to pass. The
finding names the rule and the line.

**What to do.** Return a verdict only from a test method. A survey returns the
observation to publish, or `None`. An audit returns `None` while the unit is
healthy and raises `TestFailure` when it is not. What a `before_each` or
`after_each` hook returns is not read. Do not read `self.run_data` or
`self.log_path` in `build_suite`. The rules are in [hilt-check](hilt-check.md).

## A refused composition never reaches the bench

**What changed.** A malformed declared composition is refused before any hardware is
touched. `run()` and `main()`, with or without `subtree=`, compose the declared tree
once before the run starts. An error raised out of any `build_suite` in that tree
returns before the first `configure()`: no run directory is written, no integration
hook runs, and no `cleanup()` runs. Before, each component composed after its own
`configure()` and after every `configure()` above it, so the same error arrived only
after the bench had been used.

Two changes share exit `3`. The changelog keeps them apart, under Changed and
under Fixed.

Status `1` becomes `3` when the declared composition is refused, and when the
constructor raises something other than `TypeError` or `HiltError`. On 1.1.0 those
exited `1` with a traceback, and a station script read the `1` as a unit that
Failed. `run()` called from Python still raises the refusal.

Status stays `3` when the suite cannot be loaded, selected, or constructed. A
`TypeError` or `HiltError` out of the constructor is one of those. What changed is
the report: the single `hilt run: error:` line is gone. A station script that
matched that line no longer finds it.

The report on `stderr` is three parts: the fault as JSON, the absolute path of the
log, and a one-line summary last. The summary says the unit was not tested. At a
terminal it is white on red. The log is `usage-error-<timestamp>.json` under the
evidence root (`--artifact-root`, then `HILT_ARTIFACT_ROOT`, then `./artifacts`),
and it appears under that name only once the write is complete. Exit `3` no longer
means nothing was written there. No run directory was. A command line `hilt` cannot
parse, `--junit` included, is one `hilt: error:` line and no file, whether or not
the line names a suite. The log has no schema and no `format_version`. The fields
are listed in
[hilt run](hilt-run.md#when-the-suite-cannot-be-brought-to-a-run).

**How it shows.** A station script that read exit `1` as Fail now sees `3` when
the composition is refused or the constructor raises something other than
`TypeError` or `HiltError`, for a unit no step touched. A script that matched
`hilt run: error:` on a load, select, or construct fault no longer finds that
line. A script that treated exit `3` as "no files appeared" now finds a
`usage-error-*.json` beside the run directories. The summary is the last
line, so it is still on the screen when the log has scrolled. It names the suite,
and for a refused composition the `file:line` of the `build_suite` to open.

**What to do.** Treat `3` as a suite-authoring or configuration fault. The unit was
not tested: do not reject it and do not ship it. Branch on the exit status. Do not
branch on the fault log, and do not read that file as a `result.json`. Hand the
summary to the person who maintains the suite.

## A credential that contains `<REDACTED>` is no longer masked

**What changed.** In 1.1.0 a string containing the literal `<REDACTED>` could be
registered through `redact_ctx` and masked in an authored log. In 2.0.0 the
registry skips that entire string. `<REDACTED>` is the framework's marker, and a
value that contains it is not hidden. The key still reads `<REDACTED>` in
`run_data`. Anywhere else, an authored log included, the value is written as it
stands, and the run logs a warning that names the key when `configure()` settles.
The warning sits beside `redact_ctx` in
[run_data](idioms.md#run_data-automatic-structured-evidence).

**How it shows.** An authored log that 1.1.0 wrote as `<REDACTED>` can now carry
the credential. The key still reads `<REDACTED>` in `run_data`, so that view
alone still looks masked.

**What to do.** Before the upgrade, check every value supplied under a redacted
key. Replace any credential that contains the literal `<REDACTED>`, alone or
inside a longer value, before relying on log masking.

## A secret can seal a number

**What changed.** A number, `true`, `false`, or `null` whose JSON text holds a
registered secret is written as the string `<REDACTED>`. With `"200"` registered,
the integer `200` is hidden, and so are `1200` and `200.5`. A string is still masked
in place; if what remains spells the secret once it is written as JSON, the whole
string is `<REDACTED>`. A list or mapping equal to the data that secret parses to is
`<REDACTED>` whole. This covers evidence, `run_data`, an artifact's `data`, the
fields of a failure the suite wrote, and the `extra` of a scoped-log record.
Measurements and the timeout record are not redacted and stay typed. A
measurement's `value` stays a number, or `null` when the device supplied no
reading. A field the framework wrote (`format_version`, a state, a timestamp,
`bug`, a class or artifact name) stays as written, matched by that value and not
by the field's name, so a secret `1` or `true` does not make the record
unreadable. `format_version` stays 2.

**How it shows.** A consumer that parsed a number, a boolean, or `null` now
receives the string `<REDACTED>` when the registered secret's text appears in
that value. An array or object equal to the data that secret parses to is that
same string. A reader that indexes it or loops over it gets an error, or the
marker's own letters in place of the data. A suite that registered no such
secret sees no difference from this entry.

**What to do.** Where a registered secret can appear in evidence, `run_data`, an
artifact, a failure field the suite wrote, or a scoped-log `extra`, accept the
string `<REDACTED>` in place of the number, boolean, `null`, array, or object.
Check for the marker before indexing an object or iterating an array. Do not
treat that string as a measured value. Redaction leaves a measurement's type
alone, a number or `null` for a missing reading.
