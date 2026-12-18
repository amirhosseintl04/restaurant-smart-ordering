#!/usr/bin/env bash
# Demo of the ordering flow without any LLM key (LLM_PROVIDER=stub): order with a suggestion,
# accepting it, a price question and an out-of-scope message, all through Kong.
#
#   cp .env.example .env        # once; placeholders only
#   bash scripts/demo/demo.sh   # builds and starts the stack, then runs the four steps
#
# Stop with: docker compose --env-file .env -f deploy/docker-compose.yml --profile services down -v
set -euo pipefail
cd "$(dirname "$0")/../.."

[ -f .env ] || { echo "Missing .env: run  cp .env.example .env  first." >&2; exit 1; }
compose() { docker compose --env-file .env -f deploy/docker-compose.yml --profile services "$@"; }
env_value() { grep -E "^$1=" .env | head -n 1 | cut -d= -f2- || true; }

PORT="${KONG_PROXY_PORT:-$(env_value KONG_PROXY_PORT)}"
BASE="http://127.0.0.1:${PORT:-8000}"
APIKEY="${GATEWAY_ADAPTER_API_KEY:-$(env_value GATEWAY_ADAPTER_API_KEY)}"
APIKEY="${APIKEY:-replace-me}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
RUN="$(date +%s)"
USER_ID="demo-$RUN"

echo "== Starting the stack (first build takes several minutes)"
compose up -d --build --wait --wait-timeout 300

echo "== Loading the menu projection of tenant rest_42"
compose exec -T conversation-svc python -m conversation_service.rebuild_projection --tenant rest_42

# send <step> <json fields>: UTF-8 body file, so Persian text is never mangled by the shell.
send() {
  step="$1"
  printf '{"channel":"bale","external_user_id":"%s","message_id":"%s-%s",%s}' \
    "$USER_ID" "$RUN" "$step" "$2" > "$TMP/$step.json"
  curl -sS -X POST "$BASE/v1/chat/messages" \
    -H "apikey: $APIKEY" -H "Content-Type: application/json; charset=utf-8" \
    -H "X-Correlation-Id: demo-$RUN-$step" \
    --data-binary "@$TMP/$step.json" > "$TMP/$step.out"
  echo "customer: $2"
  echo "response: $(cat "$TMP/$step.out")"
  echo
}

echo; echo "== 1. Order with a suggestion"
send order '"text":"دو تا همبر مرغ با یه نوشابه خانواده"'
SUGGESTION_ID="$(sed -n 's/.*"suggestion_id":"\([^"]*\)".*/\1/p' "$TMP/order.out")"
[ -n "$SUGGESTION_ID" ] || { echo "No suggestion in the reply; is the projection loaded?" >&2; exit 1; }

echo "== 2. Accept the suggestion (the new total comes from Order)"
send accept "\"action_id\":\"accept_suggestion\",\"suggestion_id\":\"$SUGGESTION_ID\""

echo "== 3. Price question (answered from the menu)"
send price '"text":"سیب زمینی چنده؟"'

echo "== 4. Out of scope"
send away '"text":"هوا چطوره؟"'

echo "== Notification would_notify log lines"
sleep 3
compose logs --no-color notification-svc | grep would_notify | tail -n 5 || echo "(none yet)"
