# Notes Desk

문서와 전사본을 읽고 검색하고 정리하는 셀프호스팅 작업공간입니다. 마크다운이나 텍스트 파일로 시작할 수 있습니다. Plaud 전사, AI 학습노트, 의미 검색은 필요할 때 연결합니다.

[English README](./README.md)

## 문서로 시작하기

SQLite FTS5를 지원하는 Python 3.10 이상이 필요합니다. 저장소 디렉터리에서 실행합니다.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
export NOTES_DESK_DATA_DIR="$PWD/.notes-data"
NOTES_DESK_ALLOW_LOCALHOST=1 python server.py
```

`http://127.0.0.1:8767/notes`에서 **+ 추가**를 누르고 Markdown 또는 TXT 파일을 올립니다. 자료 목록에서 문서를 열거나 키워드로 검색할 수 있습니다. 이 과정에는 API 키가 필요 없습니다. AI 생성본이 필요할 때 **AI 교재도 생성**을 선택하세요. 같은 환경에서 CLI로 가져오려면 `python doc_ingest.py file ./meeting.md --source-only`를 실행합니다.

일반 MP3나 M4A 녹음은 [Plaud-Groq-transcribe](https://github.com/Wendy-Nam/Plaud-Groq-transcribe)의 `groq_transcribe.py`와 Groq API 키로 전사한 뒤 결과 TXT를 올리면 됩니다. 녹음기 종류와 관계없이 쓸 수 있습니다.

**전사**에는 녹음 노트가, **자료**에는 가져온 문서와 교재가 표시됩니다. 두 목록 모두 검색창의 **전체**를 눌러 분류를 고르고 제목·내용 검색과 함께 쓸 수 있습니다. 전사는 강의·코칭 같은 분류로, 자료는 PDF·웹·영상 같은 출처 형식으로 좁힙니다. **액션**에서 노트의 체크리스트를 살펴보고, 직접 챙길 항목을 **내 할 일**에 담으세요. 완료한 항목은 **완료**에서 다시 열 수 있습니다. 오른쪽 아래 **AI 튜터**의 **검색**에서 관련 구절을 찾거나 **질문**에서 현재 노트 또는 전체 노트에 질문하세요. 사이드바 아래 **설정**에서 사전과 맞춤 템플릿을 관리합니다. 오디오는 **원본** 탭에서 재생합니다. 검색 결과의 시간 표시를 선택하면 원본의 해당 구간으로 이동합니다.

파일 형식과 기능에 따라 노트 생성 환경에 도구를 설치합니다. PDF는 `pypdf`, PPTX는 `python-pptx`, DOCX는 `python-docx`, YouTube는 `yt-dlp`, PDF 슬라이드 렌더링은 Poppler의 `pdftoppm`, PDF 내보내기는 `chromium`을 사용합니다.

노트 목록에서 우클릭하거나 항목 옆의 메뉴를 열고 **삭제**를 선택하세요. 노트 제목을 확인한 뒤 **예**를 누르면 작업공간과 검색에서 제거됩니다. Obsidian 원문과 녹음 파일은 보관되며 동기화를 다시 해도 삭제한 노트는 목록에 돌아오지 않습니다. 사전 항목은 설정의 목록 또는 편집 화면에서 삭제합니다.

### 노트에서 템플릿과 도해 만들기

노트를 열고 **템플릿 추가 생성**에서 정리 형식을 선택하세요. 처음에는 네 가지 선택지가 보입니다. **다른 템플릿**을 펼치면 나머지도 고를 수 있습니다. 생성된 보조 탭을 우클릭해 **다시 생성** 또는 **삭제**를 선택하세요. 모바일에서는 보조 탭을 선택하고 탭 옆의 **⋯**을 누르세요. 키보드에서는 탭에 포커스를 두고 `Shift+F10`을 누르면 메뉴가 열립니다. 삭제 전 확인창에 노트와 탭 이름이 표시됩니다. 상세 요약·정제 전사록·원본과 기존 보관함에서 가져온 기본 요약은 삭제할 수 없습니다.

**도해 생성**에서는 구성도, 의사결정 흐름도, 계층도, 타임라인, 역할별 흐름도, 전후 비교, 개념 트리, 순환 구조, 사분면 중 하나를 선택하거나 자동 선택을 맡길 수 있습니다. 결과는 독립된 SVG 도해로 저장됩니다.

도해는 프로젝트의 `.diagram-design` 색상을 사용합니다. Hermes에 설치한 `diagram-design` 스킬의 유형별 가이드도 읽습니다. 별도 디렉터리에 설치했다면 도해 생성 프로세스에 `NOTES_DESK_DIAGRAM_SKILL_DIR`를 지정하세요. **도구 → PDF 내보내기**는 현재 보고 있는 노트를 인쇄용으로 조판하며, Mermaid 렌더러는 배포 파일에 포함됩니다.

## 기존 Hermes Docker 호스트에 설치

Linux **Docker 호스트**에서 실행합니다. Hermes 컨테이너를 실행하고 데이터가 `/opt/data`에 마운트되도록 설정하세요. 호스트와 컨테이너 모두 PyYAML과 SQLite FTS5를 갖춘 Python이 필요합니다. Debian·Ubuntu 호스트에서는 `python3`, `python3-yaml`, `util-linux` 패키지를 설치하세요. 호스트와 접속할 기기에서 Tailscale에 로그인합니다.

[GitHub Releases](https://github.com/Wendy-Nam/hermes-notes-desk/releases)에서 원하는 버전의 소스 압축을 풀거나 저장소를 복제합니다. 설치 명령에 현재 실행 중인 Hermes 컨테이너 이름을 지정합니다.

```bash
git clone https://github.com/Wendy-Nam/hermes-notes-desk.git
cd hermes-notes-desk
container=hermes-agent
sudo bash ./install-host-service.sh --check "$container"
sudo bash ./install-host-service.sh "$container"
```

설치 스크립트가 호스트 마운트를 찾아 `apps/notes-desk`에 배포 파일을 복사하고, 루프백에 systemd 서비스를 등록해 Tailscale Serve와 연결합니다. 업그레이드는 새 릴리스 디렉터리에서 같은 명령을 실행하세요. 보관함, 생성본, 인덱스, 비공개 설정, Plaud 처리 이력, 접속자 허용 목록은 그대로 사용합니다.

접속할 기기에서 Tailscale에 로그인하고 출력된 `/notes` 주소를 엽니다. 기존 설치의 서비스 상태와 노트 수는 아래처럼 확인합니다.

```bash
notes_url=https://YOUR-TAILNET-HOST/notes
curl -fsS "$notes_url/api/health"
curl -fsS "$notes_url/api/items" | python3 -c 'import json, sys; print(len(json.load(sys.stdin)["items"]))'
```

기존 노트가 있는데 결과가 0건이면 `--check`가 출력한 마운트와 그 안의 `state/notes-desk/index.db`를 확인하세요. 시작 오류는 호스트에서 `sudo journalctl -u notes-desk.service -n 50 --no-pager`로 확인합니다. Tailnet 내 접속자를 제한하려면 `/var/lib/notes-desk/allowed_logins.txt`에 Tailscale 로그인 이름을 한 줄에 하나씩 적고 서비스 GID에 읽기 권한을 줍니다. URL 경로를 바꿀 때는 두 설치 명령에 동일한 `NOTES_DESK_BASE_PATH` 값을 전달합니다.

### AI 생성과 임베딩 연결

AI 생성과 튜터를 쓰려면 [`.env.example`](./.env.example)에 나온 `LLM_BASE_URL`, `LLM_API_KEY`, 제공자의 모델 이름을 설정하세요. 자격 증명은 데이터 루트의 비공개 `.env`에 관리합니다. 엔드포인트와 모델 환경변수는 로컬 서버 실행 전 또는 Hermes 컨테이너 환경에 설정합니다. 의미 검색에는 `GEMINI_API_KEY` 또는 OpenAI 호환 임베딩 모델과 제공자 자격 증명이 필요합니다. 수동으로 색인하려면 **설정**의 **검색·동기화**에서 **검색 데이터 갱신**을 누릅니다. 여러 노트를 근거로 답변을 만드는 기능은 LLM도 사용합니다.

Hermes 설치기는 `notes-desk-rag-retry.timer`를 활성화합니다. 활성화 5분 뒤 처음 실행하고, 이후 작업이 끝날 때마다 15분 뒤 색인이 빠진 노트를 확인합니다. 한 번에 최대 4건을 시도하며, 제공자가 요청을 제한하면 재시도를 미룹니다. 원문만 가져온 자료는 필요할 때 **검색 데이터 갱신**으로 색인하세요. 일정은 `systemctl list-timers notes-desk-rag-retry.timer`, 결과는 `sudo journalctl -u notes-desk-rag-retry.service -n 20 --no-pager`에서 확인합니다.

독립 실행 환경에서는 앱과 같은 Python 환경, `NOTES_DESK_DATA_DIR`, 임베딩 제공자 설정으로 `python notes_engine.py retry-rag --limit 4`를 15분마다 실행하도록 예약하세요. Hermes에서 별도 상태 디렉터리를 쓴다면 두 설치 명령에 호스트 절대 경로를 `NOTES_DESK_STATE_DIR`로 전달하세요. 설치기가 재시도 서비스에 맞는 컨테이너 경로로 변환합니다.

### Plaud 연결 방법

- **이미 Notes Desk 전사를 쓰는 Hermes.** 기존 cron이나 게이트웨이 작업이 Notes Desk의 `scripts/plaud_sync.py`를 호출한다면 그대로 사용하세요. 새 녹음을 노트 엔진에 바로 전달합니다. 기존 토큰 파일, `PLAUD_STATE_DIR`, 노트와 오디오 경로를 유지하세요.
- **[Plaud-Groq-transcribe](https://github.com/Wendy-Nam/Plaud-Groq-transcribe).** Hermes에서 실행하고 `PLAUD_OUTPUT_DIR=/opt/data/vaults/work-wiki/02_work/plaud-inbox`, `PLAUD_AUDIO_DIR=/opt/data/vaults/work-wiki/04_assets/plaud-audio`로 설정하세요. 기존 OAuth·Groq 설정과 `PLAUD_STATE_DIR`를 유지합니다. 기존 마크다운은 아래 명령으로 가져오고, 새 전사는 기존 작업 성공 후 같은 인덱싱 명령을 이어서 실행합니다.
- **기존 마크다운 보관함.** 내보낸 녹음 노트를 같은 인박스에 넣고 아래 명령을 실행하세요. Plaud 메타데이터와 전사본을 읽어 인덱스에 추가합니다. 오디오를 사용하려면 공유 마운트에서 파일에 접근할 수 있어야 합니다.

```bash
sudo docker exec -u hermes "$container" python3 /opt/data/apps/notes-desk/notes_engine.py sync-index
```

별도 보관함을 쓰는 경우 `notes-desk.service`의 systemd 드롭인에서 `NOTES_DESK_INBOX_DIR`와 `NOTES_DESK_AUDIO_DIR`에 공유 마운트 안의 **호스트** 절대 경로를 설정하세요. 직접 `sync-index`를 실행할 때는 같은 위치의 **컨테이너** 경로를 각각 전달하고, 전사 작업의 출력 경로도 맞춥니다. 서비스는 Hermes에 작업을 위임할 때 해당 경로를 변환합니다.

## 핵심 기능

### 1. 자가 학습형 6단계 고정밀 Groq Whisper 전사 보정 (`scripts/plaud_sync.py` + `glossary.learned.yaml`)
1. `whisper-large-v3` 기본 탑재 (`whisper-large-v3-turbo` 자동 폴백)
2. `ffmpeg` 음성 명료화 전처리 (`16kHz mono`, `highpass 80Hz` · `lowpass 7600Hz`, `loudnorm`)
3. 무음 구간 기반 청크 분할 (`silencedetect` + `ffprobe` 누적 오프셋 정밀 보정)
4. `verbose_json` 타임스탬프 + **누적 노트 자동 학습 메모리**(인물·역할·상호·진행 컨텍스트·어휘) 기반 컨텍스트 매칭 프롬프트 & 직전 청크 끝문장 주입
5. 텔레메트리 환각 필터링 (`no_speech_prob`, `avg_logprob`, `compression_ratio` 기반)
6. 발음 오인식 치환표(`glossary.local.yaml` + `glossary.learned.yaml`) 선행 교정 + 누적 인물·상호 컨텍스트 시트 기반 LLM 원문 보정(요약·누락 방지 60% 길이 가드 포함)

### 2. 의미 검색과 전체 노트 질문
- **순수 Python 표준라이브러리 + SQLite 벡터 저장소** (`gemini-embedding-001` 768차원 + SQLite FTS5 BM25 RRF 하이브리드 융합)
- 키워드가 기억나지 않아도 의미·맥락으로 전체 전사본·교재·박제 Q&A를 검색하고, `[1]`, `[2]` 출처(노트·섹션·`[MM:SS]` 오디오 점프) 기반 근거 종합 답변 생성

### 3. 상황별 초상세 템플릿 (`templates.yaml` v3)
- **음성/전사 템플릿 (7종)**:
  - `detailed` (상세 요약) · `timeline` (시간대별 타임라인 요약) · `lecture` (강의노트 초상세: 비유 콜아웃·용어사전·파라미터표·접이식 퀴즈) · `coaching_in` (코칭 받기: 주제별 강제 분리 + 화법 Before/After + 원문 인용) · `tutoring_out` (수업 일지: 수강생별 막힘 포인트 + 다음 회차 커리큘럼 + 복습 요약) · `sales` (세일즈콜 BANT/반론/회고) · `meeting` (미팅/커피챗)
- **학습/자료 템플릿 (5종)**:
  - `study_guide` (쉬운 상세 교재 + `입문 / 표준 / 심화` 3단 난이도 전환) · `paper_report` (논문·리포트 심층 해부) · `executive` (1페이지 핵심 요약 & 구조도) · `action_plan` (실무 적용 액션 플랜) · `lecture_outline` (1시간 강의안 변환)
- **나만의 템플릿 빌더**: 웹 UI에서 섹션 단위로 커스텀 템플릿 생성 가능

### 4. 통합 문서·영상·레포 인제스트 (`doc_ingest.py`)
- **PDF** (`pypdf` + `pdftoppm` + Vision 모델 도표·슬라이드 해설), **PPTX**, **DOCX**, **Markdown**
- **YouTube URL** (`yt-dlp` 자막 추출 및 Groq Whisper 자동 폴백)
- **GitHub 레포 URL** (README, 디렉토리 구조, `.ipynb` 노트북, 핵심 코드 파싱)
- **웹 아티클 URL**

### 5. 에디토리얼 라이트 UI & Visual Studio (`server.py`, `index.html`, `DESIGN.md`)
- **Tailscale Serve 연동** (`127.0.0.1:8767` → `/notes`), HTTP `Range(206)` 오디오 즉시 탐색 지원
- **3-Way 싱크**: 노트 속 `[MM:SS]` 배지를 클릭하면 오디오 점프 + 2분할 원문 패널 자동 오픈 + 해당 구간 하이라이트
- **드래그 하이라이트 → 1:1 AI 튜터 사이드챗** (`쉽게 비유`, `실무 예시`, `원문 근거`, `퀴즈`) + **`노트에 Q&A 박제`**(Obsidian 마크다운 자동 동기화)
- **읽기 편의 UX**: 상단 읽기 진행률 바, 플로팅 목차(TOC), 글자 크기(`-/+`), 집중(Zen) 모드, 인라인 마크다운 편집, SQLite FTS5 + Hybrid RAG 검색, 다중 소스 통합 노트
- **Visual Studio**: Editorial Light HTML/SVG 도해 생성, 온디맨드 비유 이미지 생성, Headless Chromium PDF 출판

## 비공개 데이터

보관함, 오디오, SQLite 인덱스, 자격 증명, 앱의 비공개 설정은 비공개 데이터 루트에 보관하세요. Git은 `.env`, `*.local.yaml`, `*.learned.yaml`, `templates.custom.yaml`, 로컬 작업공간 예시 `.notes-data/`를 무시합니다.
