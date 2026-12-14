"""Register a one-shot, lazy Daft loader in the dedicated runtime environment."""
import sys


class _DaftImport:
    def find_spec(self, fullname, path=None, target=None):
        if fullname != "daft":
            return None
        from importlib.machinery import PathFinder

        sys.meta_path.remove(self)
        spec = PathFinder.find_spec(fullname, path)
        if spec is None or not hasattr(spec.loader, "exec_module"):
            return None
        execute = spec.loader.exec_module

        def load(module):
            execute(module)
            try:
                from ad_daft_plan import install
                install(module)
            except Exception as exc:
                import warnings
                warnings.warn(f"Daft optimizer disabled: {exc}", RuntimeWarning)

        spec.loader.exec_module = load
        return spec


if "daft" not in sys.modules:
    sys.meta_path.insert(0, _DaftImport())
