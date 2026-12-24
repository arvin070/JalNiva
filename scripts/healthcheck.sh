#!/bin/sh
# Operational check for cron or a monitoring agent: exits non-zero when something is wrong.
#   scripts/healthcheck.sh https://jalniva.example.gov.in
set -u
URL="${1:-https://localhost}"
fail=0
ready=$(curl -sk -m 10 "$URL/health/ready") || { echo "API unreachable"; fail=1; }
echo "$ready" | grep -q '"status":"ok"' || { echo "not ready: $ready"; fail=1; }
C="docker compose -f docker-compose.prod.yml --env-file .env.production"
latest=$($C exec -T backup sh -c 'ls -t /backups/jalniva_*.dump 2>/dev/null | head -1')
if [ -z "$latest" ]; then echo "no backup found"; fail=1; else
  age=$($C exec -T backup sh -c "echo \$(( \$(date +%s) - \$(stat -c %Y $latest) ))")
  [ "$age" -lt 129600 ] || { echo "latest backup older than 36 h: $latest"; fail=1; }
fi
used=$(df -P / | awk 'NR==2 {print $5}' | tr -d %)
[ "$used" -lt 90 ] || { echo "disk ${used}% full"; fail=1; }
[ $fail -eq 0 ] && echo "ok"
exit $fail
