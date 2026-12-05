# Author: Susmit Banerjee
# Date: 2026-12-05

"""Makes the bima_buddy package importable for pytest."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
