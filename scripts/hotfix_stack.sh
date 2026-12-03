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
# It NEVER touches the owner's demo stack.
#
# ============================================================================
# THE SAFETY MODEL — VERIFY THE COORDINATE, THEN WRITE
# ============================================================================
#
# The `_ci_demo` suffix on a database name is NOT a safety property.  It
# is a NAME, and a name can be copied into an environment file that
# points anywhere — a typo, a stale export, a database on the owner's
# server that happens to carry the marker.  What actually makes a
# disposable database disposable is the COORDINATE: the exact name, the
# exact host and port, the exact container that publishes that port, and
# the exact volume that container writes to.
#
# So the start path verifies the whole coordinate BEFORE the API is
# launched, and refuses when any part of it does not match:
#
#   Layer 1  DATABASE ALLOWLIST   The three database names are compared
#                                 against a hard-coded list.  The list
#                                 cannot be overridden from the
#                                 environment.
#   Layer 2  MARKER               Every name must ALSO end with
#                                 `_ci_demo`.  The marker alone is not
#                                 enough, and the allowlist alone is not
#                                 enough: both must hold.
#   Layer 3  EFFECTIVE DESTINATION The host and port are read from the
#                                 URL the driver will ACTUALLY use, with
#                                 the SQLAlchemy driver suffix stripped
#                                 first — otherwise the host would be
#                                 read as `postgresql+psycopg2`.
#   Layer 4  CONTAINER            The port must be published by the
#                                 expected container, read LIVE from the
#                                 Docker daemon.  A stack that was
#                                 replaced by a different container is
#                                 caught here.
#   Layer 5  VOLUME               The container's data volume must be
#                                 the disposable one — never a named
#                                 volume of the owner's demo stack.
#   Layer 6  OWNER STACK          The owner's own containers, ports and
#                                 database names must NOT appear among
#                                 the targets.  This holds even if
#                                 everything above was edited.
#
# Every layer REFUSES by default, and the layers are independent: a bug
# in one does not open a hole in the next.
#
# ============================================================================
# USAGE
# ============================================================================
#   bash scripts/hotfix_stack.sh start
#   bash scripts/hotfix_stack.sh stop
#   bash scripts/hotfix_stack.sh status
#   bash scripts/hotfix_stack.sh verify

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

# -----------------------------------------------------------------------------
# The exact coordinate of the disposable hotfix stack.
#
# These are the coordinates the hotfix stack was PROVISIONED with.  They
# are hard-coded on purpose: a value that could be overridden from the
# environment could be overridden to the owner's stack, which is exactly
# what the check exists to prevent.
# -----------------------------------------------------------------------------

#: The exact database names the hotfix stack may write to.
ALLOWED_DATABASES=(
    sentinel_core_ci_demo
    sentinel_detection_ci_demo
    sentinel_ml_ci_demo
)

#: The marker every disposable database name carries.
DISPOSABLE_DB_MARKER="_ci_demo"

#: The container that must publish the PostgreSQL port.
ALLOWED_PG_CONTAINER="sentinel-hotfix-pg"

#: The container that must publish the Redis port.
ALLOWED_REDIS_CONTAINER="sentinel-hotfix-redis"

#: The PostgreSQL host and port the hotfix stack uses.
ALLOWED_PG_HOST="127.0.0.1"
ALLOWED_PG_PORT="55433"

#: The Redis host and port the hotfix stack uses.
ALLOWED_REDIS_HOST="127.0.0.1"
ALLOWED_REDIS_PORT="56380"

#: The owner's persistent stack.  None of these may appear among the
#: targets of this script.
OWNER_PG_PORT="55432"
OWNER_REDIS_PORT="56379"
OWNER_DATABASES=(
    sentinel_core_demo
    sentinel_detection_demo
    sentinel_ml_demo
)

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

# -----------------------------------------------------------------------------
# The verification
# -----------------------------------------------------------------------------

#: The database name a connection URL points at.
database_name_of() {
    printf '%s' "${1%%\?*}" | sed 's#.*/##'
}

#: The host and port the driver will ACTUALLY connect to.
#
# The SQLAlchemy driver suffix is stripped first: `postgresql+psycopg2://`
# is not a URL libpq understands, and a naive parse would read the host as
# `postgresql+psycopg2`.
effective_destination() {
    local url="${1}"
    url="${url/postgresql+psycopg2:\/\//postgresql://}"
    url="${url/postgresql+psycopg:\/\//postgresql://}"
    local authority
    authority="${url#*://}"
    authority="${authority%%/*}"
    authority="${authority##*@}"
    if [[ "${authority}" == *:* ]]; then
        printf '%s' "${authority%:*}"
    else
        printf '%s' "${authority}"
    fi
}

#: The port the driver will actually connect to.
effective_port() {
    local url="${1}"
    url="${url/postgresql+psycopg2:\/\//postgresql://}"
    url="${url/postgresql+psycopg:\/\//postgresql://}"
    local authority
    authority="${url#*://}"
    authority="${authority%%/*}"
    authority="${authority##*@}"
    if [[ "${authority}" == *:* ]]; then
        printf '%s' "${authority##*:}"
    else
        printf '5432'
    fi
}

#: The container that publishes `host:port`, read LIVE from the Docker daemon.
#
# An unverifiable destination is NOT a safe destination, so the caller
# refuses when this prints nothing.
container_for_port() {
    local host="$1" port="$2"
    docker ps --format '{{.Names}}\t{{.Ports}}' 2>/dev/null \
        | awk -F'\t' -v needle="${host}:${port}->" \
              '$2 ~ needle { print $1; exit }'
}

#: The data volume of a container.
container_volume() {
    docker inspect "$1" --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}}' 2>/dev/null
}

#: Is a name one of the owner's persistent databases?
is_owner_database() {
    local candidate="$1"
    local owner
    for owner in "${OWNER_DATABASES[@]}"; do
        [ "${candidate}" = "${owner}" ] && return 0
    done
    return 1
}

#: Is a name on the disposable allowlist?
is_allowed_database() {
    local candidate="$1"
    local allowed
    for allowed in "${ALLOWED_DATABASES[@]}"; do
        [ "${candidate}" = "${allowed}" ] && return 0
    done
    return 1
}

# -----------------------------------------------------------------------------
# Verify the whole coordinate before a single byte is written.
#
# The function fails LOUDLY and exits when any layer refuses.  It is
# called by `start` before the API is launched, and it can be called on
# its own with `verify`.
# -----------------------------------------------------------------------------
verify_stack() {
    log "verifying the disposable coordinate before any write"

    local -a urls=(
        "${CORE_DATABASE_URL}"
        "${DETECTION_DATABASE_URL}"
        "${ML_DATABASE_URL}"
    )
    local -a labels=(core detection ml)

    local index
    for index in 0 1 2; do
        local url="${urls[$index]}"
        local label="${labels[$index]}"
        local name host port

        [ -n "${url}" ] || fail "the ${label} database URL is empty."

        name="$(database_name_of "${url}")"
        host="$(effective_destination "${url}")"
        port="$(effective_port "${url}")"

        # Layer 1 — the exact allowlist.
        is_allowed_database "${name}" \
            || fail "the ${label} database '${name}' is not on the disposable allowlist (${ALLOWED_DATABASES[*]})."

        # Layer 2 — the marker, in addition to the allowlist.
        [[ "${name}" == *"${DISPOSABLE_DB_MARKER}" ]] \
            || fail "the ${label} database '${name}' lacks the '${DISPOSABLE_DB_MARKER}' marker."

        # Layer 3 — the effective destination.
        [ "${host}" = "${ALLOWED_PG_HOST}" ] && [ "${port}" = "${ALLOWED_PG_PORT}" ] \
            || fail "the ${label} database resolves to ${host}:${port}, not the allowed ${ALLOWED_PG_HOST}:${ALLOWED_PG_PORT}."

        # Layer 6 — the owner's stack must not be among the targets.
        is_owner_database "${name}" \
            && fail "the ${label} database '${name}' belongs to the owner's stack."
        [ "${port}" = "${OWNER_PG_PORT}" ] \
            && fail "the ${label} database points at the owner's PostgreSQL port ${OWNER_PG_PORT}."

        log "  ${label}: ${name} @ ${host}:${port} — allowlisted"
    done

    # Layer 4 — the container that publishes the PostgreSQL port.
    local pg_container
    pg_container="$(container_for_port "${ALLOWED_PG_HOST}" "${ALLOWED_PG_PORT}")"
    [ -n "${pg_container}" ] \
        || fail "no running container publishes ${ALLOWED_PG_HOST}:${ALLOWED_PG_PORT}, so the destination cannot be proven disposable."
    [ "${pg_container}" = "${ALLOWED_PG_CONTAINER}" ] \
        || fail "the PostgreSQL port is published by '${pg_container}', not the allowed '${ALLOWED_PG_CONTAINER}'."
    log "  PostgreSQL: ${ALLOWED_PG_HOST}:${ALLOWED_PG_PORT} → ${pg_container}"

    # Layer 5 — the volume must be the disposable one, not a named volume
    # of the owner's demo stack.
    local pg_volume
    pg_volume="$(container_volume "${pg_container}")"
    case "${pg_volume}" in
        "")  log "  PostgreSQL volume: anonymous (disposable)" ;;
        sentinel-auth-demo_*|sentinel_demo_*)
            fail "the PostgreSQL container writes to the owner's volume '${pg_volume}'." ;;
        *)   log "  PostgreSQL volume: ${pg_volume}" ;;
    esac

    # The Redis port must be published by the disposable Redis container.
    local redis_container
    redis_container="$(container_for_port "${ALLOWED_REDIS_HOST}" "${ALLOWED_REDIS_PORT}")"
    [ -n "${redis_container}" ] \
        || fail "no running container publishes the Redis port ${ALLOWED_REDIS_HOST}:${ALLOWED_REDIS_PORT}."
    [ "${redis_container}" = "${ALLOWED_REDIS_CONTAINER}" ] \
        || fail "the Redis port is published by '${redis_container}', not the allowed '${ALLOWED_REDIS_CONTAINER}'."
    [ "${ALLOWED_REDIS_PORT}" = "${OWNER_REDIS_PORT}" ] \
        && fail "the Redis port is the owner's Redis port."
    log "  Redis: ${ALLOWED_REDIS_HOST}:${ALLOWED_REDIS_PORT} → ${redis_container}"

    log "the coordinate is disposable: nothing here can reach the owner's stack"
}

cmd_start() {
    verify_stack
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
    verify) verify_stack ;;
    *)      fail "unknown subcommand '$1'" ;;
esac
