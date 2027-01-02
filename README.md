# MoaNote (모아노트)

A self-hosted workspace for reading, searching, and organizing documents and transcripts. Start with a Markdown or text file. Plaud transcription, AI study notes, and semantic search are optional.

[한국어 README](./README.ko.md)

[Android client: build and connect](android/README.md) · For Android 11+, enter the base HTTPS URL of your existing MoaNote server in the app.

The [Android web-shell preview](android/README.md) opens the mobile web app and accepts shared YouTube links and documents. Supported Android Chrome installations can also register the web app as a link share target. Review each draft before importing; regular tabs support pasting a YouTube title and URL.

### Optional reading layout

Choose **집중 읽기** in the sidebar or in the note’s **도구** menu. **기존 화면** returns to the regular layout without reloading the note. The choice is per browser, not per account. To preview without changing the default, append `?layout=focus` (or `&layout=focus` on a note URL). Use `layout=classic` to force the original view. **도구 → 집중 읽기를 기본으로 설정** saves the preview.

The optional layout opens a single **전체 노트** library. Search transcripts and documents together, use **필터** for source, category or playable audio, and select across tabs. Drag a note into a project or choose **선택 → 담기**. A note may belong to multiple projects. Removing a link or a project never deletes the note or edits its series. **함께 질문** limits retrieval to selected notes; check the scope and count before submitting. Project queries respect the active search and filters.

The back arrow reopens the library; **목차** appears on notes with at least two sections. **녹음 듣기** is available for transcripts with audio. **설정 → 외부 연동 → 회의 앱** takes you to the existing integration settings without starting a sync.

Projects and favorites share a separate `organizer.sqlite` file under `NOTES_DESK_STATE_DIR`. Back it up alongside the index. Links are per Tailscale login; unauthenticated localhost mode shares one local organizer. Another device's changes refresh when you return to the tab. Recently read is per page only. No changes to notes or vault paths are required.

## Start with a document

Use Python 3.10 or later with SQLite FTS5, then run from the checkout.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
export NOTES_DESK_DATA_DIR="$PWD/.notes-data"
NOTES_DESK_ALLOW_LOCALHOST=1 python server.py
```

Open `http://127.0.0.1:8767/notes`. Choose **+ 추가** to paste a URL, upload documents, audio or video, record live, or search the web. Pasting a URL on the library background also opens this form; confirm to start importing. Import and search Markdown or TXT source files without API credentials. To generate study notes, connect an AI model and use **만들기 → 다른 양식으로 만들기** after import. For a command-line import, run `python doc_ingest.py file ./meeting.md --source-only` in the same environment.

Open documents in **자료** and recordings in **전사**. Customer sales meetings and calls use **세일즈**, and internal work discussions use **회의**. Select **전체** to filter by recording category or material format while searching titles and contents. Check or reopen tasks directly in generated note checklists. Open **AI 튜터** and choose **질문** to ask about a note or the library, or **원문 검색** to find relevant passages. Open **설정** to manage the glossary and templates.

The **질문** tab offers editable prompts. Select a prompt, confirm the note scope, then send. **원문 검색** keeps its own draft. Filter **기록** by conversation or note title to resume a conversation. Conversations follow the signed-in account across devices. **새 대화** starts a separate conversation. Use **노트에 Q&A 저장** to share a particular answer with the note. Include `private-tutor/` under the state directory in server backups. Stop the service before copying the SQLite files.

### Provider settings

Open **설정 → 연결**, choose the model API or Hermes, and enter its address and API key. Use **모델 목록 불러오기** to select a base model, or enter an ID manually. Test the connection with **연결 테스트** before saving. A blank key field keeps the stored key. Changing its address requires replacing or removing the key. Expand **고급 설정** for per-task models, embeddings, transcription and sync. After switching embedding providers or models, use **검색 데이터 갱신** under **검색·동기화** to refresh existing notes.

In **대화 기록**, open **⋯** inside a saved conversation or search card, choose **삭제** (Delete), and confirm its title to delete that session.

Open the tutor’s **원문 검색** tab to check keyword and semantic search availability. Select a citation number in an answer to preview the excerpt. **본문 보기** opens the source passage. A timed citation with available audio shows a listening action such as **02:15 듣기**. Choose **노트 편집** in the tutor or on a text selection to request a change to the active tab. Review the proposed edits and apply them to save the note.

On a shared installation, set `NOTES_DESK_SETTINGS_ADMIN_LOGIN` to the operator’s Tailscale login in the server environment or private data-root `.env`. An existing `NOTES_DESK_HERMES_TUTOR_LOGIN` is used when the admin login is unset. **설정**, **AI 튜터** still controls the signed-in user’s preferred provider. Include the private `connection-settings.json` in your state-directory backup. It can contain API keys. If you set a custom `NOTES_DESK_STATE_DIR`, set its container-side path in the Plaud and Meet scheduled jobs as well.

### Choose a tutor backend

The default, `NOTES_DESK_TUTOR_BACKEND=model`, calls the configured model API. Set the note tutor’s name and tone by copying `persona.example.yaml` to `persona.local.yaml` in `NOTES_DESK_CONFIG_DIR` (Compose uses `/data/config`).

To use your own Hermes agent, enable the authenticated **Hermes API Server** for that profile. Put these settings in the private data-root `.env` on Hermes, or in `notes-desk.env` for a standalone Compose deployment. Run `docker compose up -d` after editing the Compose environment file.

```dotenv
NOTES_DESK_TUTOR_BACKEND=hermes
NOTES_DESK_HERMES_TUTOR_LOGIN=owner@example.org
NOTES_DESK_HERMES_BASE_URL=https://hermes.example.org/v1
NOTES_DESK_HERMES_API_KEY=YOUR_HERMES_GATEWAY_KEY
```

Use your authenticated Tailscale Serve login and a gateway URL reachable from the MoaNote engine. An engine running inside the same Hermes container can reuse the profile’s `API_SERVER_KEY` for the default local gateway at `http://127.0.0.1:8642/v1`. Standalone containers need a reachable gateway address.

Both note and library conversations use that profile’s personality and memory. Each conversation has its own Hermes session and resumes in the same session. Selected passages and retrieved sources accompany questions. The configured login controls access to the profile’s memory, and the gateway controls the agent’s tool permissions. [Hermes API Server configuration](https://hermes-agent.nousresearch.com/docs/user-guide/features/api-server)

In **설정 → AI 튜터**, switch your account between Hermes and the regular model API. The next question uses your selection, including in existing conversations. The floating button keeps its **AI 튜터** label. The panel shows the gateway’s primary profile name in Hermes mode. Set `NOTES_DESK_HERMES_DISPLAY_NAME` for a custom display name or a gateway that advertises a generic name.


To transcribe a recording, open **+ 추가** and select **음성 파일**. Upload a file of up to 256 MiB and four hours. The server needs FFmpeg, ffprobe and a Groq API key under **설정 → 연결 → 고급 설정**. The transcript appears under **전사**. Connect a text model for the detailed note and summary. Plaud is optional.

Under **+ 추가 → 직접 녹음**, allow microphone access to record in the browser. Turn on live captions with Groq and choose a translation language to show the text model’s translation alongside the original. Save the recording to transcribe the full audio. Capture timestamped memos during recording, or select a passage in the reader and choose **밑줄·주석** to add a private annotation.

To import a Notion page, an administrator saves an internal connection token under **설정 → 외부 연동 → Notion** and shares the page with that connection in Notion. Paste its URL under **+ 추가 → 링크로 가져오기**. Pages appear under **자료** and AI meeting notes under **전사**, with available summary and transcript sections. For first-time PLAUD setup, select the official MCP login token file under **설정 → 외부 연동 → PLAUD 처음 연결**.


Optional format tools belong in the environment that runs note generation. Install `pypdf` for PDFs, `python-pptx` for PPTX, `python-docx` for DOCX, `yt-dlp` for YouTube captions, Poppler's `pdftoppm` for PDF slide rendering, and `chromium` for PDF export.

The Compose image includes local OCR for scanned PDF pages in Korean and English. For a Hermes host installation, install `pypdf` in the Hermes container’s Python environment and include the Debian packages `poppler-utils tesseract-ocr tesseract-ocr-kor tesseract-ocr-eng` in that container image. The host installer checks OCR availability in the same container that imports PDFs.

During upload, MoaNote retries individual scanned pages with signs of poor recognition. Open the original view to see the results and jump to pages that still need review. Enable Gemini re-reading in advanced AI connection settings to send the image of each page still flagged after local OCR to Google, using the configured Gemini API key. This option is off by default (`NOTES_DESK_PDF_GEMINI_OCR=0`). The original view shows how many Gemini readings were applied.

Scanned pages also use the bundled Korean PP-OCR model on CPU. Both engines run locally. To add it to a Hermes installation, run `python3 /opt/data/apps/notes-desk/scripts/install_pdf_ocr.py` as the MoaNote user inside the Hermes container with Python 3.11 or newer. The installer verifies the models and keeps the separate Python environment under the persistent data mount. Compose builders can omit this model with `--build-arg NOTES_DESK_BUILD_KOREAN_OCR=0` and use Tesseract alone.


### Create a note view or diagram

Open a note and choose **만들기 → 다른 양식으로 만들기** to select a template. Search by name or purpose, or filter to your own templates with **내 양식**. Optional generated tabs appear on the left. Right-click one to regenerate or delete it. On mobile, select a tab and tap its **⋯** button. With a keyboard, focus the tab and press `Shift+F10`. Built-in recording tabs appear on the right. When detailed notes open with a summary, the separate brief tab is hidden. Existing brief links and original Google Meet summaries still open. Their menus support regeneration and protect against deletion. Regenerating a recording script keeps the timed segments in recording order and preserves available speaker labels. Audio plays in **스크립트**, and timestamp links open that tab at the selected position.

Select or right-click a passage to add a poster, an SVG diagram, or a Mermaid flowchart. Choose above or below before generating. The position belongs to that view and carries through to PDF. If later edits remove the selected passage, the reader groups its visuals at the end of the view. Right-click a poster or diagram, or open its **⋯** menu on mobile. Choose **포스터 삭제** (delete poster) or **도식 삭제** (delete diagram) and confirm to remove the selected visual from the reader and future PDF exports.

The default **자동** visual setting adds a diagram or image when it helps explain the note. You can also select no visual, a diagram, or an image. Choose **만들기 → 도해 만들기** for a standalone SVG. Select a passage in the note and choose **시각화 (그림)** for an analogy image or **시각화 (도식)** for a diagram based on that passage. Choose a system diagram, flowchart, layer stack, timeline, swimlane, before-and-after comparison, concept tree, feedback loop or quadrant. The generator uses the project’s `.diagram-design` palette and reads matching references from a Hermes `diagram-design` skill when installed. Set `NOTES_DESK_DIAGRAM_SKILL_DIR` in the engine environment for a custom skill location. **도구 → PDF 내보내기** prints the active view with a bundled Mermaid renderer.

## Run a document workspace on your own server

Clone the repository on a server with Docker Compose and start MoaNote. Plaud is optional.

```bash
git clone https://github.com/Wendy-Nam/hermes-notes-desk.git
cd hermes-notes-desk
docker compose up -d --build
```

The app listens on the server’s loopback port 8767. Sign in to Tailscale on the server and on the device you use to access MoaNote. Run this command on the server.

```bash
sudo tailscale serve --bg --set-path /notes http://127.0.0.1:8767
```

Open the printed HTTPS address ending in `/notes`. Tailscale users with access to the address share the same workspace. The library starts empty and stores imported documents and settings in a Docker volume on your server.

For AI summaries, copy `.env.example` to `notes-desk.env`, set `NOTES_DESK_SETTINGS_ADMIN_LOGIN` and run `docker compose up -d`. Sign in as that operator and open **설정**, **연결** to enter a provider URL reachable from the container, its key and model names. Source-only imports work without a provider.

If a custom reverse proxy rewrites the Host header, set `NOTES_DESK_PUBLIC_ORIGIN` to the browser-facing origin in the web service environment (for example, `https://notes.example.org`). The standard Tailscale setup works without this setting.

## Install on an existing Hermes Docker host

Run on the Linux **Docker host**. Keep the Hermes container running with its data mounted at `/opt/data`. Host and container need Python with PyYAML and SQLite FTS5. On a Debian or Ubuntu host install `python3`, `python3-yaml`, and `util-linux`. Sign in to Tailscale on the host and the device you will use to open MoaNote.

Download and extract the source archive for the desired version from [GitHub Releases](https://github.com/Wendy-Nam/hermes-notes-desk/releases), or clone the repository. From that directory, supply the running Hermes container name.

```bash
git clone https://github.com/Wendy-Nam/hermes-notes-desk.git
cd hermes-notes-desk
container=hermes-agent
sudo bash ./install-host-service.sh --check "$container"
sudo bash ./install-host-service.sh "$container"
```

To run audio uploads and PLAUD capture independently of the Hermes container, use the existing host data mount as `data` and a Docker `network` that can reach your model API. Supply a private env file with only the transcription, model and settings-admin variables the worker needs.

```bash
sudo env NOTES_DESK_TRANSCRIPTION_NETWORK="$network" \
  NOTES_DESK_TRANSCRIPTION_ENV_FILE="$worker_env" bash install-transcription-worker.sh "$data"
sudo env NOTES_DESK_TRANSCRIPTION_CONTAINER=notes-desk-transcription bash install-host-service.sh --check "$container"
sudo env NOTES_DESK_TRANSCRIPTION_CONTAINER=notes-desk-transcription bash install-host-service.sh "$container"
```

The worker shares existing recordings, processing history and locks. Pause the old Hermes schedule after verifying the worker’s first collection. Reinstalling the host service preserves the selected worker.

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

The MoaNote Plaud pipeline generates **상세 노트**, **요약**, and the refined **스크립트**. Use **만들기 → 다른 양식으로 만들기** for optional formats such as timelines and lecture notes. The **새 녹음에 추천 템플릿 추가** option in **설정 → 검색·동기화** can generate one recommended tab for each new recording. It is off by default. For existing Markdown imported with `sync-index`, open **스크립트** and run refinement when the transcript tab is empty. The old Plaud summary tab has been retired.

After authorizing PLAUD on the server, open **Settings → Integrations → PLAUD** to import new recordings now or enable scheduled collection. App scheduling starts disabled. When migrating, reuse the token and seen-state directory, verify the first run, then pause the old schedule. Host installations use `notes-desk-plaud.timer`. Standalone installations use the application scheduler.

- **Existing Hermes MoaNote producer.** Keep the current cron or gateway job that calls the MoaNote `scripts/plaud_sync.py`. It passes new recordings to the note engine directly. Leave the existing token file, `PLAUD_STATE_DIR`, and note and audio directories in place.
- **[Plaud-Groq-transcribe](https://github.com/Wendy-Nam/Plaud-Groq-transcribe).** Run it inside Hermes with `PLAUD_OUTPUT_DIR=/opt/data/vaults/work-wiki/02_work/plaud-inbox` and `PLAUD_AUDIO_DIR=/opt/data/vaults/work-wiki/04_assets/plaud-audio`. Keep its current OAuth/Groq configuration and `PLAUD_STATE_DIR`. Run the command below once for existing Markdown. Add the same index step after the existing producer command succeeds to pick up new transcripts.
- **MoaNote processing from Plaud-Groq-transcribe.** Add `--notes-desk` to the existing pipeline command inside an environment with MoaNote installed. Check the connection with `NOTES_DESK_APP_DIR=/opt/data/apps/notes-desk python3 plaud_sync.py --notes-desk --check`. Keep one Plaud scheduler per account. [Integration guide](https://github.com/Wendy-Nam/Plaud-Groq-transcribe/blob/main/README.en.md#3-optional-notes-desk-integration)

With the server-side PLAUD account already connected, an administrator can run **지금 동기화** in **설정 → 회의 앱 → PLAUD**. Each run processes up to four new recordings and shows the latest run result. Turn on **MoaNote에서 자동 수집** and save the interval to let MoaNote manage polling. This uses the existing account token and recording history. The bundled Hermes job yields when MoaNote owns the schedule. Pause that old schedule after confirming the MoaNote run. Automatic collection is off until an administrator enables it.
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
  4. `verbose_json` segment timestamps, sent without a prompt because Whisper can read it back as speech; the **cumulative context-matched glossary** (manual + auto-learned people/roles/orgs/terms) is applied during refinement
  5. Telemetry hallucination filtering (`no_speech_prob`, `avg_logprob`, `compression_ratio`)
  6. Deterministic phonetic typo correction dictionary + LLM verbatim refinement injected with cumulative people/company/active-context sheets (with length-drop protection)
- **Semantic search and cross-note questions**
  - Pure-Python stdlib vector store in SQLite (`rag_chunks`, 768-dim `gemini-embedding-001` with optional OpenAI fallback) fused via RRF with SQLite FTS5 BM25
  - Semantic passage lookup + grounded cross-note synthesis with `[1]`, `[2]` citations linking directly to source notes and `[MM:SS]` audio offsets
- **Editorial Multi-View Templates (`templates.yaml` v3)**
  - **Transcripts**: `detailed`, `brief`, `timeline` (clickable segment timestamps), `lecture` (super-detailed with analogies, glossary & collapsible quizzes), `coaching_in` (strictly separates career vs sales topics + Before/After scripts), `tutoring_out` (class log with student blockers and next lesson), `sales`, `meeting`
  - **Study Materials**: `study_guide` (template picker with Beginner, Standard, and Deep levels), `paper_report` (research question, evidence, limitations), `executive`, `action_plan`, `lecture_outline`, `comparison`, `recall_cards`
  - **Custom Template Builder** in the web UI (section-by-section prompt builder)
- **Universal Document & Media Ingestor (`doc_ingest.py`)**
  - PDF (embedded text, local OCR for scanned pages, and Vision diagram/table explanations), PPTX, DOCX, Markdown, YouTube (captions, Gemini viewing notes or Whisper transcription), GitHub repositories (`.ipynb` + key source files), and web articles
- **Editorial Light Web UI (`server.py`, `index.html`)**
  - Tailscale Serve ready (`127.0.0.1:8767` → `/notes`) with HTTP `Range` (`206`) instant audio seeking
  - Timestamp links: select an `[MM:SS]` badge to open **스크립트** and jump to the matching passage and audio position.
  - Select a passage to ask the AI tutor with a quote or make a diagram or analogy image. Pin tutor Q&A to Obsidian Markdown. Select **시각화 (그림)** to generate a Korean illustrated learning poster. Choose from 12 layouts, including comparison, process, anatomy, worked example and analogy, or let the app choose from the passage. Images generated with a note template use the same poster layouts.
  - Visual Studio: self-contained Editorial Light HTML/SVG diagram generator (`.diagram-design`), inline visuals and standalone analogy images, and headless Chromium editorial PDF export
  - Multi-source series/document rollup + SQLite FTS5 full-text search + persistent inline checklists

## Private data

Keep vaults, audio, SQLite indexes, credentials, and app overlays in the private data root. Git ignores `.env`, `*.local.yaml`, `*.learned.yaml`, `templates.custom.yaml`, and the example local workspace `.notes-data/`.

To remove a note, open its list menu (or right-click it), select **삭제**, and confirm the note title with **예**. MoaNote removes the note from its index and skips it during future syncs. Source documents and audio stay in the private vault. Glossary entries have a delete control in both the list and editor.

### Import a YouTube video

Paste a public YouTube link into **+ 추가 → 링크로 가져오기**. The web form defaults to **Gemini로 영상 요약**. Submitting it sends the URL to Google; the saved Gemini key or `GEMINI_API_KEY` determines quota and charges. Choose **자막만 가져오기** to skip video analysis. Public caption extraction requires `yt-dlp` (included in the Compose image). Apify caption requests are off by default. To opt into potentially billable fallback, set `NOTES_DESK_YOUTUBE_APIFY=1` in the ingestion worker environment and configure an Apify token.

### Connect a meeting app

In **Settings → 회의 앱**, connect Tiro with its API key, Callabo with a personal access token and workspace slug, or Readray with its read-only account authorization. Each connector starts disabled. Imported records are visible to users with access to this MoaNote workspace. Readray looks for recordings and meetings by default. Selecting a dedicated folder uses the materials in that folder.

Enable the desired app and set its time zone, start and end times, and polling interval. The default is every 30 minutes from 09:00 to 18:00 in Asia/Seoul. Windows can cross midnight. **지금 동기화** checks for new meetings immediately, including outside the schedule. The importer recognizes each vendor's stable record ID before fetching details. It preserves local edits and remembers deleted records. Recordings from separate vendors keep their own identities.

**Settings → 외부 연결** lets the administrator register a public HTTPS remote MCP server and an optional token. Enable the connection and select **도구 확인** to discover published tools. The meeting connectors above handle scheduled imports.

### Collect Google Meet documents

A connected Google Workspace account or Hermes Composio MCP can import Gemini notes and available transcripts into **전사**. MoaNote shows an imported summary under **요약** and an imported transcript under **스크립트**. Open **Google Meet 원문** to see the Google document. The importer reads nested Google Docs tabs. When the Meet API provides a conference record ID, a later summary or transcript fills the missing tab on the same note. Matching uses document IDs for Drive-only sources. Already imported documents are skipped. With Drive access only, it searches accessible Meet recording folders. In the Hermes container, use the following commands. Register the schedule once per account.

```bash
profile=${HERMES_HOME:-/opt/data}
app="$profile/apps/notes-desk"
python3 "$app/scripts/google_meet_sync.py" --check
python3 "$app/scripts/google_meet_sync.py"
install -m 755 "$app/scripts/hermes_job.py" "$profile/scripts/google_meet_sync.py"
hermes cron create '*/30 * * * *' --name 'MoaNote Google Meet' --script google_meet_sync.py --no-agent --deliver local
```

If an earlier release imported Meet recordings into the materials library, run `python3 scripts/google_meet_sync.py --migrate-existing` from the updated app directory. The command restores separate summary and script tabs from recognizable sections of the saved document, keeping each recording’s link. If the result reports `requires_remote`, run the sync with a `--days` window covering those meetings.

Use `--days 90` for a first import beyond the default 14-day window. Use `--dry-run` to check available document types without saving. Set `NOTES_DESK_GOOGLE_TOKEN_FILE` and `NOTES_DESK_GOOGLE_CLIENT_FILE` for nondefault OAuth file paths. Select an explicit connection with `--provider google` or `--provider composio`. Transcript availability depends on what Google generated and shared. [Google Meet artifacts](https://developers.google.com/workspace/meet/api/guides/artifacts)

For an existing PLAUD job that calls `$profile/scripts/plaud_sync.py`, back up that script and install the same launcher under its name. Both jobs will use the installed app version on subsequent upgrades.

### Obsidian imports and glossary learning

Under **Settings → General → Obsidian vault**, check the transcript and study folders read by the worker. Administrators can change import folders within the mounted vault. Capture still uses its configured output directories. New glossary entries require a significant, source-grounded spelling in three distinct notes. Reprocessing the same note counts once. Saving a duplicate name merges aliases and details into the existing entry.

### Optional JEV ranking

Under **Settings → AI connections → JEV**, enter, rotate or clear the API key. Test it before saving with a synthetic example. Enable JEV and allow private note use for recommendations and tutor search. Regular search can send excerpts. Strict personal-experience searches check speaker attribution and concrete adverse consequences before sending anonymous evidence features for scoring. An empty candidate set returns no citations. Scripts keep their chronological order. An existing Hermes client's private-data veto takes precedence.

### Project folders

Nest and move folders via drag and drop or the menu on each folder. Editing a folder never moves or duplicates source files.

### Short summaries on import

Set `NOTES_DESK_AUTO_BRIEF=1` on the web service to request the existing **요약** view on new imports even without optional templates. This can incur provider charges. Existing summaries, reused documents and managed Meet summaries are not rewritten. No backfill runs. The picker shows four relevant templates first; search and **더보기** still reach all templates. Set `NOTES_DESK_YOUTUBE_APIFY=1` with an Apify connection to enable the separately billed caption fallback for public videos. The service forwards the flag, not the token, to URL workers.
