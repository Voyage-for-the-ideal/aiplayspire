#!/usr/bin/env bash
set -euo pipefail
W="$(realpath -e "$(dirname "$0")/..")"
P=/home/ubuntu/headless-spire-poc
case "$W" in "$P"/runtime-acceptance-*) ;; *) echo 'Expected isolated runtime root' >&2; exit 78;; esac
[[ -f "$W/ALLOW_RUN_SMOKE" && ! -L "$W/ALLOW_RUN_SMOKE" ]] || { echo 'Run permit missing' >&2; exit 78; }
unset DISPLAY WAYLAND_DISPLAY JAVA_TOOL_OPTIONS JDK_JAVA_OPTIONS _JAVA_OPTIONS
[[ -d "$W/profile-baseline" && -f "$W/profile-baseline-manifest.json" ]] || { echo 'Frozen game profile missing' >&2; exit 78; }
/home/ubuntu/miniforge3/envs/spire/bin/python "$W/tools/check-profile.py" "$W" >&2
if [[ -n "${AIP_FORMAL_ATTEMPT_DIR:-}" ]]; then
    [[ "${AIP_FORMAL_COLLECTION_PROJECT:-}" == "$P" && "$(realpath -e "$P/current-collector")" == "$W" ]] || exit 78
    STAGING="$(realpath -e "$AIP_FORMAL_ATTEMPT_DIR")"
    [[ "$STAGING" == "$AIP_FORMAL_ATTEMPT_DIR" && "$(dirname "$STAGING")" == "$W" && "${STAGING##*/}" =~ ^\.formal-attempt-[a-zA-Z0-9_]+$ ]] || exit 78
    SAVE="$STAGING/save"
    mkdir -m 700 "$SAVE"
else
    mkdir -p "$W/sessions"
    SAVE="$(mktemp -d "$W/sessions/attempt-XXXXXXXX")"
fi
cp -a "$W/profile-baseline/." "$SAVE/"
cd "$SAVE"
exec "$P/toolchains/jdk21/bin/java" -Xms32m -Xmx512m -XX:+UseSerialGC -XX:ActiveProcessorCount=1 -Djava.awt.headless=true \
 -cp "$W/classes:$P/probe-classes:$P/upstream/out:$P/upstream/lib/gson-2.8.8.jar" \
 HeadlessSession "$P/upstream/data" "$SAVE" "$W"
