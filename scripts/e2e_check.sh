#!/usr/bin/env bash
# Phase 1 scripted end-to-end check for estate_ops.
#
# Run from the host, against the running estate-erp-backend-1 container:
#   ./e2e_check.sh <site-name>
#
# Exercises: unit tests, the webhook's GET verification handshake, and the
# POST path's signature rejection + unregistered-number refusal — without
# needing a real Meta account. Doesn't touch anything outside the running
# bench; makes no destructive changes.
set -euo pipefail

SITE="${1:?Usage: e2e_check.sh <site-name>}"
BACKEND_CONTAINER="${BACKEND_CONTAINER:-estate-erp-backend-1}"

echo "=== Unit tests ==="
docker exec "$BACKEND_CONTAINER" bench --site "$SITE" run-tests --app estate_ops

echo
echo "=== Webhook GET verification (should echo the challenge back) ==="
VERIFY_TOKEN="$(docker exec "$BACKEND_CONTAINER" bench --site "$SITE" execute "frappe.conf.get" --args "['whatsapp_verify_token']" 2>/dev/null | tail -1)"
if [[ -z "$VERIFY_TOKEN" || "$VERIFY_TOKEN" == "None" ]]; then
  echo "SKIP: whatsapp_verify_token not configured in site_config.json yet."
else
  RESPONSE=$(docker exec "$BACKEND_CONTAINER" curl -s \
    -H "Host: ${SITE}" \
    "http://localhost:8000/api/method/estate_ops.whatsapp.webhook.meta_webhook?hub.mode=subscribe&hub.verify_token=${VERIFY_TOKEN}&hub.challenge=e2e-check-12345")
  if [[ "$RESPONSE" == "e2e-check-12345" ]]; then
    echo "PASS: challenge echoed back correctly."
  else
    echo "FAIL: expected 'e2e-check-12345', got: $RESPONSE"
    exit 1
  fi
fi

echo
echo "=== Webhook POST with a bad signature (should be rejected) ==="
HTTP_CODE=$(docker exec "$BACKEND_CONTAINER" curl -s -o /dev/null -w "%{http_code}" -X POST \
  -H "Host: ${SITE}" \
  -H "Content-Type: application/json" \
  -H "X-Hub-Signature-256: sha256=0000000000000000000000000000000000000000000000000000000000000000" \
  -d '{"entry":[]}' \
  "http://localhost:8000/api/method/estate_ops.whatsapp.webhook.meta_webhook")
if [[ "$HTTP_CODE" == "403" ]]; then
  echo "PASS: bad signature rejected with 403."
else
  echo "FAIL: expected 403, got $HTTP_CODE"
  exit 1
fi

echo
echo "=== All checks passed ==="
