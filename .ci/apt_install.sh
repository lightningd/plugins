#!/usr/bin/env bash
set -euo pipefail

is_installed() {
    dpkg-query -W -f='${Status}\n' "$1" 2>/dev/null | grep -qx 'install ok installed'
}

need_eatmydata=0
if ! is_installed eatmydata; then
    need_eatmydata=1
fi

extra_missing=()
for pkg in "$@"; do
    if [ "$pkg" != "eatmydata" ] && ! is_installed "$pkg"; then
        extra_missing+=("$pkg")
    fi
done

if [ "$need_eatmydata" -eq 0 ] && [ "${#extra_missing[@]}" -eq 0 ]; then
    echo "All requested apt packages already installed; skipping apt-get."
    exit 0
fi

# GitHub ubuntu-24.04 runners pre-configure packages.microsoft.com, which we
# do not use and which transiently returns 403 Forbidden on apt-get update.
sudo rm -f /etc/apt/sources.list.d/microsoft-prod.list /etc/apt/sources.list.d/microsoft-prod.sources

APT_OPTS=(
    -o Acquire::http::Timeout=30
    -o Acquire::https::Timeout=30
    -o Acquire::Retries=3
)

sudo_retry_timeout() {
    local max_attempts="$1"
    local timeout_secs="$2"
    shift 2
    local attempt=1
    local rc=0
    while [ "$attempt" -le "$max_attempts" ]; do
        if sudo env DEBIAN_FRONTEND=noninteractive timeout --kill-after=15 "$timeout_secs" "$@"; then
            return 0
        else
            rc=$?
        fi
        if [ "$attempt" -eq "$max_attempts" ]; then
            echo "Command failed after $max_attempts attempts (rc=$rc): $*" >&2
            return "$rc"
        fi
        echo "Attempt $attempt/$max_attempts failed (rc=$rc), retrying in 5s: $*" >&2
        sleep 5
        attempt=$((attempt + 1))
    done
}

# Download under a hard timeout with retries (idempotent), then unpack offline
# so a stalled mirror can never leave dpkg interrupted mid-install.
apt_install() {
    local wrapper=()
    if [ "${1:-}" = "--eatmydata" ]; then
        wrapper=(eatmydata)
        shift
    fi
    sudo_retry_timeout 3 180 apt-get install --no-install-recommends -y \
        --download-only \
        "${APT_OPTS[@]}" \
        "$@"
    sudo env DEBIAN_FRONTEND=noninteractive ${wrapper[@]+"${wrapper[@]}"} apt-get install --no-install-recommends -y \
        --no-download \
        "$@"
}

sudo_retry_timeout 3 120 apt-get "${APT_OPTS[@]}" update

# Install eatmydata first if needed, then use it to unpack any remaining packages.
if [ "$need_eatmydata" -eq 1 ]; then
    apt_install eatmydata
fi
if [ "${#extra_missing[@]}" -gt 0 ]; then
    apt_install --eatmydata "${extra_missing[@]}"
fi
