#!/bin/sh
set -eu

OCR_PID=""
WORKER_PID=""

cleanup() {
    if [ -n "$WORKER_PID" ]; then
        kill -TERM "$WORKER_PID" 2>/dev/null || true
    fi
    if [ -n "$OCR_PID" ]; then
        kill -TERM "$OCR_PID" 2>/dev/null || true
    fi
}

trap 'cleanup; [ -n "$WORKER_PID" ] && wait "$WORKER_PID" 2>/dev/null || true; exit 0' INT TERM

ocr_enabled_norm=$(printf '%s' "${OCR_ENABLED:-false}" | tr '[:upper:]' '[:lower:]')
ocr_url="${OCR_SERVICE_URL:-http://127.0.0.1:8071/extract}"

if [ "$ocr_enabled_norm" = "1" ] || [ "$ocr_enabled_norm" = "true" ] || [ "$ocr_enabled_norm" = "yes" ]; then
    case "$ocr_url" in
        http://127.0.0.1:*|http://localhost:*)
            /app/.venv/bin/uvicorn ledgerpilot.documents.ocr_service:app \
                --host 127.0.0.1 \
                --port 8071 \
                --no-access-log &
            OCR_PID=$!
            i=0
            while [ "$i" -lt 30 ]; do
                if /app/.venv/bin/python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8071/health', timeout=2)" 2>/dev/null; then
                    echo "INFO: Embedded loopback OCR service ready on http://127.0.0.1:8071"
                    break
                fi
                i=$((i + 1))
                sleep 1
            done
            ;;
    esac
fi

/app/.venv/bin/python -m ledgerpilot.jobs.worker \
    --with-scheduler \
    --concurrency "${JOBS_WORKER_CONCURRENCY:-4}" \
    --poll-interval "${JOBS_POLL_INTERVAL_SECONDS:-0.5}" &
WORKER_PID=$!

wait "$WORKER_PID"
exit_code=$?
if [ -n "$OCR_PID" ]; then
    kill -TERM "$OCR_PID" 2>/dev/null || true
fi
exit "$exit_code"
