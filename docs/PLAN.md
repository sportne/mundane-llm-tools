# Mundane implementation plan

Use this file for open work and verification. Move completed milestones
and their test results to [HISTORY.md](HISTORY.md). The [specification](SPEC.md)
describes behavior and the [README](../README.md) covers daily use.

## Current work

Keep [filename-only operations](SPEC.md#directory-permissions) scoped
to readable directories. Avoid per-file authorization in listings, find
and status. Check each content request and write independently. Verify
with the [permission tests](../tests/test_access.py), [Git tests](../tests/test_git.py)
and [SSH tests](../tests/test_ssh.py). The [benchmark results](HISTORY.md#reduced-filename-checks)
compare both versions locally and over SSH. The [follow-up tests](HISTORY.md#git-permission-review-follow-up)
cover replaced directories and literal names in Git ignore checks.

## Open questions and verification gaps

- Defer batching large unstaged diffs on Windows. If the approved paths
  exceed the command-line limit, keep asking for a narrower scope.
- Keep branching, cross-session search and implicit resume on startup
  out of scope. Use `/clearctx` for a fresh session.
- Windows of 250k, 500k and 1M tokens were exercised on loopback. Verify
  summary quality and supported output limits on a provider serving those
  context sizes. Keep one rolling summary alongside original messages.
- Service tests use fixtures and dummy credentials. Live integrations
  remain unverified. See [the service tests](../tests/test_services.py) for
  the operations covered offline.

## Keep the code easy to follow

- Enforce [directory permissions](SPEC.md#directory-permissions) on
  contents sent to models and on every write. Trusted tools may inspect
  files internally. Paths may appear in activity output and traces.
- Use Python 3.11+, the standard library, Git and the system SSH client
  for SSH mode. Run from the checkout with `python -m mundane`. Keep turns
  and tool calls sequential.
- Start with ordinary functions, dataclasses, lists, and dictionaries.
  Keep one module per subject. Create files as each step needs them.
- Register tool instances by name in a plain dictionary for each command.
  Write out the lists, even if a few names repeat. A reader should be able
  to see exactly what review can do in one place.
- Share the conversation loop, permission checks, argument validation,
  and authenticated HTTP code. Keep endpoint paths and response parsing
  explicit in each service module. Revisit duplication when a second
  implementation shows exactly what should be shared.
- Put tests beside the work in `tests/`. Run
  `python -m unittest discover -s tests -v` after each step. Use temporary
  directories, real local Git repositories, and scripted HTTP responses.
  Tests may use loopback. No external network, running model or credentials
  are required.
