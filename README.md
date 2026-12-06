# Notes Desk — Editorial Light AI Transcript & Study Workspace

Self-hosted editorial workspace combining **situation-aware transcript & meeting notes** (custom section builder + audio sync + approximate speaker diarization), **structured timeline summaries & dual-pane source verification** (BLUF scannability), **universal study guides** (PDF / PPTX / YouTube / GitHub ingestion + 3-level difficulty), and an **Editorial Light Visual Studio** (inline HTML/SVG diagrams, Mermaid, AI visual analogies, Chromium PDF publishing).

> **[한국어 README 보기 (README.ko.md)](./README.ko.md)**

## Key Features

- **6-Point Self-Learning Groq Whisper Pipeline (`scripts/plaud_sync.py` + `glossary.learned.yaml`)**
  1. `whisper-large-v3` default with automatic `whisper-large-v3-turbo` fallback
  2. `ffmpeg` speech-clarity preprocessing (`16kHz mono`, `highpass=80Hz`, `lowpass=7600Hz`, EBU R128 `loudnorm`)
  3. Silence-aware chunking (`silencedetect` + `ffprobe` cumulative offset tracking)
  4. `verbose_json` segment timestamps + **cumulative context-matched glossary** (manual + auto-learned people/roles/orgs/terms) & previous-chunk tail conditioning
  5. Telemetry hallucination filtering (`no_speech_prob`, `avg_logprob`, `compression_ratio`)
  6. Deterministic phonetic typo correction dictionary + LLM verbatim refinement injected with cumulative people/company/active-context sheets (with length-drop protection)
- **Hybrid RAG Semantic Search & Cross-Note Q&A (`notes_engine.py`, `✨ RAG` tab)**
  - Pure-Python stdlib vector store in SQLite (`rag_chunks`, 768-dim `gemini-embedding-001` with optional OpenAI fallback) fused via RRF with SQLite FTS5 BM25
  - Semantic passage lookup + grounded cross-note synthesis with `[1]`, `[2]` citations linking directly to source notes and `[MM:SS]` audio offsets
- **Editorial Multi-View Templates (`templates.yaml` v3)**
  - **Transcripts**: `detailed`, `timeline` (clickable segment timestamps), `lecture` (super-detailed with analogies, glossary & collapsible quizzes), `coaching_in` (strictly separates career vs sales topics + Before/After scripts), `tutoring_out` (student blocker tracking + next curriculum), `sales`, `meeting`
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

## Quick Start

```bash
cp .env.example .env
cp glossary.example.yaml glossary.local.yaml
cp persona.example.yaml persona.local.yaml
# Edit .env, glossary.local.yaml, persona.local.yaml as needed

# Index existing Markdown notes
python3 notes_engine.py sync-index

# Ingest a PDF, GitHub repo, or YouTube lecture
python3 doc_ingest.py file ./slides.pdf "Lecture Slides" standard
python3 doc_ingest.py url https://github.com/org/repo

# Start standalone local web server
NOTES_DESK_ALLOW_LOCALHOST=1 python3 server.py
# Open http://127.0.0.1:8767/notes
```

### Tailscale Serve + systemd Deployment
See `install-host-service.sh` for exposing `127.0.0.1:8767` securely on your Tailnet at `https://<your-tailnet-host>/notes` with automatic `Tailscale-User-Login` authentication.

## Privacy & Open-Source Hygiene
All personal names, client/company glossaries, and custom tutor personas live strictly in gitignored `*.local.yaml` files and `.env`.
