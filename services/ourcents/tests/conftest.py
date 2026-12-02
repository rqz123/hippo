"""Tests never ask the real Earshot whether it is in use: it is free unless a test says otherwise."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))


@pytest.fixture(autouse=True)
def earshot_free(monkeypatch):
    from shared import local_ai

    async def free():
        return False

    monkeypatch.setattr(local_ai, "earshot_busy", free)
