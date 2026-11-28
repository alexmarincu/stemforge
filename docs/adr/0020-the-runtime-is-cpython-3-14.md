---
status: accepted
---

# The runtime is CPython 3.14

StemForge ships exactly one CPython minor: 3.14. The frozen Bundles embed it, `requires-python` names it as `>=3.14,<3.15`, and every CI, bundle, and release workflow pins `3.14`. A wider range would promise a runtime no Bundle ships and let the licence tree name an interpreter the pin excludes.

**Why 3.14 and not 3.15.** 3.15 is newer, but the shipped dependency set cannot yet follow it. `sphn 0.2.1` publishes cp314 wheels and only a source archive for 3.15, which would put a Rust toolchain in every build. PyGObject is the Linux bridge to the host GTK/WebKit stack: the 3.50 series is the last that builds against Ubuntu 22.04's girepository 1.0, and 3.50.2 is the line probed on 3.14, where it builds and imports from sdist with no patches. PyGObject 3.52+ requires girepository 2.0, so taking it would also move the Bundle's base image; that is a separate decision, not a runtime bump.

**Free-threading is rejected.** Separation runs in a subprocess worker, pitch shifting is the vendored Rubber Band CLI, and export is FFmpeg, so the GIL is not the bottleneck. A free-threaded 3.14t build adds a cp314t ABI and packaging work — PyInstaller has no explicit free-threaded support in 6.22.3, and PyGObject and pycairo are source builds — with no expected UI gain. Profiling that shows GIL contention is the condition for revisiting it.

**Consequences.** The lock is interpreter-only: a runtime bump changes `requires-python`, markers, and wheel tags, never a package version. The generated CPython and PyGObject notices derive the minor from `requires-python`, and a licensing test rejects drift. Both frozen Bundles must pass `--self-test`, `--smoke-test`, and the real decode/pitch/export `--smoke-pipeline` before the pin merges; the separation smoke runs where the weights are installed. A future minor gets its own decision record rather than turning this one into a "latest Python" policy. Python 3.13 is no longer supported.

**Considered options:** staying on 3.13 (rejected — the source development host and the frozen build would keep using different interpreters, so the shipped runtime is never the one developers run); supporting 3.13 and 3.14 together (rejected — two locks, two bundle matrices, and no user-visible feature); moving to 3.15 (deferred for the `sphn` wheel and PyGObject reasons above); the free-threaded 3.14t build (rejected above); and moving the Linux base to Ubuntu 24.04 in the same change (rejected — it forces girepository 2.0 and a PyGObject series change, which the Bundle gate would then have to prove separately).
