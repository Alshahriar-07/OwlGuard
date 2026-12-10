from __future__ import annotations

from scripts.night0_replay import build_report, load_fixture, replay_fixture
from tests.helpers import make_client, run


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
