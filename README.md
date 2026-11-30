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
