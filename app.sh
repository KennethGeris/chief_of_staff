#!/usr/bin/env bash
# Small launcher for the local Chief of Staff Docker and host environments.
# Run from Git Bash or WSL: ./app.sh start
# PowerShell users can use the app.ps1 wrapper: ./app start

set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

ENV_FILE="$ROOT_DIR/.env.local"
EXAMPLE_FILE="$ROOT_DIR/.env.example"

usage() {
  cat <<'USAGE'
Usage: ./app.sh <command> [args]     (PowerShell: ./app <command> [args])

Commands:
  start         Build and start the dashboard/API container
  local         Start the host dashboard with uv run cos ui
  stop          Stop running containers without removing them
  down          Stop and remove containers and the Compose network
  restart       Restart the container
  logs [svc]    Follow logs; defaults to app
  status        Show Compose service status
  cli [args]    Run cos inside the container (default: cos --help)
  init          Initialize the container database and baseline policy
  check         Run uv sync --frozen and the test suite
  help          Show this message

Examples:
  ./app.sh start
  ./app.sh cli project list
  ./app.sh cli task create PROJECT-0001 "Triage inbox" --criteria "Tests pass"
  ./app.sh logs
USAGE
}

ensure_env() {
  if [[ ! -f "$ENV_FILE" ]]; then
    cp "$EXAMPLE_FILE" "$ENV_FILE"
    printf 'Created .env.local from .env.example.\n' >&2
  fi
}

load_env() {
  if [[ -f "$ENV_FILE" ]]; then
    set -a
    # shellcheck disable=SC1090
    source "$ENV_FILE"
    set +a
  fi
}

require_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    printf 'Docker is required for this command.\n' >&2
    exit 1
  fi
  if ! docker compose version >/dev/null 2>&1; then
    printf 'Docker Compose v2 is required for this command.\n' >&2
    exit 1
  fi
}

compose() {
  docker compose --env-file "$ENV_FILE" "$@"
}

command_name="${1:-help}"
if (( $# > 0 )); then
  shift
fi

case "$command_name" in
  start)
    require_docker
    ensure_env
    load_env
    compose up --build -d app
    printf 'Chief of Staff dashboard: http://%s:%s/ui\n' \
      "${COS_HOST:-127.0.0.1}" "${COS_PORT:-8765}"
    ;;
  local)
    ensure_env
    load_env
    uv sync --frozen
    printf 'Host dashboard: http://%s:%s/ui\n' \
      "${COS_HOST:-127.0.0.1}" "${COS_PORT:-8765}"
    uv run cos ui --host "${COS_HOST:-127.0.0.1}" --port "${COS_PORT:-8765}"
    ;;
  stop)
    require_docker
    ensure_env
    compose stop
    ;;
  down)
    require_docker
    ensure_env
    compose down
    ;;
  restart)
    require_docker
    ensure_env
    compose restart app
    ;;
  logs)
    require_docker
    ensure_env
    service="${1:-app}"
    compose logs -f "$service"
    ;;
  status)
    require_docker
    ensure_env
    compose ps
    ;;
  cli)
    require_docker
    ensure_env
    if (( $# == 0 )); then
      set -- --help
    fi
    compose run --rm app cos "$@"
    ;;
  init)
    require_docker
    ensure_env
    compose run --rm app cos init
    ;;
  check)
    uv sync --frozen
    uv run pytest -q
    ;;
  help|--help|-h)
    usage
    ;;
  *)
    printf 'Unknown command: %s\n\n' "$command_name" >&2
    usage >&2
    exit 1
    ;;
esac
