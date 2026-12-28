#!/usr/bin/env bash
# Smoke test of an Arco managed runtime image, without Lambda: checks the paths AWS requires and runs the image's
# ENTRYPOINT the way Lambda does, with a function zip whose bootstrap reports what the runtime gave it.
# Usage: scripts/runtime-smoke.sh <image> <expected-php-version>
set -euo pipefail
IMAGE="${1:?image reference}"
PHP_VERSION="${2:?expected PHP version}"
[[ "$PHP_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "invalid php version: $PHP_VERSION" >&2; exit 1; }
run() { docker run --rm --platform linux/arm64 --network none "$@"; }

# AWS: /opt is for layers and /tmp must stay empty, /var/task must be an empty directory, /etc/hosts and
# /etc/resolv.conf must exist.
LAYOUT="$(run --entrypoint /bin/sh "$IMAGE" -c 'ls -A /opt /tmp /var/task 2>&1; test -e /etc/hosts && test -e /etc/resolv.conf && echo etc-ok; test -x /usr/local/bin/php && test -x /var/runtime/bootstrap && echo exec-ok')"
[[ "$LAYOUT" == $'/opt:\n\n/tmp:\n\n/var/task:\netc-ok\nexec-ok' ]] || { echo "unexpected image layout:" >&2; echo "$LAYOUT" >&2; exit 1; }

TASK="$(mktemp -d)"; trap 'rm -rf "$TASK"' EXIT
cat > "$TASK/bootstrap" <<'SH'
#!/bin/sh
printf '%s %s %s %s\n' "$ARCO_RUNTIME_CONTRACT" "$ARCO_PHP_BINARY" "$("$ARCO_PHP_BINARY" -n -r 'echo PHP_VERSION;')" "$1"
SH
chmod 0755 "$TASK/bootstrap"
# Lambda runs the ENTRYPOINT with the function's handler as the last argument and mounts the zip at /var/task.
OUT="$(run -e LAMBDA_TASK_ROOT=/var/task -v "$TASK:/var/task:ro" "$IMAGE" my.handler)"
[[ "$OUT" == "c1 /usr/local/bin/php $PHP_VERSION my.handler" ]] || { echo "unexpected bootstrap output: $OUT" >&2; exit 1; }
echo "runtime image ok: contract c1, PHP $PHP_VERSION"
