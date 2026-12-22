#!/bin/sh
# Runs on the host (Mac) before the devcontainer is created or started.
set -eu

docker network inspect claude-mcp >/dev/null 2>&1 || docker network create claude-mcp >/dev/null

# Secrets for the container, passed with --env-file. Kept outside the repo.
dir="$HOME/.config/advanced-database-technologies"
env_file="$dir/devcontainer.env"
umask 077
mkdir -p "$dir"
touch "$env_file"

# Touch ID prompt; on cancel keep the previous token instead of blanking it
if token=$(op read 'op://Private/GitHub MCP - University/credential' 2>/dev/null) && [ -n "$token" ]; then
  printf 'GITHUB_MCP_PAT=%s\n' "$token" > "$env_file"
fi
