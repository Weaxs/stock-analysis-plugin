#!/usr/bin/env bash
# Keep credentials scoped to this step. Trim pasted whitespace before any host sees them.
set -eu
shopt -s extglob
for name in OPENAI_BASE_URL OPENAI_API_KEY OPENAI_MODEL; do
  value=${!name-}
  value=${value##+([[:space:]])}
  value=${value%%+([[:space:]])}
  if [[ -z "$value" ]]; then
    if [[ "$1" == required ]]; then
      echo "Missing $name for the blocking host smoke test" >&2
      exit 1
    fi
    echo "Skipping advisory model check (missing $name)"
    exit 0
  fi
  export "$name=$value"
done
shift
exec "$@"
