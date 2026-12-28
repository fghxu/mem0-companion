"""Mem0 VS Code Copilot Adapter — our package (pure additions over vendored core)."""

import os

# mem0 reads this flag when it is first imported, before configure_sdk runs.
os.environ["MEM0_TELEMETRY"] = "false"

__version__ = "1.0.0"
CAPTURE_VERSION = "1.0.0"
