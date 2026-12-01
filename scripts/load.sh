#!/usr/bin/env bash
# Generate traffic so metrics/alerts fire. Usage: DURATION=600 BAD_ORDERS=1 ./scripts/load.sh
set -uo pipefail

# macOS bash 3.2 can't `source <(...)`, so use eval.
eval "$(azd env get-values)"
URL="${WEB_APP_URL:?WEB_APP_URL not set - run azd up first}"
DURATION="${DURATION:-600}"
BAD_ORDERS="${BAD_ORDERS:-0}"

request() {
  local method="$1" path="$2" body="${3:-}"
  if [[ -n "$body" ]]; then
    code=$(curl -s -o /dev/null -w "%{http_code}" --max-time 30 -X "$method" \
      -H "Content-Type: application/json" -d "$body" "$URL$path")
  else
    code=$(curl -s -o /dev/null -w "%{http_code}" --max-time 30 -X "$method" "$URL$path")
  fi
  echo "$(date +%T) $code $method $path"
}

echo "Sending traffic to $URL for ${DURATION}s (BAD_ORDERS=$BAD_ORDERS)"
end=$((SECONDS + DURATION))
while (( SECONDS < end )); do
  request GET /api/products &
  request GET "/api/products/sku-00$((RANDOM % 4 + 1))" &
  request POST /api/orders '{"product_id":"sku-002","quantity":2}' &
  if [[ "$BAD_ORDERS" == "1" ]]; then
    request POST /api/orders '{"product_id":"sku-999","quantity":1}' &
  fi
  wait
  sleep 1
done
