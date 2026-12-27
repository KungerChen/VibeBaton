"""Custom setuptools build_py hook: keep vibebaton._assets data-only."""
from setuptools.command.build_py import build_py


class BuildPy(build_py):
    """Prevent repo-root Python modules (e.g. conftest.py) from bundling into _assets."""

    def find_package_modules(self, package: str, package_dir: str):
        if package == "vibebaton._assets":
            return []
        return super().find_package_modules(package, package_dir)
