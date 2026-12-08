"""Step 1 skeleton: make the adapter package importable from tests and entry points."""
import sys
from pathlib import Path

ADAPTER_ROOT = Path(__file__).resolve().parent / "adapter"
if str(ADAPTER_ROOT) not in sys.path:
    sys.path.insert(0, str(ADAPTER_ROOT))
