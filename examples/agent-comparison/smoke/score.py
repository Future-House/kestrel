"""Check the final result of the synthetic example."""

import json
import sys
from pathlib import Path

try:
    value = json.loads((Path(sys.argv[1]) / "result.json").read_text())["mean"]
except (OSError, ValueError, KeyError, TypeError):
    sys.exit(1)

sys.exit(0 if type(value) in (int, float) and value == 2 else 1)
