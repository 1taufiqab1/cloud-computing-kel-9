#!/usr/bin/env bash
set -Eeuo pipefail

# =========================
# KONFIGURASI
# =========================
REMOTE="labuser@10.0.2.16"
SSH_KEY="/root/.ssh/id_ed25519_pve_lab"

OUT="/root/experiment-results"

SIZE="512M"
RUNTIME=40
RAMP_TIME=0
REPEATS=10
CASE_PAUSE=3
GROUP_PAUSE=30
MIN_FREE_KIB=1300000

FILE_A="/mnt/BIASA/fio-benchmark.bin"
FILE_B="/mnt/LUKS/fio-benchmark.bin"

CPU_PID=""
EXPECTED_RUNS=80

# =========================
# INISIALISASI
# =========================
if [[ "$EUID" -ne 0 ]]; then
    echo "Jalankan script sebagai root."
    exit 1
fi

if [[ -z "${TMUX:-}" ]]; then
    echo "Jalankan script di dalam tmux."
    exit 1
fi

for cmd in mpstat stdbuf python3 ssh flock tee; do
    command -v "$cmd" >/dev/null || {
        echo "Command belum tersedia: $cmd"
        exit 1
    }
done

if [[ ! -r "$SSH_KEY" ]]; then
    echo "SSH key tidak ditemukan: $SSH_KEY"
    exit 1
fi

if [[ -e "$OUT" ]]; then
    echo "Folder hasil sudah ada: $OUT"
    echo "Pindahkan atau hapus folder tersebut sebelum eksperimen baru."
    exit 1
fi

mkdir -p "$OUT/cpu" "$OUT/fio"
exec > >(tee -a "$OUT/run.log") 2>&1

cleanup() {
    if [[ -n "$CPU_PID" ]] && kill -0 "$CPU_PID" 2>/dev/null; then
        kill -TERM "$CPU_PID" 2>/dev/null || true
        wait "$CPU_PID" 2>/dev/null || true
    fi
}

trap cleanup EXIT

# Cegah dua benchmark berjalan bersamaan.
exec 9>/run/lock/fio-luks-experiment.lock
if ! flock -n 9; then
    echo "Benchmark lain sedang berjalan."
    exit 1
fi

ssh_remote() {
    ssh \
        -i "$SSH_KEY" \
        -o BatchMode=yes \
        -o ConnectTimeout=10 \
        -o ServerAliveInterval=15 \
        -o ServerAliveCountMax=3 \
        "$REMOTE" "$@"
}

echo "=========================================="
echo "LUKS STORAGE PERFORMANCE EXPERIMENT"
echo "Folder hasil: $OUT"
echo "Total pengujian: $EXPECTED_RUNS runs"
echo "=========================================="

# =========================
# PREFLIGHT
# =========================
echo
echo "[1] Memeriksa Ubuntu, FIO, storage, dan ruang kosong..."

ssh_remote "MIN_FREE_KIB=$MIN_FREE_KIB bash -s" <<'REMOTE'
set -e

hostname
fio --version

for d in /mnt/BIASA /mnt/LUKS; do
    mountpoint -q "$d"
    test -w "$d"

    available_kib=$(df -Pk "$d" | awk 'NR == 2 {print $4}')

    if [ "$available_kib" -lt "$MIN_FREE_KIB" ]; then
        echo "Ruang kosong tidak mencukupi: $d"
        exit 1
    fi
done

df -h /mnt/BIASA /mnt/LUKS
REMOTE

# =========================
# PERSIAPAN FILE FIO
# =========================
prepare_file() {
    local name="$1"
    local path="$2"

    echo
    echo "Menyiapkan $name..."

    ssh_remote "fio \
        --name=prepare \
        --filename='$path' \
        --size='$SIZE' \
        --rw=write \
        --bs=1M \
        --ioengine=libaio \
        --iodepth=1 \
        --numjobs=1 \
        --direct=1 \
        --overwrite=1 \
        --end_fsync=1 \
        --group_reporting \
        --eta=never" > /dev/null

    echo "$name selesai."
}

echo
echo "[2] Menyiapkan file kerja..."

prepare_file "Storage A" "$FILE_A"
prepare_file "Storage B" "$FILE_B"

# =========================
# FUNGSI SATU PENGUJIAN
# =========================
run_case() {
    local condition="$1"
    local workload="$2"
    local rw="$3"
    local bs="$4"
    local depth="$5"
    local rep="$6"
    local seed="$7"
    local file="$8"

    local name="${condition}_${workload}_r${rep}"
    local cpu_log="$OUT/cpu/${name}_CPU.txt"
    local fio_log="$OUT/fio/${name}.json"
    local fio_command
    local status=0

    echo
    echo "=========================================="
    echo "RUN: $name | Seed: $seed"
    echo "RW: $rw | BS: $bs | QD: $depth"
    echo "=========================================="

    # Rekam CPU Proxmox.
    stdbuf -oL mpstat -P ALL 1 > "$cpu_log" 2>&1 &
    CPU_PID=$!

    sleep 2

    if ! kill -0 "$CPU_PID" 2>/dev/null; then
        echo "mpstat gagal berjalan."
        CPU_PID=""
        return 1
    fi

    # Konfigurasi FIO.
    fio_command="fio \
        --name='$workload' \
        --filename='$file' \
        --size='$SIZE' \
        --rw='$rw' \
        --bs='$bs' \
        --ioengine=libaio \
        --iodepth='$depth' \
        --numjobs=1 \
        --direct=1 \
        --overwrite=1 \
        --time_based \
        --runtime='$RUNTIME' \
        --ramp_time='$RAMP_TIME' \
        --group_reporting \
        --eta=never \
        --randseed='$seed' \
        --randrepeat=1 \
        --output-format=json"

    echo "Menjalankan FIO: $name"

    if ssh_remote "$fio_command" > "$fio_log"; then
        echo "FIO selesai: $name"
    else
        status=$?
        echo "FIO gagal: $name (exit status $status)"
    fi

    # Hentikan pencatatan CPU.
    kill -TERM "$CPU_PID" 2>/dev/null || true
    wait "$CPU_PID" 2>/dev/null || true
    CPU_PID=""

    if [[ "$status" -ne 0 ]]; then
        return "$status"
    fi

    # Validasi JSON.
    python3 -m json.tool "$fio_log" > /dev/null

    echo "Selesai: $name"
    sleep "$CASE_PAUSE"
}

# =========================
# MATRIKS PENGUJIAN
# =========================
declare -A CONFIG

CONFIG[seqread]="read 1M 16"
CONFIG[seqwrite]="write 1M 16"
CONFIG[randread]="randread 4k 32"
CONFIG[randwrite]="randwrite 4k 32"

WORKLOADS=(seqread seqwrite randread randwrite)

run_count=0
group_number=0

echo
echo "[3] Memulai benchmark..."
echo "Total run: $EXPECTED_RUNS"

for workload in "${WORKLOADS[@]}"; do

    read -r rw bs depth <<< "${CONFIG[$workload]}"

    echo
    echo "######## WORKLOAD: $workload ########"

    for ((rep=1; rep<=REPEATS; rep++)); do

        rep_label="$(printf '%02d' "$rep")"
        seed="$rep"

        # Urutan A/B bergantian.
        if (( rep % 2 == 1 )); then
            CONDITIONS=(A B)
        else
            CONDITIONS=(B A)
        fi

        for condition in "${CONDITIONS[@]}"; do

            if [[ "$condition" == "A" ]]; then
                file="$FILE_A"
            else
                file="$FILE_B"
            fi

            run_case \
                "$condition" \
                "$workload" \
                "$rw" \
                "$bs" \
                "$depth" \
                "$rep_label" \
                "$seed" \
                "$file"

            run_count=$((run_count + 1))

        done
    done

    group_number=$((group_number + 1))

    if (( group_number < ${#WORKLOADS[@]} )); then
        echo "Jeda ${GROUP_PAUSE} detik..."
        sleep "$GROUP_PAUSE"
    fi

done

if (( run_count != EXPECTED_RUNS )); then
    echo "Jumlah run tidak sesuai: $run_count / $EXPECTED_RUNS"
    exit 1
fi

echo
echo "=========================================="
echo "BENCHMARK SELESAI"
echo "=========================================="
echo "Total run: $run_count"
echo "Folder hasil: $OUT"
