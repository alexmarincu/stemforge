# 9. Agent Prompt Guide

[Design index](../../DESIGN.md)

Before adding or changing UI, work through this list:

1. Read `src/warblekit/ui/theme.py`, the relevant rules in `SHELL_CSS` in
   `src/warblekit/ui/page.py`, and the design pages linked from [`DESIGN.md`](../../DESIGN.md).
2. Reuse a token and an existing `sf-` pattern. Name the pattern in the change; do not invent a
   parallel class for the same job.
3. If a genuinely new token is needed, add it to the token block (`theme.TOKENS_CSS`) first and
   update the [token table](02-colour-palette-and-roles.md) in the same change. The token-table
   test compares the two.
4. Keep the compact geometry. Use `sf-control`, `sf-control--icon`, and `sf-control--primary`; do
   not reach for Quasar's `size=sm`.
5. Add or update a UI test under `tests/ui/` that pins the visible behaviour or the marker, not the
   CSS string.
6. Run `scripts/check.sh`; the design-doc test must pass.
7. If the change is visual, capture a screenshot for the pull-request description and upload it to
   GitHub; a screenshot that appears only in a pull request or issue is never committed. Commit a
   screenshot only when a repository file references it, in an `assets/` folder inside the owning
   file's folder; root `assets/` holds the README product screenshots, which are updated when a
   shipped UI change makes them stale. Keep one copy of a shared screenshot and link to it.
8. Walk the [accessibility checklist](10-accessibility-checklist.md) for every control you touched.
