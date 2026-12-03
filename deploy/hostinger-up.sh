#!/usr/bin/env bash
# Brings EIAOP up on the shared Hostinger Docker host (run on the server from /opt/eiaop).
# Secrets are generated here, on the server, and stay in /opt/eiaop/.env (chmod 600).
# If deploy/Caddyfile.shared was uploaded, it is validated and installed as the shared Caddy config.
set -euo pipefail
cd "$(dirname "$0")/.."

./scripts/bootstrap.sh
# Public read-only demo sign-in (Viewer role), shown on the login page so visitors can look around.
grep -q '^DEMO_PASSWORD=.\+' .env || perl -pi -e "s|^DEMO_PASSWORD=.*|DEMO_PASSWORD=Demo-$(openssl rand -hex 4)-Aa1|" .env
chmod 600 .env

docker compose -f deploy/docker-compose.server.yml --env-file .env up -d --build

NEW=deploy/Caddyfile.shared
AIECC=/opt/aiecc
if [ -f "$NEW" ]; then
  echo "Validating the new shared Caddyfile..."
  docker run --rm -v "$PWD/$NEW:/etc/caddy/Caddyfile:ro" --env-file "$AIECC/.env.production" caddy:2.10-alpine \
    caddy validate --adapter caddyfile --config /etc/caddy/Caddyfile >/dev/null
  cp "$AIECC/deploy/hostinger/Caddyfile" "$AIECC/deploy/hostinger/Caddyfile.bak-$(date +%Y%m%d%H%M%S)"
  cp "$NEW" "$AIECC/deploy/hostinger/Caddyfile"
  rm "$NEW"
  (cd "$AIECC" && docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.production \
    --profile app up -d --force-recreate caddy)
fi

docker compose -f deploy/docker-compose.server.yml --env-file .env ps --format 'table {{.Service}}\t{{.Status}}'
echo "EIAOP deployed: https://eiaop.groundwire.tech"
