#!/usr/bin/env bash
set -euo pipefail
umask 077
mkdir -p backups
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
file="backups/tradebot-${stamp}.sql.gz"
docker compose exec -T db pg_dump -U tradebot -d tradebot | gzip -9 > "$file"
echo "Backup created: $file"
