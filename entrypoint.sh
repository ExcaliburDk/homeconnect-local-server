#!/bin/sh
set -e

STATE_DB="/data/homeconnect-local.db"
PORT="${HC_PORT:-5002}"
ARGS="--state $STATE_DB --bind 0.0.0.0 --port $PORT"

PURGE_DAYS="${HC_PURGE_DAYS:-${PURGE_DAYS:-30}}"
if [ -n "$PURGE_DAYS" ]; then
    ARGS="$ARGS --purgehistory $PURGE_DAYS"
fi

if [ -n "$EXTERNAL_PORT" ] && [ -z "$HC_EXTERNAL_PORT" ]; then
    export HC_EXTERNAL_PORT="$EXTERNAL_PORT"
fi

exec homeconnect-local $ARGS
