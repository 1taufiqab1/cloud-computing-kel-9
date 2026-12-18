import csv
import json
import re
import statistics
from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ROOT = Path("/root/experiment-results")
if not ROOT.is_dir():
    raise SystemExit(
        f"Folder hasil tidak ditemukan: {ROOT}. Jalankan benchmark terlebih dahulu."
    )

print("Folder hasil:", ROOT)

FIO_DIR = ROOT / "fio"
CPU_DIR = ROOT / "cpu"

OUT_COMBINED = ROOT / "combined_results.csv"

EXPECTED_RUNS = 80
TZ = ZoneInfo("Asia/Jakarta")

PATTERN = re.compile(
    r"([AB])_(seqread|seqwrite|randread|randwrite)_r(\d+)"
)


def parse_mpstat_time(parts, reference):
    """Ambil waktu mpstat dan pilih tanggal terdekat dari waktu FIO."""
    clock_text = parts[0]

    if len(parts) > 1 and parts[1].upper() in ("AM", "PM"):
        clock = datetime.strptime(
            clock_text + " " + parts[1], "%I:%M:%S %p"
        ).time()
    else:
        clock = datetime.strptime(clock_text, "%H:%M:%S").time()

    candidates = []
    for offset in (-1, 0, 1):
        day = reference.date() + timedelta(days=offset)
        candidates.append(datetime.combine(day, clock, tzinfo=TZ))

    return min(
        candidates,
        key=lambda x: abs((x - reference).total_seconds())
    )


def parse_cpu_log(path, fio_start, fio_end):
    """Ambil sampel mpstat yang berada di dalam rentang waktu FIO."""
    samples = []

    margin = timedelta(milliseconds=200)
    safe_start = fio_start + margin
    safe_end = fio_end - margin

    for line in path.read_text(errors="replace").splitlines():
        parts = line.split()

        if "all" not in parts or parts[0].startswith("Average"):
            continue

        idx = parts.index("all")
        if idx < 1:
            continue

        try:
            sample_end = parse_mpstat_time(parts, fio_start)
            sample_start = sample_end - timedelta(seconds=1)

            values = [
                float(x) for x in parts[idx + 1:idx + 11]
            ]

        except (ValueError, IndexError):
            continue

        if len(values) != 10:
            continue

        # Urutan nilai mpstat:
        # usr, nice, sys, iowait, irq, soft, steal, guest, gnice, idle
        iowait = values[3]
        idle = values[9]

        if sample_start >= safe_start and sample_end <= safe_end:
            samples.append((iowait, idle))

    return samples


# --------------------------------------------------
# BACA FIO DAN SELARASKAN DENGAN LOG CPU
# --------------------------------------------------

per_run = []
fio_files = sorted(FIO_DIR.glob("[AB]_*.json"))

for fio_path in fio_files:
    match = PATTERN.fullmatch(fio_path.stem)
    if not match:
        continue

    condition, workload, repeat = match.groups()

    cpu_path = CPU_DIR / f"{fio_path.stem}_CPU.txt"

    if not cpu_path.exists():
        print("Log CPU hilang:", cpu_path.name)
        continue

    data = json.loads(fio_path.read_text())

    if not data.get("jobs"):
        print("Data job FIO kosong:", fio_path.name)
        continue

    job = data["jobs"][0]

    io_type = "read" if workload in ("seqread", "randread") else "write"
    metrics = job[io_type]
    clat = metrics["clat_ns"]

    if "mean" not in clat:
        print("Mean latency tidak tersedia:", fio_path.name)
        continue

    fio_start = datetime.fromtimestamp(
        int(job["job_start"]) / 1000,
        tz=TZ
    )

    runtime_ms = int(job["job_runtime"])
    fio_end = fio_start + timedelta(milliseconds=runtime_ms)

    samples = parse_cpu_log(cpu_path, fio_start, fio_end)

    if not samples:
        print("Tidak ada sampel CPU yang selaras:", fio_path.name)
        continue

    # Rata-rata komponen idle dan iowait untuk menghitung CPU usage.
    avg_iowait = statistics.mean(sample[0] for sample in samples)
    avg_idle = statistics.mean(sample[1] for sample in samples)

    cpu_usage = round(
        100 - avg_idle - avg_iowait,
        4
    )

    result = {
        "condition": condition,
        "workload": workload,
        "repeat": repeat,
        "seed": int(repeat),
        "throughput_MiB_s": round(metrics["bw_bytes"] / (1024 ** 2), 3),
        "IOPS": round(metrics["iops"], 3),
        "mean_latency_ms": round(clat["mean"] / 1_000_000, 6),
        "cpu_usage_pct": cpu_usage,
        "cpu_samples": len(samples),
        "fio_runtime_ms": runtime_ms,
        "fio_error": job["error"],
    }

    per_run.append(result)


if not per_run:
    raise SystemExit(
        "Tidak ada data CPU yang berhasil disejajarkan."
    )


# --------------------------------------------------
# SIMPAN HASIL GABUNGAN DAN VALIDASI
# --------------------------------------------------

with OUT_COMBINED.open("w", newline="") as f:
    writer = csv.DictWriter(f, fieldnames=list(per_run[0].keys()))
    writer.writeheader()
    writer.writerows(per_run)

failed = [r for r in per_run if int(r["fio_error"]) != 0]

print("\nANALISIS SELESAI")
print("Records:", len(per_run), "/", EXPECTED_RUNS)
print(OUT_COMBINED)

if len(per_run) == EXPECTED_RUNS and not failed:
    print("\nVALIDATION: SUCCESS — 80 run lengkap, tanpa error FIO.")
else:
    print(
        f"\nVALIDATION: WARNING — records={len(per_run)}, "
        f"error FIO={len(failed)}"
    )
