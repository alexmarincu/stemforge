"""Integration (slow): the CPU torch + Demucs API import gate.

The released ``demucs==4.1.0`` omits numpy on Linux and Windows, so
``from demucs.api import Separator`` fails on a clean install. This test catches
that release blocker in seconds, without weights and without network. Imports
are inside the test function on purpose: importing torch at module scope would
run on collection and would make a lightweight environment fail the whole file.
"""

from __future__ import annotations

import importlib.util

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.slow]


def test_demucs_api_imports_on_the_pinned_cpu_stack() -> None:
    import demucs
    import numpy
    import torch
    from demucs.api import Separator

    assert torch.__version__.endswith("+cpu"), torch.__version__
    assert demucs.__version__ == "4.1.0"
    assert numpy.__version__.startswith("2.")
    assert callable(Separator)
    assert importlib.util.find_spec("torchaudio") is None, (
        "torchaudio is not part of the bundle; do not add it as a dependency"
    )


def test_a_verified_local_bag_loads_without_the_hub() -> None:
    """A pinned model set loads from local files when a test home supplies one.

    The suite redirects ``STEMFORGE_HOME`` to a temporary directory, so this
    check reads an explicit ``STEMFORGE_TEST_MODEL_ROOT`` portable home instead.
    Nightly can point it at the home its install step populated; without one the
    test is skipped rather than downloading.
    """
    import os

    from demucs.apply import BagOfModels
    from demucs.hf import load_safetensors_model

    from stemforge.models import ModelStore, load_spec
    from stemforge.platform.paths import AppPaths
    from stemforge.workers.separation import _bag_weights

    root = os.environ.get("STEMFORGE_TEST_MODEL_ROOT")
    if not root:
        pytest.skip("STEMFORGE_TEST_MODEL_ROOT is not set")
    paths = AppPaths.for_home(root)
    loaded = False
    for name in ("htdemucs", "htdemucs_ft", "htdemucs_6s"):
        spec = load_spec(name)
        store = ModelStore(paths, spec=spec)
        if not store.is_installed():
            continue
        loaded = True
        models = [load_safetensors_model(store.path(file)) for file in spec.files]
        sources = tuple(models[0].sources)
        assert set(sources) == set(spec.stems)
        weights = _bag_weights(sources, tuple(file.stem or "" for file in spec.files))
        bag = BagOfModels(models, weights, segment=None)
        assert set(bag.sources) == set(spec.stems)
        assert bag.max_allowed_segment > 0
    if not loaded:
        pytest.skip("no pinned model set is installed in the supplied home")


def test_no_weights_are_committed() -> None:
    """ADR 0009: weights are downloaded, never committed or bundled."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    for directory in ("src", "packaging", "tests"):
        assert not list((root / directory).rglob("*.safetensors")), directory
