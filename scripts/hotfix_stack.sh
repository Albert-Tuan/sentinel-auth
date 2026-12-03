#!/usr/bin/env bash
# Sentinel Auth — IAM LOCK HOTFIX — disposable stack runner.
#
# Starts the API, the SMTP sink and the Vite dev server against the
# DISPOSABLE hotfix stack:
#
#   PostgreSQL  127.0.0.1:55433   (container sentinel-hotfix-pg)
#   Redis       127.0.0.1:56380   (container sentinel-hotfix-redis)
#   API         127.0.0.1:59000
#   Vite        127.0.0.1:59173
#   SMTP sink   127.0.0.1:51026
#
# It NEVER touches the owner's demo stack: the ports are all different and
# the database names carry the `_ci_demo` marker.
#
# Usage:
#   bash scripts/hotfix_stack.sh start
#   bash scripts/hotfix_stack.sh stop
#   bash scripts/hotfix_stack.sh status

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_ROOT}"

HOTFIX_ENV_FILE="${HOTFIX_ENV_FILE:-${REPO_ROOT}/.ci/hotfix/hotfix.env}"
HOTFIX_STATE_DIR="${REPO_ROOT}/.ci/hotfix"
HOTFIX_LOG_DIR="${HOTFIX_STATE_DIR}/log"

log()  { printf '\033[1m[hotfix]\033[0m %s\n' "$*"; }
fail() { printf '\033[31m[hotfix] ERROR:\033[0m %s\n' "$*" >&2; exit 1; }

load_env() {
    [ -f "${HOTFIX_ENV_FILE}" ] || fail "the hotfix environment file '${HOTFIX_ENV_FILE}' does not exist."
    set -a
    # shellcheck disable=SC1090
    . "${HOTFIX_ENV_FILE}"
    set +a
}

load_env

mkdir -p "${HOTFIX_LOG_DIR}"

pid_file() { printf '%s/%s.pid' "${HOTFIX_STATE_DIR}" "$1"; }
log_file() { printf '%s/%s.log' "${HOTFIX_LOG_DIR}" "$1"; }

is_running() {
    local file
    file="$(pid_file "$1")"
    [ -f "${file}" ] && kill -0 "$(cat "${file}")" 2>/dev/null
}

stop_process() {
    local name="$1"
    local pid
    pid="$(cat "$(pid_file "${name}")" 2>/dev/null || echo "")"
    if [ -n "${pid}" ] && kill -0 "${pid}" 2>/dev/null; then
        log "stopping ${name} (pid ${pid})"
        kill -TERM -- "-${pid}" 2>/dev/null || kill -TERM "${pid}" 2>/dev/null || true
        local deadline=$(( SECONDS + 15 ))
        while kill -0 "${pid}" 2>/dev/null && [ "${SECONDS}" -lt "${deadline}" ]; do sleep 1; done
        if kill -0 "${pid}" 2>/dev/null; then
            kill -KILL -- "-${pid}" 2>/dev/null || kill -9 "${pid}" 2>/dev/null || true
        fi
    fi
    rm -f "$(pid_file "${name}")"
}

start_smtp() {
    log "starting the SMTP sink on 127.0.0.1:${MFA_SMTP_PORT}"
    rm -f "$(pid_file smtp)"
    local otp_log="${REPO_ROOT}/${MFA_SMTP_LOG}"
    mkdir -p "$(dirname "${otp_log}")"
    nohup python3 scripts/ci_smtp_sink.py \
        --host 127.0.0.1 --port "${MFA_SMTP_PORT}" --log "${otp_log}" \
        >> "$(log_file smtp)" 2>&1 &
    echo $! > "$(pid_file smtp)"
    printf '%s\n' "${otp_log}" > "${HOTFIX_STATE_DIR}/otp-log.path"

    local deadline=$(( SECONDS + 20 ))
    while [ "${SECONDS}" -lt "${deadline}" ]; do
        if python3 -c "import socket,sys; s=socket.socket(); s.settimeout(1); s.connect(('127.0.0.1',${MFA_SMTP_PORT})); s.close()" 2>/dev/null; then
            log "  the SMTP sink is listening"
            return 0
        fi
        sleep 1
    done
    fail "the SMTP sink did not start. See $(log_file smtp)."
}

start_api() {
    log "starting the FastAPI monolith on ${APP_HOST}:${APP_PORT}"
    rm -f "$(pid_file api)"
    env -i \
        PATH="${PATH}" \
        HOME="${HOME}" \
        PYTHONUNBUFFERED=1 \
        TZ=UTC \
        APP_ENV=development \
        POSTGRES_USER="${POSTGRES_USER}" \
        POSTGRES_PASSWORD="${POSTGRES_PASSWORD}" \
        CORE_DB="${CORE_DB}" \
        DETECTION_DB="${DETECTION_DB}" \
        ML_DB="${ML_DB}" \
        CORE_DATABASE_URL="${CORE_DATABASE_URL}" \
        DETECTION_DATABASE_URL="${DETECTION_DATABASE_URL}" \
        ML_DATABASE_URL="${ML_DATABASE_URL}" \
        INTERNAL_SECRET="${INTERNAL_SECRET}" \
        CORE_APP_URL="${CORE_APP_URL}" \
        DETECTION_URL="${DETECTION_URL}" \
        REDIS_URL="${REDIS_URL}" \
        FORWARDED_ALLOW_IPS="${FORWARDED_ALLOW_IPS}" \
        CORS_ALLOWED_ORIGINS="${CORS_ALLOWED_ORIGINS}" \
        RUN_PRE_TOKEN_CHECK="${RUN_PRE_TOKEN_CHECK}" \
        RUN_LOGIN_EVENT_DELIVERY="${RUN_LOGIN_EVENT_DELIVERY}" \
        MFA_SMTP_HOST="${MFA_SMTP_HOST}" \
        MFA_SMTP_PORT="${MFA_SMTP_PORT}" \
        nohup .venv/bin/python -m uvicorn app.main:app \
            --host "${APP_HOST}" --port "${APP_PORT}" --log-level info \
            >> "$(log_file api)" 2>&1 &
    echo $! > "$(pid_file api)"

    local deadline=$(( SECONDS + 90 ))
    while [ "${SECONDS}" -lt "${deadline}" ]; do
        if curl -fsS "http://${APP_HOST}:${APP_PORT}/health" >/dev/null 2>&1; then
            log "  the API is answering"
            return 0
        fi
        sleep 1
    done
    fail "the API did not become ready. See $(log_file api)."
}

start_frontend() {
    log "starting the Vite dev server on 127.0.0.1:${VITE_DEV_PORT}"
    rm -f "$(pid_file web)"
    (
        cd frontend || exit 1
        env -i \
            PATH="${PATH}" \
            HOME="${HOME}" \
            VITE_DEV_PORT="${VITE_DEV_PORT}" \
            VITE_DEV_API_TARGET="${VITE_DEV_API_TARGET}" \
            VITE_API_BASE_URL="" \
            setsid ./node_modules/.bin/vite \
                --host 127.0.0.1 --port "${VITE_DEV_PORT}" \
                >> "$(log_file web)" 2>&1 &
        echo $! > "$(pid_file web)"
    )
    local deadline=$(( SECONDS + 90 ))
    while [ "${SECONDS}" -lt "${deadline}" ]; do
        if curl -fsS "http://127.0.0.1:${VITE_DEV_PORT}/" >/dev/null 2>&1; then
            log "  the frontend is serving"
            return 0
        fi
        sleep 1
    done
    fail "the frontend did not become ready. See $(log_file web)."
}

cmd_start() {
    start_smtp
    start_api
    start_frontend
    log ""
    log "the hotfix stack is up:"
    log "  API      http://${APP_HOST}:${APP_PORT}"
    log "  Frontend http://127.0.0.1:${VITE_DEV_PORT}"
    log "  SMTP     127.0.0.1:${MFA_SMTP_PORT}"
}

cmd_stop() {
    stop_process web
    stop_process api
    stop_process smtp
    log "the hotfix stack processes were stopped"
}

cmd_status() {
    for name in smtp api web; do
        if is_running "${name}"; then
            log "${name}: running (pid $(cat "$(pid_file "${name}")"))"
        else
            log "${name}: stopped"
        fi
    done
}

case "${1:-start}" in
    start)  cmd_start ;;
    stop)   cmd_stop ;;
    status) cmd_status ;;
    *)      fail "unknown subcommand '$1'" ;;
esac
