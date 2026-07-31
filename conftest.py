"""Pytest bootstrap.

Placing this at the repo root puts the repo root on ``sys.path`` so tests
can ``import lib...`` regardless of where pytest is invoked from.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
