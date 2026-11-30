"""Offline PostgreSQL migrations and a read benchmark for synthetic orders."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import math
import os
import random
from threading import Barrier
from time import perf_counter


POSTGRES_DDL = """
CREATE TABLE orders (
    order_id BIGINT PRIMARY KEY,
    customer_id BIGINT NOT NULL,
    amount_cents BIGINT NOT NULL
)
"""


@contextmanager
def connect(backend, source=False):
    if backend == "spanner":
        from google.cloud import spanner

        client = spanner.Client(project=os.environ["GOOGLE_CLOUD_PROJECT"])
        database = client.instance(os.environ["SPANNER_INSTANCE"]).database(
            os.environ["SPANNER_DATABASE"]
        )
        try:
            yield database
        finally:
            database.close()
    else:
        import psycopg

        env = "SOURCE_DSN" if source or backend == "compute" else "ALLOYDB_DSN"
        with psycopg.connect(os.environ[env], autocommit=True) as connection:
            yield connection


def rows(connection, backend):
    sql = "SELECT order_id, customer_id, amount_cents FROM orders ORDER BY order_id"
    if backend == "spanner":
        with connection.snapshot() as snapshot:
            yield from snapshot.execute_sql(sql)
    else:
        with connection.transaction(), connection.cursor(name="migration_orders") as cursor:
            cursor.execute(sql)
            yield from cursor


def write_batch(connection, backend, batch):
    if backend == "spanner":
        with connection.batch() as mutation:
            mutation.insert("orders", ("order_id", "customer_id", "amount_cents"), batch)
    else:
        with connection.transaction(), connection.cursor() as cursor:
            cursor.executemany("INSERT INTO orders VALUES (%s, %s, %s)", batch)


def add_to_digest(digest, row):
    digest.update((",".join(str(value) for value in row) + "\n").encode("ascii"))


def fingerprint(connection, backend):
    digest = hashlib.sha256()
    count = 0
    for row in rows(connection, backend):
        add_to_digest(digest, row)
        count += 1
    return count, digest.hexdigest()


def migrate(target, batch_size):
    with connect("compute", source=True) as source, connect(target) as destination:
        if next(iter_rows := rows(destination, target), None) is not None:
            iter_rows.close()
            raise ValueError("The destination orders table must be empty.")
        iter_rows.close()
        digest = hashlib.sha256()
        count = 0
        batch = []
        started = perf_counter()
        for row in rows(source, "compute"):
            add_to_digest(digest, row)
            count += 1
            batch.append(tuple(row))
            if len(batch) == batch_size:
                write_batch(destination, target, batch)
                batch.clear()
        if batch:
            write_batch(destination, target, batch)
        load_s = perf_counter() - started
        started = perf_counter()
        actual = fingerprint(destination, target)
        verify_s = perf_counter() - started
        if actual != (count, digest.hexdigest()) or count == 0:
            raise ValueError("Migration verification failed or source was empty.")
        return dict(target=target, rows=count, sha256=actual[1],
                    load_seconds=load_s, verify_seconds=verify_s)


def read_order(connection, backend, key, width):
    sql = "SELECT order_id, amount_cents FROM orders WHERE order_id BETWEEN {} AND {} ORDER BY order_id"
    end = key + width - 1
    if backend == "spanner":
        from google.cloud.spanner_v1 import param_types

        with connection.snapshot() as snapshot:
            result = list(snapshot.execute_sql(
                sql.format("@first", "@last"), params={"first": key, "last": end},
                param_types={"first": param_types.INT64, "last": param_types.INT64},
            ))
    else:
        result = connection.execute(sql.format("%s", "%s"), (key, end)).fetchall()
    if len(result) != width:
        raise ValueError(f"Expected {width} rows for key {key}, got {len(result)}")


def workload(worker, queries, row_count, seed):
    rng = random.Random(seed + worker)
    for index in range(queries):
        width = 1 if index % 5 else 20
        yield rng.randint(1, row_count - width + 1), width


def percentile(samples, fraction):
    ordered = sorted(samples)
    return ordered[math.ceil(fraction * len(ordered)) - 1]


def summarize(samples, elapsed, hourly_usd):
    count = len(samples)
    return dict(queries=count, elapsed_seconds=elapsed, queries_per_second=count / elapsed,
                p50_ms=percentile(samples, 0.5) * 1000,
                p95_ms=percentile(samples, 0.95) * 1000,
                configured_hourly_usd=hourly_usd,
                estimated_usd_per_million_queries=hourly_usd * elapsed / 3600 / count * 1_000_000)


def benchmark(args):
    with connect(args.backend) as connection:
        count, digest = fingerprint(connection, args.backend)
    if count != args.rows or digest != args.sha256:
        raise ValueError("Benchmark dataset differs from the verified migration dataset.")

    start = []
    ready = Barrier(args.workers, action=lambda: start.append(perf_counter()))

    def run_worker(worker):
        try:
            with connect(args.backend) as connection:
                for key, width in workload(worker, args.warmup, args.rows, args.seed + 1_000_000):
                    read_order(connection, args.backend, key, width)
                ready.wait()
                samples = []
                for key, width in workload(worker, args.queries, args.rows, args.seed):
                    before = perf_counter()
                    read_order(connection, args.backend, key, width)
                    samples.append(perf_counter() - before)
                return perf_counter(), samples
        except Exception:
            ready.abort()
            raise

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(run_worker, range(args.workers)))
    elapsed = max(end for end, _ in results) - start[0]
    samples = [sample for _, worker_samples in results for sample in worker_samples]
    return dict(backend=args.backend, rows=count, sha256=digest, seed=args.seed,
                workers=args.workers, queries_per_worker=args.queries,
                warmup_per_worker=args.warmup, **summarize(samples, elapsed, args.hourly_usd))


def seed_source(count):
    with connect("compute") as connection, connection.transaction():
        connection.execute(POSTGRES_DDL)
        connection.execute(
            "INSERT INTO orders SELECT id, id % 10000, (id * 37) % 100000 "
            "FROM generate_series(1::bigint, %s::bigint) AS id", (count,)
        )
        connection.execute("ANALYZE orders")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    seed = commands.add_parser("seed")
    seed.add_argument("--rows", type=int, default=100_000)
    migration = commands.add_parser("migrate")
    migration.add_argument("target", choices=("alloydb", "spanner"))
    migration.add_argument("--batch-size", type=int, default=1000)
    run = commands.add_parser("run")
    run.add_argument("backend", choices=("compute", "alloydb", "spanner"))
    run.add_argument("--rows", type=int, required=True)
    run.add_argument("--sha256", required=True)
    run.add_argument("--hourly-usd", type=float, required=True)
    run.add_argument("--workers", type=int, default=8)
    run.add_argument("--queries", type=int, default=1000, help="Measured queries per worker")
    run.add_argument("--warmup", type=int, default=100, help="Warmup queries per worker")
    run.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    if args.command == "seed":
        if args.rows < 20:
            parser.error("Seed at least 20 rows.")
        seed_source(args.rows)
    elif args.command == "migrate":
        if args.batch_size < 1:
            parser.error("Batch size must be positive.")
        print(json.dumps(migrate(args.target, args.batch_size), indent=2))
    else:
        if min(args.rows - 19, args.workers, args.queries) < 1 or args.warmup < 0:
            parser.error("Use at least 20 rows, one worker, one measured query and zero or more warmup queries.")
        if not math.isfinite(args.hourly_usd) or args.hourly_usd <= 0:
            parser.error("Hourly cost must be finite and positive.")
        print(json.dumps(benchmark(args), indent=2))


if __name__ == "__main__":
    main()
