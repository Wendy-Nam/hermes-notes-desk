#!/usr/bin/env bash
# Start a Notes Desk worker with access to the shared recordings and index.
set -euo pipefail

if [[ $# != 1 ]]; then
  printf 'Usage: %s /absolute/path/to/notes-data\n' "$0" >&2
  exit 2
fi

root=$(realpath -e -- "$1")
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
name=${NOTES_DESK_TRANSCRIPTION_CONTAINER:-notes-desk-transcription}
target=${NOTES_DESK_CONTAINER_DATA_DIR:-/opt/data}
image=${NOTES_DESK_TRANSCRIPTION_IMAGE:-notes-desk-transcription:local}
network=${NOTES_DESK_TRANSCRIPTION_NETWORK:-bridge}
uid=$(stat -Lc %u -- "$root")
gid=$(stat -Lc %g -- "$root")
if [[ $uid == 0 || ! $name =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ || $target != /* || $root == *','* || $target == *','* ]]; then
  printf 'Use a non-root shared data directory, a valid container name, and mount paths without commas.\n' >&2
  exit 2
fi
if docker container inspect "$name" >/dev/null 2>&1; then
  docker start "$name" >/dev/null
  printf 'Using existing worker %s.\n' "$name"
  exit 0
fi

args=(--name "$name" --user "$uid:$gid" --network "$network" --restart unless-stopped
      --read-only --tmpfs /tmp:rw,nosuid,nodev --init --cap-drop ALL --security-opt no-new-privileges
      -e "NOTES_DESK_DATA_DIR=$target" -e "NOTES_DESK_APP_DIR=$target/apps/notes-desk"
      -e "NOTES_DESK_CONFIG_DIR=$target/apps/notes-desk" -e PYTHONDONTWRITEBYTECODE=1)
if [[ -n ${NOTES_DESK_TRANSCRIPTION_ENV_FILE:-} ]]; then
  args+=(--env-file "$NOTES_DESK_TRANSCRIPTION_ENV_FILE")
fi
if [[ -f $root/config/plaud/tokens-mcp.json ]] &&
   ! grep -q '^NOTES_DESK_PLAUD_TOKEN_FILE=' "${NOTES_DESK_TRANSCRIPTION_ENV_FILE:-/dev/null}"; then
  args+=(-e "NOTES_DESK_PLAUD_TOKEN_FILE=$target/config/plaud/tokens-mcp.json")
fi
vault_dirs=()
for entry in notes_desk.plaud_inbox:02_work/plaud-inbox notes_desk.plaud_audio:04_assets/plaud-audio \
             notes_desk.study_library:02_work/study-library; do
  vault_dirs+=("$(python3 "$repo/vault_routes.py" "$root/vaults/work-wiki" "${entry%%:*}" "${entry#*:}")")
done
for dir in "$root/apps/notes-desk" "$root/state/notes-desk" "${vault_dirs[@]}"; do
  if [[ ! -d $dir ]]; then
    install -d -m 0750 -o "$uid" -g "$gid" -- "$dir"
  fi
done
# Bind the whole vault, not its subfolders: a reorganization that copies folders and
# leaves relative symlinks behind would strand a subfolder bind on a deleted directory.
for path in apps/notes-desk state/notes-desk vaults/work-wiki; do
  args+=(--mount "type=bind,source=$(realpath -e -- "$root/$path"),target=$target/$path")
done
for path in config/plaud home/.plaud data/state; do
  if [[ -d $root/$path ]]; then
    args+=(--mount "type=bind,source=$root/$path,target=$target/$path")
  fi
done

docker build --tag "$image" "$repo"
docker run --detach "${args[@]}" "$image" python3 -c 'import signal; signal.pause()' >/dev/null
printf 'Worker %s started. Install the host service with NOTES_DESK_TRANSCRIPTION_CONTAINER=%s.\n' "$name" "$name"
