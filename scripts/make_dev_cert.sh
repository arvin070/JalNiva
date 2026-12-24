#!/bin/sh
# Self-signed certificate for testing the production stack locally (not for real use).
set -eu
d=infrastructure/nginx/certs
openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=localhost" \
  -keyout "$d/privkey.pem" -out "$d/fullchain.pem"
echo "wrote $d/fullchain.pem and $d/privkey.pem (self-signed, 30 days)"
