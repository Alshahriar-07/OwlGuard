"""Night 0 differential replay.

The fixture is replayed exactly as the grader delivers it:

* ``seq`` waves are sent one event at a time, waiting for each response;
* every ``ooo`` wave dispatches its events concurrently in the wave's listed
  order with at most 100 ms stagger, and all responses are collected before
  the next wave starts;
* HTTP status and the complete response body are compared field by field.

The fixture is never modified. Run against a live service:

    python scripts/night0_replay.py --base-url http://127.0.0.1:8000 \
        --report night0_report.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Awaitable, Callable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FIXTURE = PROJECT_ROOT / "problem_set" / "Night_Watch_Night_0.json"

MAX_STAGGER_SECONDS = 0.1


def load_fixture(path: Path | str = DEFAULT_FIXTURE) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def build_steps(fixture: dict) -> list[tuple[str, list[dict]]]:
    """Group deliveries into sequential steps and out-of-order waves."""
    deliveries = fixture["deliveries"]
    blocks: dict[object, list[dict]] = {}
    for delivery in deliveries:
        if delivery.get("wave") == "ooo":
            blocks.setdefault(delivery.get("block", 0), []).append(delivery)

    order_hint: dict[tuple, int] = {}
    for wave in fixture.get("waves", []):
        if wave.get("kind") != "ooo":
            continue
        block = wave.get("block", 0)
        for position, seq in enumerate(wave.get("order") or []):
            order_hint[(block, seq)] = position

    steps: list[tuple[str, list[dict]]] = []
    emitted: set[object] = set()
    for index, delivery in enumerate(deliveries):
        if delivery.get("wave") == "ooo":
            block = delivery.get("block", 0)
            if block in emitted:
                continue
            emitted.add(block)
            group = sorted(
                blocks[block],
                key=lambda item: (
                    order_hint.get((block, item["event"]["seq"]), 10**9),
                    deliveries.index(item),
                ),
            )
            steps.append(("ooo", group))
        else:
            steps.append(("seq", [delivery]))
    return steps


def first_difference(expected, actual, path: str = "$") -> str | None:
    if type(expected) is not type(actual) and not (
        isinstance(expected, (int, float))
        and isinstance(actual, (int, float))
        and not isinstance(expected, bool)
        and not isinstance(actual, bool)
    ):
        return f"{path}: type {type(expected).__name__} != {type(actual).__name__}"
    if isinstance(expected, dict):
        for key in expected:
            if key not in actual:
                return f"{path}.{key}: missing in actual"
            diff = first_difference(expected[key], actual[key], f"{path}.{key}")
            if diff:
                return diff
        for key in actual:
            if key not in expected:
                return f"{path}.{key}: unexpected field in actual"
        return None
    if isinstance(expected, list):
        if len(expected) != len(actual):
            return f"{path}: list length {len(expected)} != {len(actual)}"
        for index, (left, right) in enumerate(zip(expected, actual)):
            diff = first_difference(left, right, f"{path}[{index}]")
            if diff:
                return diff
        return None
    if expected != actual:
        return f"{path}: expected {expected!r}, got {actual!r}"
    return None


def check_delivery(delivery: dict, status: int, body) -> dict:
    expected_status = delivery["status"]
    expected_body = delivery["body"]
    difference = None
    if status != expected_status:
        difference = f"$.status: expected {expected_status}, got {status}"
    elif not isinstance(body, dict):
        difference = "$: response body is not a JSON object"
    else:
        difference = first_difference(expected_body, body)
    return {
        "seq": delivery["event"]["seq"],
        "type": delivery["event"]["type"],
        "wave": delivery.get("wave"),
        "status_expected": expected_status,
        "status_actual": status,
        "passed": difference is None,
        "difference": difference,
        "expected": expected_body,
        "actual": body,
    }


RequestFn = Callable[[dict], Awaitable[tuple[int, object]]]


async def replay_fixture(
    fixture: dict,
    request: RequestFn,
    stagger: float = 0.05,
) -> list[dict]:
    """Replay every wave and return one result record per delivery."""
    stagger = min(stagger, MAX_STAGGER_SECONDS)
    results: list[dict] = []

    for kind, deliveries in build_steps(fixture):
        if kind == "seq":
            for delivery in deliveries:
                status, body = await request(delivery["event"])
                results.append(check_delivery(delivery, status, body))
            continue

        async def send(delivery: dict, delay: float) -> dict:
            if delay:
                await asyncio.sleep(delay)
            status, body = await request(delivery["event"])
            return check_delivery(delivery, status, body)

        tasks = [
            asyncio.create_task(send(delivery, position * stagger))
            for position, delivery in enumerate(deliveries)
        ]
        results.extend(await asyncio.gather(*tasks))

    return results


def build_report(fixture: dict, results: list[dict]) -> dict:
    passed = sum(1 for result in results if result["passed"])
    return {
        "night": fixture.get("night"),
        "path": fixture.get("path"),
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "all_passed": passed == len(results),
        "waves": [
            {"kind": wave.get("kind"), "order": wave.get("order")}
            for wave in fixture.get("waves", [])
        ],
        "results": results,
    }


def format_report(report: dict) -> str:
    lines = [
        f"OwlGuard Night 0 replay — night {report['night']} ({report['path']})",
        f"deliveries: {report['total']}  passed: {report['passed']}  "
        f"failed: {report['failed']}",
    ]
    for result in report["results"]:
        mark = "PASS" if result["passed"] else "FAIL"
        lines.append(
            f"  [{mark}] seq={result['seq']:<3} {result['type']:<17} "
            f"wave={result['wave']:<3} status={result['status_actual']}"
        )
        if not result["passed"]:
            lines.append(f"         {result['difference']}")
    lines.append("ALL PASSED" if report["all_passed"] else "MISMATCHES FOUND")
    return "\n".join(lines)


async def _run_http(base_url: str, fixture: dict, stagger: float) -> dict:
    import httpx

    async with httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=10.0) as client:

        async def request(event: dict) -> tuple[int, object]:
            response = await client.post("/decide", json=event)
            try:
                body = response.json()
            except ValueError:
                body = response.text
            return response.status_code, body

        results = await replay_fixture(fixture, request, stagger=stagger)
    return build_report(fixture, results)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay the Night 0 fixture.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--fixture", default=str(DEFAULT_FIXTURE))
    parser.add_argument("--report", default="", help="write the JSON report here")
    parser.add_argument("--stagger-ms", type=int, default=50)
    args = parser.parse_args(argv)

    if not Path(args.fixture).is_file():
        print(
            f"fixture not found: {args.fixture}\n"
            "Night 0 ships in the official problem-set zip as "
            "problem_set/Night_Watch_Night_0.json. The fixture is never "
            "modified by this script.",
            file=sys.stderr,
        )
        return 2

    fixture = load_fixture(args.fixture)
    report = asyncio.run(
        _run_http(args.base_url, fixture, stagger=args.stagger_ms / 1000.0)
    )
    text = format_report(report)
    print(text)
    if args.report:
        Path(args.report).write_text(
            json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        print(f"report written to {args.report}")
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
