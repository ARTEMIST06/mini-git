#!/usr/bin/env python3
"""Convenience entry point: ``python minigit.py <command>``.

The implementation lives in the ``minigit`` package; this shim exists so the
tool also runs without installing anything.  (Python prefers the package
directory over this file for ``import minigit``, so there is no clash.)
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from minigit.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
