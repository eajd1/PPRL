#!/bin/sh
set -eu
token=$(cat /run/simulation-auth/adapter-token)
case "$token" in
  *[!A-Za-z0-9_-]*|'') echo 'Invalid simulation adapter token' >&2; exit 1 ;;
esac
if [ "${#token}" -lt 32 ]; then
  echo 'Simulation adapter token must contain at least 32 characters' >&2
  exit 1
fi
mkdir -p /run/simulation-proxy
printf 'proxy_set_header Authorization "Bearer %s";\n' "$token" > /run/simulation-proxy/authorization.conf
chmod 600 /run/simulation-proxy/authorization.conf
