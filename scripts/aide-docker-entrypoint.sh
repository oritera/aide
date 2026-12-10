#!/usr/bin/env sh
set -eu

mode="${1:-${AIDE_MODE:-gateway}}"
if [ "$#" -gt 0 ]; then
  shift
fi

: "${AIDE_HOST:=0.0.0.0}"
: "${AIDE_PORT:=8000}"
: "${AIDE_WORKSPACE:=/workspace}"
: "${AIDE_DATA_ROOT:=/data}"
: "${AIDE_THREADS:=5}"

mkdir -p "$AIDE_WORKSPACE" "$AIDE_DATA_ROOT"

case "$mode" in
  gateway)
    exec aide gateway \
      --workspace "$AIDE_WORKSPACE" \
      --host "$AIDE_HOST" \
      --port "$AIDE_PORT" \
      "$@"
    ;;
  worker)
    if [ -n "${AIDE_GATEWAY_URL:-}" ]; then
      exec aide worker \
        --workspace "$AIDE_WORKSPACE" \
        --host "$AIDE_HOST" \
        --port "$AIDE_PORT" \
        --thread "$AIDE_THREADS" \
        --gateway "$AIDE_GATEWAY_URL" \
        "$@"
    fi
    exec aide worker \
      --workspace "$AIDE_WORKSPACE" \
      --host "$AIDE_HOST" \
      --port "$AIDE_PORT" \
      --thread "$AIDE_THREADS" \
      "$@"
    ;;
  aide|cli)
    exec aide "$@"
    ;;
  sh|bash|python|python3|mtp|ioa|codex|claude)
    exec "$mode" "$@"
    ;;
  *)
    exec "$mode" "$@"
    ;;
esac
