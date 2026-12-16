#!/usr/bin/env bash
set -euo pipefail
git pull --ff-only
docker compose build api
docker compose up -d
docker image prune -f
docker compose ps
