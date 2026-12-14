# HILT

HILT (Hardware-In-the-Loop Testing) is Python HIL testing with a pit of success:
composable tests, guardrails that make a bad test hard to write, and an
engine that won't let an unhandled failure pass silently. A Floor Technician
categorizes a failure and
starts the right recovery protocol without reading suite source; a developer
writes the suite that makes that possible.

- **Floor technicians:** the station page is the
  [Floor Technician guide](floor-technician.md). That is the URL that belongs
  on a station label.
- **Suite authors:** start with [getting started](getting-started.md), then the
  [overview](overview.md), the [lifecycle](lifecycle.md), [idioms](idioms.md), and
  [contracts](contracts.md).
- **Public surface:** [API stability](api-stability.md) is the policy;
  the [API reference](api.md) is generated from the public names' docstrings.
  A station on 1.1.0 reads [upgrading to 2.0.0](upgrading-2.0.md) before the
  upgrade.
- **Inspector contributors:** the [target specification](inspector.md) carries the
  terminal workflow that `hilt inspect` opens.

Build this site locally with `make docs`, or run `make docs-serve` to read it in a
browser while you edit. The header toggle switches between light and dark. A broken
cross-reference fails the
gate. Nothing hosts it: GitLab renders every page from `docs/` on `main`, and a
release branch carries the built site under `docs/site/` (`make docs-release`) so a
station can open it from a clone without a network (#138).
