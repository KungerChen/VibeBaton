"""Read the current Studio gate using the same checks as the host."""
import json
import os
from pathlib import Path

from vibebaton.regression_lock import STUDIO_GATE
from vibebaton.regression_proof import studio_gate


def current_studio_gate(sha):
    return studio_gate(json.loads(os.environ[STUDIO_GATE]), Path.cwd().resolve(), sha)
