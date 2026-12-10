"""Scenario registry. `register` refuses a scenario without an id, operation, level, title or
without a method for every engine; `scenarios()` returns them in the order a session runs
them: reads, creates, updates, deletes; within an operation by level (bulk deletes last)."""

from dbbench.model import Engine, Level, Op
from dbbench.scenarios.base import Scenario

_REGISTRY: dict[str, type[Scenario]] = {}


def register(cls: type[Scenario]) -> type[Scenario]:
    for attribute in ("id", "op", "level", "title"):
        if not hasattr(cls, attribute):
            raise TypeError(f"{cls.__name__}: missing `{attribute}`")
    missing = [e.value for e in Engine if not callable(getattr(cls, e.value, None))]
    if missing:
        raise TypeError(f"{cls.id}: no method for {', '.join(missing)}")
    if cls.id in _REGISTRY:
        raise TypeError(f"{cls.id}: registered twice")
    _REGISTRY[cls.id] = cls
    return cls


def _order(cls: type[Scenario]) -> tuple:
    return list(Op).index(cls.op), list(Level).index(cls.level), cls.id


def scenarios(ids: list[str] | None = None) -> list[Scenario]:
    """Registered scenarios (or the given ids) in run order."""
    unknown = set(ids or []) - set(_REGISTRY)
    if unknown:
        raise KeyError(f"unknown scenarios: {', '.join(sorted(unknown))}")
    chosen = [_REGISTRY[i] for i in ids] if ids else list(_REGISTRY.values())
    return [cls() for cls in sorted(chosen, key=_order)]
