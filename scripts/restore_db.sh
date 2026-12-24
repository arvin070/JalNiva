#!/bin/sh
# Restore a backup into the production database (DESTRUCTIVE: replaces current data).
#   scripts/restore_db.sh jalniva_20270101T000000Z.dump
# Stop the backend first:  docker compose -f docker-compose.prod.yml stop backend
set -eu
dump="${1:?usage: restore_db.sh <dump file name in the backups volume>}"
C="docker compose -f docker-compose.prod.yml --env-file .env.production"
echo "This replaces the database with $dump. Type RESTORE to continue:"; read -r ok
[ "$ok" = "RESTORE" ] || { echo "aborted"; exit 1; }
$C exec -T backup sh -c "pg_restore --clean --if-exists --no-owner -d \"\$PGDATABASE\" /backups/$dump"
$C start backend
echo "restored $dump; storage files (uploads) are in the 'storage' volume and must be restored separately"
