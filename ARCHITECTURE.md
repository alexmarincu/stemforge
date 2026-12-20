# StemForge architecture

StemForge is a desktop application that separates a Track into the Stems its
Separation model declares and one Instrumental, renders one Pitch and Speed pair in a
single Rubber Band pass that keeps Pitch's duration and Speed's pitch and formants, and
exports the result through a native save dialog. It runs entirely on the user's machine: a
NiceGUI page in a pywebview window, one serial Job queue, and a crash-isolated Demucs
worker.

This document describes the system as it is. The [README](README.md) tells the product
story, [`GLOSSARY.md`](GLOSSARY.md) defines the vocabulary, and [`docs/adr/`](docs/adr/)
records why each decision was made. When this guide and an ADR disagree about intent, the
ADR wins; when either disagrees with the code, the code wins.

## Contents

1. [Introduction and Goals](docs/architecture/01-introduction-and-goals.md)
2. [Constraints](docs/architecture/02-constraints.md)
3. [Context and Scope](docs/architecture/03-context-and-scope.md)
4. [Solution Strategy](docs/architecture/04-solution-strategy.md)
5. [Building Block View](docs/architecture/05-building-block-view.md)
6. [Runtime View](docs/architecture/06-runtime-view.md)
7. [Deployment View](docs/architecture/07-deployment-view.md)
8. [Crosscutting Concepts](docs/architecture/08-crosscutting-concepts.md)
9. [Architecture Decisions](docs/architecture/09-architecture-decisions.md)
10. [Quality Requirements](docs/architecture/10-quality-requirements.md)
11. [Risks and Technical Debt](docs/architecture/11-risks-and-technical-debt.md)
12. [Glossary](docs/architecture/12-glossary.md)
