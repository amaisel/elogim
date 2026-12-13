# Archive

Planning notes kept for the record. They describe the project as it was when
each was written, not as it is now; the code, tests and
[DEPLOY.md](../../DEPLOY.md) are the current truth.

- [`PLAN.md`](PLAN.md): the original build plan, from before live ESPN data,
  the historical Elo backfill and kickoff locks existed. All of it has since
  shipped.
- [`2026-03-og-plan.md`](2026-03-og-plan.md): an earlier, phase-by-phase
  version of that plan. It used to sit in `og/`, the vendored copy of 538's
  repository, which made it look like 538's file; it is this project's own.
- [`superpowers/`](superpowers/): a design spec, an implementation plan and a
  follow-up list written with a coding agent for the preseason and simplified
  sign-in work (August 2026). The sign-in flow they describe (tap your name on
  a public roster) was later replaced by a typed name.
