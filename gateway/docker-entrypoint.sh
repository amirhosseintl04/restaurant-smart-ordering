#!/bin/sh
# Kong container entrypoint (I1-13, ADR-06): render the declarative config from
# gateway/kong.yml.tmpl and the environment, then hand over to the image's own entrypoint.
# Fails before Kong starts if a variable the template needs is missing.
set -eu

GATEWAY_DIR=$(dirname "$0")
OUTPUT=${KONG_DECLARATIVE_CONFIG:?KONG_DECLARATIVE_CONFIG must point at the rendered file}

# The rendered file holds credentials: readable by the kong user only.
umask 077
mkdir -p "$(dirname "$OUTPUT")"
luajit "$GATEWAY_DIR/render-config.lua" "$GATEWAY_DIR/kong.yml.tmpl" "$OUTPUT"

# The values now live only in the rendered file; Kong itself never needs them.
for name in $(env | sed -n 's/^\(GATEWAY_[A-Z0-9_]*\)=.*/\1/p'); do
  unset "$name"
done

exec /docker-entrypoint.sh "$@"
