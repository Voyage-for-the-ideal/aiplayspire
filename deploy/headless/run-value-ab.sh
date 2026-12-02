#!/usr/bin/env bash
set -euo pipefail
P=/home/ubuntu/headless-spire-poc
W="$(realpath -e "$P/current-collector")"
case "$W" in "$P"/runtime-acceptance-*) ;; *) exit 78;; esac
bash "$W/repo/deploy/headless/run-current-collector.sh" --preflight
export PYTHONPATH="$W/repo" PYTHONDONTWRITEBYTECODE=1
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
unset DISPLAY WAYLAND_DISPLAY JAVA_TOOL_OPTIONS JDK_JAVA_OPTIONS _JAVA_OPTIONS
cd "$W/saves"
exec /home/ubuntu/miniforge3/envs/spire/bin/python -m sts_ai_framework.headless.value_ab --root "$W" "$@"
