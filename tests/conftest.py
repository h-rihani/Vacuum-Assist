"""Let the pure-Python tests run without Home Assistant installed.

The tested modules (job, predictor, map_utils, sanitize, const) don't use
Home Assistant, but importing them runs the package's __init__.py, which
does. Without Home Assistant, register the package without running it.
"""

import importlib.util
import sys
import types
from pathlib import Path

if importlib.util.find_spec("homeassistant") is None:
    root = Path(__file__).resolve().parent.parent / "custom_components"
    for name, path in (
        ("custom_components", root),
        ("custom_components.vacuum_assistant", root / "vacuum_assistant"),
    ):
        pkg = types.ModuleType(name)
        pkg.__path__ = [str(path)]
        sys.modules.setdefault(name, pkg)
