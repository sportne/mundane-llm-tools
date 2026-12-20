# Mundane implementation plan

Use this file for open work and verification. Move completed milestones
and their test results to [HISTORY.md](HISTORY.md). The [specification](SPEC.md)
describes behavior and the [README](../README.md) covers daily use.

## Current work

The [compaction budget and evidence review](HISTORY.md#compaction-budget-and-evidence-review)
is complete. No implementation task is currently scheduled.

## Open questions and verification gaps

- Consider automatically saving interactive chat history and exposing a
  read-only tool to retrieve evidence removed by compaction. Decide what
  to retain, how to scope retrieval to trusted sessions, how current
  directory permissions apply and how users can disable or delete history.
  Saving remains explicit with `/save` for now.
- Windows of 250k, 500k and 1M tokens were exercised on loopback. Verify
  summary quality and supported output limits on a provider serving those
  context sizes. Keep one rolling summary alongside original messages.
- A denied path supplied by a model can appear in activity output and
  traces. Decide whether to hide these arguments as well as withholding
  file contents. See [directory permissions](SPEC.md#directory-permissions).
- Service tests use fixtures and dummy credentials. Live integrations
  remain unverified. See [the service tests](../tests/test_services.py) for
  the operations covered offline.

## Keep the code easy to follow

- Use Python 3.11+, the standard library, and the Git executable. Run from
  the checkout with `python -m mundane`. Keep turns and tool calls sequential.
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
