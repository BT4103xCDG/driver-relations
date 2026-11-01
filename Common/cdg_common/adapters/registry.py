"""Factory: get_client("fms_ins", mode="sim") returns the registered implementation.

Concrete classes register themselves (simulated ones in dr10.sim, real ones in a future connector package).
Pipelines call get_client() or receive clients from the composition root, they never import Sim* classes.
"""
from __future__ import annotations

from typing import Any, Callable

_REGISTRY: dict[tuple[str, str], Callable[..., Any]] = {}


def register(name: str, mode: str, factory: Callable[..., Any]) -> None:
    _REGISTRY[(name, mode)] = factory


def get_client(name: str, mode: str = "sim", **kwargs: Any) -> Any:
    try:
        factory = _REGISTRY[(name, mode)]
    except KeyError:
        known = sorted(f"{n}/{m}" for n, m in _REGISTRY)
        raise KeyError(f"no '{mode}' client registered for '{name}'. Registered: {known}") from None
    return factory(**kwargs)


def registered() -> list[tuple[str, str]]:
    return sorted(_REGISTRY)
