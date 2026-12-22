#!/usr/bin/env bash
# Full benchmark matrix on the host: every engine × the given sizes, one database at a time.
#   ./matrix.sh [--stats] [--scale] <size>...        new matrix run in results/matrix-<time>/
#   ./matrix.sh [--stats] [--scale] --resume <dir>   continue it: finished sessions are skipped
# <size>: small | medium | large
# Per engine and size: ./db.sh up → bench run (both phases; it loads the data itself)
# → ./db.sh down. After all engines of a size: bench verify. At the end: bench report
# (CSV and charts in <dir>/report/).
# --stats: sample `docker stats` of the database container every 5 s into
#          <dir>/stats_<engine>_<size>.jsonl.
# --scale: after bench run, also bench scale (concurrent clients) on the same database.
set -euo pipefail
cd "$(dirname "$0")"

ENGINES=(postgres mariadb mongo neo4j)
usage() { sed -n '2,11p' "$0"; exit 1; }

stats=false; scale=false; dir=""
while [ $# -gt 0 ]; do
  case "$1" in
    --stats)  stats=true; shift ;;
    --scale)  scale=true; shift ;;
    --resume) [ $# -ge 2 ] || usage; dir=$2; shift 2 ;;
    -*)       usage ;;
    *)        break ;;
  esac
done

if [ -n "$dir" ]; then
  [ -f "$dir/sizes" ] || { echo "not a matrix run: $dir"; exit 1; }
  read -r -a sizes < "$dir/sizes"
else
  [ $# -gt 0 ] || usage
  sizes=("$@")
  dir="results/matrix-$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$dir"
  echo "${sizes[*]}" > "$dir/sizes"
fi
echo "matrix run: $dir (sizes: ${sizes[*]})"

# compose joins an external network (see docker-compose.yml)
network=$(grep -E '^DB_NETWORK=' .env 2>/dev/null | cut -d= -f2 || true)
network=${network:-claude-mcp}
docker network inspect "$network" >/dev/null 2>&1 || docker network create "$network" >/dev/null

finished() {  # $1 engine, $2 size, $3 suffix ("" or _scale): a session that ran to the end
  grep -l '"finished_at"' "$dir"/*_"$1"_"$2$3"/meta.json >/dev/null 2>&1
}

set_aside() {  # sessions left by an interrupted run: kept, but out of verify and report
  for partial in "$dir"/*_"$1"_"$2$3"; do
    [ -d "$partial" ] && mv "$partial" "$partial.incomplete"
  done
  return 0
}

sample_stats() {  # $1 engine, $2 output file; runs until killed
  local container
  container=$(docker compose --profile "$1" ps -q "$1")
  while true; do
    printf '{"time": "%s", "stats": %s}\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
      "$(docker stats --no-stream --format '{{json .}}' "$container")" >> "$2"
    sleep 5
  done
}

sampler=""
trap '[ -n "$sampler" ] && kill "$sampler" 2>/dev/null || true' EXIT

status=0
for size in "${sizes[@]}"; do
  if [ ! -f "data/$size/manifest.json" ] || { $scale && [ ! -d "data/$size/params/scale" ]; }; then
    uv run bench generate "$size"
  fi
  for engine in "${ENGINES[@]}"; do
    todo_run=true; todo_scale=$scale
    finished "$engine" "$size" "" && todo_run=false
    $scale && finished "$engine" "$size" _scale && todo_scale=false
    if ! $todo_run && ! $todo_scale; then
      echo "== $engine $size: done, skipped"
      continue
    fi
    echo "== $engine $size"
    ./db.sh up "$engine"
    if $stats; then
      sample_stats "$engine" "$dir/stats_${engine}_${size}.jsonl" &
      sampler=$!
    fi
    if $todo_run; then
      set_aside "$engine" "$size" ""
      uv run bench run "$engine" "$size" --results "$dir"
    fi
    if $todo_scale; then
      set_aside "$engine" "$size" _scale
      uv run bench scale "$engine" "$size" --results "$dir"
    fi
    if [ -n "$sampler" ]; then
      kill "$sampler" 2>/dev/null || true; wait "$sampler" 2>/dev/null || true; sampler=""
    fi
    ./db.sh down "$engine"
  done
  uv run bench verify "$size" --results "$dir" || status=1
done
uv run bench report "$dir"
exit $status
