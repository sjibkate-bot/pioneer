#!/usr/bin/env bash
# Start or update Pioneer on the VM:  sudo /opt/pioneer/deploy/gcp/start.sh
# Reads the API key and the admin passcode from Google Secret Manager (the VM's service
# account needs Secret Accessor on both), then builds and starts the containers.
set -euo pipefail
cd "$(dirname "$0")"

[ -f .env ] || { echo "Create the settings file first: cp pioneer.env.example .env, then edit it." >&2; exit 1; }
set -a; . ./.env; set +a

secret() { gcloud secrets versions access latest --secret="$1" --quiet; }

PIONEER_ADMIN_PASSWORD="$(secret pioneer-admin-password)"
[ -n "$PIONEER_ADMIN_PASSWORD" ] || { echo "The secret pioneer-admin-password is empty." >&2; exit 1; }
export PIONEER_ADMIN_PASSWORD
if [ "${AI_ENABLED:-true}" = "true" ]; then
  ANTHROPIC_API_KEY="$(secret pioneer-anthropic-api-key)"
  export ANTHROPIC_API_KEY
fi

# optional alert notifications: only if these secrets exist
ALERT_WEBHOOK_URL="$(secret pioneer-alert-webhook 2>/dev/null || true)"; export ALERT_WEBHOOK_URL
SMTP_PASSWORD="$(secret pioneer-smtp-password 2>/dev/null || true)"; export SMTP_PASSWORD

docker compose up -d --build --remove-orphans
docker compose ps
echo
echo "Pioneer: https://${PIONEER_HOST}/   (health: https://${PIONEER_HOST}/api/health)"
