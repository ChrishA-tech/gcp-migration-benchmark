"""Compare repeated benchmark runs with matching data and workloads."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
from statistics import median


def compare(paths):
    grouped = defaultdict(list)
    workload_fields = ("rows", "sha256", "seed", "workers", "queries_per_worker", "warmup_per_worker")
    workloads = set()
    for path in paths:
        run = json.loads(path.read_text())
        grouped[run["backend"]].append(run)
        workloads.add(tuple(run[field] for field in workload_fields))
    if len(workloads) != 1 or set(grouped) != {"compute", "alloydb", "spanner"}:
        raise ValueError("Provide matching runs for Compute Engine, AlloyDB, and Spanner.")
    result = {}
    for backend, runs in grouped.items():
        if len({run["configured_hourly_usd"] for run in runs}) != 1:
            raise ValueError(f"Hourly cost differs between runs for {backend}.")
        result[backend] = {
            "runs": len(runs),
            **{
                field: median(run[field] for run in runs)
                for field in ("queries_per_second", "p50_ms", "p95_ms",
                              "estimated_usd_per_million_queries")
            },
        }
    baseline = result["compute"]
    for summary in result.values():
        summary["throughput_vs_compute"] = summary["queries_per_second"] / baseline["queries_per_second"]
        summary["cost_per_query_vs_compute"] = (
            summary["estimated_usd_per_million_queries"] / baseline["estimated_usd_per_million_queries"]
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+")
    args = parser.parse_args()
    print(json.dumps(compare(args.runs), indent=2))
