#!/usr/bin/env python3
"""SYNTHETIC pinfo stand-in (not Plaso): see README.md."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_tools import pinfo

sys.exit(pinfo())
