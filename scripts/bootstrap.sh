#!/usr/bin/env bash
# Creates .env with strong random secrets. Safe to re-run: never overwrites.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f .env ] && { echo ".env already exists"; exit 0; }
cp .env.example .env
gen() { openssl rand -hex 24; }
for k in POSTGRES_PASSWORD APP_DB_PASSWORD ANALYTICS_DB_PASSWORD REDIS_PASSWORD JWT_SECRET MCP_DEMO_TOKEN; do
  perl -pi -e "s|^$k=\$|$k=$(gen)|" .env
done
perl -pi -e "s|^ENCRYPTION_KEY=\$|ENCRYPTION_KEY=$(openssl rand -base64 32 | tr '+/' '-_')|" .env
perl -pi -e "s|^SEED_ADMIN_PASSWORD=\$|SEED_ADMIN_PASSWORD=$(openssl rand -hex 8)-Aa1|" .env
chmod 600 .env
echo "Created .env. The demo sign-in password is SEED_ADMIN_PASSWORD in that file."
