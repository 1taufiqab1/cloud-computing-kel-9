import csv
import statistics
from pathlib import Path

ROOT = Path("/root/experiment-results")

if not ROOT.is_dir():
    raise SystemExit(
        f"Folder hasil tidak ditemukan: {ROOT}. Jalankan benchmark terlebih dahulu."
    )

print("Folder hasil:", ROOT)

INPUT = ROOT / "combined_results.csv"

EXPECTED_RUNS = 80
REPEATS = 10

METRICS = [
    "throughput_MiB_s",
    "IOPS",
    "mean_latency_ms",
    "cpu_usage_pct",
]

WORKLOADS = [
    "seqread",
    "seqwrite",
    "randread",
    "randwrite",
]

CONDITIONS = ["A", "B"]

# Format repeat dari script benchmark: 01 sampai 10.
REPEAT_LABELS = [f"{i:02d}" for i in range(1, REPEATS + 1)]


# --------------------------------------------------
# LOAD DAN VALIDASI DATA
# --------------------------------------------------

if not INPUT.is_file():
    raise SystemExit(f"File input tidak ditemukan: {INPUT}")

with INPUT.open(newline="") as f:
    reader = csv.DictReader(f)

    required_columns = {
        "condition",
        "workload",
        "repeat",
        "fio_error",
        *METRICS,
    }

    if not reader.fieldnames or not required_columns.issubset(reader.fieldnames):
        missing = required_columns - set(reader.fieldnames or [])
        raise SystemExit(f"Kolom CSV tidak lengkap: {sorted(missing)}")

    rows = list(reader)

if len(rows) != EXPECTED_RUNS:
    raise SystemExit(
        f"Diharapkan {EXPECTED_RUNS} records, ditemukan {len(rows)}"
    )

data = {}

for row in rows:
    key = (
        row["condition"],
        row["workload"],
        row["repeat"],
    )

    if key in data:
        raise SystemExit(f"Record duplikat: {key}")

    try:
        fio_error = int(row["fio_error"])
    except (ValueError, TypeError):
        raise SystemExit(f"Nilai fio_error tidak valid pada: {key}")

    if fio_error != 0:
        raise SystemExit(f"FIO error pada: {key}")

    # Pastikan seluruh metrik berisi angka yang valid.
    for metric in METRICS:
        try:
            float(row[metric])
        except (ValueError, TypeError):
            raise SystemExit(
                f"Nilai {metric} tidak valid pada: {key}"
            )

    data[key] = row


# Pastikan seluruh kombinasi workload, kondisi, dan repeat tersedia.
for workload in WORKLOADS:
    for condition in CONDITIONS:
        for repeat in REPEAT_LABELS:
            key = (condition, workload, repeat)

            if key not in data:
                raise SystemExit(f"Record hilang: {key}")

print("Validasi dataset: PASSED")
print("Total records:", len(data))


# --------------------------------------------------
# RINGKASAN A/B
# --------------------------------------------------

summary = []

for workload in WORKLOADS:
    for metric in METRICS:
        a_values = [
            float(data[("A", workload, r)][metric])
            for r in REPEAT_LABELS
        ]

        b_values = [
            float(data[("B", workload, r)][metric])
            for r in REPEAT_LABELS
        ]

        mean_a = statistics.mean(a_values)
        mean_b = statistics.mean(b_values)
        diff = mean_b - mean_a
        change_pct = diff / mean_a * 100 if mean_a != 0 else None

        summary.append({
            "workload": workload,
            "metric": metric,
            "n": len(a_values),
            "A_mean": round(mean_a, 4),
            "A_sd": round(statistics.stdev(a_values), 4),
            "B_mean": round(mean_b, 4),
            "B_sd": round(statistics.stdev(b_values), 4),
            "B_minus_A": round(diff, 4),
            "change_pct": round(change_pct, 2) if change_pct is not None else None,
        })


# --------------------------------------------------
# SIMPAN DAN TAMPILKAN HASIL
# --------------------------------------------------

SUMMARY_PATH = ROOT / "summary.csv"

with SUMMARY_PATH.open("w", newline="") as f:
    writer = csv.DictWriter(f, fieldnames=list(summary[0].keys()))
    writer.writeheader()
    writer.writerows(summary)

print("\nRINGKASAN A/B")
print("=" * 85)

for row in summary:
    change = (
        f'{row["change_pct"]:+.2f}%'
        if row["change_pct"] is not None
        else "N/A"
    )

    print(
        f'{row["workload"]:12} {row["metric"]:18} '
        f'A={row["A_mean"]:10.4f}±{row["A_sd"]:.4f} '
        f'B={row["B_mean"]:10.4f}±{row["B_sd"]:.4f} '
        f'Delta={row["B_minus_A"]:+.4f} Change={change}'
    )

print("\nFile hasil:")
print(SUMMARY_PATH)
print("\nANALISIS SELESAI")
