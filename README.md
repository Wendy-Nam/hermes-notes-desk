# Notes Desk

A self-hosted workspace for reading, searching, and organizing documents and transcripts. Start with a Markdown or text file. Plaud transcription, AI study notes, and semantic search are optional.

[한국어 README](./README.ko.md)

## Start with a document

Use Python 3.10 or later with SQLite FTS5, then run from the checkout.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
export NOTES_DESK_DATA_DIR="$PWD/.notes-data"
NOTES_DESK_ALLOW_LOCALHOST=1 python server.py
```

Open `http://127.0.0.1:8767/notes`. Select **+ 추가** and upload a Markdown or TXT file. Click **가져오기** and open the document in **자료**. Recordings appear in **전사**. Both lists share a title and content search field. Select **전체** to filter recordings by category or materials by source format. These filters work without API credentials. Open **액션** to browse checklists, save selected tasks to **내 할 일**, and complete or reopen them. The round **AI 튜터** button in the lower-right corner opens a messenger. Choose **질문** to ask about a note or the library, or **검색** to find relevant passages. Open **설정** to manage the glossary and templates. Select **AI 교재도 생성** when you want generated study notes. For a command-line import, run `python doc_ingest.py file ./meeting.md --source-only` in the same environment.

For ordinary MP3 or M4A recordings, use `groq_transcribe.py` from [Plaud-Groq-transcribe](https://github.com/Wendy-Nam/Plaud-Groq-transcribe) with a Groq API key, then upload the resulting TXT. This workflow works with audio files from any recorder.

Optional format tools belong in the environment that runs note generation. Install `pypdf` for PDFs, `python-pptx` for PPTX, `python-docx` for DOCX, `yt-dlp` for YouTube, Poppler's `pdftoppm` for PDF slide rendering, and `chromium` for PDF export.


### Create a note view or diagram

Open a note and choose **템플릿 추가 생성** to select a template. Four options are shown first. Expand **다른 템플릿** for the rest. Right-click a generated optional tab to regenerate or delete it. On mobile, select the tab and tap its **⋯** button. With a keyboard, focus the tab and press `Shift+F10`. The detailed summary, refined transcript, original and imported legacy summary are protected from deletion. Choose **도해 생성** for a standalone SVG. Choose a system diagram, flowchart, layer stack, timeline, swimlane, before-and-after comparison, concept tree, feedback loop or quadrant. The generator uses the project’s `.diagram-design` palette and reads matching references from a Hermes `diagram-design` skill when installed. Set `NOTES_DESK_DIAGRAM_SKILL_DIR` in the engine environment for a custom skill location. **도구 → PDF 내보내기** prints the active view with a bundled Mermaid renderer. Audio plays in **원본**. Timestamp links open that view at the selected position.

## Install on an existing Hermes Docker host

Run on the Linux **Docker host**. Keep the Hermes container running with its data mounted at `/opt/data`. Host and container need Python with PyYAML and SQLite FTS5. On a Debian or Ubuntu host install `python3`, `python3-yaml`, and `util-linux`. Sign in to Tailscale on the host and the device you will use to open Notes Desk.

Download and extract the source archive for the desired version from [GitHub Releases](https://github.com/Wendy-Nam/hermes-notes-desk/releases), or clone the repository. From that directory, supply the running Hermes container name.

```bash
git clone https://github.com/Wendy-Nam/hermes-notes-desk.git
cd hermes-notes-desk
container=hermes-agent
sudo bash ./install-host-service.sh --check "$container"
sudo bash ./install-host-service.sh "$container"
```

The installer discovers the host mount, copies the distributed files into its `apps/notes-desk` directory, and starts systemd on loopback behind Tailscale Serve. Run the same commands from the new release for upgrades. The installer preserves the vault, generated notes, index, private settings, Plaud processing history, and login allowlist.

Open the printed Tailnet URL ending in `/notes`. From your signed-in device, verify an existing deployment using the following commands.

```bash
notes_url=https://YOUR-TAILNET-HOST/notes
curl -fsS "$notes_url/api/health"
curl -fsS "$notes_url/api/items" | python3 -c 'import json, sys; print(len(json.load(sys.stdin)["items"]))'
```

If a previously populated install shows zero notes, check the mount printed by `--check` and its `state/notes-desk/index.db`. For startup errors, run `sudo journalctl -u notes-desk.service -n 50 --no-pager` on the host. To restrict access within your tailnet, put one allowed Tailscale login per line in `/var/lib/notes-desk/allowed_logins.txt` and give the service GID read access. Set `NOTES_DESK_BASE_PATH` in both installer commands to use a different URL path.

### Optional AI and embeddings

For AI generation and the tutor, configure `LLM_BASE_URL`, `LLM_API_KEY`, and your provider's model names using [`.env.example`](./.env.example). Keep credentials in the data root's private `.env`. Export endpoint and model variables before launching locally, or set them in the Hermes container environment. For semantic indexing configure `GEMINI_API_KEY` or an OpenAI-compatible embedding model and provider credentials. Open **설정**, choose **검색·동기화**, and select **검색 데이터 갱신** for a manual refresh. Cross-note Q&A also uses the LLM.

On Hermes, the installer enables `notes-desk-rag-retry.timer`. It checks for notes with missing embeddings 5 minutes after activation, then 15 minutes after each run. Each run attempts up to four eligible notes. Provider rate limits can defer the next attempt. Use the manual refresh to embed study materials imported as source only. Use `systemctl list-timers notes-desk-rag-retry.timer` to check the schedule and `sudo journalctl -u notes-desk-rag-retry.service -n 20 --no-pager` to see results.

For a standalone deployment, schedule `python notes_engine.py retry-rag --limit 4` every 15 minutes with cron or your service manager. Use the app's Python environment, `NOTES_DESK_DATA_DIR`, and embedding provider settings. For a custom Hermes state directory, pass its absolute host path as `NOTES_DESK_STATE_DIR` to both installer commands. The installer maps it into the container for the retry service.

### Optional Plaud connection

- **Existing Hermes Notes Desk producer.** Keep the current cron or gateway job that calls the Notes Desk `scripts/plaud_sync.py`. It passes new recordings to the note engine directly. Leave the existing token file, `PLAUD_STATE_DIR`, and note and audio directories in place.
- **[Plaud-Groq-transcribe](https://github.com/Wendy-Nam/Plaud-Groq-transcribe).** Run it inside Hermes with `PLAUD_OUTPUT_DIR=/opt/data/vaults/work-wiki/02_work/plaud-inbox` and `PLAUD_AUDIO_DIR=/opt/data/vaults/work-wiki/04_assets/plaud-audio`. Keep its current OAuth/Groq configuration and `PLAUD_STATE_DIR`. Run the command below once for existing Markdown. Add the same index step after the existing producer command succeeds to pick up new transcripts.
- **Existing Markdown archive.** Place the exported recordings in the same inbox and run the index command. Its lightweight import uses the Plaud frontmatter and transcript from each note. Audio requires files accessible inside the shared mount.

```bash
sudo docker exec -u hermes "$container" python3 /opt/data/apps/notes-desk/notes_engine.py sync-index
```

For alternate vault paths, set `NOTES_DESK_INBOX_DIR` and `NOTES_DESK_AUDIO_DIR` in a `notes-desk.service` systemd drop-in to the corresponding absolute **host** paths inside the shared mount. Pass the matching **container** paths to any direct `sync-index` invocation and keep the producer writing to those same folders. The service maps these paths when delegating to Hermes.

## Key Features

- **6-Point Self-Learning Groq Whisper Pipeline (`scripts/plaud_sync.py` + `glossary.learned.yaml`)**
  1. `whisper-large-v3` default with automatic `whisper-large-v3-turbo` fallback
  2. `ffmpeg` speech-clarity preprocessing (`16kHz mono`, `highpass=80Hz`, `lowpass=7600Hz`, EBU R128 `loudnorm`)
  3. Silence-aware chunking (`silencedetect` + `ffprobe` cumulative offset tracking)
  4. `verbose_json` segment timestamps + **cumulative context-matched glossary** (manual + auto-learned people/roles/orgs/terms) & previous-chunk tail conditioning
  5. Telemetry hallucination filtering (`no_speech_prob`, `avg_logprob`, `compression_ratio`)
  6. Deterministic phonetic typo correction dictionary + LLM verbatim refinement injected with cumulative people/company/active-context sheets (with length-drop protection)
- **Semantic search and cross-note questions**
  - Pure-Python stdlib vector store in SQLite (`rag_chunks`, 768-dim `gemini-embedding-001` with optional OpenAI fallback) fused via RRF with SQLite FTS5 BM25
  - Semantic passage lookup + grounded cross-note synthesis with `[1]`, `[2]` citations linking directly to source notes and `[MM:SS]` audio offsets
- **Editorial Multi-View Templates (`templates.yaml` v3)**
  - **Transcripts**: `detailed`, `timeline` (clickable segment timestamps), `lecture` (super-detailed with analogies, glossary & collapsible quizzes), `coaching_in` (strictly separates career vs sales topics + Before/After scripts), `tutoring_out` (class log with student blockers and next lesson), `sales`, `meeting`
  - **Study Materials**: `study_guide` (3-level difficulty toggle: Beginner / Standard / Deep), `paper_report` (Why → How → Results → So What), `executive`, `action_plan`, `lecture_outline`
  - **Custom Template Builder** in the web UI (section-by-section prompt builder)
- **Universal Document & Media Ingestor (`doc_ingest.py`)**
  - PDF (hybrid text + `pdftoppm` + Vision diagram/table explanation), PPTX, DOCX, Markdown, YouTube (`yt-dlp` subtitles or Whisper fallback), GitHub repositories (`.ipynb` + key source files), and web articles
- **Editorial Light Web UI (`server.py`, `index.html`)**
  - Tailscale Serve ready (`127.0.0.1:8767` → `/notes`) with HTTP `Range` (`206`) instant audio seeking
  - 3-Way Sync: click any `[MM:SS]` badge to seek audio, open source pane, and highlight the exact segment
  - Highlight-to-Ask floating popover (`💡 Analogy`, `💼 Work Example`, `🔍 Source Evidence`, `❓ Quiz`) → 1:1 Tutor Side-Chat + one-click Q&A pinning back to Obsidian Markdown
  - Visual Studio: self-contained Editorial Light HTML/SVG diagram generator (`.diagram-design`), on-demand image generation, and headless Chromium editorial PDF export
  - Multi-source series/document rollup + SQLite FTS5 full-text search + Action checklist hub

## Private data

Keep vaults, audio, SQLite indexes, credentials, and app overlays in the private data root. Git ignores `.env`, `*.local.yaml`, `*.learned.yaml`, `templates.custom.yaml`, and the example local workspace `.notes-data/`.

To remove a note, open its list menu (or right-click it), select **삭제**, and confirm the note title with **예**. Notes Desk removes the note from its index and skips it during future syncs. Source documents and audio stay in the private vault. Glossary entries have a delete control in both the list and editor.
