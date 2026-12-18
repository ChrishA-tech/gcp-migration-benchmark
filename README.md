# PostgreSQL migration benchmark on Google Cloud

Use PostgreSQL on Compute Engine as the baseline. Copy the same synthetic orders to AlloyDB for PostgreSQL and to Spanner using its GoogleSQL dialect. The migration utility times the copy and verifies the row count and SHA-256 checksum of the ordered rows. The read benchmark measures throughput and median and p95 client-side latency. The comparison estimates cost per million queries from measured throughput and configured hourly infrastructure cost.

## Prepare the experiment

- Use a billing-enabled Google Cloud project. Provision a Compute Engine VM running PostgreSQL, an AlloyDB primary, a Spanner instance and a dedicated runner in the same region. Record the region, VM machine type and disk, AlloyDB instance size and availability configuration, and Spanner edition and compute capacity.
- Use the same runner and network path conditions for all runs where possible. Keep PostgreSQL and AlloyDB private and configure the runner for authenticated access. Use Application Default Credentials with access to read and write the dedicated Spanner database.
- Use disposable databases. This project models an offline copy of one table. It has no change capture, live cutover, or automatic cleanup. Stop writes to the source before copying. If a copy fails partway through, recreate the dedicated target table before retrying.

## Seed and migrate

Install Python 3.10 or later and the clients on the runner. Set `SOURCE_DSN` and `ALLOYDB_DSN` to PostgreSQL connection strings. Keep credentials out of version control.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest -v

export GOOGLE_CLOUD_PROJECT=your-project
export SPANNER_INSTANCE=your-instance
export SPANNER_DATABASE=orders-benchmark

psql "$ALLOYDB_DSN" -v ON_ERROR_STOP=1 -f alloydb.sql
gcloud spanner databases create "$SPANNER_DATABASE" --instance="$SPANNER_INSTANCE" \
  --project="$GOOGLE_CLOUD_PROJECT" --ddl-file=spanner.sql

mkdir -p results
python benchmark.py seed --rows 100000
python benchmark.py migrate alloydb > results/migration-alloydb.json
python benchmark.py migrate spanner > results/migration-spanner.json
psql "$ALLOYDB_DSN" -v ON_ERROR_STOP=1 -c 'ANALYZE orders'
```

Confirm both migration reports have the same row count and checksum. Each report records load and verification time separately. The measured load includes reading the source, computing its checksum, and committing batches. It excludes provisioning and schema setup.

## Measure price-performance

Set `COMPUTE_HOURLY`, `ALLOYDB_HOURLY`, and `SPANNER_HOURLY` to the comparable USD hourly cost of each database configuration in the chosen region. Record the rate date and components. Include provisioned compute and the hourly equivalent of billable storage. If adding backups, replication, or network charges, account for them consistently and state the assumptions. Record the runner separately as a shared experiment cost. The output is a rate-based estimate, independent of invoice discounts and minimum charges.

```bash
CHECKSUM=$(python -c 'import json; print(json.load(open("results/migration-spanner.json"))["sha256"])')

for trial in 1 2 3; do
  for backend in compute alloydb spanner; do
    case "$backend" in
      compute) rate="$COMPUTE_HOURLY" ;;
      alloydb) rate="$ALLOYDB_HOURLY" ;;
      spanner) rate="$SPANNER_HOURLY" ;;
    esac
    python benchmark.py run "$backend" --rows 100000 --sha256 "$CHECKSUM" \
      --hourly-usd "$rate" --workers 8 --queries 1000 --warmup 100 \
      > "results/run-$backend-$trial.json"
  done
done

python compare.py results/run-*.json > results/comparison.json
```

The driver checks the migrated dataset before each run, warms up each worker, then issues the same seeded mix of 80% point reads and 20% twenty-row primary-key range reads. Choose measured query counts divisible by five to preserve the mix. Each worker has one request in flight. Latency includes client and network overhead. Throughput uses total successful queries divided by elapsed wall-clock time across workers. Estimated USD per million queries equals hourly USD divided by throughput and 3,600, multiplied by one million. The comparison takes the median of each run-level metric and reports throughput and cost-per-query ratios relative to Compute Engine.

Record the median p95, throughput, estimated cost per million queries, migration timings, and all three infrastructure configurations when presenting results. A read-only workload and a single configuration per database support conclusions about that experiment. No cloud benchmark results are included in this archive.

[Compute Engine pricing](https://cloud.google.com/compute/pricing) · [AlloyDB pricing](https://cloud.google.com/alloydb/pricing) · [Spanner pricing](https://cloud.google.com/spanner/pricing)

## Data source and retrieval

There is no external or live dataset in this repository. The orders are
synthetic and are generated in the source PostgreSQL database by
`seed_source` in `benchmark.py`: `order_id` runs from 1 to the requested row
count, `customer_id` is `id % 10000`, and `amount_cents` is
`(id * 37) % 100000`. The operator provisions Compute Engine, AlloyDB and
Spanner in their own Google Cloud project and supplies `SOURCE_DSN`,
`ALLOYDB_DSN`, `GOOGLE_CLOUD_PROJECT`, `SPANNER_INSTANCE` and
`SPANNER_DATABASE` through the environment, as described above. Hourly costs
are operator-configured values passed with `--hourly-usd`; the code does not
fetch pricing. No cloud benchmark results are committed, so any numbers a
reader produces are from their own run, region and configuration, and should
be reported with the retrieval date of the pricing rates they used.

## Error handling

- Migration refuses a non-empty destination table, and fails if the source is
  empty or if the destination row count and SHA-256 checksum do not match the
  source fingerprint computed during the copy.
- A benchmark run re-fingerprints the target first and fails before timing if
  the row count or checksum differs from the verified migration dataset.
- Each read checks that it returned exactly the requested width (1 or 20
  rows); a short or long result raises instead of being timed as a success.
- If any worker raises, the start barrier is aborted and the exception
  propagates out of the thread pool, so a partial run is not summarised.
- `compare.py` rejects run sets that do not cover all three backends with a
  matching workload (rows, checksum, seed, workers, queries, warmup), and
  rejects differing hourly costs within one backend.
- The command line rejects fewer than 20 seed rows, a non-positive batch size,
  and a non-finite or non-positive hourly cost. Missing environment variables
  and database connection errors propagate; there is no retry, no change
  capture and no automatic cleanup, so a part-finished copy is retried only
  after recreating the disposable target table.

## Error analysis and limitations

- This is one synthetic table with deterministic, near-uniform keys. It has no
  skew, no secondary indexes, no writes during the read phase and no joins, so
  it cannot show how the three engines behave under a real application schema.
- The workload is read-only: 80% point reads and 20% twenty-row primary-key
  range reads, one request in flight per worker, with latency measured on the
  client, so network and runner overhead are included in every sample.
- Percentiles use the nearest-rank method over the pooled worker samples, and
  throughput is total successful queries over elapsed wall-clock time.
  `compare.py` reports the median of each run-level metric across trials, which
  hides trial-to-trial spread unless the individual run files are also shown.
- Cost per million queries is an estimate from the configured hourly rate and
  measured throughput. It excludes discounts, minimum charges and anything the
  operator did not fold into the hourly figure, such as backups or network
  egress.
- One configuration per database in one region supports conclusions about that
  experiment only. Cache state, `ANALYZE`, machine type, disk and Spanner
  compute capacity all move the result and must be recorded with it.
- Because no measured results are committed, this repository makes no claim
  about which backend is faster or cheaper.

## Run and test

Follow "Seed and migrate" and "Measure price-performance" above for a cloud
run. The unit tests need no cloud account, because the PostgreSQL and Spanner
clients are imported lazily inside `connect`:

```bash
python -m pip install pytest
python -m pytest -q
```

The tests cover workload repeatability and key bounds, the throughput,
percentile and cost arithmetic, the cross-engine digest encoding, and the
comparison medians and mismatch rejection. Continuous integration runs the
same tests plus a compile check on every Python file; it does not provision
Google Cloud resources.

## Licence

MIT. See [LICENSE](LICENSE).
