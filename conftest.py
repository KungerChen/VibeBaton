"""Route full pytest runs before collection; route targeted selection by platform policy."""
import os
from pathlib import Path
from runpy import run_path
import shlex

import pytest


@pytest.hookimpl(tryfirst=True)
def pytest_cmdline_main(config):
    args = [*config.getini("addopts"), *shlex.split(os.environ.get("PYTEST_ADDOPTS", "")),
            *config.invocation_params.args]
    hook = Path(__file__).resolve().parent / "scripts/regression_discovery.py"
    return run_path(str(hook))["dispatch"](
        "pytest", args, invocation=list(config.invocation_params.args), config=config)
