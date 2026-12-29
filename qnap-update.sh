#!/bin/sh
set -eu

# ==============================================================================
# QNAP / Docker Updater for Home Connect Local Server
# ==============================================================================

PATH="$PATH:/share/CACHEDEV1_DATA/.qpkg/container-station/bin:/usr/local/bin"

HOST_PORT="${HOST_PORT:-5002}"
CONTAINER_PORT="${CONTAINER_PORT:-5002}"
CONTAINER_NAME="${CONTAINER_NAME:-HomeConnect-Local-Server}"
IMAGE_NAME="${IMAGE_NAME:-homeconnect-local:latest}"
DATA_VOLUME="${DATA_VOLUME:-homeconnect-local-server-data}"
MQTT_HOST="${MQTT_HOST:-10.0.0.181}"
MQTT_PORT="${MQTT_PORT:-1883}"

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
PROJECT_DIR="${PROJECT_DIR:-$SCRIPT_DIR}"

WORK_DIR="/tmp/homeconnect-local-build.$$"
DOCKER_HOME="$WORK_DIR/docker-home"
mkdir -p "$DOCKER_HOME/.docker"
cleanup() {
    rm -rf "$WORK_DIR"
}
trap cleanup EXIT INT TERM

docker_cmd() {
    HOME="$DOCKER_HOME" DOCKER_CONFIG="$DOCKER_HOME/.docker" docker "$@"
}

echo "=========================================================="
echo " Building & Deploying Home Connect Local Server"
echo " Container:   $CONTAINER_NAME ($IMAGE_NAME)"
echo " Network:     host (mDNS + LAN discovery enabled)"
echo " Volume:      $DATA_VOLUME"
echo " Port:        $CONTAINER_PORT"
echo " MQTT Broker: $MQTT_HOST:$MQTT_PORT"
echo " Project Dir: $PROJECT_DIR"
echo "=========================================================="

docker_cmd build -t "$IMAGE_NAME" "$PROJECT_DIR"

if docker_cmd ps -a --format '{{.Names}}' | grep -qx "$CONTAINER_NAME"; then
    echo "Stopping and replacing existing container: $CONTAINER_NAME..."
    docker_cmd stop "$CONTAINER_NAME" >/dev/null 2>&1 || true
    docker_cmd rm "$CONTAINER_NAME" >/dev/null 2>&1 || true
fi

docker_cmd volume create "$DATA_VOLUME" >/dev/null

docker_cmd run -d \
    --name "$CONTAINER_NAME" \
    --restart unless-stopped \
    --network host \
    -e TZ=Europe/Copenhagen \
    -e HC_PORT="$CONTAINER_PORT" \
    -e EXTERNAL_PORT="$HOST_PORT" \
    -e HOME_NAME="${HOME_NAME:-Home Connect Local Server}" \
    -e MQTT_ENABLED="${MQTT_ENABLED:-true}" \
    -e MQTT_HOST="$MQTT_HOST" \
    -e MQTT_PORT="$MQTT_PORT" \
    -e MQTT_TOPIC="${MQTT_TOPIC:-homeconnect}" \
    -e HASS_PREFIX="${HASS_PREFIX:-homeassistant}" \
    -e HASS_DISCOVERY="${HASS_DISCOVERY:-curated}" \
    -v "$DATA_VOLUME:/data" \
    "$IMAGE_NAME" >/dev/null

sleep 2
docker_cmd ps --filter "name=^/${CONTAINER_NAME}$" --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'
