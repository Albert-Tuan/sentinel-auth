#!/usr/bin/env bash
# Enterprise demo — lifecycle script for the ISOLATED rehearsal stack.
#
# It manages ONLY the `sentinel-auth-entdemo` compose project and the three
# host processes of the rehearsal stack.  It never touches the owner's demo
# stack (`sentinel-auth-demo`), the canonical deployment, or any owner
# database.
#
#   scripts/entdemo_stack.sh start     # infra + SMTP sink + API + frontend
#   scripts/entdemo_stack.sh stop      # stop the processes, KEEP the volumes
#   scripts/entdemo_stack.sh status    # what is running right now
#   scripts/entdemo_stack.sh restart   # stop + start (the data must survive)
#   scripts/entdemo_stack.sh logs      # tail the API log
#   scripts/entdemo_stack.sh verify    # the acceptance checks
#
# The ports are the CANONICAL demo ports (55432/56379/58000/55173/51025):
# this stack took them over from the owner's demo stack, which is retired.
# The database names keep the `_entdemo` marker, so the two datasets stay
# distinguishable even though the ports are shared.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK_ROOT="${REPO_ROOT}/../_demo-enterprise"
cd "${REPO_ROOT}"

: "${COMPOSE_PROJECT_NAME:=sentinel-auth-entdemo}"
: "${ENTDEMO_ENV_FILE:=${WORK_ROOT}/env/entdemo.env}"
: "${ENTDEMO_STATE_DIR:=${WORK_ROOT}/logs}"
: "${ENTDEMO_COMPOSE_FILE:=${WORK_ROOT}/compose/docker-compose.entdemo.yml}"
: "${ENTDEMO_POSTGRES_INIT_DIR:=${HOME}/.cache/sentinel-auth-entdemo/postgres/init}"
: "${ENTDEMO_POSTGRES_SCHEMA_DIR:=${HOME}/.cache/sentinel-auth-entdemo/postgres}"
: "${PYTHON_BIN:=${REPO_ROOT}/.venv/bin/python}"
: "${APP_READY_TIMEOUT:=120}"
: "${FRONTEND_READY_TIMEOUT:=120}"

# The frontend's ``vite`` shim resolves ``node`` from PATH.  The rehearsal
# stack pins Node the same way the owner stack does — Node 22 is the major
# version the CI matrix exercises.
resolve_node() {
    local candidate
    for candidate in /usr/bin/node node; do
        if command -v "${candidate}" >/dev/null 2>&1; then
            if "${candidate}" --version 2>/dev/null | grep -qE '^v22\.'; then
                printf '%s' "${candidate}"
                return 0
            fi
            [ -z "${NODE_FALLBACK:-}" ] && NODE_FALLBACK="${candidate}"
        fi
    done
    printf '%s' "${NODE_FALLBACK:-node}"
}

NODE_BIN="$(resolve_node)"

log()  { printf '\033[1m[entdemo]\033[0m %s\n' "$*"; }
warn() { printf '\033[33m[entdemo]\033[0m %s\n' "$*" >&2; }
fail() { printf '\033[31m[entdemo] ERROR:\033[0m %s\n' "$*" >&2; exit 1; }

mkdir -p "${ENTDEMO_STATE_DIR}"

read -r -a COMPOSE <<< "${COMPOSE_CMD:-docker compose}"
compose() { "${COMPOSE[@]}" --project-name "${COMPOSE_PROJECT_NAME}" -f "${ENTDEMO_COMPOSE_FILE}" "$@"; }

load_env() {
    [ -f "${ENTDEMO_ENV_FILE}" ] || fail "the environment file '${ENTDEMO_ENV_FILE}' does not exist."
    set -a
    # shellcheck disable=SC1090
    . "${ENTDEMO_ENV_FILE}"
    set +a
}

# -----------------------------------------------------------------------------
# The safety guards
# -----------------------------------------------------------------------------

# Every database this script writes into must carry the `_entdemo` marker and
# the three contexts must resolve to three DIFFERENT databases.
validate_config() {
    log "validating the rehearsal configuration"

    local missing=()
    for name in POSTGRES_USER POSTGRES_PASSWORD CORE_DB DETECTION_DB ML_DB \
                CORE_DATABASE_URL DETECTION_DATABASE_URL ML_DATABASE_URL \
                INTERNAL_SECRET APP_HOST APP_PORT VITE_DEV_PORT \
                POSTGRES_PORT REDIS_PORT MFA_SMTP_PORT CORE_APP_URL DETECTION_URL; do
        [ -z "${!name:-}" ] && missing+=("${name}")
    done
    [ "${#missing[@]}" -eq 0 ] || fail "missing required variable(s): ${missing[*]}"

    [ "${#INTERNAL_SECRET}" -ge 32 ] || fail "INTERNAL_SECRET is shorter than 32 characters."

    local core_db detection_db ml_db
    core_db="$(database_name_of "${CORE_DATABASE_URL}")"
    detection_db="$(database_name_of "${DETECTION_DATABASE_URL}")"
    ml_db="$(database_name_of "${ML_DATABASE_URL}")"

    if [ "${core_db}" = "${detection_db}" ] || [ "${core_db}" = "${ml_db}" ] \
       || [ "${detection_db}" = "${ml_db}" ]; then
        fail "the three bounded contexts must resolve to three DIFFERENT databases, but they resolve to: core='${core_db}', detection='${detection_db}', ml='${ml_db}'."
    fi
    for db in "${core_db}" "${detection_db}" "${ml_db}"; do
        case "${db}" in
            *_entdemo) ;;
            *) fail "the database '${db}' does not carry the '_entdemo' marker. This stack must never be pointed at a shared or an owner database." ;;
        esac
    done

    # The ports must be the CANONICAL demo ports.  This stack took over the
    # owner's ports on purpose, so the old "must not be the owner's ports"
    # rule was replaced by "must be exactly these, and must not collide
    # with another stack that is still running".
    local -a expected_ports=("55432" "56379" "58000" "55173" "51025")
    local -a actual_ports=("${POSTGRES_PORT}" "${REDIS_PORT}" "${APP_PORT}" "${VITE_DEV_PORT}" "${MFA_SMTP_PORT}")
    local i
    for i in "${!expected_ports[@]}"; do
        [ "${actual_ports[$i]}" = "${expected_ports[$i]}" ] || fail \
            "${actual_ports[$i]} is not the canonical demo port ${expected_ports[$i]}. \
This stack owns 55432/56379/58000/55173/51025 and must use exactly those."
    done

    # The owner's own demo stack must not be running on the same ports.
    local owner_running
    owner_running="$(docker ps --filter "label=com.docker.compose.project=sentinel-auth-demo" \
        --format '{{.Names}}' 2>/dev/null || true)"
    if [ -n "${owner_running}" ]; then
        fail "the owner's demo stack is still running (${owner_running}). \
Stop it first with 'scripts/demo_stack.sh stop' — this stack now owns those ports."
    fi

    log "  the configuration is valid"
}

database_name_of() {
    local url="$1"
    printf '%s' "${url}" | sed -E 's#^[a-zA-Z0-9+]+://##; s#^[^/]*/##; s#\?.*$##; s#/+$##'
}

pid_file() { printf '%s/%s.pid' "${ENTDEMO_STATE_DIR}" "$1"; }
log_file() { printf '%s/%s.log' "${ENTDEMO_STATE_DIR}" "$1"; }

is_running() {
    local file
    file="$(pid_file "$1")"
    [ -f "${file}" ] && kill -0 "$(cat "${file}")" 2>/dev/null
}

process_pid() {
    local file
    file="$(pid_file "$1")"
    [ -f "${file}" ] && cat "${file}" || echo ""
}

# The port must be free, or held by THIS project's own container.
port_owner() {
    local port="$1"
    ss -ltnpH "sport = :${port}" 2>/dev/null \
        | grep -oE 'users:\(\("?[^"]+"?[^)]*\)' | head -1 || true
}

own_container_names() {
    docker ps --filter "label=com.docker.compose.project=${COMPOSE_PROJECT_NAME}" --format '{{.Names}}' 2>/dev/null || true
}

port_held_by_own_container() {
    local port="$1" name ports
    for name in $(own_container_names); do
        ports="$(docker port "${name}" 2>/dev/null || true)"
        printf '%s' "${ports}" | grep -oE '[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+:[0-9]+' \
            | grep -qE ":${port}\$" && return 0
    done
    return 1
}

check_ports_free() {
    log "checking the rehearsal ports"
    local conflicts=0 label port owner
    while IFS='|' read -r label port; do
        [ -n "${port}" ] || continue
        if ss -ltnH "sport = :${port}" 2>/dev/null | grep -q .; then
            if port_held_by_own_container "${port}"; then
                log "  port ${port} (${label}) is published by this project's own container"
                continue
            fi
            owner="$(port_owner "${port}")"
            warn "port ${port} (${label}) is already in use${owner:+ by ${owner}}"
            conflicts=$((conflicts + 1))
        fi
    done <<EOF
PostgreSQL|${POSTGRES_PORT}
Redis|${REDIS_PORT}
SMTP sink|${MFA_SMTP_PORT}
API|${APP_PORT}
Frontend|${VITE_DEV_PORT}
EOF
    [ "${conflicts}" -eq 0 ] || fail "${conflicts} rehearsal port(s) are already in use. Nothing was started."
    log "  all rehearsal ports are free"
}

stage_schemas() {
    log "staging the canonical schema files"
    local schemas=(
        "schema-core-v3.4.sql"
        "schema-detection-v3.4.sql"
        "schema-ml-service-v3.3.sql"
    )
    mkdir -p "${ENTDEMO_POSTGRES_INIT_DIR}" "${ENTDEMO_POSTGRES_SCHEMA_DIR}"
    cp -f "${REPO_ROOT}/infra/postgres/init/00-init-databases.sh" "${ENTDEMO_POSTGRES_INIT_DIR}/00-init-databases.sh"
    chmod 0755 "${ENTDEMO_POSTGRES_INIT_DIR}/00-init-databases.sh"
    for schema in "${schemas[@]}"; do
        cp -f "${REPO_ROOT}/infra/postgres/${schema}" "${ENTDEMO_POSTGRES_SCHEMA_DIR}/${schema}"
        chmod 0644 "${ENTDEMO_POSTGRES_SCHEMA_DIR}/${schema}"
    done
    local file staged
    for file in "${REPO_ROOT}/infra/postgres/init/00-init-databases.sh" "${REPO_ROOT}"/infra/postgres/schema-*.sql; do
        staged="${ENTDEMO_POSTGRES_SCHEMA_DIR}/$(basename "${file}")"
        [ -f "${staged}" ] || staged="${ENTDEMO_POSTGRES_INIT_DIR}/$(basename "${file}")"
        cmp -s "${file}" "${staged}" || fail "the staged copy of '$(basename "${file}")' does not match the repository's file."
    done
    log "  the schema files are staged in ${ENTDEMO_POSTGRES_SCHEMA_DIR}"
}

compose_exec() {
    ENTDEMO_POSTGRES_INIT_DIR="${ENTDEMO_POSTGRES_INIT_DIR}" \
    ENTDEMO_POSTGRES_SCHEMA_DIR="${ENTDEMO_POSTGRES_SCHEMA_DIR}" \
        compose exec -T "$@"
}

psql_in() {
    local db="$1" sql="$2"
    compose_exec -e PGPASSWORD="${POSTGRES_PASSWORD}" postgres \
        psql -v ON_ERROR_STOP=1 -U "${POSTGRES_USER}" -d "${db}" -Atc "${sql}" 2>/dev/null || echo ""
}

verify_topology() {
    log "verifying the three-database topology"
    local db tables expected
    for db in "${CORE_DB}:13" "${DETECTION_DB}:12" "${ML_DB}:3"; do
        local name="${db%%:*}"
        expected="${db##*:}"
        tables="$(psql_in "${name}" "SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE';")"
        [ "${tables}" = "${expected}" ] || fail "the database '${name}' has ${tables} base tables, expected ${expected}."
        log "  ${name}: ${tables} base tables"
    done
    log "  cross-context isolation verified"
}

start_smtp_sink() {
    log "starting the SMTP sink on 127.0.0.1:${MFA_SMTP_PORT}"
    rm -f "$(pid_file smtp)"
    local sink_log otp_log
    sink_log="$(log_file smtp)"
    otp_log="${MFA_SMTP_LOG:-${ENTDEMO_STATE_DIR}/entdemo-otp.log}"
    mkdir -p "$(dirname "${otp_log}")"
    nohup "${PYTHON_BIN}" scripts/ci_smtp_sink.py \
        --host 127.0.0.1 --port "${MFA_SMTP_PORT}" --log "${otp_log}" \
        >> "${sink_log}" 2>&1 &
    echo $! > "$(pid_file smtp)"
    printf '%s\n' "${otp_log}" > "${ENTDEMO_STATE_DIR}/otp-log.path"
    local deadline=$(( SECONDS + 20 ))
    while [ "${SECONDS}" -lt "${deadline}" ]; do
        if "${PYTHON_BIN}" -c "import socket,sys; s=socket.socket(); s.settimeout(1); s.connect(('127.0.0.1',${MFA_SMTP_PORT})); s.close()" 2>/dev/null; then
            log "  the SMTP sink is listening (pid $(process_pid smtp))"
            return 0
        fi
        sleep 1
    done
    fail "the SMTP sink did not start. See ${sink_log}."
}

start_api() {
    log "starting the FastAPI monolith on ${APP_HOST}:${APP_PORT}"
    rm -f "$(pid_file api)"
    local api_log
    api_log="$(log_file api)"
    env -i \
        PATH="${PATH}" \
        HOME="${HOME}" \
        PYTHONUNBUFFERED=1 \
        TZ=UTC \
        APP_ENV="${APP_ENV:-development}" \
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
        ML_SERVICE_URL="${ML_SERVICE_URL:-${DETECTION_URL}}" \
        REDIS_URL="${REDIS_URL}" \
        FORWARDED_ALLOW_IPS="${FORWARDED_ALLOW_IPS:-127.0.0.1}" \
        CORS_ALLOWED_ORIGINS="${CORS_ALLOWED_ORIGINS}" \
        RUN_PRE_TOKEN_CHECK="${RUN_PRE_TOKEN_CHECK:-1}" \
        RUN_LOGIN_EVENT_DELIVERY="${RUN_LOGIN_EVENT_DELIVERY:-1}" \
        ${ML_MODEL_PATH:+ML_MODEL_PATH="${ML_MODEL_PATH}"} \
        MFA_SMTP_HOST="${MFA_SMTP_HOST:-127.0.0.1}" \
        MFA_SMTP_PORT="${MFA_SMTP_PORT}" \
        nohup "${PYTHON_BIN}" -m uvicorn app.main:app \
            --host "${APP_HOST}" --port "${APP_PORT}" \
            >> "${api_log}" 2>&1 &
    echo $! > "$(pid_file api)"
    log "  the API was started (pid $(process_pid api)), logging to ${api_log}"
}

wait_for_api() {
    log "waiting for the API to become ready"
    local deadline=$(( SECONDS + APP_READY_TIMEOUT ))
    while [ "${SECONDS}" -lt "${deadline}" ]; do
        if curl -fsS "http://${APP_HOST}:${APP_PORT}/health" >/dev/null 2>&1; then
            log "  the API is answering"
            return 0
        fi
        sleep 1
    done
    fail "the API did not become ready within ${APP_READY_TIMEOUT} seconds. See $(log_file api)."
}

start_frontend() {
    log "starting the Vite dev server on 127.0.0.1:${VITE_DEV_PORT}"
    rm -f "$(pid_file web)"
    local web_log
    web_log="$(log_file web)"
    (
        cd frontend || exit 1
        env -i \
            PATH="$(dirname "${NODE_BIN}"):${PATH}" \
            HOME="${HOME}" \
            VITE_DEV_PORT="${VITE_DEV_PORT}" \
            VITE_DEV_API_TARGET="http://${APP_HOST}:${APP_PORT}" \
            VITE_API_BASE_URL="" \
            setsid ./node_modules/.bin/vite --host 127.0.0.1 --port "${VITE_DEV_PORT}" \
                >> "${web_log}" 2>&1 &
        echo $! > "$(pid_file web)"
    )
    log "  the frontend was started (pid $(process_pid web))"
}

wait_for_frontend() {
    log "waiting for the frontend to become ready"
    local deadline=$(( SECONDS + FRONTEND_READY_TIMEOUT ))
    while [ "${SECONDS}" -lt "${deadline}" ]; do
        if curl -fsS "http://127.0.0.1:${VITE_DEV_PORT}/" >/dev/null 2>&1; then
            log "  the frontend is serving"
            return 0
        fi
        sleep 1
    done
    fail "the frontend did not become ready within ${FRONTEND_READY_TIMEOUT} seconds."
}

stop_process() {
    local name="$1" pid
    pid="$(process_pid "${name}")"
    [ -n "${pid}" ] || return 0
    if kill -0 "${pid}" 2>/dev/null; then
        log "stopping ${name} (pid ${pid})"
        kill -TERM -- "-${pid}" 2>/dev/null || kill "${pid}" 2>/dev/null || true
        local deadline=$(( SECONDS + 15 ))
        while kill -0 "${pid}" 2>/dev/null && [ "${SECONDS}" -lt "${deadline}" ]; do sleep 1; done
        if kill -0 "${pid}" 2>/dev/null; then
            kill -KILL -- "-${pid}" 2>/dev/null || kill -9 "${pid}" 2>/dev/null || true
        fi
    fi
    rm -f "$(pid_file "${name}")"
}

stop_all_processes() {
    stop_process web
    stop_process api
    stop_process smtp
}

cmd_start() {
    load_env
    validate_config
    check_ports_free
    stage_schemas
    log "starting the infrastructure"
    ENTDEMO_POSTGRES_INIT_DIR="${ENTDEMO_POSTGRES_INIT_DIR}" \
    ENTDEMO_POSTGRES_SCHEMA_DIR="${ENTDEMO_POSTGRES_SCHEMA_DIR}" \
        compose up -d
    log "waiting for PostgreSQL"
    local deadline=$(( SECONDS + 90 ))
    while [ "${SECONDS}" -lt "${deadline}" ]; do
        if compose_exec -e PGPASSWORD="${POSTGRES_PASSWORD}" postgres pg_isready -U "${POSTGRES_USER}" -d postgres >/dev/null 2>&1; then
            log "  PostgreSQL is accepting connections"
            break
        fi
        sleep 2
    done
    verify_topology
    start_smtp_sink
    start_api
    wait_for_api
    start_frontend
    wait_for_frontend
    log ""
    log "the rehearsal stack is up:"
    log "  frontend  : http://127.0.0.1:${VITE_DEV_PORT}"
    log "  API       : http://${APP_HOST}:${APP_PORT}"
    log "  readiness : http://${APP_HOST}:${APP_PORT}/ready"
    log "  logs      : ${ENTDEMO_STATE_DIR}"
    log ""
    log "seed the dataset with: scripts/entdemo_seed.py --seed"
}

cmd_stop() {
    load_env
    stop_all_processes
    log "stopping the infrastructure (the rehearsal volumes are KEPT)"
    compose down
    log "the rehearsal stack is stopped; its volumes are intact"
}

cmd_restart() {
    load_env
    validate_config
    stop_all_processes
    cmd_start
}

cmd_status() {
    load_env
    log "infrastructure:"
    compose ps 2>/dev/null || true
    local component label
    for component in smtp api web; do
        case "${component}" in
            smtp) label="SMTP sink " ;;
            api)  label="API       " ;;
            web)  label="frontend  " ;;
        esac
        if is_running "${component}"; then
            log "${label}: running (pid $(process_pid "${component}"))"
        else
            log "${label}: not running"
        fi
    done
    echo
    log "readiness:"
    curl -fsS "http://${APP_HOST}:${APP_PORT}/ready" 2>/dev/null | "${PYTHON_BIN}" -m json.tool || warn "  the API is not answering"
}

cmd_logs() {
    load_env
    tail -n 100 -f "$(log_file api)" 2>/dev/null || echo "no API log"
}

cmd_logs_all() {
    load_env
    for component in api smtp web; do
        echo "--- ${component} ---"
        tail -n 40 "$(log_file "${component}")" 2>/dev/null || echo "no ${component} log"
    done
}

cmd_verify() {
    load_env
    validate_config
    log "running the rehearsal acceptance checks"
    CORE_APP_URL="${CORE_APP_URL}" ENTDEMO_ENV_FILE="${ENTDEMO_ENV_FILE}" \
        "${PYTHON_BIN}" scripts/entdemo_verify.py
}

usage() {
    cat <<'EOF'
usage: scripts/entdemo_stack.sh <command>

  start     start the infrastructure, the SMTP sink, the API and the frontend
  stop      stop everything (the rehearsal volumes are KEPT)
  restart   stop + start again (the data must survive)
  status    show what is running and the readiness state
  verify    run the rehearsal acceptance checks
  logs      tail the API log
  logs-all  show the tail of every component log
EOF
}

main() {
    case "${1:-}" in
        start)    cmd_start ;;
        stop)     load_env; cmd_stop ;;
        restart)  cmd_restart ;;
        status)   cmd_status ;;
        verify)   cmd_verify ;;
        logs)     cmd_logs ;;
        logs-all) cmd_logs_all ;;
        ""|help|-h|--help) usage ;;
        *) usage; fail "unknown command '${1}'" ;;
    esac
}

main "$@"
