#!/bin/bash
# Weekly E1 snapshot (HUONG_DAN_E1_HANG_TUAN.md, section 4), run by launchd every Monday.
# Phishing pages are opened only inside the phishing-api container. The script stops, and only
# writes a log line, when Docker, the external drive or the image is missing, or when today's
# snapshot already exists (one run per UTC day).
set -u
export PATH="/usr/local/bin:/opt/homebrew/bin:/Applications/Docker.app/Contents/Resources/bin:$PATH"
SRC="$(cd "$(dirname "$0")/../../../.." && pwd)"
RES="$SRC/experiments/reports/paper_experiments/results"
LOG="$RES/e1_weekly_cron.log"
DAY="$(date -u +%Y-%m-%d)"
note() { echo "$(date -u +%FT%TZ) $*" >> "$LOG"; }

[ -d "$SRC" ] || exit 0
command -v docker >/dev/null 2>&1 || { note "docker not installed, skipped"; exit 0; }
docker info >/dev/null 2>&1 || { open -ga Docker 2>/dev/null; sleep 90; docker info >/dev/null 2>&1 || { note "docker daemon not running, skipped"; exit 0; }; }
[ -f "$RES/e1_weekly_$DAY.json" ] && { note "snapshot $DAY exists, skipped"; exit 0; }
[ -f "$RES/e1_live.json" ] || { note "e1_live.json missing, skipped"; exit 0; }
cd "$SRC" || exit 0
if ! docker image inspect phishing-api >/dev/null 2>&1; then
  note "building phishing-api image"
  docker compose build api >> "$LOG" 2>&1 || { note "image build failed"; exit 0; }
fi
note "run $DAY start"
docker run --rm --user root \
  --env-file .env \
  -v "$PWD/.env:/app/.env:ro" \
  -v "$PWD/data:/app/data" \
  -v "$PWD/../dataset:/app/dataset:ro" \
  -v "$PWD/experiments/evaluation:/app/evaluation:ro" \
  -v "$PWD/experiments/reports/paper_experiments/scripts:/exp/scripts:ro" \
  -v "$PWD/experiments/reports/paper_experiments/results:/exp/out" \
  -w /exp/scripts phishing-api python e1_weekly.py \
  >> "$RES/e1_weekly.log" 2>&1
rc=$?
note "run $DAY end rc=$rc"
# journal line (section 7); phish / clean counts from the first summary line of this run
first=$(grep -E "^$DAY .*phish [0-9]+ clean [0-9]+" "$RES/e1_weekly.log" | tail -1)
ph=$(echo "$first" | sed -nE 's/.*phish ([0-9]+).*/\1/p'); cl=$(echo "$first" | sed -nE 's/.*clean ([0-9]+).*/\1/p')
J="$RES/nhat_ky_e1_hang_tuan.md"
[ -f "$J" ] || printf '| Ngày (UTC) | Người chạy | phish | clean | Chi phí USD | Lỗi / ghi chú |\n|---|---|---|---|---|---|\n' > "$J"
echo "| $DAY | launchd (tự động) | ${ph:-?} | ${cl:-?} | xem log | rc=$rc; kiểm tra mục 5 của hướng dẫn |" >> "$J"
