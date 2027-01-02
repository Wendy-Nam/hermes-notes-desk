FROM python:3.12-slim-bookworm

RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium ffmpeg libgl1 libglib2.0-0 tzdata fonts-noto-cjk git poppler-utils tesseract-ocr tesseract-ocr-eng tesseract-ocr-kor \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt pypdf python-docx python-pptx yt-dlp
COPY live_captions.py note_annotations.py notion_import.py mcp_connections.py meeting_schedule.py meeting_sync.py readray_sync.py connection_settings.py mermaid_design.py hermes_tutor.py notes_jev.py poster_design.py tutor_sessions.py server.py notes_engine.py notes_projects.py monid_client.py notes_editing.py notes_glossary.py notes_retrieval.py notes_study.py notes_tasks.py notes_transcript.py notes_tutor.py doc_ingest.py pdf_export.py diagram_design.py vault_routes.py ./
COPY index.html templates.yaml glossary.example.yaml persona.example.yaml .diagram-design ./
COPY assets/ ./assets/
COPY scripts/ ./scripts/
ARG NOTES_DESK_BUILD_KOREAN_OCR=1
ENV NOTES_DESK_OCR_RUNTIME=/opt/notes-desk-pdf-ocr
RUN if [ "$NOTES_DESK_BUILD_KOREAN_OCR" = 1 ]; then python scripts/install_pdf_ocr.py --runtime "$NOTES_DESK_OCR_RUNTIME"; fi
RUN useradd --create-home --uid 10001 notes && install -d -o notes -g notes /data /data/config
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 NOTES_DESK_DATA_DIR=/data \
    NOTES_DESK_CONFIG_DIR=/data/config NOTES_DESK_HOST=0.0.0.0 NOTES_DESK_ALLOW_LOCALHOST=0
USER notes
EXPOSE 8767
CMD ["python", "server.py"]
