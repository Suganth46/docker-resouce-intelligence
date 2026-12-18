#!/bin/sh
set -eu
umask 077
key=$(cat /run/secrets/api_key)
case "$key" in
  ''|*[!A-Za-z0-9_-]*) echo "Expected a URL-safe API key" >&2; exit 1 ;;
esac
printf 'proxy_set_header X-Api-Key "%s";\n' "$key" > /etc/nginx/api-key.inc
