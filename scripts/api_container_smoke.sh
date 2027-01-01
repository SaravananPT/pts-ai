#!/bin/sh
# API container smoke test (Phase 15). Offline: mock LLM provider, no simulation.
# Usage: make api-container-smoke
set -eu
export OPSPILOT_API_KEY=smoke-op OPSPILOT_APPROVER_API_KEY=smoke-appr OPSPILOT_LLM__PROVIDER=mock
docker compose -f compose.yml --profile api up -d --build api
trap 'docker compose -f compose.yml --profile api rm -sf api >/dev/null' EXIT
for i in $(seq 1 30); do
  [ "$(docker inspect -f '{{.State.Health.Status}}' opspilot-api)" = healthy ] && break; sleep 2
done
check() { code=$(curl -s -o /dev/null -w '%{http_code}' "$@"); echo "$code"; }
[ "$(check http://127.0.0.1:8000/health)" = 200 ] || { echo FAIL health; exit 1; }
[ "$(check http://127.0.0.1:8000/ready)" = 200 ] || { echo FAIL ready; exit 1; }
[ "$(check -X POST http://127.0.0.1:8000/diagnose -H 'content-type: application/json' \
     -d '{"incident_id":"i","description":"d"}')" = 401 ] || { echo FAIL auth; exit 1; }
[ "$(docker inspect -f '{{.Config.User}}' opspilot-api)" = opspilot ] || { echo FAIL user; exit 1; }
curl -s http://127.0.0.1:8000/metrics | grep -q opspilot_http_requests_total || { echo FAIL metrics; exit 1; }
docker stats --no-stream --format 'memory {{.MemUsage}}' opspilot-api
echo "OK: API container smoke passed"
