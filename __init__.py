"""Claude Code delegated-runtime Hermes plugin.

Hermes may load plugin directories by file path.  Keep this package initializer
independent of ambient ``sys.path`` by loading the sibling registration module
under a plugin-private name.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_PLUGIN_DIR = Path(__file__).resolve().parent


def _load_sibling(module_stem: str):
    module_name = f"claude_code_runtime_plugin_{module_stem}"
    if module_name in sys.modules:
        return sys.modules[module_name]
    module_path = _PLUGIN_DIR / f"{module_stem}.py"
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    inserted = False
    plugin_dir_text = str(_PLUGIN_DIR)
    if plugin_dir_text not in sys.path:
        sys.path.insert(0, plugin_dir_text)
        inserted = True
    try:
        spec.loader.exec_module(module)
    finally:
        if inserted:
            try:
                sys.path.remove(plugin_dir_text)
            except ValueError:  # pragma: no cover - defensive cleanup
                pass
    return module


register = _load_sibling("claude_code_runtime_plugin").register

__all__ = ["register"]
