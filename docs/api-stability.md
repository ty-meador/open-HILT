# API Stability

1.0.0 is a promise. This document states what the promise covers, how version numbers
carry it, how a name leaves the surface, and where every change is announced. The
developer reads it to know which names are safe to build a station on and how much
warning a change carries. Suites written for 1.0 keep running on every 1.x, so the
Floor Technician's stations do not break on an upgrade.

The self-tests hold the framework to this document (`tests/test_public_surface.py`):
the reference table below and `hilt.__all__` must name the same set, every example
and every documented code block imports only that set from the package root, and
`hilt.__version__` reports the installed distribution.

## Migrating a suite to 2.0.0

| 1.x | 2.0.0 |
| --- | --- |
| `cleanup(self, utils)` | `cleanup(self, ctx, utils)` |
| `claim(self, utils, *args, **kwargs)` | `claim(self, ctx, utils, *args, **kwargs)` |
| Survey or audit `observe(self, utils)` | `observe(self, ctx, utils)` |
| Reachability claim `await arp.ping(utils)` | Call `await arp.ping(ctx, utils)` |
| Read `utils.ctx["rail"]` | Read `ctx["rail"]` |
| Register a session through a ctx write during setup | Call `utils.register_secret(session)` immediately after acquisition |

Setup takes `configure(self, utils)`. Its return supplies the instance’s context.
The utility accepts a string and masks subsequent records run-wide, including a failure
before setup returns. Returning a value under a declared redacted key still registers it.
Integration hooks retain their separate before/after context objects.

A declared `build_suite(self)` still builds from construction inputs. A suite can
now declare `build_suite(self, ctx: MyCtx)` to choose its procedure after setup.
`hilt/pure-build-suite` lets the declared form name a local and branch with `if` on
what `__init__` stored: the test reads attributes of `self` and literals only (#185).
The ctx form may also call a helper and branch on the snapshot. Every path through
either form returns a composition. A hardware-free preview walks only the declared form. See
[the idiom](idioms.md#the-procedure-comes-from-incoming-state-the-claim-set-comes-from-identity).
The snapshot contains this instance's setup return. Read entries as plain JSON
data. Lists and dictionaries come back as detached copies. An entry containing
a handle raises a named `ContractViolation` when read, including through mapping
helpers. Redacted entries retain their real values during composition. The node's
`ctx` in `result.json` records the keys as written and each value redacted, always
as the string `<REDACTED>`. The node timeline prints that object on its single
`build_suite ctx` line, masked like every other line. An optional lookup that takes a
default records the missing key on the line, not in `ctx`. Every run writes
result `format_version` 2, including
a declared-form suite, whose nodes carry `{}`. The 2.0.0 reader accepts only that
version. A version-1 `result.json` is an `unsupported-version` error that cites the
version; it is not read as a tree. Timeline and artifact envelopes stay at
`format_version` 1. See `docs/inspector-json.md`.

Every `summary_tree` node also carries `composition`: `"runtime"` on a ctx-form suite
that has not composed its children, as in a preview or after a setup that stopped
first, and `null` on every other node. The field is always present, like `ctx`. The
Inspector's Re-Run runs what the unit on the bench composes and draws a branch that
differs from the production run; it does not refuse one. See `docs/inspector.md`.

A run now composes the declared tree once before it starts, so a malformed
`build_suite(self)` reachable in that walk is refused before any hardware is touched: the
error leaves `run()` before the first `configure()`, no run directory is written, and
no `cleanup()` runs. In 1.x each component first composed after its own `configure()`,
and the same error arrived with the bench in use. A declared `build_suite` is therefore
called once more per run than before, ahead of its own `configure()`. One that can only
compose after its own setup, because it reads something `configure()` left behind,
raises at that first call and the run stops there; declare it as
`build_suite(self, ctx)` and read the value from `ctx`. That form is checked when it
composes, after its own `configure()` and before any of its tests run, together with
the declared components it composes (`docs/idioms.md`, When a Malformed Composition Is
Refused). A refusal there is a verdict and not an exception, because the bench is in
use: the suite settles Fail with `bug: true` and `result.json` is written. `hilt run`
reports a declaration refused before the run as a usage error, exit `3` with one error
line, where 1.x printed a traceback and exited `1`.

Callback parameter and return types may be imported under `if TYPE_CHECKING:`.
Every registration must accept the 2.0.0 call with the supplied arguments and refuse
the 1.x call with those same arguments. A 1.x callback that takes one framework
argument needs `ctx` as its first framework parameter. For an old readiness claim
such as `_ready(self, utils, confirmed=False)`, the services object would fill
`confirmed`. Write `def _ready(self, ctx, utils, *, confirmed=False)`.

Three 2.0.0 shapes can also bind both calls. Each raises `CallbackSignatureError`
at `self.test`, `use_survey`, or `use_audit`, or at class definition for `cleanup`.

| Ambiguous shape | Fix |
| --- | --- |
| Optional positional input, e.g. `self.test("rail", self._read, 5)` for `_read(self, ctx, utils, n=1)` | Pass `n` by keyword, as `self.test("rail", self._read, n=5)`, or declare it keyword-only. |
| Input landing in `*rest` | Replace `*rest` with a keyword-only input and pass it by keyword, as `def _read(self, ctx, utils, *, rest=())` and `self.test("rail", self._read, rest=(5,))`. |
| A decorator exposing only `(*args, **kwargs)` | Preserve the wrapped callback's signature with `functools.wraps`. |

## The public surface

**`hilt.__all__` is the public surface. Everything else is private.**

- A name is public if and only if it appears in `hilt.__all__`. Import it from
  `hilt`; the module a name is defined in is an implementation detail and may move
  without notice. `from hilt import TestComponent` is a promise; `from hilt.base
  import TestComponent` is not.
- The documented attributes, methods, parameters, and raised exceptions of a public
  name are part of the promise. "Documented" means named in this document, in
  `docs/contracts.md`, `docs/idioms.md`, `docs/inspector-json.md`,
  `docs/junit-xml.md`, or `docs/hilt-check.md`, or in the name's own docstring.
- A public object has no attribute of a private type. Every value a suite can read
  from a public object carries a public type, so the reader can follow every name back
  to its meaning. `ScopedLogger` is promised as its `logging.LoggerAdapter` base plus
  the documented `scope` and `bread_crumbs` additions.
- `hilt.__version__` is public: the installed distribution's version string.
- The invariants in `docs/contracts.md` are promises in their own right. A change that
  weakens one is a breaking change even when no name moves.
- The records the framework emits (`result.json`, `timeline.jsonl`, the point-in-time
  artifact envelope) are promised through their published JSON Schemas and
  `format_version`, under the policy in `docs/inspector-json.md`.
- Three environment variables are public configuration, and the framework reads no
  others: `HILT_ARTIFACT_ROOT`, the artifact root when `TestUtils` is given none;
  `environment=DEBUG`, which publishes every variable despite an `env_allow` or
  `env_deny` list and logs a warning saying so (`docs/inspector-json.md`); and
  `SSH_AUTH_SOCK`, the SSH agent `get_shell` and `use_shell` fall back to when no
  credential is given. The run environment as a whole is published as evidence under
  `env_allow` / `env_deny`, not read as configuration.
- The `hilt run` command line is public in two respects: its exit status contract
  (`0` Pass, `1` Fail, `2` Aborted, `3` usage error) and its `--json` record, which is
  the `result.json` record under the same `format_version` policy
  (`docs/hilt-run.md`). The `hilt.cli` module behind it is not.
- The `hilt new` command line is public in two respects: the files it writes (a
  gated-PASS suite and a matching self-test stub) and its exit status (`0` wrote the
  files, `3` usage error). The `hilt.scaffold` module behind it is not
  (`docs/hilt-new.md`).
- The `hilt inspect` command line is public in three respects: its selection rule
  (PATH is a run directory or its `result.json`; no PATH opens the most recently
  modified `result.json` under `HILT_ARTIFACT_ROOT`, default `artifacts/`), its
  exit status (`0` the Inspector was closed, `3` nothing to inspect, not a saved
  version-2 run, or a `--suite` that cannot be loaded), and the rule that the Re-Run
  tab executes only the suite the run recorded as `suite_target` or the one `--suite`
  names, never one derived from evidence. The screen behind it,
  `hilt.inspector_app`, and the re-run adapter, `hilt.inspector_rerun`, are not
  (`docs/inspector.md`).
- The `hilt-check` command line is public in two respects: its exit status contract
  and the rule codes it ships (`docs/hilt-check.md`). The Python API of the
  `hilt_check` package is not.

Private, with no promise attached:

- Any name beginning with an underscore, at any depth.
- Every submodule path. `hilt.lifecycle`, `hilt.routing`, `hilt.executor`,
  `hilt.timeline`, `hilt.mock`, and the rest are the framework's organs; the
  self-tests import from them, suites do not.
- Annotation-only aliases that appear in signatures but are not exported
  (`WaitPredicate`, `HaltReason`, `ExecFn`). They are documented by their expansion.
- Directory and file names beneath the artifact root. `TestComponent.log_path` and the
  `result` pointer in the timeline are the API; the layout that produces them is not.
- The transports, `RemoteInterface`, `SshInterface`, and `SerialInterface`. A suite
  author never constructs a transport: `TestUtils.use_shell` and `TestUtils.get_shell`
  open an SSH connection and hand back a `Shell`; `TestUtils.use_serial` and
  `TestUtils.get_serial` do the same for a console by device path, and their
  documented parameters are the promise the serial transport is reached through.
  Transport authors and the self-tests import `hilt.remote`, `hilt.ssh`, and
  `hilt.serial` directly; a transport contract for third parties is a design note
  of its own (issues #91, #93–#97).
- The Device API backends, `DeviceApiInterface`, `HttpInterface`, `CoapInterface`,
  and `MockDeviceApi`. A suite author never constructs one: `TestUtils.get_http`
  and `TestUtils.get_coap` open the session and hand back a `DeviceApi`. Self-tests
  import `hilt.device_api` directly.
- `hilt.junit.JunitXml`. The runner owns the reporter: `hilt run --junit PATH`
  is the promised way to a JUnit report. A harness adapter that imports
  `hilt.junit` directly does so without the promise, as `docs/junit-xml.md` says.
- The self-test fixtures, the loopback sshd, and `MockTransport`. A transport double
  for suite authors is a feature to be designed, not a side door into the test kit.

## Version numbers

The distribution version follows [Semantic Versioning 2.0.0](https://semver.org):
`MAJOR.MINOR.PATCH`.

**Before 1.0.0 (`0.y.z`)** nothing is promised. A name may be renamed or removed in any
release, without a deprecation period; the composition vocabulary ruling on issue #110
(`case` and `group` removed outright, a `hilt-check` rule naming the replacement) is
the precedent. Every such change still lands in `CHANGELOG.md` under the release that
makes it, so the trail exists before the promise does.

**From 1.0.0** a release bumps exactly one component:

| Component | Bumped when | Examples |
|---|---|---|
| **MAJOR** | A promise is broken. | A name leaves `__all__`; a documented parameter, attribute, or return type changes incompatibly; a contract in `docs/contracts.md` weakens; a `format_version` bumps; `requires-python` rises; a `hilt-check` rule code is removed or renamed. |
| **MINOR** | The surface grows or a deprecation is announced. | A new name in `__all__`; a new optional keyword parameter; a new call form of an existing method that leaves every existing call valid; a new field on a record within its `format_version`; a new `hilt-check` rule; a name marked deprecated. |
| **PATCH** | Behaviour is corrected without changing the surface. | A bug fix that brings behaviour in line with a documented contract; a dependency bump that changes nothing a suite can observe; documentation. |

Two consequences the developer can rely on:

- **A fix is not a break.** When a documented contract and the code disagree, the
  document is the promise and the code is the bug. Correcting it is a PATCH even if a
  suite depended on the wrong behaviour.
- **A `format_version` bump is a MAJOR.** The Inspector and the harness that read a
  station's records are part of the station. A new record version that an installed
  consumer refuses is a break, whatever the Python surface did.

Dependencies are private. `asyncssh` and anything else the framework imports may change
major version in a MINOR or PATCH release as long as nothing a suite can observe
changes; a dependency that becomes observable (a type in a public signature) becomes
part of the promise at that moment and is documented as such.

## Deprecation

A public name is never removed in the MAJOR line that introduced it. It is deprecated
first, and removed no sooner than the next MAJOR release and no sooner than two MINOR
releases after the deprecation was announced. Both conditions hold at once.

Announcing a deprecation is one MR that does all of the following:

1. **The old spelling keeps working**, with the documented behaviour, for the whole
   deprecation period.
2. **Calling it emits `DeprecationWarning`** through `warnings.warn` with
   `stacklevel=2`, so the warning points at the suite's line, not the framework's. The
   message names the replacement and the release that will remove the old spelling.
3. **The reference table marks it** with `Deprecated in x.y, removed in z.0` and the
   replacement, and the section that documents the name says the same.
4. **`CHANGELOG.md` records it** under *Deprecated* for the release that announces it,
   and under *Removed* for the release that removes it.
5. **`hilt-check` gains a rule** that flags the deprecated spelling and names the
   replacement, in the pattern of `hilt/retired-names`, so the finding reaches the
   developer's CI before it reaches a station log.

The developer sees the warning in the self-tests of their own suite (pytest surfaces
`DeprecationWarning` by default) and in `hilt-check` output; `hilt run` routes
Python warnings through the run log so the station's console carries the notice as
well.

A removal at the next MAJOR deletes the code and the rule, moves the table row to the
changelog's *Removed* list, and stops there: a removed name is not reused for something
else within the following MAJOR line.

## The changelog

`CHANGELOG.md` at the repository root follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/): an *Unreleased* section at
the top, one section per release below it, entries grouped under *Added*, *Changed*,
*Deprecated*, *Removed*, *Fixed*, and *Security*.

Every MR that changes a public name, a documented contract, a record format, or a
`hilt-check` rule adds its line to *Unreleased* in the same MR. A release renames
*Unreleased* to the version and date and opens a fresh *Unreleased* above it. The
changelog is the announcement; the GitLab issue is the ruling behind it.

## Changing the surface

A change to the public surface is a change to a promise, and the workflow in
`STANDARDS.md` section 7 applies: it is raised as an issue for Ty's sign-off before
its MR opens, stating how the change helps the developer help the Floor Technician.
The MR then updates `hilt.__all__`, the reference table below, the section that
documents the name, and `CHANGELOG.md` together. The public-surface self-test refuses
an MR that updates one without the others.

## Reference

Every name in `hilt.__all__`, what it is, and where its contract is written. *Kind*
is checked against the object by the self-tests.

| Name | Kind | What it is | Described in |
|---|---|---|---|
| `PASS` | constant | The verdict. `return PASS` passes with no evidence; `return PASS({...})` passes and carries the readings that prove it. | `docs/overview.md` (Why HILT Rejects "Pass by Default"), `docs/idioms.md` (Evidence Travels With the Verdict), `docs/contracts.md` (Terminal State Contract) |
| `AfterEachContext` | class | The narrow integration-hook context after a node settles: `BeforeEachContext` plus `result`. | `docs/idioms.md` (Integration Hooks), `docs/contracts.md` (Integration Hook Contract) |
| `AfterEachHook` | type alias | `Callable[[AfterEachContext], Awaitable[None]]`; the `after_each` parameter of `TestComponent.run`. | `docs/idioms.md` (Integration Hooks) |
| `ArpResolutionFailure` | class | `TestFailure` raised when the resolver cannot map a MAC address to an IP. | `docs/idioms.md` (ArpResolver — MAC to IP) |
| `ArpResolver` | class | Resolve a MAC address to an IP through the node's current exec route; `mac`, `resolve`, `reacquire`, `ping`. | `docs/idioms.md` (ArpResolver — MAC to IP, ArpResolver with Via-Routing) |
| `Artifact` | class | Immutable point-in-time evidence (`name`, `type`, `data`, `timestamp`) for `TestUtils.capture_artifact`. | `docs/idioms.md` (Point-in-Time Artifacts), `docs/inspector-json.md` |
| `BeforeEachContext` | class | The narrow integration-hook context before a node runs: `name`, `ancestor_names`, `bread_crumbs`, `logger`, `env`. | `docs/idioms.md` (Integration Hooks), `docs/contracts.md` (Integration Hook Contract) |
| `BeforeEachHook` | type alias | `Callable[[BeforeEachContext], Awaitable[None]]`; the `before_each` parameter of `TestComponent.run`. | `docs/idioms.md` (Integration Hooks) |
| `CoapCode` | class | Named CoAP response codes as dotted strings (`CONTENT` is `2.05`, `CHANGED` is `2.04`, `NOT_FOUND` is `4.04`). A CoAP `DeviceResponse.status` is one of these strings; `from_wire` renders a code byte the same way. | `docs/idioms.md` (Device API — CoAP/HTTP), signed `docs/hil/device-api.md` |
| `ContractViolation` | class | A developer bug: suite code did something the verdict contract forbids. Records as Fail with `bug: true`. | `docs/overview.md` (Failure Taxonomy), `docs/contracts.md` (Failure Taxonomy Contract) |
| `DeviceApi` | class | The session handle returned by `TestUtils.get_http` and `TestUtils.get_coap`; `request`, `scheme`, `base_url`. | `docs/idioms.md` (Device API — CoAP/HTTP), signed `docs/hil/device-api.md` |
| `DeviceApiOperationFailure` | class | `HiltError` raised when a device-API transfer does not complete. Not a DUT verdict; HTTP 4xx/5xx is data on `DeviceResponse`. | `docs/idioms.md` (Device API — CoAP/HTTP), signed `docs/hil/device-api.md` |
| `DeviceRequest` | class | One resource operation: `method`, `path`, `payload` bytes or keyword-only `json=`, `headers`, retry declaration, `evidence_headers`. | `docs/contracts.md` (Device API Contract), `docs/idioms.md` (Device API — CoAP/HTTP), signed `docs/hil/device-api.md` |
| `DeviceResponse` | class | What a transfer returned: `status`, `body` bytes, `headers`; `json()` and `parse(response_type="json" or "yaml")` decode explicitly. Status is data: an HTTP integer, or a CoAP dotted code (`2.05`). | `docs/contracts.md` (Device API Contract), `docs/idioms.md` (Device API — CoAP/HTTP), signed `docs/hil/device-api.md` |
| `EvidenceViolation` | class | `ContractViolation` raised by the child boundary when a verdict's evidence is not JSON, shadows a ctx key, or lacks a key `@evidence` declared; `key`. | `docs/idioms.md` (Evidence Travels With the Verdict), `docs/contracts.md` (Evidence Contract) |
| `ExecResult` | class | What a command produced: `stdout`, `stderr`, `exit_code`, `truncated`, `captured_bytes`. `exec` never throws. | `docs/contracts.md` (Utils Contract) |
| `ExternalIntegrationFailure` | class | A harness-level halt: an integration hook threw. Aborts the run. | `docs/overview.md` (Failure Taxonomy), `docs/contracts.md` (Integration Hook Contract) |
| `Failure` | type alias | The union of `TestFailure`, `ExternalIntegrationFailure`, `OperatorInterrupt`, and `MissingVerdict`; the type of `RunResult.failure`. | `docs/contracts.md` (Failure Taxonomy Contract) |
| `FrameworkContractViolation` | class | A framework bug: the second layer of the guard, unreachable by design. Exported so a log line can be followed. | `docs/contracts.md` (Failure Taxonomy Contract) |
| `HiltError` | class | Root of the framework's exception taxonomy. | `docs/contracts.md` (Failure Taxonomy Contract) |
| `JsonObject` | type alias | `dict[str, JsonValue]`; the shape of `run_data`, of a node's `evidence`, and of `Artifact.data`. | `docs/idioms.md` (run_data — Automatic Structured Evidence) |
| `Measurement` | class | One `utils.measure` call as recorded: `name`, `value`, `unit`, `limits`, `in_limits`, `timestamp`. Frozen; `in_limits` is evidence, never a verdict. `value` is `None` for a reading not taken, and such a reading is never inside its window. | `docs/measurements.md` (The call) |
| `MissingVerdict` | class | No verdict was produced: the test method returned something other than `PASS`. | `docs/overview.md` (Failure Taxonomy), `docs/contracts.md` (Terminal State Contract) |
| `NodeType` | class | `StrEnum` discriminator on `RunResult.type` and `SummaryTreeNode.type`: `SUITE`, `TEST`, `PARALLEL`, `SEQUENCE`; the wire values are fixed by the result schema. | `docs/inspector-json.md` (Version 2 result) |
| `OperatorInterrupt` | class | A harness-level halt: the operator interrupted the run. Aborts the run. | `docs/overview.md` (Failure Taxonomy), `docs/contracts.md` (Failure Taxonomy Contract) |
| `Phase` | class | Ordered `StrEnum` of the six survey dispatch points, `PRE_CONFIGURE` through `POST_CLEANUP`; the `phases=` selection of `use_survey` and the artifact-name prefix. | `docs/idioms.md` (Constructor-Only Hooks), `docs/contracts.md` (Evidence Contract) |
| `RunEnv` | class | The run environment on `TestUtils.env`: a read-only `Mapping[str, str]` plus `text`, `require`, `port`, `int`, and `float`, readers that Fail the run naming the bench variable to set. | `docs/idioms.md` (TestUtils Injection), `docs/hilt-run.md` (Selecting the suite) |
| `RunResult` | class | Self-contained evidence for one settled node: `state`, `failure`, `timeout`, `ancestor_names`, `bread_crumbs`, `summary_tree`, `env`, `run_data`, `to_json`. | `docs/idioms.md` (RunResult Navigation), `docs/inspector-json.md`, `docs/contracts.md` (Evidence Contract) |
| `RunSignal` | class | Read-only view of the halt signals affecting a node: `fired`, `reason`. `TestUtils.signal`. | `docs/idioms.md` (TestUtils Injection) |
| `ScopedLogger` | class | The per-node logger on `TestUtils.logger` and the hook contexts; a `logging.LoggerAdapter` with `scope` and `bread_crumbs`. | `docs/idioms.md` (Logging), `docs/contracts.md` (Evidence Contract) |
| `Shell` | class | The scoped exec handle returned by `TestUtils.use_shell`, `TestUtils.get_shell`, `TestUtils.use_serial`, and `TestUtils.get_serial`; the `via` argument to all four. | `docs/idioms.md` (SSH Device, SSH Tunneling), `docs/utilities.md` (Serial console), `docs/contracts.md` (Exec Routing Contract) |
| `Slot` | class | `StrEnum` of the lifecycle positions the framework calls suite code from; `RunResult.slot`. | `docs/inspector-json.md` (Version 2 result), `docs/contracts.md` (Lifecycle Contract) |
| `State` | class | `StrEnum` of the three terminal states, `PASS`, `FAIL`, `ABORTED`; `RunResult.state`. There is no fourth. | `docs/overview.md` (The Three Terminal States), `docs/contracts.md` (Terminal State Contract) |
| `SummaryTreeNode` | class | Plain recursive snapshot of the run tree on `RunResult.summary_tree`; `evidence`, `evidence_declared`, `to_json`. | `docs/inspector-json.md` (Summary tree) |
| `TestComponent` | class | The atom: a claim about hardware and the procedure that produces its evidence. `configure`, `build_suite`, `cleanup`, `run`, `main`, `test`, `sequence`, `parallel`, `use_survey`, `use_audit`, `name`, `log_path`, `run_data`, and the `redact_ctx` class attribute. `sequence` and `parallel` each have two call forms: `(children)` for the root of `build_suite()`, which takes the component's name, and `(name, children)`. Optionally parameterized as `TestComponent[CtxT]` to type the suite's own context; the bare name keeps today's meaning. | `docs/overview.md` (The Atom), `docs/idioms.md`, `docs/contracts.md` (Lifecycle Contract) |
| `TestFailure` | class | A verdict of Fail: the hardware did not meet the spec. The exception a test method raises; `evidence=` carries the readings taken before it failed. | `docs/overview.md` (Failure Taxonomy), `docs/contracts.md` (Failure Taxonomy Contract) |
| `TestUtils` | class | The scoped service object handed to every lifecycle method: `logger`, `register_secret`, `env`, `signal`, `artifact_root`, `exec_route`, `exec`, `wait_for`, `capture_artifact`, `get_arp_resolver`, `use_shell`, `get_shell`, `use_serial`, `get_serial`, `get_http`, `get_coap`, `measure`. | `docs/idioms.md` (TestUtils Injection), `docs/utilities.md` (Serial console), `docs/contracts.md` (Utils Contract) |
| `TimeoutEvidence` | class | Structured evidence when a time budget cut a subtree: `reason`, `declared`, `budget_seconds`, `elapsed_seconds`, `clock`; `RunResult.timeout`. | `docs/idioms.md` (Time Budgets), `docs/contracts.md` (Time Budget Contract) |
| `Verdict` | class | The return type of a test method: `PASS` or `PASS(evidence)`; `evidence`. Generic in the evidence shape, so `-> Verdict[MyEvidence]` lets pyright check the payload. | `docs/overview.md` (Why HILT Rejects "Pass by Default"), `docs/idioms.md` (Evidence Travels With the Verdict), `docs/hilt-check.md` (`hilt/unannotated-interface`) |
| `evidence` | function | Decorator naming the keys a test method's `PASS` must carry: `@evidence("k", ...)` or `@evidence(MyTypedDict)`. Static at class definition. | `docs/idioms.md` (Evidence Travels With the Verdict), `docs/hilt-check.md` (`hilt/evidence-fulfilled`, `hilt/evidence-shadows-ctx`) |
| `measure` | function | Package-root spelling of `utils.measure`, resolved to the node whose `configure()` or test method is running and refused outside one. `utils.measure` is the documented home. | `docs/measurements.md` (The package-root alias) |
