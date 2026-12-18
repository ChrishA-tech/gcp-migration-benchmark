import hashlib
import unittest

from benchmark import add_to_digest, summarize, workload


class BenchmarkTest(unittest.TestCase):
    def test_workload_is_repeatable_and_keys_fit(self):
        operations = list(workload(0, 20, 25, 42))
        self.assertEqual(operations, list(workload(0, 20, 25, 42)))
        self.assertEqual(sum(width == 20 for _, width in operations), 4)
        self.assertTrue(all(key >= 1 and key + width - 1 <= 25 for key, width in operations))

    def test_metrics(self):
        result = summarize([0.001, 0.002, 0.003, 0.004], 2, 0.72)
        self.assertEqual(result["queries_per_second"], 2)
        self.assertEqual(result["p50_ms"], 2)
        self.assertEqual(result["p95_ms"], 4)
        self.assertAlmostEqual(result["estimated_usd_per_million_queries"], 100)

    def test_cross_engine_digest_encoding(self):
        digest = hashlib.sha256()
        add_to_digest(digest, [1, 2, 300])
        add_to_digest(digest, (2, 3, 400))
        self.assertEqual(digest.hexdigest(), hashlib.sha256(b"1,2,300\n2,3,400\n").hexdigest())

    def test_comparison_uses_medians_and_rejects_mismatched_workloads(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from compare import compare

        with TemporaryDirectory() as directory:
            paths = []
            for backend, throughput, cost in (
                ("compute", 100, 10), ("alloydb", 200, 8),
                ("alloydb", 300, 6), ("spanner", 400, 5),
            ):
                path = Path(directory) / f"{len(paths)}.json"
                row = dict(backend=backend, rows=100, sha256="test", seed=42,
                           workers=2, queries_per_worker=10, warmup_per_worker=5,
                           configured_hourly_usd=2, queries_per_second=throughput,
                           p50_ms=1, p95_ms=2, estimated_usd_per_million_queries=cost)
                path.write_text(json.dumps(row))
                paths.append(path)
            result = compare(paths)
            self.assertEqual(result["alloydb"]["throughput_vs_compute"], 2.5)
            self.assertEqual(result["spanner"]["cost_per_query_vs_compute"], 0.5)
            row["seed"] = 84
            paths[-1].write_text(json.dumps(row))
            with self.assertRaisesRegex(ValueError, "matching runs"):
                compare(paths)

    def test_percentile_bounds_and_compare_rejects_hourly_mismatch(self):
        from benchmark import percentile
        from compare import compare
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        self.assertEqual(percentile([0.004, 0.001, 0.003, 0.002], 0.5), 0.002)
        self.assertEqual(percentile([0.004, 0.001], 0.95), 0.004)
        with TemporaryDirectory() as directory:
            paths = []
            for backend, hourly in (("compute", 1), ("alloydb", 2), ("spanner", 3)):
                path = Path(directory) / f"{backend}.json"
                row = dict(backend=backend, rows=100, sha256="test", seed=42,
                           workers=2, queries_per_worker=10, warmup_per_worker=5,
                           configured_hourly_usd=hourly, queries_per_second=100,
                           p50_ms=1, p95_ms=2, estimated_usd_per_million_queries=5)
                path.write_text(json.dumps(row))
                paths.append(path)
            # A second alloydb run at a different hourly cost must be rejected.
            extra = Path(directory) / "extra.json"
            row = json.loads(paths[1].read_text())
            row["configured_hourly_usd"] = 9
            extra.write_text(json.dumps(row))
            with self.assertRaisesRegex(ValueError, "Hourly cost differs"):
                compare(paths + [extra])
            with self.assertRaisesRegex(ValueError, "matching runs"):
                compare(paths[:2])
