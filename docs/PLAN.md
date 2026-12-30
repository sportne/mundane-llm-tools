# Mundane implementation plan

See the [specification](SPEC.md) for current behavior and the
[port reference](PORT.md) for migration decisions.

## Open questions and verification gaps

- [Concurrent browser chats](concurrent-chats.md) covers queued conversations
  and local parallel reads. Shared SSH concurrency and overlapping writes
  remain out of scope.
- [Tool ideas](tool-ideas.md) records the search context experiment and
  compares five potential additions with the tools we have today.

- Keep browser code, assets, tests and instructions
  under `mundane/browser/`. No core imports of that package, worker UI
  assets, third-party code, build step or external resources. Exercise
  the CLI without the package.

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
- Put tests beside the work in `tests/`. Use a [disposable workspace](development.md#disposable-workspaces)
  for tests, demos and benchmarks. Verify cleanup on success and interruption. Run
  `python -m unittest discover -s tests -v` after each step. Use temporary
  directories, real local Git repositories, and scripted HTTP responses.
  Tests may use loopback. No external network, running model or credentials
  are required.
