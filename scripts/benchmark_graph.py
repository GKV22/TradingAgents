"""Measure local graph overhead with two stubbed analysts and one shared quote."""
from statistics import median
from time import perf_counter

from tests.test_phase5_execution import GraphTests, initial


def trial(parallel, rounds=21):
    harness = GraphTests()
    harness.setUp()
    elapsed = []
    try:
        graph = harness.build(parallel=parallel)
        for i in range(rounds):
            start = perf_counter()
            graph.invoke({**initial(), "run_id": f"benchmark-{i}"})
            if i:
                elapsed.append(1000 * (perf_counter() - start))
        return {"median_ms": round(median(elapsed), 2), "measured": len(elapsed),
                "quotes_per_run": harness.calls["provider"] / rounds}
    finally:
        harness.doCleanups()


if __name__ == "__main__":
    for mode in (False, True):
        print("parallel" if mode else "serial", trial(mode))
