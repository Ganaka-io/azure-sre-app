#!/usr/bin/env bash
# Turn demo failure scenarios on/off. Usage: ./scripts/scenario.sh <scenario> <on|off>
set -euo pipefail

usage() {
  cat <<EOF
Usage: $0 <scenario> <on|off>
       $0 reset

Scenarios:
  latency          Adds 5s delay to every /api call           (alert: slow-response)
  errors           30% of /api calls return HTTP 500          (alert: http-5xx)
  memory-leak      Unbounded in-process cache grows ~50MB/min  (alert: high-memory)
  cpu              Background CPU burn on the plan            (alert: high-cpu)
  health           /health returns 503                        (alerts: health-check, availability)
  bad-config       Deletes CATALOG_CONTAINER app setting -> app crashes on startup
  storage-network  Disables public network access on storage -> /api/products 503
  app-down         Stops the web app                          (alert: availability)
  reset            Turns every scenario off
EOF
  exit 1
}

[[ $# -ge 1 ]] || usage
SCENARIO="$1"
STATE="${2:-}"
[[ "$SCENARIO" == "reset" || "$STATE" == "on" || "$STATE" == "off" ]] || usage

# macOS bash 3.2 can't `source <(...)`, so use eval.
eval "$(azd env get-values)"
RG="$RESOURCE_GROUP"
APP="$WEB_APP_NAME"
ST="$STORAGE_ACCOUNT_NAME"

set_settings() {
  az webapp config appsettings set -g "$RG" -n "$APP" --settings "$@" -o none
}

on() { [[ "$STATE" == "on" ]]; }
pick() { if on; then echo "$1"; else echo "$2"; fi; }

case "$SCENARIO" in
  latency)        set_settings "FAULT_LATENCY_MS=$(pick 5000 0)" ;;
  errors)         set_settings "FAULT_ERROR_RATE_PERCENT=$(pick 30 0)" ;;
  memory-leak)    set_settings "FAULT_MEMORY_LEAK=$(pick true false)" ;;
  cpu)            set_settings "FAULT_CPU_SPIKE=$(pick true false)" ;;
  health)         set_settings "FAULT_HEALTH_FAIL=$(pick true false)" ;;
  bad-config)
    if on; then
      az webapp config appsettings delete -g "$RG" -n "$APP" --setting-names CATALOG_CONTAINER -o none
    else
      set_settings CATALOG_CONTAINER=catalog
    fi ;;
  storage-network)
    az storage account update -g "$RG" -n "$ST" --public-network-access "$(pick Disabled Enabled)" -o none ;;
  app-down)       az webapp "$(pick stop start)" -g "$RG" -n "$APP" ;;
  reset)
    set_settings FAULT_LATENCY_MS=0 FAULT_ERROR_RATE_PERCENT=0 FAULT_MEMORY_LEAK=false \
      FAULT_CPU_SPIKE=false FAULT_HEALTH_FAIL=false CATALOG_CONTAINER=catalog
    az storage account update -g "$RG" -n "$ST" --public-network-access Enabled -o none
    az webapp start -g "$RG" -n "$APP"
    ;;
  *) usage ;;
esac

echo "Scenario '$SCENARIO' ${STATE:-reset} applied to $APP."
