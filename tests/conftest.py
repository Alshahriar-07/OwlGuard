from __future__ import annotations

import pytest

from app.main import registry


@pytest.fixture(autouse=True)
def fresh_registry():
    registry.clear()
    yield
    registry.clear()
