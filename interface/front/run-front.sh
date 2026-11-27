#!/bin/sh
set -eu
: "${UI_PUBLIC_URL:?UI_PUBLIC_URL must be supplied by compose}"
# Deployment-time adjustment only; no source JavaScript/HTML files are changed.
for page in /usr/share/nginx/html/*.html; do
    sed -i "s|http://localhost:5050|${UI_PUBLIC_URL}|g" "$page"
done
exec nginx -g 'daemon off;'
