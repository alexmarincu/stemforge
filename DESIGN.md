# Warblekit Design System

The visual language of the Warblekit desktop shell: the palette, the type, the component patterns,
and the layout rules an agent needs before changing `src/warblekit/ui/`. This document mirrors the
shipped language; it is not a redesign brief.

`src/warblekit/ui/theme.py` is canonical. Every value in the chapters comes from there, from
`SHELL_CSS` in `src/warblekit/ui/page.py`, or from the component that owns the pattern. If the code
and this document disagree, the code is right and this document is stale. The token-table test in
`tests/unit/test_design_doc.py` keeps the palette and geometry that a test can check from drifting.

Scope is the app shell. The README and any future marketing page have their own visual language and
are out of scope. The screenshot layout rule in `CODING_STANDARDS.md` still applies: commit a
screenshot only when a repository file references it, place it in an `assets/` folder inside the
owning file's folder, and upload images used only in an issue or pull request to GitHub instead.
README product screenshots in root `assets/` are committed product assets; update them when a
shipped UI change makes them stale.

## Chapters

- [1. Visual Theme and Atmosphere](docs/design/01-visual-theme-and-atmosphere.md)
- [2. Colour Palette and Roles](docs/design/02-colour-palette-and-roles.md)
- [3. Typography Rules](docs/design/03-typography-rules.md)
- [4. Component Stylings](docs/design/04-component-stylings.md)
- [5. Layout Principles](docs/design/05-layout-principles.md)
- [6. Depth and Elevation](docs/design/06-depth-and-elevation.md)
- [7. Do's and Don'ts](docs/design/07-dos-and-donts.md)
- [8. Responsive Behaviour](docs/design/08-responsive-behaviour.md)
- [9. Agent Prompt Guide](docs/design/09-agent-prompt-guide.md)
- [10. Accessibility checklist](docs/design/10-accessibility-checklist.md)
