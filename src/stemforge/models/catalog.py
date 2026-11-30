"""Every pinned Separation model, resolved to one spec and one store each.

The lock file is the only catalogue: a model exists because the pin names it.
Each model owns its weight directory and install marker, so a status, install,
or verification for one model never opens another model's files. The catalog
keeps the pin's order, which is the order the card and About present.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final

from stemforge.models.spec import MODEL_NAME, ModelSpec, load_specs
from stemforge.models.store import ModelStatus, ModelStore
from stemforge.platform.paths import AppPaths

__all__ = [
    "SELECTABLE_MODEL_NAMES",
    "SLOW_MODEL_NAMES",
    "ModelCatalog",
]

# The selector lists every pinned model. Consumers read each artifact's own
# Stem set, so adding a model is a pin and a loader, not a new role branch.
SELECTABLE_MODEL_NAMES: Final = ("htdemucs", "htdemucs_ft", "htdemucs_6s")
SLOW_MODEL_NAMES: Final = frozenset({"htdemucs_ft"})


class ModelCatalog:
    """The pinned models in order, with a per-model store and cheap status."""

    def __init__(
        self,
        paths: AppPaths,
        *,
        specs: Sequence[ModelSpec] | None = None,
        stores: Mapping[str, ModelStore] | None = None,
    ) -> None:
        resolved = tuple(load_specs() if specs is None else specs)
        if not resolved:
            raise ValueError("the model catalog must contain at least one model")
        names = [spec.name for spec in resolved]
        if len(set(names)) != len(names):
            raise ValueError("the model catalog has a duplicate model name")
        self._paths = paths
        self._specs = resolved
        self._by_name = {spec.name: spec for spec in resolved}
        overrides = dict(stores or {})
        unknown = set(overrides) - set(self._by_name)
        if unknown:
            raise ValueError(f"model store overrides an unlisted model: {sorted(unknown)}")
        for name, store in overrides.items():
            if store.spec.name != name:
                raise ValueError(f"store for {name} pins {store.spec.name}")
        self._stores = {
            spec.name: overrides.get(spec.name) or ModelStore(paths, spec=spec) for spec in resolved
        }

    @property
    def paths(self) -> AppPaths:
        return self._paths

    @property
    def specs(self) -> tuple[ModelSpec, ...]:
        """Every pinned model record in pin order."""
        return self._specs

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(spec.name for spec in self._specs)

    @property
    def default_name(self) -> str:
        """Standard when the pin has it; otherwise the pin's first model."""
        return MODEL_NAME if MODEL_NAME in self._by_name else self._specs[0].name

    def has(self, name: str) -> bool:
        return name in self._by_name

    def spec(self, name: str) -> ModelSpec:
        """One model's pinned record; an unknown name is a caller defect."""
        try:
            return self._by_name[name]
        except KeyError:
            raise ValueError(f"unknown separation model: {name}") from None

    def store(self, name: str) -> ModelStore:
        """The model's durable store; the catalog owns exactly one per model."""
        self.spec(name)
        return self._stores[name]

    def status(self, name: str) -> ModelStatus:
        return self.store(name).status()

    def statuses(self) -> tuple[ModelStatus, ...]:
        return tuple(self.status(name) for name in self.names)
