"""
Shared drop-in plugin module & package loader with atomic registration staging (AGENTS.md Rules 8 & 9).

Handles both single `.py` files and multi-file package directories (`<pkg>/__init__.py`)
with full support for:
  - Relative imports inside package directories (`from .impl import MyAdapter`)
  - Nested subpackages inside drop-in directories
  - Auto-discovery of re-exported classes defined in submodules of the same drop-in package
  - Atomic staging & rollback of registry mutations so partially failed extensions never leak
    half-registered plugins into live registries
  - Clean `sys.modules` cleanup before reload & rollback on load failure (fault isolation)
"""
from __future__ import annotations

from contextlib import contextmanager
import importlib
import importlib.util
import inspect
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Callable


def discover_dropin_entries(plugins_dir: Path) -> list[tuple[str, Path]]:
    """
    Return `(entry_key, target_file)` pairs for all loadable `.py` files and
    package directories (`<dir>/__init__.py`) directly inside `plugins_dir`.
    """
    if not plugins_dir.is_dir():
        return []
    entries: list[tuple[str, Path]] = []
    for entry in sorted(plugins_dir.iterdir()):
        if entry.name.startswith("_") or entry.name.startswith("."):
            continue
        if entry.is_file() and entry.suffix == ".py":
            entries.append((entry.stem, entry))
        elif entry.is_dir() and (entry / "__init__.py").is_file():
            entries.append((entry.name, entry / "__init__.py"))
    return entries


def purge_module_tree(module_name: str) -> None:
    """Remove `module_name` and all `module_name.*` submodules from `sys.modules`."""
    prefix = f"{module_name}."
    for key in [k for k in list(sys.modules.keys()) if k == module_name or k.startswith(prefix)]:
        sys.modules.pop(key, None)


def load_dropin_module(module_name: str, file_path: Path) -> ModuleType | None:
    """
    Load a drop-in Python file or package `__init__.py` as `module_name`.

    - For packages (`file_path.name == "__init__.py"`), passes `submodule_search_locations`
      so relative imports (`from .impl import Source`) resolve cleanly.
    - Registers the module in `sys.modules` before `exec_module` and rolls back any
      partially loaded submodules on error so broken plugins remain isolated.
    """
    is_package = file_path.name == "__init__.py"
    submodule_locations = [str(file_path.parent)] if is_package else None

    purge_module_tree(module_name)
    importlib.invalidate_caches()

    spec = importlib.util.spec_from_file_location(
        module_name,
        str(file_path),
        submodule_search_locations=submodule_locations,
    )
    if spec is None or spec.loader is None:
        return None

    module = importlib.util.module_from_spec(spec)
    if is_package:
        module.__path__ = [str(file_path.parent)]  # type: ignore[attr-defined]
        module.__package__ = module_name

    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        purge_module_tree(module_name)
        raise
    return module


def is_class_from_loaded_module(member: object, module_name: str, base_cls: type) -> bool:
    """
    Return True if `member` is a concrete subclass of `base_cls` defined in `module_name`
    or any submodule (`module_name.*`) of that loaded drop-in package.
    """
    if not (inspect.isclass(member) and issubclass(member, base_cls) and member is not base_cls):
        return False
    if inspect.isabstract(member):
        return False
    mod = getattr(member, "__module__", "") or ""
    return mod == module_name or mod.startswith(f"{module_name}.")


class StagingRegistryProxy:
    """
    Staging wrapper passed to plugin `register(registry)` hooks so registrations are validated
    immediately but only published to the target registry once the entire extension succeeds (IN-01a).
    """

    def __init__(
        self,
        commit_fn: Callable[..., Any],
        validate_fn: Callable[..., Any] | None = None,
    ) -> None:
        self._commit_fn = commit_fn
        self._validate_fn = validate_fn
        self._staged: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def register(self, *args: Any, **kwargs: Any) -> None:
        if self._validate_fn is not None:
            self._validate_fn(*args, **kwargs)
        self._staged.append((args, kwargs))

    def commit(self) -> None:
        for args, kwargs in self._staged:
            self._commit_fn(*args, **kwargs)
        self._staged.clear()

    def discard(self) -> None:
        self._staged.clear()


@contextmanager
def atomic_registry_transaction(target_map: dict[Any, Any]):
    """
    Snapshot `target_map` before loading a single extension unit (drop-in module or entry point).
    If any exception occurs during import, hook execution, or auto-discovery, restore `target_map`
    to its exact prior state so zero partial registrations remain visible (IN-01a).
    """
    snapshot = dict(target_map)
    try:
        yield
    except Exception:
        target_map.clear()
        target_map.update(snapshot)
        raise
