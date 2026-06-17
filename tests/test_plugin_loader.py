from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import textwrap


PLUGIN_ROOT = Path(__file__).resolve().parents[1]


def test_plugin_init_loads_by_file_path_without_global_plugin_path() -> None:
    script = textwrap.dedent(
        f"""
        import importlib.util
        import sys
        from pathlib import Path

        plugin_root = Path({str(PLUGIN_ROOT)!r}).resolve()
        sys.path = [p for p in sys.path if Path(p or '.').resolve() != plugin_root]
        module_path = plugin_root / '__init__.py'
        spec = importlib.util.spec_from_file_location('claude_code_runtime_plugin_init_smoke', module_path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert callable(module.register)
        print('LOAD_OK')
        """
    )
    cp = subprocess.run(
        [sys.executable, "-c", script],
        cwd=PLUGIN_ROOT.parent,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )

    assert cp.returncode == 0, cp.stderr
    assert cp.stdout.strip() == "LOAD_OK"
