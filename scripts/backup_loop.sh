#!/bin/sh
# Runs inside the `backup` service: a custom-format pg_dump every BACKUP_INTERVAL_SECONDS,
# keeping BACKUP_KEEP_DAYS days. Each dump is checked with pg_restore --list.
set -eu
while true; do
  ts=$(date -u +%Y%m%dT%H%M%SZ)
  f="/backups/jalniva_${ts}.dump"
  if pg_dump -Fc -f "$f.part" && pg_restore --list "$f.part" > /dev/null; then
    mv "$f.part" "$f"
    echo "backup ok $f $(du -h "$f" | cut -f1)"
  else
    echo "BACKUP FAILED at $ts" >&2
    rm -f "$f.part"
  fi
  find /backups -name 'jalniva_*.dump' -mtime +"${BACKUP_KEEP_DAYS}" -delete
  sleep "${BACKUP_INTERVAL_SECONDS}"
done
