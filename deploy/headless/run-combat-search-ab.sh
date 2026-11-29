#!/usr/bin/env bash
set -euo pipefail
P=/home/ubuntu/headless-spire-poc
W="$(realpath -e "$P/current-collector")"
case "$W" in "$P"/runtime-acceptance-*) ;; *) exit 78;; esac
[[ $# == 3 && "$1" =~ ^[a-z0-9][a-z0-9-]{0,42}$ ]] || exit 64
B="$W/reports/combat-search-ab/$1"
[[ "$(realpath -e "$B")" == "$B" ]] || exit 78
PY=/home/ubuntu/miniforge3/envs/spire/bin/python
export PYTHONPATH="$B/overlay" PYTHONDONTWRITEBYTECODE=1
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
unset DISPLAY WAYLAND_DISPLAY JAVA_TOOL_OPTIONS JDK_JAVA_OPTIONS _JAVA_OPTIONS
cd "$W/saves"
cmd=("$PY" -u -m sts_ai_framework.headless.combat_ab --root "$W" --batch "$1" --checkpoint "$2")
if [[ "$3" == --preflight ]]; then
    exec "${cmd[@]}"
fi
[[ ( "$3" == --run || "$3" == --smoke-only || "$3" == --formal-only ) && ! -e "$B/status.json" ]] || exit 64
env_flags=()
for key in PYTHONPATH PYTHONDONTWRITEBYTECODE OMP_NUM_THREADS OPENBLAS_NUM_THREADS MKL_NUM_THREADS; do
    env_flags+=("--setenv=$key=${!key}")
done
exec sudo -n systemd-run --unit="aiplayspire-combat-search-ab-$1" \
    --uid="$(id -u)" --gid="$(id -g)" --working-directory="$W/saves" \
    --property=Restart=no --property="StandardOutput=append:$B/supervisor.log" \
    --property=StandardError=inherit "${env_flags[@]}" "${cmd[@]}" "$3"
