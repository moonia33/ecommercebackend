#!/bin/sh
set -e

if [ "${RUN_MIGRATIONS:-0}" = "1" ]; then
    DB_STATEMENT_TIMEOUT_MS=0 python manage.py migrate --noinput
fi

exec "$@"
