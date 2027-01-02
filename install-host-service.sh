#!/usr/bin/env bash
# Install notes-desk on its Docker host and expose it through Tailscale Serve.
set -euo pipefail

fail() {
  printf 'notes-desk: %s\n' "$*" >&2
  exit 1
}

CHECK_ONLY=0
if [[ ${1:-} == --check ]]; then
  CHECK_ONLY=1
  shift
fi
[[ $# -le 1 ]] || fail "Usage: $0 [--check] [container-name]"
[[ $EUID -eq 0 ]] || fail "Run this script as root on the Docker host."
command -v docker >/dev/null || fail "Docker is required on the host."
command -v systemctl >/dev/null || fail "systemd is required on the host."
command -v setpriv >/dev/null || fail "Install util-linux on the host."

RELEASE_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]:-.}")" && pwd -P)
CONTAINER="${1:-${NOTES_DESK_CONTAINER:-hermes-agent}}"
CONTAINER_DATA_DIR="${NOTES_DESK_CONTAINER_DATA_DIR:-/opt/data}"
CONTAINER_APP_DIR="${NOTES_DESK_CONTAINER_APP_DIR:-$CONTAINER_DATA_DIR/apps/notes-desk}"
BASE_PATH="${NOTES_DESK_BASE_PATH:-/notes}"
BASE_PATH="${BASE_PATH%/}"
PORT="${NOTES_DESK_PORT:-8767}"
ALLOWLIST="${NOTES_DESK_ALLOWED_LOGINS_FILE:-/var/lib/notes-desk/allowed_logins.txt}"
UNIT_DIR=/etc/systemd/system
DOCKER_SOCKET=/var/run/docker.sock
DOCKER_CONFIG_DIR=/var/lib/notes-desk
TRANSCRIPTION_CONTAINER=${NOTES_DESK_TRANSCRIPTION_CONTAINER-}
if [[ ! ${NOTES_DESK_TRANSCRIPTION_CONTAINER+x} && -r $UNIT_DIR/notes-desk.service ]]; then
  while IFS= read -r line; do
    if [[ $line == Environment=NOTES_DESK_TRANSCRIPTION_CONTAINER=* ]]; then
      TRANSCRIPTION_CONTAINER=${line#*=NOTES_DESK_TRANSCRIPTION_CONTAINER=}
      break
    fi
  done < "$UNIT_DIR/notes-desk.service"
fi

[[ $CONTAINER =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ ]] || fail "Invalid Docker container name."
[[ -z $TRANSCRIPTION_CONTAINER || $TRANSCRIPTION_CONTAINER =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ ]] ||
  fail "Invalid Notes Desk transcription container name."
[[ $TRANSCRIPTION_CONTAINER != "$CONTAINER" ]] || fail "Use a separate Notes Desk transcription container."
[[ $BASE_PATH =~ ^(/[a-zA-Z0-9_-]+)+$ ]] || fail "Set NOTES_DESK_BASE_PATH to a path such as /notes."
[[ $PORT =~ ^[1-9][0-9]{0,4}$ && $PORT -le 65535 ]] || fail "Set NOTES_DESK_PORT to a valid TCP port."

[[ -S $DOCKER_SOCKET ]] || fail "Start the local Docker daemon at $DOCKER_SOCKET."
DATA_MOUNT=$(docker --host "unix://$DOCKER_SOCKET" inspect --format '{{range .Mounts}}{{println .Destination .Source}}{{end}}' "$CONTAINER") ||
  fail "Container '$CONTAINER' was not found. Set NOTES_DESK_CONTAINER to its name."
MOUNT_SOURCE=
while IFS=' ' read -r mount_target mount_source; do
  if [[ $mount_target == "$CONTAINER_DATA_DIR" ]]; then
    MOUNT_SOURCE=$mount_source
    break
  fi
done <<< "$DATA_MOUNT"
[[ -n $MOUNT_SOURCE && -d $MOUNT_SOURCE ]] ||
  fail "Container '$CONTAINER' has no accessible host mount at $CONTAINER_DATA_DIR."
DATA_DIR="${NOTES_DESK_DATA_DIR:-$MOUNT_SOURCE}"
[[ $DATA_DIR -ef $MOUNT_SOURCE ]] ||
  fail "NOTES_DESK_DATA_DIR must match the host mount source $MOUNT_SOURCE."

[[ $CONTAINER_APP_DIR == "$CONTAINER_DATA_DIR/"* ]] ||
  fail "The container app directory must be inside $CONTAINER_DATA_DIR."
APP_RELATIVE="${CONTAINER_APP_DIR#"$CONTAINER_DATA_DIR"/}"
case "/$APP_RELATIVE/" in
  */../* | */./* | *//*) fail "Use a normalized NOTES_DESK_CONTAINER_APP_DIR inside $CONTAINER_DATA_DIR." ;;
esac
APP_DIR="${NOTES_DESK_HOST_APP_DIR:-$DATA_DIR/$APP_RELATIVE}"
[[ $APP_DIR == "$DATA_DIR/$APP_RELATIVE" || $APP_DIR -ef $DATA_DIR/$APP_RELATIVE ]] ||
  fail "The host app directory must match the container app mount at $DATA_DIR/$APP_RELATIVE."
STATE_DIR="${NOTES_DESK_STATE_DIR:-$DATA_DIR/state/notes-desk}"
# A reorganized vault names its folders in 99_System/vault-routes.json.
vault_route() { python3 "$RELEASE_DIR/vault_routes.py" "$DATA_DIR/vaults/work-wiki" "$1" "$2" 2>/dev/null || printf '%s\n' "$DATA_DIR/vaults/work-wiki/$2"; }
INBOX_DIR="${NOTES_DESK_INBOX_DIR:-$(vault_route notes_desk.plaud_inbox 02_work/plaud-inbox)}"
AUDIO_DIR="${NOTES_DESK_AUDIO_DIR:-$(vault_route notes_desk.plaud_audio 04_assets/plaud-audio)}"
STUDY_DIR="${NOTES_DESK_STUDY_DIR:-$(vault_route notes_desk.study_library 02_work/study-library)}"
VAULT_ROOT="${NOTES_DESK_VAULT_ROOT:-}"

RELEASE_FILES=(
  .diagram-design .env.example .gitignore DESIGN.md LICENSE README.md README.ko.md
  assets/desk.webmanifest assets/share-worker.js assets/icon-192.png assets/icon-512.png
  assets/library.js assets/library.css live_captions.py note_annotations.py notion_import.py assets/recording.js assets/recording.css assets/recording-pcm.js assets/annotations.js assets/annotations.css assets/notion-import.js
  mcp_connections.py meeting_schedule.py meeting_sync.py readray_sync.py connection_settings.py diagram_design.py doc_ingest.py pdf_export.py assets/mermaid-10.9.8.min.js assets/mermaid-10.9.8.LICENSE
  assets/meeting-apps.png assets/pdf-export.css assets/render-mermaid.js glossary.example.yaml index.html install-host-service.sh notes_jev.py notes_engine.py notes_projects.py
  persona.example.yaml requirements.txt install-transcription-worker.sh scripts/plaud_sync.py scripts/hermes_job.py scripts/google_meet_sync.py scripts/korean_pdf_ocr.py scripts/gemini_pdf_ocr.py scripts/install_pdf_ocr.py server.py
  skills/study-tutor/SKILL.md templates.yaml tutor_sessions.py poster_design.py hermes_tutor.py mermaid_design.py vault_routes.py
  monid_client.py notes_editing.py notes_glossary.py notes_retrieval.py notes_study.py notes_tasks.py notes_transcript.py notes_tutor.py
)
if [[ ! $RELEASE_DIR -ef $APP_DIR ]]; then
  for file in "${RELEASE_FILES[@]}"; do
    [[ -f $RELEASE_DIR/$file && ! -L $RELEASE_DIR/$file ]] ||
      fail "Release file missing or not a regular file: $file."
  done
else
  [[ -f $APP_DIR/server.py && -f $APP_DIR/notes_projects.py && -f $APP_DIR/connection_settings.py && -f $APP_DIR/index.html && -f $APP_DIR/notes_engine.py && -f $APP_DIR/tutor_sessions.py && -f $APP_DIR/hermes_tutor.py && -f $APP_DIR/mermaid_design.py && -f $APP_DIR/poster_design.py && -f $APP_DIR/templates.yaml ]] ||
    fail "The shared app directory is missing Notes Desk application files."
  for file in "${RELEASE_FILES[@]}"; do
    if [[ $file == *.py && ! -f $APP_DIR/$file ]]; then
      fail "Missing application module: $file"
    fi
  done
fi

DATA_ROOT=$(realpath -e -- "$DATA_DIR")
[[ $(realpath -m -- "$APP_DIR") == "$DATA_ROOT/$APP_RELATIVE" ]] ||
  fail "The application directory must remain at $DATA_ROOT/$APP_RELATIVE."
for path in "$APP_DIR/assets" "$APP_DIR/scripts" "$APP_DIR/skills" "$APP_DIR/skills/study-tutor"; do
  [[ ! -L $path ]] || fail "Replace the application directory symlink at $path before installing."
done

# The values below are inserted in quoted systemd unit settings.
for path in "$APP_DIR" "$DATA_DIR" "$CONTAINER_DATA_DIR" "$CONTAINER_APP_DIR" "$STATE_DIR" "$INBOX_DIR" "$AUDIO_DIR" "$STUDY_DIR" "$ALLOWLIST"; do
  [[ $path == /* && $path != *['"\$%']* && $path != *[[:cntrl:]]* ]] ||
    fail "Use absolute service paths without shell or systemd metacharacters."
done
if [[ -n $VAULT_ROOT ]]; then
  [[ $VAULT_ROOT == /* && $VAULT_ROOT != *['"\$%']* && $VAULT_ROOT != *[[:cntrl:]]* ]] ||
    fail "Use an absolute NOTES_DESK_VAULT_ROOT without shell or systemd metacharacters."
  VAULT_ROOT=$(realpath -e -- "$VAULT_ROOT")
  [[ -d $VAULT_ROOT && $VAULT_ROOT == "$DATA_ROOT/"* ]] ||
    fail "NOTES_DESK_VAULT_ROOT must be inside the host data mount."
fi
STATE_ROOT=$(realpath -m -- "$STATE_DIR")
[[ $STATE_ROOT == "$DATA_ROOT/"* ]] || fail "NOTES_DESK_STATE_DIR must be inside the host data mount."
CONTAINER_STATE_DIR="$CONTAINER_DATA_DIR/${STATE_ROOT#"$DATA_ROOT"/}"

SERVICE_UID=$(stat -Lc %u -- "$DATA_DIR")
SERVICE_GID=$(stat -Lc %g -- "$DATA_DIR")
DOCKER_GID=$(stat -Lc %g -- "$DOCKER_SOCKET")
[[ $SERVICE_UID != 0 ]] || fail "The host data mount must be owned by the non-root Hermes runtime user."
RUN_AS_HERMES=(/usr/bin/setpriv --reuid="$SERVICE_UID" --regid="$SERVICE_GID" --groups="$DOCKER_GID")
TRANSCRIPTION_TARGET=${TRANSCRIPTION_CONTAINER:-$CONTAINER}
TRANSCRIPTION_USER=hermes
if [[ -n $TRANSCRIPTION_CONTAINER ]]; then
  TRANSCRIPTION_USER="$SERVICE_UID:$SERVICE_GID"
  worker_mounts=$(docker --host "unix://$DOCKER_SOCKET" inspect --format '{{range .Mounts}}{{println .Destination .Source .RW}}{{end}}' "$TRANSCRIPTION_TARGET") ||
    fail "Start the Notes Desk transcription worker '$TRANSCRIPTION_TARGET' before installing."
  writable_mounts=("$STATE_DIR" "$INBOX_DIR" "$AUDIO_DIR" "$STUDY_DIR")
  for path in "$DATA_DIR/data/state" "$DATA_DIR/home/.plaud" "$DATA_DIR/config/plaud"; do
    if [[ -d $path ]]; then writable_mounts+=("$path"); fi
  done
  worker_writable=()
  for path in "$APP_DIR" "${writable_mounts[@]}"; do
    host_path=$(realpath -m -- "$path")
    # The worker gets the logical path (symlinks kept); its mount must point at the real folder.
    logical_path=$(realpath -ms -- "$path")
    [[ $host_path == "$DATA_ROOT/"* && $logical_path == "$DATA_ROOT/"* ]] ||
      fail "Worker paths must be inside the shared host data directory."
    expected_dest="$CONTAINER_DATA_DIR/${logical_path#"$DATA_ROOT"/}"
    matched_dest=
    mapped_source=
    matched_mode=
    while IFS=' ' read -r dest rest; do
      # Source paths may contain spaces (e.g. "90. 원문"); RW is the last field.
      mode=${rest##* }
      source=${rest% *}
      if [[ -n $dest && ( $expected_dest == "$dest" || $expected_dest == "$dest/"* ) && ${#dest} -gt ${#matched_dest} ]]; then
        matched_dest=$dest
        mapped_source="$source${expected_dest#"$dest"}"
        matched_mode=$mode
      fi
    done <<< "$worker_mounts"
    [[ -n $mapped_source && $(realpath -m -- "$mapped_source") == "$host_path" ]] ||
      fail "Worker '$TRANSCRIPTION_TARGET' must share $host_path at $expected_dest."
    if [[ $path != "$APP_DIR" ]]; then
      [[ $matched_mode == true ]] || fail "Worker mount at $expected_dest must be writable."
      worker_writable+=("$expected_dest")
    fi
  done
  WORKER_CHECK='import os, shutil, sys, yaml
assert shutil.which("ffmpeg") and shutil.which("ffprobe"), "Install FFmpeg and FFprobe in worker."
for path in sys.argv[1:]:
    assert os.path.isdir(path) and os.access(path, os.R_OK | os.W_OK | os.X_OK), f"Worker cannot write {path}."
    for name in ("index.db", "index.db-wal", "index.db-shm", "plaud-sync.lock.guard", "tokens-mcp.json"):
        file = os.path.join(path, name)
        assert not os.path.exists(file) or os.access(file, os.R_OK | os.W_OK), f"Worker cannot access {file}."'
  DOCKER_CONFIG="$DOCKER_CONFIG_DIR" "${RUN_AS_HERMES[@]}" docker --host "unix://$DOCKER_SOCKET" \
    exec -u "$TRANSCRIPTION_USER" "$TRANSCRIPTION_TARGET" python3 -B -c "$WORKER_CHECK" "${worker_writable[@]}" ||
    fail "Verify the transcription worker runtime and shared data permissions."
fi

for path in "$APP_DIR" "$DATA_DIR" "$STATE_DIR" "$STATE_DIR/index.db"; do
  if [[ -e $path ]] && ! "${RUN_AS_HERMES[@]}" test -w "$path"; then
    fail "Service UID $SERVICE_UID cannot write to $path."
  fi
done
if [[ -e $ALLOWLIST ]] && ! "${RUN_AS_HERMES[@]}" test -r "$ALLOWLIST"; then
  fail "Allow service GID $SERVICE_GID to read the login list at $ALLOWLIST."
fi

PYTHON_CHECK='import sqlite3, sys, yaml; assert sys.version_info >= (3, 10); sqlite3.connect(":memory:").execute("CREATE VIRTUAL TABLE fts_check USING fts5(content)")'
"${RUN_AS_HERMES[@]}" /usr/bin/python3 -B -c "$PYTHON_CHECK" ||
  fail "Install Python 3.10+ with PyYAML and SQLite FTS5 on the host."
DOCKER_CONFIG="$DOCKER_CONFIG_DIR" "${RUN_AS_HERMES[@]}" docker --host "unix://$DOCKER_SOCKET" exec -u hermes "$CONTAINER" python3 -B -c "$PYTHON_CHECK" ||
  fail "Verify Docker access for service UID $SERVICE_UID and Python 3.10+ with PyYAML and SQLite FTS5 in '$CONTAINER'."

# URL imports execute under this interpreter in the Hermes container.
YOUTUBE_CHECK='import importlib.util, os, shutil; print("available" if shutil.which("yt-dlp") or os.access("/opt/hermes/.venv/bin/yt-dlp", os.X_OK) or importlib.util.find_spec("yt_dlp") else "optional; configure Gemini for video notes or install yt-dlp here for captions")'
DOCKER_CONFIG="$DOCKER_CONFIG_DIR" "${RUN_AS_HERMES[@]}" docker --host "unix://$DOCKER_SOCKET" exec -u hermes "$CONTAINER" python3 -B -c "print('YouTube captions (container): ', end=''); $YOUTUBE_CHECK"

# File imports run in the Hermes engine container.
if DOCKER_CONFIG="$DOCKER_CONFIG_DIR" "${RUN_AS_HERMES[@]}" docker --host "unix://$DOCKER_SOCKET" exec -u hermes "$CONTAINER" sh -c '
  command -v pdftoppm >/dev/null && python3 -B -c "import pypdf" || exit 1
  languages=$(tesseract --list-langs) || exit 1
  printf "%s\n" "$languages" | grep -Fxq kor && printf "%s\n" "$languages" | grep -Fxq eng
' 2>/dev/null; then
  printf 'Scanned PDF OCR (container): Korean and English available.\n'
else
  printf 'Scanned PDF OCR (optional): install pypdf, poppler-utils, tesseract-ocr, tesseract-ocr-kor and tesseract-ocr-eng in %s.\n' "$CONTAINER" >&2
fi

printf 'Host data: %s\nContainer data: %s:%s\nApplication: %s\nListen: 127.0.0.1:%s%s\n' \
  "$DATA_DIR" "$CONTAINER" "$CONTAINER_DATA_DIR" "$APP_DIR" "$PORT" "$BASE_PATH"
if [[ ! -f $STATE_DIR/index.db ]]; then
  printf 'No existing index at %s/index.db. Import Markdown using sync-index after installation.\n' "$STATE_DIR"
fi
[[ $CHECK_ONLY == 0 ]] || exit 0

if [[ ! $RELEASE_DIR -ef $APP_DIR ]]; then
  OWNER_ARGS=(-o "$SERVICE_UID" -g "$SERVICE_GID")
  for dir in "$APP_DIR" "$APP_DIR/assets" "$APP_DIR/scripts" "$APP_DIR/skills" "$APP_DIR/skills/study-tutor"; do
    [[ -d $dir ]] || install -d -m 0755 "${OWNER_ARGS[@]}" -- "$dir"
  done
  for file in "${RELEASE_FILES[@]}"; do
    install -m "$(stat -c %a -- "$RELEASE_DIR/$file")" "${OWNER_ARGS[@]}" \
      -- "$RELEASE_DIR/$file" "$APP_DIR/$file"
  done
  printf 'Installed release files from %s\n' "$RELEASE_DIR"
fi
"${RUN_AS_HERMES[@]}" test -r "$APP_DIR/server.py" ||
  fail "Service UID $SERVICE_UID cannot read $APP_DIR/server.py."

[[ -d $DOCKER_CONFIG_DIR ]] || install -d -m 0755 "$DOCKER_CONFIG_DIR"
UNIT_TMP=$(mktemp -d "$UNIT_DIR/.notes-desk.XXXXXX")
trap 'find "$UNIT_TMP" -maxdepth 1 -type f -delete && rmdir -- "$UNIT_TMP"' EXIT
cat > "$UNIT_TMP/notes-desk.service" <<UNIT
[Unit]
Description=Notes Desk
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
ExecStart=${RUN_AS_HERMES[*]} /usr/bin/python3 "${APP_DIR}/server.py"
Environment=DOCKER_HOST=unix://${DOCKER_SOCKET}
Environment=DOCKER_CONFIG=${DOCKER_CONFIG_DIR}
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=NOTES_DESK_HOST=127.0.0.1
Environment=NOTES_DESK_PORT=${PORT}
Environment=NOTES_DESK_BASE_PATH=${BASE_PATH}
Environment="NOTES_DESK_DATA_DIR=${DATA_DIR}"
Environment="NOTES_DESK_STATE_DIR=${STATE_DIR}"
Environment=NOTES_DESK_CONTAINER=${CONTAINER}
Environment=NOTES_DESK_TRANSCRIPTION_CONTAINER=${TRANSCRIPTION_CONTAINER}
Environment=NOTES_DESK_TRANSCRIPTION_USER=${TRANSCRIPTION_USER}
Environment="NOTES_DESK_INBOX_DIR=${INBOX_DIR}"
Environment="NOTES_DESK_AUDIO_DIR=${AUDIO_DIR}"
Environment="NOTES_DESK_STUDY_DIR=${STUDY_DIR}"
Environment="NOTES_DESK_VAULT_ROOT=${VAULT_ROOT}"
Environment="NOTES_DESK_CONTAINER_DATA_DIR=${CONTAINER_DATA_DIR}"
Environment="NOTES_DESK_CONTAINER_APP_DIR=${CONTAINER_APP_DIR}"
Environment="NOTES_DESK_ALLOWED_LOGINS_FILE=${ALLOWLIST}"
Environment=NOTES_DESK_ALLOW_LOCALHOST=0
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
cat > "$UNIT_TMP/notes-desk-rag-retry.service" <<UNIT
[Unit]
Description=Retry missing Notes Desk embeddings
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=oneshot
TimeoutStartSec=5min
Environment=DOCKER_CONFIG=${DOCKER_CONFIG_DIR}
Environment="NOTES_DESK_STATE_DIR=${CONTAINER_STATE_DIR}"
ExecStart=${RUN_AS_HERMES[*]} docker --host "unix://${DOCKER_SOCKET}" exec -u hermes -e "NOTES_DESK_DATA_DIR=${CONTAINER_DATA_DIR}" -e "NOTES_DESK_APP_DIR=${CONTAINER_APP_DIR}" -e NOTES_DESK_STATE_DIR ${CONTAINER} python3 -B "${CONTAINER_APP_DIR}/notes_engine.py" retry-rag --limit 4
UNIT
cat > "$UNIT_TMP/notes-desk-rag-retry.timer" <<'UNIT'
[Unit]
Description=Retry missing Notes Desk embeddings periodically

[Timer]
OnActiveSec=5min
OnUnitInactiveSec=15min

[Install]
WantedBy=timers.target
UNIT
cat > "$UNIT_TMP/notes-desk-meetings@.service" <<UNIT
[Unit]
Description=Collect enabled Notes Desk meeting sources inside their configured windows
After=network-online.target docker.service
[Service]
Type=oneshot
TimeoutStartSec=2h
Environment=DOCKER_CONFIG=${DOCKER_CONFIG_DIR}
Environment="NOTES_DESK_STATE_DIR=${CONTAINER_STATE_DIR}"
ExecStart=${RUN_AS_HERMES[*]} docker --host "unix://${DOCKER_SOCKET}" exec -u hermes -e "NOTES_DESK_DATA_DIR=${CONTAINER_DATA_DIR}" -e "NOTES_DESK_APP_DIR=${CONTAINER_APP_DIR}" -e NOTES_DESK_STATE_DIR ${CONTAINER} python3 -B "${CONTAINER_APP_DIR}/meeting_schedule.py" --provider %i
UNIT
cat > "$UNIT_TMP/notes-desk-meetings@.timer" <<'UNIT'
[Unit]
Description=Check Notes Desk meeting sync schedules every minute
[Timer]
OnCalendar=*-*-* *:*:00
AccuracySec=1s
[Install]
WantedBy=timers.target
UNIT
cat > "$UNIT_TMP/notes-desk-plaud.service" <<UNIT
[Unit]
Description=Collect new Notes Desk PLAUD recordings
After=network-online.target docker.service
[Service]
Type=oneshot
TimeoutStartSec=2h
Environment=DOCKER_CONFIG=${DOCKER_CONFIG_DIR}
Environment="NOTES_DESK_STATE_DIR=${CONTAINER_STATE_DIR}"
ExecStart=${RUN_AS_HERMES[*]} docker --host "unix://${DOCKER_SOCKET}" exec -u ${TRANSCRIPTION_USER} -e "NOTES_DESK_DATA_DIR=${CONTAINER_DATA_DIR}" -e "NOTES_DESK_APP_DIR=${CONTAINER_APP_DIR}" -e NOTES_DESK_STATE_DIR -e "NOTES_DESK_INBOX_DIR=${CONTAINER_DATA_DIR}/${INBOX_DIR#"$DATA_DIR"/}" -e "NOTES_DESK_AUDIO_DIR=${CONTAINER_DATA_DIR}/${AUDIO_DIR#"$DATA_DIR"/}" -e "NOTES_DESK_STUDY_DIR=${CONTAINER_DATA_DIR}/${STUDY_DIR#"$DATA_DIR"/}" ${TRANSCRIPTION_TARGET} python3 -B "${CONTAINER_APP_DIR}/scripts/plaud_sync.py" --notes-desk-scheduled
UNIT
cat > "$UNIT_TMP/notes-desk-plaud.timer" <<'UNIT'
[Unit]
Description=Check the Notes Desk PLAUD sync schedule every minute
[Timer]
OnCalendar=*-*-* *:*:00
AccuracySec=1s
[Install]
WantedBy=timers.target
UNIT
chmod 0644 "$UNIT_TMP"/*
mv -f -- "$UNIT_TMP"/* "$UNIT_DIR/"

systemctl daemon-reload
systemctl enable notes-desk.service
systemctl restart notes-desk.service
systemctl is-active notes-desk.service
systemctl enable --now notes-desk-rag-retry.timer notes-desk-plaud.timer notes-desk-meetings@{tiro,callabo,readray}.timer

if command -v tailscale >/dev/null; then
  tailscale serve --bg --set-path "$BASE_PATH" "http://127.0.0.1:$PORT"
  tailscale serve status
else
  printf 'Install Tailscale and configure Serve for %s.\n' "$BASE_PATH"
fi
