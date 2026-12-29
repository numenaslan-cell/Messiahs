#!/bin/sh
# Messiahs one-command Docker trial / Messiahs Docker 一鍵試用
# Builds the image locally and runs a guided demo in a throwaway container.
# Nothing is installed on the host, no host folder is mounted, and the container has no network.
set -eu

IMAGE=messiahs-gate:local
MODE=interactive
LANGSEL=

usage() {
  cat <<'EOF'
Usage: ./try.sh [--auto | --ci] [--en | --zh] [--clean]

  (no option)  Build the image and run the interactive demo
  --auto, --ci Run the same demo with scripted answers (non-interactive)
  --en, --zh   Demo language (default: Chinese if your locale is zh*, otherwise English)
  --clean      Remove the locally built image
EOF
}

for arg in "$@"; do
  case "$arg" in
    --auto|--ci) MODE=auto ;;
    --en) LANGSEL=en ;;
    --zh) LANGSEL=zh ;;
    --clean) MODE=clean ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $arg" >&2; usage >&2; exit 2 ;;
  esac
done

if [ -z "$LANGSEL" ]; then
  case "${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}" in
    zh*) LANGSEL=zh ;;
    *) LANGSEL=en ;;
  esac
fi

command -v docker >/dev/null 2>&1 || { echo "Docker is required. Install Docker and run ./try.sh again." >&2; exit 1; }
docker info >/dev/null 2>&1 || { echo "Cannot reach the Docker daemon. Start Docker, or check that your user may run it." >&2; exit 1; }

if [ "$MODE" = clean ]; then
  if docker image inspect "$IMAGE" >/dev/null 2>&1; then docker image rm "$IMAGE"; else echo "Nothing to clean up."; fi
  exit 0
fi

cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1   # Git Bash on Windows: keep container paths unchanged

TTY=-i
if [ "$MODE" = interactive ]; then
  if [ -t 0 ] && [ -t 1 ]; then
    TTY=-it
  else
    echo "No interactive terminal found. Use ./try.sh --auto to watch the demo with scripted answers." >&2
    exit 2
  fi
fi

echo "Building $IMAGE locally (the first build downloads the base image)..."
if ! OUT=$(docker build -t "$IMAGE" . 2>&1); then
  printf '%s\n' "$OUT" >&2
  echo "Docker build failed." >&2
  exit 1
fi

exec docker run --rm "$TTY" --network none --security-opt no-new-privileges \
  "$IMAGE" python3 -u -B /opt/messiahs-trial/trial.py --mode "$MODE" --lang "$LANGSEL"
