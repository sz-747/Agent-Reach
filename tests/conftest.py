# -*- coding: utf-8 -*-
"""Pytest configuration for Agent Reach tests.

Adds the repo-root ``scripts/`` directory to ``sys.path`` so standalone helper
scripts (e.g. ``x_board.py``) are importable from the test suite. ``scripts/`` is
not an installable package, so this is the lightweight, stdlib-only way to test
it without touching ``pyproject.toml`` or ``agent_reach``.
"""

import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


@pytest.fixture(autouse=True)
def _reset_x_cache():
    """Clear the process-wide X fetch cache around every test.

    The cache (``agent_reach.x_cache``) is a module-level singleton, so a result
    cached by one test would otherwise leak into another and silently suppress a
    backend call the next test expects. Resetting before and after keeps each test
    deterministic regardless of order.
    """
    from agent_reach import x_cache

    x_cache.clear()
    yield
    x_cache.clear()
