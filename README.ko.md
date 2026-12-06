# Notes Desk — 에디토리얼 라이트 AI 전사 · 스터디 · 비주얼 워크스페이스

**Tiro**(상황별 상세 템플릿 · 나만의 템플릿 · 음성 연동), **Readray / LilysAI**(타임라인 요약 · BLUF 스캔 구조 · 원문/노트 2분할 교차검증), **NotebookLM**(PDF · PPTX · YouTube · GitHub 교재화 & 1:1 AI 튜터), 그리고 **에디토리얼 라이트 Visual Studio**(HTML/SVG 도해 · Mermaid · AI 비유 이미지 · Chromium PDF 출판)를 하나로 통합한 셀프호스팅 웹 데스크입니다.

## 핵심 기능

### 1. 자가 학습형 6단계 고정밀 Groq Whisper 전사 보정 (`scripts/plaud_sync.py` + `glossary.learned.yaml`)
1. `whisper-large-v3` 기본 탑재 (`whisper-large-v3-turbo` 자동 폴백)
2. `ffmpeg` 음성 명료화 전처리 (`16kHz mono`, `highpass 80Hz` · `lowpass 7600Hz`, `loudnorm`)
3. 무음 구간 기반 청크 분할 (`silencedetect` + `ffprobe` 누적 오프셋 정밀 보정)
4. `verbose_json` 타임스탬프 + **누적 노트 자동 학습 메모리**(인물·역할·상호·진행 컨텍스트·어휘) 기반 컨텍스트 매칭 프롬프트 & 직전 청크 끝문장 주입
5. 텔레메트리 환각 필터링 (`no_speech_prob`, `avg_logprob`, `compression_ratio` 기반)
6. 발음 오인식 치환표(`glossary.local.yaml` + `glossary.learned.yaml`) 선행 교정 + 누적 인물·상호 컨텍스트 시트 기반 LLM 원문 보정(요약·누락 방지 60% 길이 가드 포함)

### 2. Hybrid RAG 시맨틱 검색 & 크로스-노트 Q&A (`✨ RAG` 탭)
- **순수 Python 표준라이브러리 + SQLite 벡터 저장소** (`gemini-embedding-001` 768차원 + SQLite FTS5 BM25 RRF 하이브리드 융합)
- 키워드가 기억나지 않아도 의미·맥락으로 전체 전사본·교재·박제 Q&A를 검색하고, `[1]`, `[2]` 출처(노트·섹션·`[MM:SS]` 오디오 점프) 기반 근거 종합 답변 생성

### 2. Readray · Tiro 벤치마킹 초상세 템플릿 (`templates.yaml`)
- **음성/전사 템플릿 (7종)**:
  - `detailed` (일반 상세정리노트) · `timeline` (Readray 스타일 시간대별 타임라인 요약) · `lecture` (강의노트 초상세: 비유 콜아웃·용어사전·파라미터표·접이식 퀴즈) · `coaching_in` (코칭 받기: 주제별 강제 분리 + 화법 Before/After + 원문 인용) · `tutoring_out` (과외 가르치기: 수강생별 막힘 포인트 + 다음 회차 커리큘럼 + 복습 요약) · `sales` (세일즈콜 BANT/반론/회고) · `meeting` (미팅/커피챗)
- **학습/자료 템플릿 (5종)**:
  - `study_guide` (쉬운 상세 교재 + `입문 / 표준 / 심화` 3단 난이도 전환) · `paper_report` (Readray 논문·리포트 해부) · `executive` (1페이지 핵심 요약 & 구조도) · `action_plan` (실무 적용 액션 플랜) · `lecture_outline` (1시간 강의안 변환)
- **나만의 템플릿 빌더**: 웹 UI에서 섹션 단위로 커스텀 템플릿 생성 가능

### 3. 통합 문서·영상·레포 인제스트 (`doc_ingest.py`)
- **PDF** (`pypdf` + `pdftoppm` + Vision 모델 도표·슬라이드 해설), **PPTX**, **DOCX**, **Markdown**
- **YouTube URL** (`yt-dlp` 자막 추출 및 Groq Whisper 자동 폴백)
- **GitHub 레포 URL** (README, 디렉토리 구조, `.ipynb` 노트북, 핵심 코드 파싱)
- **웹 아티클 URL**

### 4. 가독성 극대화 웹 데스크 & Visual Studio (`server.py`, `index.html`)
- **Tailscale Serve 연동** (`127.0.0.1:8767` → `/notes`), HTTP `Range(206)` 오디오 즉시 탐색 지원
- **3-Way 싱크**: 노트 속 `[MM:SS]` 배지를 클릭하면 오디오 점프 + 2분할 원문 패널 자동 오픈 + 해당 구간 하이라이트
- **드래그 하이라이트 → 1:1 AI 튜터 사이드챗** (`💡 쉽게 비유`, `💼 실무 예시`, `🔍 원문 근거`, `❓ 퀴즈`) + **`📌 노트에 Q&A 박제`**(Obsidian 마크다운 자동 동기화)
- **읽기 편의 UX**: 상단 읽기 진행률 바, 플로팅 목차(TOC), 글자 크기(`A-/A+`), 집중(Zen) 모드, Tiro식 인라인 편집, SQLite FTS5 전문 검색, 다중 소스 통합 노트
- **Visual Studio**: Editorial Light HTML/SVG 도해 생성, 온디맨드 비유 이미지 생성, Headless Chromium PDF 출판

## 빠른 시작

```bash
cp .env.example .env
cp glossary.example.yaml glossary.local.yaml
cp persona.example.yaml persona.local.yaml

# 기존 마크다운 노트 FTS5 인덱싱
python3 notes_engine.py sync-index

# PDF / GitHub / YouTube 자료 추가
python3 doc_ingest.py file ./lecture.pdf "강의 자료" standard
python3 doc_ingest.py url https://github.com/org/repo

# 로컬 서버 실행
NOTES_DESK_ALLOW_LOCALHOST=1 python3 server.py
# 브라우저에서 http://127.0.0.1:8767/notes 접속
```

### Tailscale Serve + systemd 호스트 서비스 등록
`install-host-service.sh`를 실행하면 호스트 `systemd` 등록과 함께 Tailnet 전용 HTTPS 경로(`/notes`)로 안전하게 노출됩니다.
