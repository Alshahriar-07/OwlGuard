from __future__ import annotations

import pytest

from scripts.night0_replay import (
    DEFAULT_FIXTURE,
    build_report,
    load_fixture,
    replay_fixture,
)
from tests.helpers import make_client, run

pytestmark = pytest.mark.skipif(
    not DEFAULT_FIXTURE.is_file(),
    reason="official Night 0 fixture not present (problem_set/ is git-ignored)",
)


def test_night0_replay_matches_every_delivery():
    fixture = load_fixture()

    async def scenario():
        async with make_client() as client:

            async def request(event):
                response = await client.post("/decide", json=event)
                return response.status_code, response.json()

            results = await replay_fixture(fixture, request)
            return build_report(fixture, results)

    report = run(scenario())
    failures = [result for result in report["results"] if not result["passed"]]
    assert not failures, failures
    assert report["all_passed"]
    assert report["total"] == len(fixture["deliveries"])
