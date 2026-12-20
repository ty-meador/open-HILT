# Changelog

All notable changes to HILT are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the version numbers follow
the policy in `docs/api-stability.md`. Before 1.0.0 nothing is promised; the trail is
kept so that it exists before the promise does. Add a notable change in the MR that
delivers it; at release, move the completed entries into a dated version section and
leave a fresh Unreleased section above it. Use the
[release MR checklist](.gitlab/merge_request_templates/Release.md) to make the cut.

## Unreleased

### Fixed

- The Pi-hole and SSH-tunneling examples require successful, complete command
  output before passing the uptime, FTL service, Pi-hole status, and kernel
  version claims. An unsuccessful or clipped `pihole -v` leaves versions out
  of the run record while the health checks continue (#203).
- The class-owned SSH example rejects failed or truncated `uptime` and `df`
  readings. A partial disk listing could pass the space check before the row
  showing a full filesystem arrived (#202).
- The NUC13 example reports `(not read)` for truncated partition listings,
  usable-memory totals, and CPU digest output. All three claims could pass on
  the retained bytes (#201).
- The NUC13 example's shared kernel readers reject truncated command output.
  A clipped reading could pass a claim, including a zero error total drawn from
  an incomplete set of memory controllers. Suites that copied the example can
  take the updated `examples/nuc13/kernel/__init__.py` (#200).
- The suite-author guide's kiosk example reports `(not read)` when a command's
  output is truncated, even if it exits zero. A partial speed or driver name could
  previously pass a printer claim. Authors who copied the example can take the
  updated `kiosk/readers.py` from the worked example (#199).

## [2.0.2] - 2026-12-18

One addition for the suite author who writes with a coding agent, and one correction to
the NUC13 example. Nothing a suite or a station can observe changes. No public name,
contract, record format, exit status, or `hilt-check` rule is touched, so there is no
upgrade action from 2.0.1. If you copied `examples/nuc13/` out of the 2.0.1 source
distribution, take `examples/nuc13/kernel/__init__.py` again: the correction is there.

### Added

- `skills/open-hilt-suite/`: a skill that teaches a coding agent to write a suite for a
  product from its bill of materials. It is a procedure (`SKILL.md`) and a whole worked
  package (`worked-example.md`), in the shapes of `examples/nuc13/`: a system part
  number is a class that names the part number of each part it is built from; each
  part number is a class in a module of its own; the bill of materials is read once
  and each part holds its own line to what it is in a `bom-check` claim; a child that
  only some part numbers have is chosen in `build_suite`, with an `if` on what the
  constructor was given; and a claim whose expected answer is an absence takes that
  answer only from something it reached itself. The worked package is a made-up kiosk
  given whole on the page, so the skill needs nothing but the installed package. The
  gate assembles that package from the page, runs it against a stand-in for the unit,
  and runs the commands of the last step as printed, on every run
  (`tests/test_skill_open_hilt_suite.py`), so a copy of the skill is as current as the
  release it came from. To install it, copy the `skills/open-hilt-suite` directory,
  at the tag of the release you installed, into the skills directory of the coding
  agent you use. The wheel does not carry it; the source distribution does.

### Fixed

- The NUC13 example now reports `(not read)` when the station cannot search a
  device directory or read its driver or radio link. Previously either claim
  could report Pass for an unbound PCI function or a wired interface (#198).

## [2.0.1] - 2026-12-16

One addition for the suite author: an example the size of a product. Nothing a suite
or a station can observe changes. No public name, contract, record format, exit
status, or `hilt-check` rule is touched, so there is no upgrade action from 2.0.0.

### Added

- `examples/nuc13/`: a suite for a whole product, an Intel NUC13 judged part by part
  over one SSH hop. It declares 550 nodes and 357 claims: what the unit says it is,
  then the board with its PCI functions, USB devices and network interfaces, the
  firmware, every core with its caches, each memory module, and the drive down to each
  partition. It is the reference for a suite that has outgrown one file. A system part
  number is a class that names the part number of every part it is built from; each
  part number is a class in a module of its own; the shopfloor's bill of materials is
  read once and each part holds its own line to what it is in a `bom-check` claim; and
  a child that only some part numbers have is chosen in `build_suite`, with an `if` on
  what the constructor was given. A claim whose expected answer is an absence (no
  driver bound, no radio behind a wired interface) takes that answer only from
  something it reached itself, so it does not pass when re-run alone on a unit that
  did not answer. The suite only reads, as an ordinary user, and carries no
  credential: the login is the station's SSH agent. The package imports itself as
  `nuc13` and runs from the directory that holds it;
  [Getting started](docs/getting-started.md) has the command. The gate composes the
  suite and runs its claims against a stand-in for the unit on every run
  (`tests/test_examples_nuc13.py`).

## [2.0.0] - 2026-12-14

A Floor Technician can now tell a step the unit did not need from a step the run
never reached. Stations reading the result must handle the fourth state and its
reason in version 2 of the record. Keep a 1.1.0 reader for archived runs.

A station on 1.1.0 reads
[Upgrading from 1.1.0 to 2.0.0](docs/upgrading-2.0.md) before this release.
Every **BREAKING** entry below has an entry on that page.

### Added

- `SKIPPED`, and with it a fourth terminal state, `Skipped` (#186). A step that some
  units need and others do not, such as a bridge firmware image flashed before the
  target image, is declared and run on every unit, and its test method returns
  `SKIPPED("why")` on a unit that does not need it, the same way it returns `PASS`.
  The Floor Technician reads the same tree on every unit, and a skipped row carries the
  developer's reason. Only the author's sentinel produces the state: the framework
  never infers it, and a declared node that never ran is still pending, not Skipped.
  `from hilt import SKIPPED`; `State.SKIPPED`, `Verdict.skipped`, and
  `Verdict.skip_reason` are public with it. `SKIPPED("why")` is a `Verdict`, so a test
  method's `-> Verdict` already covers it.
- Only a test method returns `SKIPPED` (#186). A skip is a verdict on one claim, and a
  suite is not skipped from `configure()`: a step some units need is one test method
  that skips itself. `configure()` returns its context and nothing else. A
  `configure()` that returns `SKIPPED("why")`, `PASS`, `None`, or anything else that is
  not a mapping is Fail under the `CONTRACT VIOLATION` banner with `bug: true`; the
  message names what was returned by kind and, for a skip, the test method as the
  place for it. A value that is not a mapping was a Fail before, reported as an
  `AttributeError` about `.items`. Pyright refuses a verdict there first, because
  `configure()` is annotated for its context.
- The reason is required (#186). The bare word `SKIPPED`, `SKIPPED("")`, a blank
  reason, or a reason that is not a string, returned from a test method, is the
  author's bug: the node is Fail under the `CONTRACT VIOLATION` banner with
  `bug: true`, and the message carries the correction, `return SKIPPED("why")`. The
  bare word is not a `Verdict`, so pyright refuses it under `-> Verdict` first.
- A skipped claim is not held to its `@evidence` declaration, and may carry evidence
  of its own by keyword: `SKIPPED("why", evidence={...})`, as `TestFailure` spells it
  (#186). The payload is validated like any other and recorded as the node's
  `evidence`; a value that is not JSON, or a key that shadows a ctx entry, is a
  `ContractViolation` Fail. `SKIPPED("why")({...})` is a `TypeError`. The reason is
  still required. It is masked by the run's redaction like any other published line,
  and the node's timeline carries `Skipped: <reason>` at `info`.
- `hilt run` exits `4` when the root settles Skipped, and the verdict line prints the
  reason: `hilt run: <node>: Skipped (<reason>)` (#186). Nothing passed and nothing
  failed, so the status is neither `0` nor `1`, and a station script cannot take a run
  that claimed nothing for a good unit. Skipping the root is not expected and is not
  outlawed; the code makes it obvious.
- `skip_reason` on the result record and on every `summary_tree` node, and
  `RunResult.skip_reason` and `SummaryTreeNode.skip_reason` beside them (#186): the
  author's sentence on a Skipped node, `null` in every other state.
- Inspector: the Re-Run tab draws a branch that differs from the production run, and
  marks it. Every re-run builds the suite afresh; when that suite declares a group
  differently from the saved run, the tab shows the group as declared now, in place
  of the saved rows, and every row under it is blue and reads
  `differs from production run`. Its rows can be highlighted and re-run. The production
  rows return when a later re-run declares them again. Each tab keeps its own cursor,
  carried across by the node's place, and the Inspect tab is never redrawn. Brought
  over from the earlier 2.0.0 line (#177). A group whose steps have changed since it
  was re-run reads `partly re-run`, and so does every row above it: the state it held
  was earned by steps the row no longer shows. A re-run that is refused, or does not
  settle, is answered in the log pane until the next Enter, also where an earlier
  re-run left a log: on the line the cursor rests on when the Enter ends, and on the
  line in the pressed place. The cursor's line answers wherever it is, so the answer
  is on screen when the pressed row is gone from the suite, when a group folds back
  into its component's line, and when the cursor was moved while the suite loaded.
  An Enter that ran nothing leaves every earlier re-run's states and logs as they
  were, the pressed node's included. A log is shown only under the row it was loaded
  for: one loaded while a re-run redraws the tree is not drawn under another row.
- Inspector: a Skipped row is drawn `Skipped: <reason>` in cyan, so the technician
  reads why beside the word without opening the log (#186). `h` still hides Pass rows
  only, so Skipped rows stay on screen, and the failure arrows still stop on Fail and
  Aborted only.

### Changed

- A suite `hilt run` cannot load, select, construct, or compose is now reported in
  three parts on `stderr` (#184): a JSON fault log, the absolute path it was written
  to, and a one-line summary last, so the summary is still on the screen when the log
  has scrolled. The summary says the unit was not tested and what to fix, and is white
  on red at a terminal. The log is written under the evidence root as
  `usage-error-<timestamp>.json` and holds only that fault, the traceback included.
  It takes that name only once it is written in full, so a write cut short leaves no
  partial log. A leading `~` in the evidence root is now expanded for the fault log
  and for `hilt inspect`'s search, as a run already expanded it, so one setting names
  one directory. The earlier single `hilt run: error:` line for these faults is gone; a mistyped
  command line is still one `hilt: error:` line and writes nothing. Exit `3` no longer
  means nothing was written under the evidence root (`docs/hilt-run.md`).
- A malformed declared composition is refused before any hardware is touched (#190).
  `run()` and `main()`, with or without `subtree=`, compose the declared tree once
  before the run starts, so an error raised out of any `build_suite` in it leaves the
  call before the first `configure()`: no run directory is written, no integration
  hook runs, and no `cleanup()` runs. Before, each component first composed after its
  own `configure()` and every one above it, so the same error arrived only after the
  bench had been used. `docs/idioms.md` already promised the earlier refusal. What the
  walk composed is kept and run, so `build_suite` is still called once per instance,
  now ahead of that instance's `configure()`. The documented lifecycle order is
  therefore `build_suite`, `configure`, `cleanup`, and `docs/lifecycle.md`,
  `docs/contracts.md`, and `docs/overview.md` teach it that way.
- **BREAKING:** `result.json` and the `hilt run --json` record are `format_version` 2
  (#186). The `state` set gains `Skipped`, and `skip_reason` is a required field of the
  result and of every `summary_tree` node. A reader written for three states would
  misread a fourth, so the number moved. A consumer accepts `format_version` 2,
  validates against the new `docs/schema/result-v2.schema.json`, handles `Skipped`
  wherever it handles a state, and reads `skip_reason` beside it.
  `docs/schema/result-v1.schema.json` stays published, unchanged. `hilt inspect` and
  the Inspector read result version 2 only: a run saved by 1.x is refused as
  `unsupported-version` with `result format_version 1; reader accepts integer 2`, and
  is neither migrated nor read on a best effort. `timeline.jsonl` and the artifact
  envelope stay at `format_version` 1.
- A `sequence` continues past a Skipped child (#186). It still stops at the first Fail
  or Aborted. Fail and Aborted dominate a `sequence` or `parallel` exactly as before;
  otherwise the composition is Pass when any child it ran passed, and Skipped only when
  every child it ran was skipped, carrying the first skipped child's reason. A suite
  that never returns `SKIPPED` settles as it did.
- `hilt/pure-build-suite` lets `build_suite` name locals, call helpers, and branch with
  `if`, with a `return` of a composition on every path (#185, #186). The test of the
  `if` reads only attributes of `self` and literals, which is what `__init__` stored,
  so one instance declares one tree for the preview, a `run(subtree=...)` check, and
  the Inspector's Re-Run compare. A claim that exists for one part number and not
  another is chosen there. Still flagged: a loop, a write to `self`, a filtered
  comprehension, a conditional expression, a lambda, `await`, a walrus, a path that
  returns nothing, and a statement after the return. A choice that depends on the unit
  is not made in `build_suite`: that claim is declared on every unit and returns
  `SKIPPED`. A `build_suite` that is one `return` of a composition is still clean.
- `build_suite` is called once for an instance and what it returned is kept (#186). It
  used to be called again each time the tree was read: by a preview, by the
  `run(subtree=...)` check, and by the lifecycle after `configure()`. `build_suite`
  constructs the components it composes, and a constructor that reads the station's
  part file (#185) could build another tree the second time, so a `run(subtree=...)`
  or an Inspector re-run could execute a claim other than the one that was checked. The
  tree that is previewed or checked is now the tree that runs, at every depth. A
  `build_suite` that raises is asked again. Do not rely on how often or when it is
  called; it may be called before `configure()`.
- A class whose `build_suite` takes anything besides `self` is refused at class
  definition (#186). The composition is declared before `configure()` runs, so there is
  nothing to hand it; the refusal names where the choice belongs, `SKIPPED("why")` from
  the test method. The extra parameter used to surface as a bare
  `TypeError` out of `run()`.
- `hilt/pure-build-suite` flags a read of `self.run_data` or `self.log_path` anywhere
  in `build_suite`, and of the framework slots behind them (#186). They are attributes
  of `self` and are not what `__init__` stored: the run fills them in after the tree
  has been previewed. `if "board" in self.run_data:` used to pass as a read of `self`.
- A `build_suite` with no parameter a positional `self` can fill is refused at class
  definition (#186): `def build_suite():` and `def build_suite(*, ctx):` used to pass
  it, and Python's own `TypeError` came out of `run()` after `configure()` had run.
- A `build_suite()` that returns something other than a composition, such as the
  `None` of a branch with no `return`, raises a `ContractViolation` that names the
  node and the fix. It was an `AttributeError` about a framework attribute. The
  run-entry check now reports it before the first `configure()` (#190).
- `docs/schema/result-v2.schema.json` holds `state` and `skip_reason` together, on the
  result and on every `summary_tree` node (#186). `Skipped` carries a reason with at
  least one character that is not whitespace, and every other state, a pending node
  included, carries `null`. The Inspector's reader refuses a record where they
  disagree as `invalid-record`; it used to draw a skip reason beside a Pass.
- The firmware example in `docs/idioms.md` is one sequence, `fw_version_check`, then
  `flash_bridge_fw`, then `flash_latest_fw` (#186). `configure()` collects the unit's
  firmware version and judges nothing; a version that was not read is left out of the
  context. `fw_version_check` fails on its own row unless the context holds a version
  the flash steps can act on, so the bridge is skipped only on a version the unit
  positively reported, and the bridge version is checked before it is published as
  evidence. As first written, an empty answer from a failed command read as "does not
  need the bridge" and let the flash proceed. Each flash step also fails on its own
  row, and writes nothing, when the context holds no version: the Inspector can re-run
  one step alone, without the check before it. A step re-run alone on a version that
  was read runs on the technician's authority.
- `hilt/no-verdict-in-cleanup` also flags `return SKIPPED(...)` in `cleanup` (#186).
  Only a test method may skip; `cleanup`'s return is discarded and the node already
  has its state.
- `hilt/no-verdict-in-hook`, a new `hilt-check` rule, flags `return PASS` and
  `return SKIPPED(...)` in a survey, an audit, and a `before_each`/`after_each` hook
  (#186). Each message names what that hook returns instead. At run time, a verdict
  returned from a survey or an audit is refused by name: the `ContractViolation` says
  which hook, which word, and the right shape. It used to read
  `Object of type Verdict is not JSON serializable`. What the refusal costs is
  unchanged: a survey's is logged and the run's verdict stands, and an audit's fails
  the run with `bug: true`.
- The documentation follows: `docs/overview.md` and `docs/contracts.md` state four
  terminal states, `docs/idioms.md` gains *A Step Some Units Need*, and
  `docs/inspector-json.md`, `docs/floor-technician.md`, `docs/hilt-run.md`,
  `docs/inspector.md`, and `docs/hilt-check.md` describe the record, the exit status,
  the screen, and the rules as they stand.

### Removed

- **BREAKING:** JUnit XML support is gone: the `hilt run --junit PATH` option, the
  `hilt.junit` module with `JunitXml`, and `docs/junit-xml.md`. `--junit` is now an
  unknown option, a usage error: `hilt run` exits `3` and runs nothing. The report was a second rendering of
  `result.json` that could say less than the record does. JUnit has one element,
  `skipped`, for two things HILT keeps apart, a claim its author skipped and a
  declared node the run never reached, and it has nothing for a reading or a skip
  reason beyond a message string. `result.json` is the record, `--json` prints it, and
  its schema is published. A CI system that wants JUnit XML derives it from that
  record on its own side.

### Fixed

- `docs/contracts.md`, the configure-returns-context note and the scope note in
  `docs/idioms.md`, and `docs/overview.md` no longer say a parent's `configure()`
  return becomes `utils.ctx` for every descendant, or that a parent's ctx never
  flows into composed children (#196). It becomes `utils.ctx` for that component's
  test methods, hooks, `cleanup()`, and the `self.test` leaves it composes. A
  `TestComponent` it composes receives its own ctx. `docs/lifecycle.md` already
  said so, and the code already did.
- `hilt run` now exits `3` when the suite's declared composition is refused or its
  constructor raises an exception other than `TypeError` or `HiltError` (#184).
  These cases used to exit `1` with a traceback. A station script read the
  `1` as a unit that Failed, for a unit no step had touched. A `build_suite` that
  returns something other than a composition now names where it is defined, since no
  line of the author's is left on the stack to point at. A framework fault while
  composing keeps its traceback. `run()` called from Python still raises the refusal
  as before.
- The Inspector's Re-Run tab no longer runs another claim in place of the one the
  technician picked. Every re-run builds the suite afresh, and a suite whose
  constructor reads the station's part file may declare a different tree than it did
  when the tab opened. The new suite was run without a second look, and its result was
  filed under the picked row whenever the two trees had the same number of rows, so a
  claim that never ran could read Pass. The picked node is now looked for before
  anything executes: same place, same name and kind at every level, same nodes beneath
  it. A node that is gone is not run, nothing runs in its place, and the pane says what
  was picked and what stands there now. A node that is still there runs even when
  another branch of the tree has changed, and a re-run's states are filed by that
  identity, never by row number. The saved run was never affected.
- A failed `configure()` records the declared children as pending. A technician can
  reopen the saved run and retry a named claim after the fixture recovers (#170).
- A configure timeout or integration halt records unexecuted children as pending.
  Each verdict and log link belongs to the position that ran (#172). A broken
  declaration no longer reaches this point: it is refused at run entry (#190).
- `run_data` no longer publishes a secret that `configure()` returned under a second
  key. With `redact_ctx = ("pw",)`, a ctx entry such as `"note": "login pw=hunter2"`
  was written to `result.json` as it stood, while the log beside it showed
  `login pw=<REDACTED>`. The ctx view is now redacted by value as well as by key
  name, as the Evidence Contract already said (#180). The `<REDACTED>` a redacted key
  shows stays whole, even when a secret its letters spell, such as `RED`, is redacted
  too.
- A secret that the marker's own letters spell no longer cuts into a marker another
  secret has just become. With `hunter2` and `RED` both redacted, the log line
  `pw=hunter2` was recorded as `pw=<<REDACTED>ACTED>`, and a failure's `str()` read
  the same way. Both now read `pw=<REDACTED>`. No secret was published either way
  (#181).
- `<REDACTED>` is the framework's marker and is no longer searched for a secret. A
  `<REDACTED>` already in a line is left as it stands, so a line that is masked a
  second time reads as it did after the first. Before, an `after_each` hook that
  logged a failure, a skip reason or evidence from the result it was handed wrote
  `pw=<<REDACTED>ACTED>` when a secret such as `RED` was redacted too. The marker
  itself cannot be redacted: a value under a redacted key that contains `<REDACTED>`
  is no longer hidden outside `run_data`, and the run logs a warning that names the
  key. `docs/idioms.md` says so beside `redact_ctx` (#181).
- A skip reason in the timeline and a contract violation's record in `result.json`
  no longer cut a marker. With `hunter2` and `RED` both redacted the timeline read
  `Skipped: pw=<<REDACTED>ACTED> stays` beside a node that said `pw=<REDACTED> stays`,
  and a stray exception's `fail_message` in `result.json` was cut the same way. Both
  now read `pw=<REDACTED>` (#181).
- A number, `true`, `false`, or `null` whose JSON text holds a registered secret is
  written as the string `<REDACTED>` (#197). With `"200"` registered, the integer
  `200` is hidden, and so are `1200` and `200.5`. A string is still masked in place;
  if what remains spells the secret once it is written as JSON, a control character's
  escape included, the whole string is `<REDACTED>`. A list or mapping equal to the
  data that secret parses to is `<REDACTED>` whole. This covers evidence, `run_data`,
  an artifact's `data`, the fields of a failure the suite wrote, and the `extra` of
  a scoped-log record. Measurements and the timeout record are not redacted and stay
  typed. A field the framework wrote
  (`format_version`, a state, a timestamp, `bug`, a class or artifact name) stays as
  written, matched by that value and not by the field's name, so a secret `1` or
  `true` does not make the record unreadable. `format_version` stays 2.
- A stray byte preserved by `surrogateescape` can now be recorded in setup data,
  an authored log, or a captured artifact. The run keeps its verdict and the saved
  record keeps the escaped reading (#179).

### Security

- The development lock now selects `filelock` 4.3.3 for the dependency auditor's
  cache, clearing the advisories against 4.2.4. The published package does not
  depend on `filelock`.

## [1.1.0] - 2026-11-22

A MINOR release: the surface grows, and every suite written for 1.0 runs unchanged. For
the suite author there are two additions, the nameless root of `build_suite()` and
`max_sessions` on an SSH hop, and an exception that escapes suite code is now logged
with its traceback. For the Floor Technician the Inspector draws each component as one
row, keeps the ancestors of a scrolled row pinned, gives the log a quarter of the screen
with `l` to show it full screen, and steps between siblings on Shift with an arrow.
`result.json` and the timelines stay at `format_version` 1, and no `hilt-check` rule
changes. There is no upgrade action beyond `pip install --upgrade open-hilt`.

### Added

- `self.sequence([...])` and `self.parallel([...])`: the composition `build_suite()`
  returns may be written without a name and takes the component's name (issue #165).
  The component was already named at construction, and
  `self.sequence(self.name, [...])` said it a second time. Both forms are typed
  overloads; `self.sequence(name, children)` is unchanged and every existing suite
  keeps working. Only the root may go without a name: a nameless composition nested
  inside another one is a `ContractViolation` raised where it is nested, and a name
  with no children is refused with a message that names both forms. The examples, the
  bench suites, `docs/idioms.md`, and the suite `hilt new` writes use the nameless
  root. `hilt new` now scaffolds its claim inside that root sequence, so the next claim
  is one more entry in a list.
- Inspector, pinned ancestors (issue #164): when the tree is scrolled, the ancestors of
  the first row in view stay pinned at the top of the tree pane, root first, each drawn
  as its own row with its state and owner mark, above a dim rule. A header leaves when
  the last row of its subtree has scrolled past. The pinned lines take at most a third
  of the pane and drop their outermost levels first; no row is drawn under them, so the
  highlighted row is never hidden. It holds with passes hidden and on the Re-Run tab.
- Inspector, `l` (issue #164): shows the log full screen and brings the tree back. The
  highlighted node, the errors-only filter, and the place in the log are kept, and the
  arrows still move the selection while the tree is out of sight.
- Inspector, `Shift-↑` / `Shift-↓` (issue #164): move to the highlighted row's previous
  or next sibling, the row before or after it under the same parent, without stepping
  through the rows nested between. The jump never leaves the parent; the cursor stays
  put when there is no such row. Both tabs.
  `Alt-↑` / `Alt-↓` do the same. Both pairs are bound because a terminal may keep one:
  Terminator moves between its own panes on Alt with an arrow and never passes it on.
- `max_sessions` on `TestUtils.use_shell` and `TestUtils.get_shell`: the most commands
  the opened SSH connection runs at once. Every `exec` opens its own session, and an
  sshd refuses a session past its `MaxSessions` (10 by default), so a wide `parallel`
  under one hop could Fail a healthy device with `transport closed: open failed`. With
  the bound set at or below the device's limit, a command past it waits its turn, in
  call order, instead of being refused. The bound belongs to the node that opens the
  hop and is shared by every node that inherits the route; the `ssh connect:` line
  states it. The default, `None`, leaves commands unbounded, as before.

### Changed

- `hilt inspect` draws a component and its same-named root as one row (issue #165).
  The record holds two nodes per component, the component and the composition its
  `build_suite()` returned, and the tree printed nearly every name twice. A `suite`
  row is now drawn together with its only child when the two carry the same name and
  recorded the same state. The row's log is both timelines merged in time order, the
  owner arrow for a rolled-up claim sits on the folded row, paths on screen name each
  level once, and Enter on the Re-Run tab re-runs the component. A differently named
  root keeps its row, and so does a pair whose states differ. Nothing in the record
  changes: `result.json` stays at `format_version` 1 with both nodes, and runs saved
  by earlier versions fold the same way. `docs/inspector.md` has the rule under "The
  fold".
- Inspector layout (issue #164): the log pane has a quarter of the body between the tab
  bar and the footer, where it had half, and never fewer than six lines; on a short
  terminal the tree yields first. The footer shows each pair of keys under one label
  (`← → Failures`, `n p Page`) and lists `h` and `l` before the log keys, so both are
  whole on a 100-column terminal.
- Inspector log paging (issue #164): a change of height keeps the record the reader was
  on in view. It used to keep the page number, which on a taller or shorter pane is a
  different part of the chronology.
- `README.md`, `docs/lifecycle.md`, and `docs/hilt-new.md` follow the changes above. The
  README's Inspector section shows the new screen and its keys, and it is the PyPI
  project page, so the change reaches that page with this release. The lifecycle
  page's examples and block table use the nameless root, and the `hilt new` page
  describes the root sequence the scaffold now writes.

### Fixed

- An exception that escapes suite code is logged with its traceback (issue #167). The
  `CONTRACT VIOLATION IN <node>: <Type> escaped the node: <message>` line told the
  author that a bug existed and not where: no file or line was written anywhere in the
  run directory, so a misspelled attribute read two calls below `configure` had to be
  found by searching the source. The traceback now follows that line in the node's log,
  at `error`, one entry per line, in `timeline.log`, `timeline.jsonl`, the console, and
  the Inspector's log pane. It starts at the author's code and keeps a `raise ... from`
  chain. The `cleanup failed (verdict unaffected)` line and the halt line of a hook
  that threw are followed by theirs in the same way. A `TestFailure` is a verdict and
  logs none. The lines pass through the node's logger, so a `redact_ctx` value is
  masked in them. `result.json` is unchanged.
- Inspector, pinned ancestors (issue #164): a tree pane of three lines pinned one
  ancestor when the highlighted row was at the foot of the tree, against the rule in
  `docs/inspector.md` that a pane under four rows pins nothing. The rule is now the
  code.
- The PyPI project page: the hero image and the links into `docs/` work. PyPI does not
  resolve a relative link, so on the 1.0.0 and 1.0.1 pages the image was broken and
  eleven links led nowhere. `README.md` keeps its relative links, which are right in the
  tree and on a release branch; the build rewrites them for the package metadata to the
  release's own tag on GitLab (`hatch-fancy-pypi-readme`, a build requirement only, not
  a dependency of the installed package).
- `docs/inspector-json.md` no longer says the Inspector is outside this port's scope; it
  names `hilt inspect` as a reader of the record. The README's Status section no longer
  states a version number that the next release makes wrong.

## [1.0.1] - 2026-11-21

The distribution is renamed from `hilt-core` to `open-hilt`, and this is the first
release under the new name. Nothing a suite can observe changes: the import package,
the console scripts, and the rule codes stay `hilt`, and no public name, contract,
record format, or `hilt-check` rule is touched. The one upgrade action is the install
name, below. The section was first cut on 2026-11-14 as a documentation release that
was never tagged or uploaded; its entries ship here, with the documentation site's
new theme. The README is the PyPI project page, and the Status fix below reaches that
page with this release.

Upgrade from `hilt-core` 1.0.0: both distributions install the same `hilt` package and
the same console scripts, so remove the old one first.

```sh
pip uninstall hilt-core
pip install open-hilt
```

Requirement files, lock files, and extras follow the name: `hilt-core[serial]` becomes
`open-hilt[serial]`, likewise `[yaml]` and `[pylsp]`. No `import` line changes.

### Added

- `docs/lifecycle.md`: an onboarding page for the lifecycle. It opens with a diagram of
  the three lifecycle methods (`configure`, `build_suite`, `cleanup`), follows with a
  second diagram of the suite `build_suite` returns and the test methods that suite
  uses, then one small component in code and a diagram of nested components each
  running their own lifecycle. The Lifecycle Contract in `docs/contracts.md` stays the
  normative statement.
- `make docs-serve`: the documentation site served locally, rebuilt and reloaded when a
  page under `docs/` or a docstring under `src/` is saved.

### Changed

- The PyPI distribution name is `open-hilt` (was `hilt-core`). `hilt.__version__` and
  the packaged Inspector schemas are read from the `open-hilt` distribution, and the
  missing-extra messages of `hilt.serial` and `hilt.device_api` name `open-hilt[serial]`
  and `open-hilt[yaml]`. `hilt-core` 1.0.0 stays on PyPI as published and receives no
  further releases.
- The documentation site has a theme, Material for MkDocs, in place of the MkDocs
  default. It follows the reader's light or dark system setting, the header toggle
  overrides that and is remembered, and the palette is the hero image's
  (`docs/assets/stylesheets/hilt.css`). The API reference marks each name as a class,
  method, attribute, or type, in the page and in its table of contents. The build opened
  as `file://` from a release branch stays self-contained: system fonts, and a search
  box that works with no server and no network. `mermaid` fences are drawn as diagrams
  in the site as they are on GitLab; that one script is fetched when a page with a
  diagram is opened, and with no network the fence is shown as source, as before.
  `mkdocs-material` joins the `dev` dependency group.

### Fixed

- README Status section said HILT was at 0.0.x with the API still moving; it now
  states the 1.0.0 promise and points at `docs/api-stability.md` for what 1.x guarantees.

## [1.0.0] - 2026-11-06

The initial Python release. The distribution on PyPI is `hilt-core` (`pip install hilt-core`;
renamed `open-hilt` in 1.0.1);
the import package, console scripts, and rule codes stay `hilt`. PyPI refuses the bare
name `hilt` as confusable with an existing project (issue #9). The six foundation phases
below summarize merged behavior using today's API names, with links to the MRs that
established it; they are not six published versions. Subsequent entries include the hardening and
refinement merged through [!108](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/108)
on 2026-09-06. The TypeScript repositories remain behavioral references, not a promise
of feature parity: the Python Inspector is still separate work.

### Changed

- The framework is now **HILT** (Hardware-In-the-Loop Testing); the GitLab project moved
  to `Tyler-Meador/HILT`. The import package is `hilt`, the console entry points are
  `hilt` and `hilt-check`, the rule codes are `hilt/...`, and every `LITMUS_*`
  environment variable is `HILT_*` (`HILT_ARTIFACT_ROOT`, `HILT_RC__*`,
  `HILT_BOT_TOKEN`, `HILT_BENCH_*`). The atom `LitmusTest` is `TestComponent`;
  `LitmusError` is `HiltError`; `LitmusCheckCommand` and `LitmusLsp` carry the `Hilt`
  prefix. The bench cache moved from `~/.cache/litmus-bench/` to `~/.cache/hilt-bench/`.
  No behaviour changed; a suite ports with the import and class rename alone. Earlier
  entries below use today's names.

### Added

- A module-level `__suite__` names the suite `hilt run` picks when the target has no
  `::SuiteClass` (bench finding F11, issue #160). The gateway shape keeps the appliance
  and the device behind it in one file; that file now says `__suite__ = PiHole` and
  runs by path alone, where it used to need `::PiHole` on every command line. The
  selector still overrides it, a module with several suites and no `__suite__` is
  refused as before, and a `__suite__` bound to anything but a `TestComponent` subclass is
  a usage error naming the fix. The run record names the class either way.
- CoAP `DeviceResponse.status` is the dotted code (`"2.05"`), not the wire
  integer `69` (bench finding F7, issue #156). `CoapCode.CONTENT`, `CHANGED`,
  and `NOT_FOUND` are the names a claim compares against, and that same string
  is what the record stores. HTTP status stays an integer. The CoAP bench
  suite drops its local constants.
- `utils.env.int` and `utils.env.float` sit beside `port` (bench finding F8, issue
  #157). A missing variable uses the keyword `default` when the call passed one,
  and otherwise Fails naming the variable. A value that is not a base-10 integer,
  or not a finite float, Fails naming the variable and the value. The serial bench
  suite reads `SERIAL_BAUD` this way.
- `hilt-check` rule `hilt/evidence-shadows-ctx` (bench finding F14, issue #161): a
  key `@evidence` declares that the class's `configure()` is statically known to return,
  or that is the framework-owned `measurements` slot, is a finding on the declaring
  literal at check time rather than a `ContractViolation` on the first run. Ctx and
  evidence land on one record, so the reading may not reuse the name of the limit or
  target it was judged against; `docs/idioms.md` now says so beside `@evidence`. A clash
  with an enclosing suite's ctx stays with tier 1. Self-tests reproduce the three bench
  findings by reverting the bench's renames.
- `redact_ctx` on a suite class names the ctx keys that are not for the record (bench
  finding F5, issue #154), exactly or as regular expressions matched against the whole
  key. The key appears in `run_data` as `<REDACTED>`, and a string under it is masked
  wherever it appears, run-wide: every scoped-log record, a failure's `str()`,
  `repr()`, and `to_json()` once the child boundary has recorded it, evidence on a
  verdict, captured artifacts, `RunResult.to_json()`, and every file in the run
  directory. This is the standard the Evidence Contract already held an SSH credential
  to; the env snapshot stays verbatim (issue #53). `ScopedLogger`, `RunContext`,
  `ChildBoundary`, and the artifact store take the run's `Redactions` registry; the
  bench's Pi-hole suite declares its FTL session id. By Ty's ruling on the issue.
- `DeviceRequest(..., json=value)` encodes a JSON body and defaults its content type;
  `DeviceResponse.json()` and `parse(response_type="json" or "yaml")` decode the
  returned bytes explicitly (bench finding F6, issue #155). YAML uses the optional
  `hilt[yaml]` extra. Status and raw bytes stay available; parsing supplies no verdict.
  The Pi-hole child suite no longer imports `json` or writes content-type boilerplate.
- `utils.measure(name, None, ...)` records a reading not taken (bench finding F10, issue
  #159). The entry sits in `measurements` in call order with `value: null`; against a
  window it carries `in_limits: false`, so a claim gated on the window fails through its
  own gate, and without one it is a hole in the trend. The timeline line reads
  `<name> not taken ...` at `warning`. `NaN` stays a `ContractViolation`. The
  `measurement.value` field of `result-v1.schema.json` became nullable in place, under
  the versioning policy's pre-1.0.0 clause, by Ty's ruling on the issue; `Measurement`,
  `TestUtils.measure` and `hilt.measure` widen `value` to `int | float | None`. The
  bench's guest suite drops its five `try` blocks for one parsing helper.
- `TestUtils.use_serial` and `TestUtils.get_serial`, `use_shell` / `get_shell` for a console
  reached by its device path (bench finding F2, issue #139). `use_serial(device=...)` in
  `configure()` opens the console and binds `utils.exec` to it for the node and its
  descendants; `use_serial()` reads the active route; `get_serial(device=...)` opens an
  auxiliary console. The port joins the node's opened set, so the post-cleanup sweep and
  the run-level abort sweep close it. Behind a hop the console borrows the router's live
  SSH session (`SerialInterface(tunnel=...)`). `hilt/shell-in-configure` and
  `hilt/no-input-fallback` recognise the new names.
- `DeviceApi` serialises requests per handle (bench finding F13, issue #139): `parallel`
  leaves sharing the session `configure()` opened queue in call order instead of dying on
  `ValueError: one in-flight request per handle`. A queued request's `timeout` bounds only
  its own transfer; one still waiting when the handle is cancelled or closed is never sent
  and fails with `DeviceApiOperationFailure`. The `ValueError` remains only for re-entrancy.
  The `ContractViolation` banner for a non-`TestFailure` exception that escapes a node now
  names the exception instead of advising `return PASS`.
- `.githooks/commit-msg` and `tools/attribution_check.py` (issue #149): a commit message
  that credits an assistant is refused at commit time, and `make check` scans
  `origin/main..HEAD` for one that got past the hook. STANDARDS.md section 7 records the
  tenet. The trailers that reached `main` before this were stripped from the record.
- `hilt/no-input-fallback`, the tier-3 rule the #142 ruling named and Ty ruled into
  1.0.0 on issue #144 (issue #147). Inside `configure()` of a `TestComponent`, a `self`
  attribute and a discovery utility (`get_arp_resolver`, `use_shell`, `get_shell`,
  `get_http`, `get_coap`) may not stand as alternatives for one value: an `or` chain, a
  conditional expression, or a local name bound from each by a different assignment
  (`if`/`else`, `try`/`except`, a re-assignment after a `None` check) is reported with
  the attribute and the utility named. Identity fed into discovery and identity read
  from `utils.env` are the blessed shapes and stay quiet, as are the same shapes outside
  `configure()`. The rule guards a style, not a verdict; its row in
  `docs/hilt-check.md` says so rather than inventing a runtime counterpart.
- Four tier-3 rules, recorded here after the fact (issue #149): they reached `main` on
  2026-10-11 without an entry. `hilt/env-via-utils` reports suite code that reads
  `os.environ` or `os.getenv` under any alias instead of `utils.env`, the run's
  recorded snapshot. `hilt/logger-not-print` reports a builtin `print` inside a
  `TestComponent` subclass, whose output never reaches the timeline. `hilt/no-swallowed-cancel`
  reports a bare `except`, `except BaseException`, or `except CancelledError` around an
  await that does not re-raise, and any `contextlib.suppress` naming either, because
  `CancelledError` is the abort signal. `hilt/model-resolution-failure` reports an
  awaited `.resolve()`, `.reacquire(...)` or `.request(...)` that is not inside a `try`
  whose handler raises `TestFailure`. Each rule has a row in `docs/hilt-check.md`
  naming the tier that already holds the guarantee, or saying that none can.
- Doctrine: the node names what it needs, the framework decides where it comes from
  (issue #142, Ty's ruling of 2026-09-12; recorded under issue #143). A constructor
  argument is identity fixed at composition time; runtime state comes from `utils` in
  `configure()` as one call with no fallback; anything a parent and a child could both
  supply belongs in `TestUtils`, which inherits it down the tree and records the
  provenance. The paragraph sits under "The Parent Owns the Route" in `docs/idioms.md`.
  The `examples/` audit the ruling asked for found no constructor-or-discovery
  fallback; the identity-or-`utils.env` read a root node needs is the run's declared
  input and stays.
- The Inspector's Re-Run tab (issue #89, Ty's ruling of 2026-09-10). Inspect stays the
  archive of the production run and executes nothing; Re-Run shows the same tree
  unhydrated, and Enter on any node executes that subtree with the code that ran in
  production, its fresh log in the pane below. Re-run evidence is scratch: a node's
  previous re-run is deleted when it is re-run again and the directory goes when the
  Inspector closes. Tab is held during a live re-run; `q` takes the operator-interrupt
  path and quits once the node settles Aborted. The suite comes from the new
  `suite_target` field `hilt run` records in `result.json` (absolute file or module,
  `::`, class) or from `hilt inspect --suite`; a suite whose declared tree differs from
  the saved one is refused by path. Behind it, `TestComponent.run(subtree=...)` runs one
  declared node through the sealed lifecycle with every leaf outside it left pending,
  and `run(suite_target=...)` records the provenance. The Failures tab is folded into
  Inspect as `h`, which hides passing rows; the legacy tree glyphs (`├─`, `└─`, `│`) and
  the cyan owner arrow on the row whose timeline the highlighted node rolled into are
  back on both tabs.
- `SerialInterface`, a `RemoteInterface` peer for a serial/UART console (issue #91).
  A local device node via `pyserial-asyncio` (`hilt[serial]` extra; core install
  unchanged) or the same transport through an owned SSH `via` hop. Prompt
  detection, optional login sequence, CRLF/echo/ANSI line discipline, a
  `__HILT_RC__` exit-status sentinel, `BoundedCapture` output bounding, and
  BREAK/Ctrl-C/close abort. Off `hilt.__all__`. The shared transport-contract
  suite gains a pty-backed `serial_peer`.
- Package metadata for discovery (issue #103): keywords, trove classifiers, and project
  URLs (docs site, source, issue tracker, changelog) in `pyproject.toml`, with the README
  already the long description. The name stays as it is until #9 rules at 1.0.0.
- `make build` and `make smoke` (issue #102): the gate now builds the wheel and sdist
  with `uv build`, installs the wheel into a clean venv under `.smoke/`, and starts both
  console entry points from there. A package that cannot build or import is red before
  it is tagged. The publish job stays out until the name decision (#9) and CI return.
- `hilt-check` rule `hilt/measurement-name-unique` (issue #132, raised by the #109
  sweep): two `measure(...)` calls, either spelling, with the same literal name inside one
  `configure` or test method are reported at the second call. The tier-1 duplicate-name
  guard is unchanged; the rule moves that finding from the first run to the editor.
- `hilt-check` rule `hilt/measurement-in-node` (issue #133, raised by the #109 sweep):
  a `measure(...)` call, either spelling, inside `cleanup`, a registered survey or audit,
  a `before_each`/`after_each` hook, or outside any function is reported with the slot it
  sits in. The tier-1 outside-a-node guard is unchanged. `SuiteModule.registered_methods`
  now carries the registrar lookup the ctx-provenance rule kept privately.
- `hilt inspect [PATH]` (issue #89, Ty's ruling of 2026-09-09): opens a saved run in
  the Inspector. PATH is a run directory or its `result.json`; without PATH the most
  recently modified `result.json` under `HILT_ARTIFACT_ROOT` (default `artifacts/`;
  `--artifact-root DIR` overrides) opens, the legacy discovery rule carried over.
  Nothing under the root, or a selection that is not a saved version-1 run, is exit 3
  with the reader's diagnostic on stderr and nothing opened in its place; no suite code
  runs. With this the Inspector's acceptance list is on `main` in full; the Run tab
  stays behind its own decision.
- Parametric measurements (issue #86, signed note #85): `utils.measure` records a
  number with a unit and an inclusive window beside the verdict and returns a frozen
  `Measurement`; `hilt.measure` is the same call resolved to the running node. The
  node's own `run_data["measurements"]` fills, and every `summary_tree` node carries
  `measurements` (`null` when it never ran), under result `format_version` 1 unbumped;
  `docs/schema/result-v1.schema.json` gains `$defs/measurement`. A limit is evidence,
  never a verdict: `in_limits` is recorded, the state is untouched, and an
  out-of-window reading logs at `warning`. Four framework guards refuse a malformed
  reading, a duplicate name, a call outside `configure()` or the test method, and the
  alias outside a running node. The pi-hole dogfood records `ssh_round_trip_ms` with
  an upper limit and gates on it in plain sight.
- Inspector main view (issue #89): `hilt.inspector_app.InspectorApp`, a Textual
  screen over one saved run. A tab row (Inspect, Failures), the structural tree above
  with Pass, Fail, Aborted, and Pending rendered as distinct states and readings not
  taken named on the row, and the highlighted node's chronology below, loaded on
  cursor movement without Enter and labelled with its owner when the node's records
  rolled up. The guide's keys: `q` and `Ctrl-C` quit, `Tab` cycles the two tabs, arrows
  move and jump between Fail and Aborted nodes without wrapping, `n`/`p` page, `f`
  filters to errors while reader diagnostics such as a truncation marker stay in
  place. Every key handler is one model call and a redraw; the plain text of each
  redraw is kept on the app so the self-tests and a screenshot can be read back.
  `textual` becomes a runtime dependency by Ty's ruling of 2026-09-09 (MIT; the tree is
  GPL-2.0 compatible). The Run tab stays behind its own decision.
- Inspector artifact modal screen (issue #89): `hilt.inspector_app.ArtifactScreen`.
  A digit in the log pane opens the capture carrying that number; the modal owns the
  guide's artifact keys until `b` closes it (`[` `]` types or the left side, arrows
  captures or the right side, `n` `p` page both sides together, `d` compare). One
  capture renders as its lines, a comparison as two aligned columns with differing
  rows highlighted, an unreadable capture as the reader's diagnostic with the recorded
  reference. Every key is one call into the modal model.
- Internal Inspector artifact modal model (issue #89): loads the selected capture,
  or the two sides of a comparison, through the contained capture reader and pages
  the result. A capture is printed in its recorded key order; an unavailable or
  undecodable one shows the reader's diagnostic with the recorded reference and is
  never replaced by another file. A comparison aligns the two captures row by row so
  one page cursor moves both sides together; a singleton type stays single without a
  reload; a delayed read never replaces a newer selection. `tests/inspector_rack.py`
  now records the shared 70-DUT run every Inspector test opens. The main view screen
  is now implemented as described above.
- Internal Inspector artifact navigation (issue #89): opens the requested numbered
  capture, groups by recorded type in first-appearance order, and preserves chronology
  order within each type. Comparison targets stay distinct; a collision swaps the
  two sides, including for a two-capture group. Targets retain their original pointer
  and decoding kind for the existing contained reader. A moved 70-DUT proof reads
  captures and the root result without suite execution or evidence changes.
- Device API (CoAP/HTTP) implementation (issue #119, signed contract #97):
  `DeviceApi`, `DeviceRequest`, `DeviceResponse`, and
  `DeviceApiOperationFailure` on the public surface; `TestUtils.get_http` and
  `get_coap` open a session. HTTP 4xx/5xx is data. Retries default to zero and
  each attempt is evidenced. Declared methods are GET, PUT, POST and DELETE;
  PATCH is refused at the call site as undeclared (signed note #97, decision 7).
  Abort closes the session. Mock, HTTP/1.1, and
  CoAP CON/ACK backends share one contract suite. Attempt logs withhold every
  header value unless the author opts that name into `evidence_headers` — a
  secret-name allowlist cannot keep credentials out of artifacts. Core install
  unchanged (stdlib asyncio).
- Device API (CoAP/HTTP) signed interface design note (issue #97): typed
  request/response, status-as-data, retries as evidence, closed-session
  abort, deny-by-default request-header values (`evidence_headers`
  opt-in; CoAP names are registered option names, not numbers),
  response option values never recorded by the framework, and a
  refusal to treat HTTP as `exec` with a URL. Design only;
  no Device API implementation or public Python name is introduced.
  Signed by Ty in !130 on 2026-09-09; recorded on issue #97. PATCH stays
  undeclared and refused at the call site; declaring it is a later note.
- `docs/hil/i2c-spi.md`: the signed design note for I2C and SPI transaction
  contracts — atomic transfers, I2C NACK/arbitration, SPI chip-select and
  mode, and a released bus as the abort safe-state. Design only; no code
  change. Signed by Ty in !129 on 2026-09-09; recorded on issue #96.
- `docs/hil/can.md`: the signed design note for a CAN bus interface contract —
  typed frames, immutable acceptance filters, bus-off as an operational
  condition, and silence as the abort safe-state. Design only; no code
  change. Signed by Ty in !128 on 2026-09-09; recorded on issue #95.
- Internal Inspector timeline presentation (issue #89): tail-first paging, errors-only
  filtering that keeps decoding and availability diagnostics, and stable capture
  numbers across the complete loaded chronology. Paging, filtering, and resizing never
  change a number's target or edit the saved records. A moved 70-DUT proof resolves
  numbered captures through the existing contained reader without suite execution.
  Artifact target navigation, modal loading, content paging/diff rendering, and the
  main view screen are now implemented as described above.
- Internal Inspector saved-run loader (issue #89): establishes an original run root
  from one final root-scoped result publication, then relocates captures through the
  existing contained reader. Missing, damaged, ambiguous, or misplaced publication
  evidence preserves the tree and chronology with an explicit unavailable mapping.
  Operator selections share the tree reader's resolution and diagnostic boundary;
  a pending root cannot supply chronology or relocation from a damaged recorded link.
  Disagreement between result and tree roots names the result defect explicitly.
  Tested against a moved 70-DUT run without suite execution or evidence changes;
  the screens are now implemented as described above.
- Internal Inspector selection model (issue #89): Inspect and Failures navigation
  loads the selected node's contained timeline, clearing the previous chronology
  before I/O. Each load has its own identity, so delayed completion cannot replace
  a newer selection's evidence. Pending nodes render not run; missing logs remain
  explicitly unavailable. Tested from a moved 70-DUT result without suite execution;
  the screens are now implemented as described above.
- Internal Inspector timeline containment (issue #89): reads recorded run-relative
  log paths beneath the opened run, retains the complete path after relocation, and
  reports unavailable references without reading another run's chronology. Timeline
  and capture readers now share checked, cached packaged schemas. The screens are
  now implemented as described above.
- Internal Inspector saved-tree model (issue #89): schema-validated result loading,
  declaration-order rows, shared Fail/Aborted navigation, and nearest-ancestor log
  ownership. Pending nodes never borrow chronology, duplicate names retain distinct
  indices, and missing declared readings remain named. Operator selections resolve
  symlinks and `..` before establishing the run root, without relaxing recorded-reference
  containment. Tested from a moved 70-DUT result without live suite execution;
  the screens are now implemented as described above.
- Internal Inspector capture reader (issue #89): reads schema-validated artifact
  envelopes and root results beneath the opened run, preserves full relative paths
  under an explicit relocation mapping, and reports unavailable evidence without
  substituting captures from the original run. Publishes the existing version-1
  artifact envelope schema; shared strict JSON parsing keeps both Inspector readers
  consistent. The screens are now implemented as described above.
- `hilt[pylsp]` extra: a `python-lsp-server` plugin over the `hilt_check`
  registry. Every `--list-rules` finding is a diagnostic on the open buffer;
  `hilt/gated-pass` wraps an unconditional `return PASS` (derived from
  contiguous, call-free guards, otherwise an `if False:` scaffold that cannot
  pass) and `hilt/method-reference` lifts a trivial lambda to the method
  reference. Core install unchanged (issue #78).
- PWM interface design note (issue #94), signed by Ty in
  [!125](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/125#note_3800005090)
  on 2026-09-08: representable frequency/duty transfers, bounded linear duty
  ramps, exclusive channel ownership, and disabled-output termination with
  explicit unconfirmed outcomes. Design only; no PWM implementation or public
  Python name is introduced.
- Optional context typing: `TestComponent[CtxT]` and `TestUtils[CtxT]` carry a suite's own
  `TypedDict` into `utils.ctx`, so a misspelled key is a pyright error at the author's
  desk instead of a contract-violation Fail on the floor (issue #75). Opt-in and
  defaulted: the
  bare names still mean `Mapping[str, Any]`, composition and `via` stay shape-agnostic,
  and the runtime context object is unchanged.

- Internal Inspector timeline reader (issue #89): preserves valid JSON Lines in file
  order with explicit truncation, decoding, version, and availability diagnostics.
  Validates against the published timeline schema packaged with the installation;
  `jsonschema` is now a runtime dependency. This is the log-pane reading boundary,
  not a shipped terminal UI or an execution adapter.
- Inspector target specification review rulings (issue #89): Inspect and Failures
  ship independently of a separately approved Run adapter; ancestor-configure replay
  and suite reconstruction from saved evidence are prohibited. Relocated artifacts
  preserve their full run-relative path, with explicit unavailable diagnostics instead
  of basename substitution. Specification only; the Inspector remains unimplemented.
- `make mutants`: a `mutmut` mutation audit over the kernel of trust (`verdict.py`,
  `base.py`, `lifecycle.py`), configured in `[tool.mutmut]` and kept out of `make check`.
  STANDARDS §6 records the standing rule: every surviving mutant gets a killing test or
  a written equivalence reason in the MR that ran the audit. The first audit closed its
  survivors with tests on deadline-cancellation ownership, deferred and parameterized
  `Verdict` annotations, and the node named by composition-time violations (issue #69).
- `hilt/shell-in-configure`, the tier-3 rule that flags `utils.use_shell(...)` with
  arguments outside `configure()`, seeded in the fixture and listed in the rule table
  with its tier-1 counterpart (issue #76).
- `docs/hil/serial.md`: the design note for a serial/UART console transport as a
  `RemoteInterface` peer — prompt detection, timeouts, line discipline,
  exit-status recovery via a sentinel, output bounding, safe-state on abort, and
  the `via`-hop composition that reaches a remote console over SSH. Signed by Ty
  on 2026-09-10; implementation is `SerialInterface` (issue #91).
- `docs/hil/index.md` and `docs/hil/gpio.md`: the HIL interface design-note index
  and the GPIO interface design note (issue #93), fixing a pin
  direction/level/debounce contract, abort safe-state (every declared output
  pin driven to its idle level), and a pin-settle error taxonomy. Debounce
  names a stability window and an acquisition deadline separately; a node
  deadline idles only the pins its own subtree opened, never the whole bench;
  `PinSettleFailure` is a `HiltError`, not a `TestFailure`; and `PinLevel`
  carries `UNAVAILABLE` for a controller that could not be reached. Signed by
  Ty on 2026-09-07. Design-only; no code and no public-surface change.
- `RunEnv`, the type of `utils.env`: still a read-only mapping, now with `require`,
  `text`, and `port` readers that Fail the run naming the bench variable to set. The
  SSH-backed examples use them in place of per-file helper functions.
- **Phase 0 — Skeleton and kernel of trust.** Python 3.14 with uv, ruff, pyright
  strict, and pytest; the identity-checked `PASS` sentinel, structured failure taxonomy,
  and runtime child boundary. A non-PASS return is node-local Aborted, never an implicit
  pass. The Python overview, contracts, and idioms carry the migration's requirements
  ([!1](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/1),
  [!5](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/5),
  [!9](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/9)).
- **Phase 1 — The test atom.** `TestComponent` owns configure → build_suite → cleanup,
  freezes authored instance state after construction, and checks subclass structure
  before execution. Bound methods compose as tests, sequences, and parallel nodes;
  `asyncio.TaskGroup` preserves sibling verdict isolation. Context stays local to its
  authored instance, and cleanup survives abort and repeated cancellation
  ([!13](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/13),
  [!17](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/17),
  [!19](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/19),
  [!21](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/21),
  [!23](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/23),
  [!24](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/24),
  [!25](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/25)).
- **Phase 2 — Utilities and evidence.** Per-node `TestUtils` and scoped logging,
  `wait_for(looking_for=...)`, passive surveys, active audits, and point-in-time
  artifacts with chronological pointers. Detached `run_data` and recursive
  `summary_tree` snapshots preserve evidence without live suite objects. The polling
  example demonstrates the complete trail
  ([!33](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/33),
  [!34](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/34),
  [!37](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/37),
  [!38](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/38),
  [!41](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/41),
  [!42](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/42),
  [!65](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/65)).
- **Phase 3 — Transports and routing.** Framework-managed local execution and
  asyncssh connections, borrowed SSH tunnels, inherited routes, and via-device
  lifecycles. Routing and authentication provenance identify where a command ran;
  `utils.exec` returns command outcomes as data while cancellation propagates.
  Remote-device and tunneling examples exercise the authoring surface
  ([!12](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/12),
  [!14](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/14),
  [!20](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/20),
  [!22](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/22),
  [!28](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/28),
  [!36](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/36),
  [!39](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/39),
  [!44](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/44),
  [!64](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/64)).
- **Phase 4 — Integration hooks and run abort.** Root `before_each` and `after_each`
  dispatch around every executed node through narrow contexts. Hook failure preserves
  the pair, propagates `ExternalIntegrationFailure` class-intact, and hard-closes
  in-flight transports across the tree. Tests cover all main/audit/halt race orderings
  and a transport command stopped during abort
  ([!46](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/46),
  [!48](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/48),
  [!49](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/49),
  [!63](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/63),
  [!69](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/69)).
- **Phase 5 — Rack validation and static analysis.** A 70-DUT mock rack checks
  concurrency, isolation, and abort behavior. The `hilt-check` registry and CLI add
  gated-PASS, pure-composition, immutable-self, constructor-hook, and interface
  annotation rules as defense in depth over the runtime contracts. The pi-hole
  dogfood suite carries the end-to-end authoring example
  ([!55](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/55),
  [!56](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/56),
  [!57](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/57),
  [!58](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/58),
  [!59](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/59),
  [!66](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/66),
  [!71](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/71),
  [!72](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/72)).
- Durable per-run `timeline.log` and versioned `timeline.jsonl`, per-node log links
  in the summary tree, and atomic root `result.json` publication for Pass, Fail,
  and Aborted. The final root timeline entry points to the published result
  ([!77](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/77),
  [!79](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/79),
  [!86](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/86)).
- SIGINT/SIGTERM produce an operator-named Aborted result and hard-close transports;
  a second signal during finalization exits immediately. Combined stdout/stderr
  capture has a per-run byte budget and records truncation as evidence
  ([!84](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/84),
  [!85](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/85)).
- Verification gates: repeated full-suite soak, ratcheting branch coverage floors,
  locked-dependency audit and refresh tooling, and nightly soak/rack reporting.
  Transport fault injection, shared transport contracts, the abort-phase matrix,
  and generated composition properties strengthen the self-tests. The nightly
  reporting implementation does not itself establish fourteen green nights
  ([!45](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/45),
  [!74](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/74),
  [!75](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/75),
  [!83](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/83),
  [!87](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/87),
  [!88](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/88),
  [!93](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/93),
  [!102](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/102)).
- Additional language-server rule migrations: `hilt/raise-test-failure`,
  `hilt/no-verdict-in-cleanup`, and `hilt/method-reference`; runnable network
  resolution, hardware lifecycle, and computed run-data examples
  ([!90](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/90),
  [!91](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/91)).
- GPL-2.0-only license and notice
  ([!78](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/78)).
- Release MR checklist with validation evidence, unresolved distribution prerequisites,
  changelog cut, and the handoff to Zavala for merge and release review (issue #101).
- Docs site: `make docs` builds `docs/` with mkdocs and an API reference from
  the public surface's docstrings. The gate fails on a broken cross-reference.
  A version tag publishes the site to GitLab Pages
  (`https://tyler-meador.gitlab.io/HILT/`); the Floor Technician guide
  there is the URL that belongs on a station label (issue #82,
  [!108](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/108)).
- `hilt new SuiteName`: writes a gated-PASS suite and a matching self-test stub
  (`SuiteName.py` / `test_suite_name.py` derived from the class name). The generated
  suite has an annotated constructor, `configure` returning a narrowed ctx, a pure
  `build_suite`, one gated test method, and `cleanup`. `--directory DIR` selects the
  destination; `--force` overwrites. The files pass `hilt-check`, ruff, and pyright
  strict unmodified. Teaching examples are verified against that core shape rather
  than regenerated from it. `docs/hilt-new.md` (issue #79).
- `docs/floor-technician.md`, the station page: how to read `result.json` without
  reading suite source, the Fail / Aborted / bug-signal recovery protocol, and
  every Inspector JSON field explained from the Floor Technician's side. Linked
  from the README and `docs/overview.md`; published on the docs site
  (issue #83, issue #82).
- `hilt run <path-or-module>[::SuiteClass]`, the runner: loads a suite file or
  module, selects one `TestComponent` subclass, runs it, and exits 0 Pass, 1 Fail,
  2 Aborted, 3 usage error. `--artifact-root DIR` overrides `HILT_ARTIFACT_ROOT`,
  `--json` prints the `format_version` 1 result record, `--junit PATH` writes the
  JUnit XML report. The exit contract and the record are public; `docs/hilt-run.md`
  (issue #73).
- `docs/api-stability.md`: the public surface is `hilt.__all__`, semantic versioning
  from 1.0.0, the deprecation procedure, and a reference row for every public name.
  `tests/test_public_surface.py` holds the code to the document (issue #100).
- `hilt.__version__`, the installed distribution's version.
- Exported from the package root after the `__all__` audit: `JsonObject`, `Shell`,
  `State`, `NodeType`, `Slot`, `TimeoutEvidence`, `RunSignal`, `ScopedLogger`. Each was
  already reachable from a public object or named by the documentation; none is new
  behaviour. `RemoteInterface`, `SshInterface`, and `JunitXml` stay off the surface on
  purpose; the policy says why.
- `docs/schema/result-v1.schema.json` and `docs/schema/timeline-v1.schema.json`, the
  published Inspector record schemas, with the versioning policy in
  `docs/inspector-json.md` (issue #92).
- `hilt.junit.JunitXml`, the JUnit XML projection of a `RunResult` (issue #87).
- `Phase`, the ordered `StrEnum` of the six survey dispatch points, and
  `use_survey(fn, phases=...)` to schedule a survey at a subset of them; the default
  is all six and an empty selection is a `ValueError` at registration. A skipped
  boundary writes one debug line and no artifact. `TestUtils.exec_route` states where
  `utils.exec` lands when it is read: `local`, or the endpoint of the hop the route
  attaches to. The phase is the schedule and the route is the guard, because after a
  failed `configure` the engine still fires `pre-cleanup` and `post-cleanup` with exec
  on the test host (issue #116).
- `hilt-check` rule `hilt/ctx-provenance`: every `utils.ctx["k"]` read in a test
  method, hook, `configure`, or `cleanup` is provided by `configure()`'s return or
  written earlier in the same method; a sibling leaf's write does not count (issue #112).
- `docs/measurements.md`: the design note for the parametric measurements protocol —
  `utils.measure(name, value, *, unit=None, limits=None)`, the `measurements` array the
  reserved `run_data` slot will carry, the evidence-not-verdict rule for limits, and the
  export contract the downstream SPC/Cpk consumer needs. Barrelled at the package root
  as `hilt.measure` per Ty's condition on the approval; `utils.measure` stays the
  documented home. No code changes yet — `#86` implements the note (issue #85).

### Changed

- HILT is relicensed from GPL-2.0-only to Apache-2.0. `LICENSE` carries the Apache
  License 2.0 text, `NOTICE` the Apache-style copyright notice, and `pyproject.toml`
  the `Apache-2.0` SPDX expression. Suites that import hilt no longer raise a
  copyleft question when they ship to a contract manufacturer, and the license grants
  patent rights. Copies already obtained under GPL-2.0-only keep that license.
- The docs no longer describe a "BUG signal" or a "THIS IS A BUG IN <name>" message.
  A non-`TestFailure` exception that escapes suite code is a `ContractViolation`:
  the banner is `CONTRACT VIOLATION IN <name>`, the record is Fail with `bug: true`.
  `docs/contracts.md`, `docs/idioms.md`, `docs/hilt-check.md`, the HIL pages, the
  README, and the `ChildBoundary` docstring now say so in those words.
- `TestUtils.wait_for` returns the predicate's last truthy value (bench finding F9,
  issue #158). `True` is still `True`, and a falsy look keeps polling until the same
  timeout verdict. The Pi-hole query-log claim returns the matching entries from the
  predicate instead of writing them into a closed-over list.
- `docs/idioms.md` says what the Lifecycle Contract already implied: `cleanup()` reads
  every ctx key with `.get()` or `in`, because it also runs when `configure()` raised
  before returning, and a `[]` read there logs a `ContractViolation` beside the real
  Fail (bench finding F3, issue #152). The bench's `pihole_rack.py` cleanup follows it.
  Ty declined a ctx checkpoint for cleanup on issue #163 because it adds too much
  to the contracts. A later release may reconsider it.
- The gate is green again from a fresh venv, and the tree agrees with the October
  changes that turned it red. `make check` and `make typecheck` run pyright with the
  `bench` dependency group, so `gpiod` resolves for `bench/gpio_sim.py` and
  `bench/suites/gpio_lines.py` on every machine rather than only one that once ran a
  GPIO target. `.gitlab-ci.yml` is gone (2026-10-11), so the dormant `nightly-soak`
  schedule named in the #138 entries below no longer exists: the docs-site test now
  asserts there is no pipeline definition, and `STANDARDS.md` §6 and
  `tools/nightly_soak.py` no longer name the schedule. The README overhaul moved the
  docs-tree and station URLs and the example runs into `docs/getting-started.md`; the
  tests that pinned them follow. `docs/utilities.md` joins the site nav. The catalogue
  tests read both seed files, `seeded_suite.py` and `seeded_seams.py`, and the
  `no-input-fallback` seed no longer also trips `hilt/model-resolution-failure`,
  whose one seed is in `seeded_seams.py`. `uv.lock` takes urllib3 2.8.0, which the
  gate's audit requires for PYSEC-2026-4175/4176/4177; it reaches the tree only through
  `pip-audit`'s `requests` in the dev group.
- The executor's SIGKILL escalation is under test (issue #145). A host child that
  ignores SIGTERM is killed once the two-second grace runs out, and a second cancel
  landing inside that grace still kills and reaps it before the cancellation goes on;
  neither branch of `LocalExec._terminate` had executed under the gate before. The
  `src/hilt/executor.py` floor rises from 92.8 to 98.9. The probe behind these tests
  found the grandchild gap fixed under #146.
- The gate is the bench run, and the tree now says so (issue #138, Ty's ruling of
  2026-09-10 on #104: no CI, permanently). `STANDARDS.md` §1 and §6, the README, and
  the Makefile no longer name a pipeline: `make check` on the MR head is the gate, the
  reviewer runs it again before merging, and nothing arms auto-merge. `.gitlab-ci.yml`
  loses the `check` and `soak` jobs and the `nightly-soak` and `dependency-update`
  schedules; only the tag-only `pages` job remains, pending Ty's ruling on where the
  docs site is hosted. Both bench tools post without a pipeline: `tools/nightly_soak.py`
  takes the head sha from `git rev-parse`, defaults its API root and project id to this
  project (`GITLAB_API_V4_URL` / `GITLAB_PROJECT_ID` override), and names the bench
  host and `.soak/` directory as the night's record where it used to name a pipeline
  URL; `tools/dependency_update.py` carries the same defaults. New targets:
  `make nightly-record` (the soak, recorded on #68), `make deps-plan`, and
  `make deps-update`.
- Nothing hosts the docs site, a release is a branch, and the nightly is dormant
  (issue #138, Ty's rulings of 2026-09-11). GitLab renders `docs/` on `main`; a
  release is cut as `release/MAJOR.MINOR.PATCH` from the validated commit, where
  `make docs-release` commits the built site under `docs/site/` (`main` never carries
  it; `use_directory_urls: false` so a clone opens it from disk, `exclude_docs` keeps
  one build out of the next), the version tag sits on that branch head, and
  `make build` plus `uv publish` are bench steps of the release checklist. The
  tag-only `pages` job is gone with the Pages URL: README, `pyproject.toml`, and
  `mkdocs.yml` point at the tree, and the station label carries the rendered
  `docs/floor-technician.md`. `.gitlab-ci.yml` keeps one job, `nightly-soak`, the
  bench driver behind a pipeline schedule that stays switched off (no pipeline
  minutes to spend); until a schedule runs again the Phase 6 exit is one recorded
  bench soak green on the release candidate head, posted to #68, in place of
  fourteen consecutive nights.
- The parent owns the route (issue #137, Ty's ruling of 2026-09-10, signed
  2026-09-11). A route is owned by the node whose `configure()` declared it with
  `use_shell` and is inherited by every node it composes until a descendant declares
  `inherit=False`; a device class never takes a routing argument. A gateway is a
  parent whose `configure()` opens the hop and whose `build_suite()` composes the
  devices behind it, and its hop closes in its own teardown after every child's. A
  gateway that cannot come up Fails in its own configure slot and the children it
  never composed stay pending. `examples/networked_device.py` is rebuilt on this
  shape: `DutDevice(name, mac, firmware_version)` has no routing surface, and
  `hilt run ...::Gateway` runs the same DUT class through the hop. The Exec
  Routing Contract, the Time Budget Contract, and the idioms say so; the #115
  ruling (owned hops outlive the post-cleanup survey) now describes the only kind
  of hop there is.
- The lifecycle seam inside the framework (issue #126, Ty's ruling of 2026-09-10,
  raised by the #109 sweep): the half of `TestUtils` that `base.py` drives, the run
  bracket, the context phases, transport teardown, timeline ownership, measurement
  sealing, and router inheritance, now lives on a package-internal `NodeRuntime` the
  lifecycle reaches through `node_runtime(utils)` by plain names; `TestUtils` holds
  one and reads its state on the author's behalf. Thirty-five `reportPrivateUsage`
  suppressions in `base.py` are gone. No public name, signature, or behavior changed.

- `use_shell` declares this node's exec route only while `configure()` is running:
  a declaring call (`host`, `via`, `inherit=False`, `propagate=False`) from a test
  method, `cleanup`, a survey, or an audit raises `ContractViolation` before the
  router is touched, so the `exec routing:` line written after `configure` is the
  route every command of the node ran under. The bare `use_shell()` read and
  `get_shell` are unchanged. The Exec Routing Contract now states the window, what a
  second declaration inside `configure` means, and who owns an opened shell
  (issue #76).
- The nightly soak draws and records a fresh Hypothesis seed for each pytest run,
  extending generated composition coverage while retaining a replay command in every
  run log. The ordinary gate and eight-run race soak keep their fixed seed
  (follow-up to [!102](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/102)).
- The pi-hole dogfood example reads the Pi-hole v6 log layout (`FTL.log` and
  `webserver.log` under `/var/log/pihole/`), schedules its survey from
  `post-configure` onward behind an `exec_route` guard so no tail runs on the test
  host, carries each claim's reading on the verdict, and Fails on an unreadable
  kernel log instead of passing on its empty output. Every example under `examples/`
  now carries teaching comments that give the reasoning behind each pattern.
- **Evidence travels with the verdict (issue #118).** `PASS` is callable: `return PASS({...})`
  carries a leaf's readings, `TestFailure(..., evidence=...)` carries them on the fail
  path, and `@evidence(...)` declares what a pass must carry; a pass without its declared
  evidence is a `ContractViolation`, never a green run. `utils.ctx` is read-only once
  `configure()` returns, so inputs come in through configure and readings go out with
  the verdict. A leaf's `run_data` is the ctx view plus its evidence; every summary-tree
  node carries `evidence` and `evidence_declared` (additive under format version 1).
  `Verdict` is a public class, `EvidenceViolation` names the three evidence breaks, the
  snapshot helpers moved from `hilt.evidence` to `hilt.run_data`, and `hilt-check`
  gained `hilt/evidence-fulfilled` while `hilt/ctx-provenance` now flags every ctx
  write. `ArpResolver.reacquire` returns the new address instead of writing ctx.

- A node halted by an integration hook now finishes its abort — hard close, paired
  `after_each`, sealed Aborted result — even when a parallel sibling's cancellation lands
  mid-close. The started row an integrator wrote in `before_each` was being left open when
  the throwing node had a live sibling; the sequence shapes under test never raced one
  (issue #117).
- The Inspector `type` discriminator speaks the composition vocabulary: `suite`, `test`,
  `parallel`, `sequence` replace `test-suite`, `test-case`, `test-group`,
  `test-sequence`, and the `NodeType` members are `SUITE`, `TEST`, `PARALLEL`,
  `SEQUENCE`. Changed in place under result `format_version` 1 by ruling: no consumer
  exists before 1.0.0, so no version roll (issue #111).
- A shell a node opened with `use_shell` / `get_shell` now stays connected through that
  node's post-cleanup survey and closes after it, before the via lease is released. It
  used to close inside cleanup, so a post-cleanup survey on a self-owned hop settled
  `remote interface is not connected` and recorded an empty artifact while the same
  survey on an inherited via hop read the device (issue #115).
- The five locally executable examples run through `hilt run`: their constructor
  parameters carry the lesson's values as defaults, and the standalone wrapper classes
  and `__main__` blocks are gone (issue #73). The SSH-backed examples initially kept
  theirs; those targets now resolve from `utils.env` in `configure()`, and the
  SSH examples also use `hilt run`. Missing target configuration produces a
  modeled Fail naming the variable to set (issue #113,
  [!105](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/105)).
- A `[]` read of a `utils.ctx` key that `configure()` did not provide raises
  `ContractViolation` ("context insufficient") naming the test and the key, instead of a
  bare `KeyError`; `get`, `in`, and `setdefault` are unchanged. `TestUtils(ctx=...)` now
  copies the seed into the run's context rather than adopting the dict (issue #112).
- Composition vocabulary settled as `self.test`, `self.sequence`, `self.parallel`;
  `self.case` and `self.group` removed outright, and `hilt-check` gained
  `hilt/retired-names` to point at the replacement (issue #110).
- Per-node time budgets: `fail_after` and `abort_after` on any node, subtree-bound and
  tighten-only (issues #59, #60,
  [!81](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/81)).
- `configure()` accepts a `Mapping[str, Any]` return annotation so suite-local
  `TypedDict` overrides type-check; runtime context remains a mutable dict
  ([!68](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/68)).
- Author-facing framework errors name the violated contract and the concrete fix,
  including missing verdicts, malformed composition, and finalization timeouts
  (issue #80, [!103](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/103)).

### Fixed

- `hilt/model-resolution-failure` and `hilt/no-verdict-in-cleanup` agree on
  `cleanup()` (bench finding F4, issue #153). The first demanded a `try` whose handler
  raises `TestFailure` around every awaited `request()` / `resolve()` / `reacquire()`; the
  second forbids that raise in `cleanup()`, so no teardown could satisfy both. In
  `cleanup()`, and helpers nested in it, the resolution rule now asks for a handler that
  raises nothing and logs the miss, which is what the Lifecycle Contract's "must not
  throw" already required: an escaping exception there is swallowed and skips the rest of
  the teardown.
- `SerialInterface.exec` takes a turn (issue #150, the console's F13). `parallel` leaves
  under a `use_serial` route ran their commands on one console at the same moment, so the
  second caller's read collided with the first's: `utils.exec` raised
  `asyncio.StreamReader`'s `RuntimeError` through the node, a false `ContractViolation`
  beside a false `"prompt timeout"` on a healthy board. Concurrent `exec` calls now queue
  in call order on one lock; `prompt_timeout` bounds only a command's own wait for the
  prompt, and one still queued when `cancel_in_flight` or `disconnect` lands never reaches
  the wire and settles `"transport closed"`. The halt takes no turn. `docs/hil/serial.md`
  records the Serial Turn Contract and the cost particular to a console: queued leaves
  share one shell's state. `SerialConnector` now names the hop it refused and the
  `inherit=False` escape, as `SshConnector` does.
- `SerialInterface.connect()` prompts the console instead of only listening (bench
  finding F1, issue #139). A console that printed its prompt before the port opened
  never printed another, so `configure()` timed out. Once the wire is open the
  transport now writes one carriage return before the first expect. After the shell
  prompt resolves, it drains the line until the wire has been quiet for 0.2 s, bounded
  at 2 s, so the second prompt that the carriage return earned is not what the first
  `exec` matches. The transport now writes to the DUT on connect: a console at a
  bootloader countdown takes the carriage return as the key that stops autoboot, and
  a half-typed line runs. The signed Serial Prompt Contract in `docs/hil/serial.md`
  does not yet say so; that amendment waits on issue #149.
- `CoapInterface` speaks RFC 7959 block-wise transfer (bench finding F15, issue #139).
  A request body larger than 1024 bytes came back 2.04 and short. It now goes out as
  Block1 blocks, and a 2.31 naming a smaller block size shrinks the rest of the
  transfer. A Block2 response is fetched to the end and handed over whole. Beneath
  that was a second fault: the option decoder never consumed the extension bytes of
  the 13 and 14 delta and length forms, so any option numbered 13 or higher misplaced
  the payload marker.
- `SshInterface` password auth no longer scans `~/.ssh`: the password path passed
  `client_keys=[]`, which asyncssh reads as "load the default key files", so every
  connect loaded and validated whatever keys the test host held (about 0.2s for a
  4096-bit RSA key) and offered credentials the provenance line never named. It now
  passes `client_keys=None`. Found through the 70-DUT operator-interrupt self-test,
  which had hung on hosts with a large RSA key since the key appeared: the slow
  connects outran the rendezvous and the in-process sshd's `aclose()` then waited on
  sessions nobody would close. The loopback sshd now aborts live sessions on close and
  the test cancels its rack on a failed rendezvous, so a timeout reports instead of
  parking.
- Abort now reaches a grandchild that ignores SIGTERM (issue #146). `LocalExec`
  measured its two-second grace against the direct child alone; under dash a compound
  command (`a; b`, `a && b`, a pipe) keeps the shell as that child, the shell dies on
  SIGTERM at once, and a grandchild that ignores the signal kept the pipes open, so the
  abort never escalated and `run()` waited out the orphan's whole lifetime (30.01 s in
  the probe). The grace is now measured against the process group: SIGTERM at once,
  SIGKILL to every survivor when the grace expires, and the group is waited for after
  the kill for a bounded settle so an orphan zombie under a reaper that never collects
  it cannot hold a run open. Local exec only; the contract text and the
  `cancel_in_flight()` surface are unchanged.
- The Inspector's Re-Run tab no longer shows a verdict on a node above the one that
  was pressed. Re-running a single leaf runs its ancestors' lifecycle and rolls their
  state up over that one child, so a group whose other child failed in production came
  back Pass and carried the pass to the root, hiding the failure the archive still
  held. Those nodes now read **partly re-run**; their fresh chronology stays readable,
  and the production verdict stays on the Inspect tab (issue #141).
- `tools/attribution_check.py` fails closed (issue #151, follow-up to !182). The range
  scan in `make check` skipped every `#` line as editor commentary, but a recorded
  message has none: `git commit -m` keeps a `#` line as written, so an attribution
  committed with `--no-verify` passed the gate built to catch it. The scan now reads
  every recorded line. The hook cuts its buffer the way git's default cleanup does,
  dropping `#` commentary and everything below the `commit -v` scissors line, so a staged
  diff that names an assistant no longer refuses the commit.

### Security

- Upgrade the locked `certifi` pin to `2026.10.19` to clear `PYSEC-2026-4320`,
  found by the required dependency audit; landed standalone in !195.
- Upgrade the locked `black` pin to `26.10.1` to clear `CVE-2026-114134`, found by the
  required dependency audit. `black` arrives only through the `python-lsp-server`
  development tool; the bump landed standalone so `main` did not stay red.
- Upgrade the locked `filelock` pin to `4.2.4` to clear `CVE-2026-112907`,
  `CVE-2026-112913`, and `CVE-2026-112940`, found by the required dependency audit.
  `filelock` arrives only through `pip-audit`'s own cache (`cachecontrol[filecache]`), so
  the major-version step touches the audit tool and nothing HILT ships; the bump landed
  standalone so `main` did not stay red.
- Optional `env_allow` / `env_deny` filtering of the published environment snapshot;
  SSH credential containment tests pin that password and private-key values do not
  escape into logs, results, or other evidence
  ([!51](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/51),
  [!82](https://gitlab.com/Tyler-Meador/HILT/-/merge_requests/82)).

### Removed

- `via=` on the `TestComponent` constructor, with the framework-owned via lifecycle
  behind it: `run_configure_only`, `run_cleanup_only`, the via lease count, and the
  adoption of a via's failure into the consumer's configure slot (issue #137). The
  only `via` left is the tunnel argument to `use_shell` / `get_shell`, declared
  inside `configure()` by the node that owns the route. Pre-1.0: no deprecation
  period; the `tests/test_via.py` suite is replaced by `tests/test_parent_route.py`.
- `self.case` and `self.group` (issue #110). Pre-1.0: no deprecation period.
