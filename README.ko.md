# 모아노트 (MoaNote)

흩어진 자료를 모아, 내 지식으로.

문서와 전사본을 읽고 검색하고 정리하는 셀프호스팅 작업공간입니다. 마크다운이나 텍스트 파일로 시작할 수 있습니다. Plaud 전사, AI 학습노트, 의미 검색은 필요할 때 연결합니다.

[English README](./README.md)

[Android 앱 설치·연결 안내](android/README.md) · 브라우저에서 쓰는 모아노트 기본 주소를 앱 첫 화면에 입력하세요.

안드로이드에서 유튜브 → 공유 → 모아노트를 사용하려면 [웹 기반 시험 APK](android/README.md)를 사용하거나, 지원되는 Chrome에서 이 사이트를 웹 앱으로 설치하세요. 일반 탭에서도 ‘추가’에 제목을 포함한 YouTube 공유 문구를 붙여넣을 수 있습니다. 가져오기 전에 영상 요약과 자막 중 하나를 선택합니다.

### 집중 읽기 (선택)

왼쪽 목록 하단이나 노트의 **도구 → 집중 읽기**를 누르세요. 오른쪽 위 **기존 화면**으로 노트를 다시 불러오지 않고 돌아갈 수 있습니다. 선택은 계정이 아닌 현재 브라우저에만 저장됩니다.

기본값을 바꾸지 않고 둘러보려면 주소 끝에 `?layout=focus`를 붙이세요. 이미 `?id=…`가 있다면 `&layout=focus`를 붙입니다. 계속 쓰려면 **도구 → 집중 읽기를 기본으로 설정**을 누르세요. `layout=classic`으로 열면 저장한 선택과 관계없이 기존 화면이 열립니다.

- 첫 화면은 **전체 노트**입니다. 회의와 PDF를 같이 검색하고 **필터**에서 출처·분류·재생 가능 여부를 좁힙니다. **선택** 후 자료 종류를 바꿔도 체크가 유지됩니다.
- 왼쪽 **프로젝트**에 노트를 끌어 놓거나 **선택 → 담기**로 한 번에 정리합니다. 노트를 한 곳 이상에 담을 수 있으며, 프로젝트에서 빼거나 프로젝트를 지워도 원본과 시리즈는 그대로입니다. **원본 노트 삭제**는 별도 동작입니다.
- **함께 질문**은 선택한 노트에서만 근거를 찾습니다. **프로젝트에 질문**은 해당 프로젝트를 대상으로 합니다. 검색·필터가 있으면 현재 결과로 한정하며 전송 전 대상과 개수를 확인할 수 있습니다.
- 노트에서 왼쪽 화살표로 목록에 돌아오세요. 소제목이 두 개 이상이면 **목차**가 나타납니다.
- 음성이 있는 회의는 **녹음 듣기**, 요약 생성은 **만들기**, 기존 요약 관리는 해당 탭의 **⋯**에서 시작하세요.
- **설정 → 외부 연동 → 회의 앱**으로 기존 연결 설정을 열 수 있습니다. 열기만 해서는 수집을 시작하지 않습니다.

프로젝트·즐겨찾기는 서버의 `NOTES_DESK_STATE_DIR/organizer.sqlite`에 연결 정보만 별도로 저장합니다. 같은 Tailscale 로그인으로 웹에 접속하면 창으로 돌아올 때 갱신됩니다. 로그인 없는 로컬 모드에서는 하나의 로컬 분류를 공유합니다. 최근 본 노트는 현재 창에서만 유지됩니다. 백업할 때 이 파일도 포함하세요.

## 문서로 시작하기

SQLite FTS5를 지원하는 Python 3.10 이상이 필요합니다. 저장소 디렉터리에서 실행합니다.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
export NOTES_DESK_DATA_DIR="$PWD/.notes-data"
NOTES_DESK_ALLOW_LOCALHOST=1 python server.py
```

`http://127.0.0.1:8767/notes`에서 **+ 추가**를 누릅니다. 링크를 붙여넣거나 파일을 선택하세요. 컴퓨터에서는 전체 노트 목록에 주소를 붙여넣어도 됩니다. 가져오기 버튼을 누르기 전에는 서버로 보내지 않습니다. 직접 녹음과 웹 자료 검색은 같은 창 아래에 있습니다. Markdown·TXT 원문을 가져와 읽거나 키워드로 검색하는 데 API 키는 필요 없습니다. AI 모델을 연결했다면 가져온 자료에서 **만들기 → 다른 양식으로 만들기**를 누르세요. 같은 환경에서 CLI로 원문을 가져오려면 `python doc_ingest.py file ./meeting.md --source-only`를 실행합니다.

일반 녹음은 **+ 추가 → 파일 업로드**에서 올리세요. 파일당 최대 256 MiB, 4시간까지 지원합니다. 서버에 FFmpeg와 ffprobe가 필요하며 **설정 → 연결 → 고급 설정**에서 Groq API 키를 입력할 수 있습니다. 전사한 스크립트는 **전사**에 저장됩니다. 텍스트 모델을 연결하면 상세 노트와 요약도 생성합니다. Plaud 계정 없이 사용할 수 있습니다.

**전사**에는 녹음 노트가, **자료**에는 가져온 문서와 교재가 표시됩니다. 외부 고객과의 영업 미팅·통화는 **세일즈**, 내부 협업과 업무 논의는 **회의**로 분류합니다. 두 목록 모두 검색창의 **전체**를 눌러 분류를 고르고 제목·내용 검색과 함께 쓸 수 있습니다. 전사는 강의·코칭 같은 분류로, 자료는 PDF·웹·영상 같은 출처 형식으로 좁힙니다. 생성된 노트 본문의 체크리스트에서 할 일을 완료하거나 다시 열 수 있습니다. **AI 튜터**의 **원문 검색**에서 관련 구절을 찾거나 **질문**에서 현재 노트 또는 전체 노트에 질문하세요. 사이드바 아래 **설정**에서 사전과 맞춤 템플릿을 관리합니다. 오디오는 **스크립트** 탭에서 재생합니다. 검색 결과의 시간 표시를 선택하면 스크립트의 해당 구간으로 이동합니다.

튜터의 **질문**에서 추천 질문을 고르면 초안만 입력됩니다. 노트 범위와 문구를 확인하고 보내세요. **원문 검색**으로 이동해도 질문 초안은 남습니다. **기록**에서 대화 제목이나 노트 이름을 검색해 이어갈 수 있습니다. 같은 계정으로 접속하면 다른 기기에서도 대화와 답변 근거를 볼 수 있습니다. **새 대화**를 누르면 별도의 대화를 시작합니다. 노트에 공유할 답변은 **노트에 Q&A 저장**으로 따로 남기세요. 서버를 옮길 때는 상태 디렉터리의 `private-tutor/`도 백업하세요. SQLite 파일을 복사할 때는 서비스를 먼저 중지하세요.

### 제공자 연결 설정

**설정 → 연결**에서 사용할 제공자(일반 모델 API 또는 Hermes)를 선택하고 주소와 키를 입력하세요. **모델 목록 불러오기**로 기본 모델을 고르거나 모델명을 직접 입력할 수 있습니다. **연결 테스트**로 응답을 확인한 뒤 저장하세요. 비워 둔 키는 유지되며, 주소를 바꾸면 새 키를 입력하거나 기존 키를 제거해야 합니다. 작업별 모델과 임베딩, 전사, 동기화 설정은 **고급 설정**에 있습니다. 임베딩 제공자나 모델을 바꾸면 **검색·동기화**의 **검색 데이터 갱신**으로 기존 노트를 다시 색인하세요.

AI 튜터의 **대화 기록**에서 기록 카드 오른쪽의 **⋯**에서 **삭제**를 선택하고 제목을 확인하면 해당 대화나 검색 기록을 삭제할 수 있습니다.

AI 튜터의 **원문 검색** 탭에서 키워드 검색과 의미 검색의 준비 상태를 확인할 수 있습니다. 답변의 근거 번호를 누르면 인용한 구절이 열립니다. **본문 보기**는 원문 구절로 이동합니다. 재생할 녹음과 시각이 확인된 근거에는 **02:15 듣기**처럼 해당 시각을 표시합니다. 본문을 수정하려면 현재 노트에서 튜터의 **노트 편집**을 선택하거나 수정할 문단을 선택하세요. 변경 전후를 확인하고 적용하면 그 탭에 저장됩니다.

공유 서버에서는 환경변수나 데이터 루트의 비공개 `.env`에 `NOTES_DESK_SETTINGS_ADMIN_LOGIN`을 운영자의 Tailscale 로그인으로 설정하세요. 이 값이 비어 있으면 기존 `NOTES_DESK_HERMES_TUTOR_LOGIN`을 사용합니다. **설정 → AI 연결**에서 계정의 답변 서비스와 기본 질문 모드를 선택하세요. 일반 모델의 이름과 말투는 관리자가 이 화면에서 편집할 수 있습니다. 상태 디렉터리의 `connection-settings.json`에는 API 키가 포함될 수 있으므로 비공개로 백업하세요. `NOTES_DESK_STATE_DIR`을 변경한 설치에서는 PLAUD와 Meet 예약 작업에도 같은 디렉터리의 컨테이너 경로를 지정하세요.

### 직접 녹음과 읽기 메모

- **+ 추가 → 직접 녹음**에서 마이크를 허용하세요. 자막 언어와 번역 언어를 선택하면 녹음 중 원문과 번역을 볼 수 있습니다. 자막에는 Groq 전사 연결, 번역에는 텍스트 모델 연결이 필요합니다. 녹음을 마친 뒤 저장하면 원본 음성으로 최종 스크립트를 만듭니다.
- 녹음 중 메모를 쓰면 녹음 시각이 함께 저장됩니다. 노트 본문에서 구절을 선택하고 **밑줄·주석**을 누르면 해당 보기에 개인 주석을 남길 수 있습니다.
- **설정 → 외부 연동 → Notion**에 내부 연결 토큰을 등록하고, Notion에서 가져올 페이지를 해당 연결에 공유하세요. 관리자가 **+ 추가 → 링크로 가져오기**에 주소를 붙여 넣으면 일반 페이지는 **자료**, AI 회의록은 **전사**에서 열립니다. 회의록의 요약과 스크립트는 원본에서 제공하는 범위만 가져옵니다.
- **설정 → 외부 연동 → PLAUD 처음 연결**에서 공식 MCP 로그인 안내를 열 수 있습니다. 로그인 후 생성된 `tokens-mcp.json` 파일을 선택하면 연결을 확인하고 저장합니다. **지금 동기화**로 새 녹음을 가져오세요.

### AI 튜터 연결 방식

기본값 `NOTES_DESK_TUTOR_BACKEND=model`은 앱에 설정한 모델 API를 사용합니다. 현재 노트의 튜터 이름과 말투는 `persona.example.yaml`을 복사한 `persona.local.yaml`에서 설정하세요. 해당 파일은 `NOTES_DESK_CONFIG_DIR`에 두며 Compose에서는 `/data/config`입니다.

자기 Hermes 에이전트에 연결하려면 사용할 프로필에서 인증된 **Hermes API Server**를 켜고 아래 값을 모아노트의 비공개 설정에 넣으세요. Hermes 설치에서는 데이터 루트의 `.env`, 독립 Compose 설치에서는 `notes-desk.env`를 사용합니다. Compose 환경 파일을 바꿨으면 `docker compose up -d`로 반영하세요.

```dotenv
NOTES_DESK_TUTOR_BACKEND=hermes
NOTES_DESK_HERMES_TUTOR_LOGIN=owner@example.org
NOTES_DESK_HERMES_BASE_URL=https://hermes.example.org/v1
NOTES_DESK_HERMES_API_KEY=YOUR_HERMES_GATEWAY_KEY
```

로그인 값에는 Tailscale Serve에서 본인으로 인증되는 계정을, URL에는 모아노트 엔진에서 접근 가능한 프로필의 게이트웨이 주소를 넣으세요. 엔진이 같은 Hermes 컨테이너에서 기본 게이트웨이 `http://127.0.0.1:8642/v1`에 연결하면 해당 프로필의 `API_SERVER_KEY`를 재사용할 수 있습니다. 별도 컨테이너에서는 자체 루프백 대신 인증된 게이트웨이의 네트워크 주소를 사용하세요.

현재 노트와 전체 노트 모두 해당 프로필의 말투와 기억을 사용합니다. 대화마다 별도 Hermes 세션을 열고, 이전 대화를 이어갈 때는 같은 세션을 사용합니다. 참고 구절은 질문과 함께 해당 에이전트로 전달됩니다. 개인 기억에 접근할 수 있는 계정은 지정한 로그인 하나이며, 에이전트의 도구 권한은 연결한 게이트웨이의 정책을 따릅니다. [Hermes API Server 설정](https://hermes-agent.nousresearch.com/docs/user-guide/features/api-server)

**설정 → AI 튜터**에서 내 계정의 Hermes와 일반 모델 API를 전환할 수 있습니다. 기존 대화도 다음 질문부터 전환한 방식을 사용합니다. 플로팅 버튼은 **AI 튜터**, Hermes 채팅창은 게이트웨이가 알려 주는 프로필 이름으로 표시됩니다. 별칭을 쓰거나 게이트웨이 이름이 기본값이면 `NOTES_DESK_HERMES_DISPLAY_NAME`을 지정하세요.


파일 형식과 기능에 따라 노트 생성 환경에 도구를 설치합니다. PDF는 `pypdf`, PPTX는 `python-pptx`, DOCX는 `python-docx`, YouTube 자막은 `yt-dlp`, PDF 슬라이드 렌더링은 Poppler의 `pdftoppm`, PDF 내보내기는 `chromium`을 사용합니다.

Compose 이미지에는 한국어와 영어 스캔 PDF를 위한 로컬 OCR이 포함됩니다. Hermes 호스트 설치 시 PDF를 가져오는 Hermes 컨테이너의 Python 환경에 `pypdf`를 설치하고, 해당 컨테이너 이미지에 Debian 패키지 `poppler-utils tesseract-ocr tesseract-ocr-kor tesseract-ocr-eng`를 포함하세요. 호스트 설치 스크립트가 컨테이너의 OCR 사용 가능 여부를 표시합니다.

PDF를 올리면 인식 품질이 낮아 보이는 쪽만 서버에서 자동으로 다시 읽습니다. 원본 탭에서 재인식 결과를 보고, 확인이 필요한 쪽으로 바로 이동할 수 있습니다. 설정의 AI 연결 고급 옵션에서 **PDF 확인 권장 페이지**를 켜면 로컬 OCR 후에도 확인이 필요한 페이지 이미지만 설정된 Gemini 키로 Google에 전송해 다시 읽습니다. 기본값은 꺼짐(`NOTES_DESK_PDF_GEMINI_OCR=0`)입니다. 원본 탭에서 Gemini 결과를 반영한 쪽수를 볼 수 있습니다.

스캔 문서는 CPU에서 한국어 PP-OCR과 Tesseract를 함께 실행합니다. 문서는 서버에서 처리합니다. Hermes 설치에서는 컨테이너 안에서 Python 3.11 이상을 사용해 모아노트 사용자로 `python3 /opt/data/apps/notes-desk/scripts/install_pdf_ocr.py`를 실행하세요. 설치기는 모델을 검증하고 전용 Python 환경을 영구 데이터 폴더에 보관합니다. Compose 이미지를 Tesseract만 포함해 빌드하려면 `--build-arg NOTES_DESK_BUILD_KOREAN_OCR=0`을 사용하세요.

노트 목록에서 우클릭하거나 항목 옆의 메뉴를 열고 **삭제**를 선택하세요. 노트 제목을 확인한 뒤 **예**를 누르면 작업공간과 검색에서 제거됩니다. Obsidian 원문과 녹음 파일은 보관되며 동기화를 다시 해도 삭제한 노트는 목록에 돌아오지 않습니다. 사전 항목은 설정의 목록 또는 편집 화면에서 삭제하거나 복원할 수 있습니다. 전사할 때는 직접 등록한 용어와 해당 녹음의 제목·발화에 등장하는 학습 어휘를 사용합니다.

### 노트에서 템플릿과 도해 만들기

노트를 열고 **만들기 → 다른 양식으로 만들기**에서 정리 형식을 선택하세요. 이름이나 용도로 검색하고 **내 양식**만 골라 볼 수 있습니다. 생성된 보조 탭은 왼쪽에 표시되며, 우클릭해 **다시 생성** 또는 **삭제**를 선택할 수 있습니다. 모바일에서는 탭을 선택한 뒤 **⋯**을 누르세요. 키보드에서는 탭에 포커스를 두고 `Shift+F10`을 누르면 메뉴가 열립니다. 삭제 전 확인창에 노트와 탭 이름이 표시됩니다. 상세 노트가 핵심 요약으로 시작하면 별도 **요약** 탭은 숨깁니다. 기존 요약 링크와 Google Meet 원문 요약은 계속 열 수 있습니다. 녹음의 기본 탭에서도 **다시 생성**을 선택할 수 있습니다. 스크립트는 보관된 전사 구간을 시간순으로 정리하고 화자 표기를 유지합니다. 기본 탭은 삭제할 수 없습니다.

본문 시각자료 기본값인 **자동**은 설명에 도움이 될 때 도해 또는 이미지를 넣습니다. **없음**, **도해**, **이미지**를 직접 선택할 수 있습니다.

본문 구절을 드래그하거나 우클릭해 포스터, 도식, Mermaid 흐름도를 만들 수 있습니다. 생성 창에서 선택 구절의 위·아래를 고르면 해당 보기에 배치되고 PDF에도 같은 위치로 출력됩니다. 나중에 기준 문단을 지우면 시각 자료는 해당 보기 끝에 모아 표시합니다. 포스터나 도식을 우클릭하거나 모바일에서 **⋯**를 누르세요. **포스터 삭제** 또는 **도식 삭제**를 선택하고 확인하면 해당 그림이 읽기 화면과 새로 내보내는 PDF에서 빠집니다.

**만들기 → 도해 만들기**에서는 구성도, 의사결정 흐름도, 계층도, 타임라인, 역할별 흐름도, 전후 비교, 개념 트리, 순환 구조, 사분면 중 하나를 선택하거나 자동 선택을 맡길 수 있습니다. 결과는 독립된 SVG 도해로 저장됩니다. 본문을 선택해 **시각화 (그림)**이나 **시각화 (도식)**을 누르면 해당 구절을 바탕으로 이미지를 만들거나 도해로 정리할 수 있습니다.

도해는 프로젝트의 `.diagram-design` 색상을 사용합니다. Hermes에 설치한 `diagram-design` 스킬의 유형별 가이드도 읽습니다. 별도 디렉터리에 설치했다면 도해 생성 프로세스에 `NOTES_DESK_DIAGRAM_SKILL_DIR`를 지정하세요. **도구 → PDF 내보내기**는 현재 보고 있는 노트를 인쇄용으로 조판하며, Mermaid 렌더러는 배포 파일에 포함됩니다.

## 내 서버에 자료 요약실 열기

Docker Compose를 사용할 수 있는 서버에서 저장소를 복제한 뒤 실행하세요. PLAUD 연동은 선택 사항입니다.

```bash
git clone https://github.com/Wendy-Nam/hermes-notes-desk.git
cd hermes-notes-desk
docker compose up -d --build
```

앱은 서버의 루프백 포트 8767에서 실행됩니다. 서버와 접속할 기기에서 Tailscale에 로그인한 후 서버에서 아래 명령을 실행합니다.

```bash
sudo tailscale serve --bg --set-path /notes http://127.0.0.1:8767
```

출력된 HTTPS 주소의 `/notes`를 엽니다. 이 주소에 접근할 수 있는 Tailscale 사용자는 같은 작업공간을 사용합니다. 처음에는 자료 목록이 비어 있고, 가져온 자료와 설정은 서버의 Docker 볼륨에 저장됩니다.

AI 요약을 사용하려면 `.env.example`을 `notes-desk.env`로 복사하고 `NOTES_DESK_SETTINGS_ADMIN_LOGIN`을 지정한 뒤 `docker compose up -d`를 실행하세요. 해당 계정으로 **설정**의 **연결**을 열고 컨테이너에서 접근할 수 있는 모델 API 주소, 키, 모델명을 입력하세요. 원문 가져오기는 제공자를 연결하기 전에도 사용할 수 있습니다.

자체 리버스 프록시가 Host 헤더를 바꾸는 경우, 웹 서비스 환경 변수 `NOTES_DESK_PUBLIC_ORIGIN`에 브라우저에서 접속하는 출처(예: `https://notes.example.org`)를 지정하세요. 기본 Tailscale 설치에서는 생략합니다.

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

녹음 업로드와 PLAUD 수집을 별도 컨테이너에서 운용하려면 다음 순서로 설정하세요. `data`는 기존 Hermes 데이터 마운트의 호스트 경로입니다. `network`는 모델 API에 접근할 수 있는 Docker 네트워크입니다. 비공개 환경 파일에는 전사·노트 생성과 설정 관리자 인증에 필요한 변수만 넣으세요.

```bash
sudo env NOTES_DESK_TRANSCRIPTION_NETWORK="$network" \
  NOTES_DESK_TRANSCRIPTION_ENV_FILE="$worker_env" bash install-transcription-worker.sh "$data"
sudo env NOTES_DESK_TRANSCRIPTION_CONTAINER=notes-desk-transcription bash install-host-service.sh --check "$container"
sudo env NOTES_DESK_TRANSCRIPTION_CONTAINER=notes-desk-transcription bash install-host-service.sh "$container"
```

기존 녹음·전사 이력과 잠금 파일을 공유합니다. 과거 Hermes 예약 작업은 새 워커의 첫 수집을 확인한 뒤 일시 중지하세요. 앱을 다시 설치할 때 기존 워커 선택은 유지됩니다.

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

모아노트의 PLAUD 처리 작업은 녹음을 정제한 **스크립트**, 자세한 **상세 노트**, 짧은 **요약**을 만듭니다. 타임라인이나 강의 등 다른 형식이 필요하면 **만들기 → 다른 양식으로 만들기**에서 고르세요. **설정 → 검색·동기화**에서 **새 녹음에 추천 템플릿 추가**를 켜면 녹음 분류에 맞는 보조 탭을 하나 만듭니다. 기본값은 꺼짐입니다. `sync-index`로 가져온 녹음의 스크립트가 비어 있으면 해당 탭에서 정제를 실행하세요. 예전 PLAUD 요약 탭은 종료되었습니다.

서버에서 공식 PLAUD 계정 인증을 마친 뒤 **설정 → 외부 연동 → PLAUD**에서 새 녹음을 바로 가져오거나 모아노트 자동 수집을 켤 수 있습니다. 새 설치에서는 꺼져 있습니다. 기존 수집기를 이전할 때는 같은 토큰과 처리 이력 디렉터리를 사용하고, 첫 정상 실행을 확인한 뒤 기존 예약을 일시 중지하세요. 서버 설치는 `notes-desk-plaud.timer`, 단독 실행은 앱 내부 예약을 사용합니다.

- **이미 모아노트 전사를 쓰는 Hermes.** 기존 cron이나 게이트웨이 작업이 모아노트의 `scripts/plaud_sync.py`를 호출한다면 그대로 사용하세요. 새 녹음을 노트 엔진에 바로 전달합니다. 기존 토큰 파일, `PLAUD_STATE_DIR`, 노트와 오디오 경로를 유지하세요.
- **[Plaud-Groq-transcribe](https://github.com/Wendy-Nam/Plaud-Groq-transcribe).** Hermes에서 실행하고 `PLAUD_OUTPUT_DIR=/opt/data/vaults/work-wiki/02_work/plaud-inbox`, `PLAUD_AUDIO_DIR=/opt/data/vaults/work-wiki/04_assets/plaud-audio`로 설정하세요. 기존 OAuth·Groq 설정과 `PLAUD_STATE_DIR`를 유지합니다. 기존 마크다운은 아래 명령으로 가져오고, 새 전사는 기존 작업 성공 후 같은 인덱싱 명령을 이어서 실행합니다.
- **Plaud-Groq-transcribe에서 모아노트 처리 사용.** 모아노트가 설치된 Hermes 환경에서 기존 동기화 실행에 `--notes-desk`를 붙이세요. 먼저 `NOTES_DESK_APP_DIR=/opt/data/apps/notes-desk python3 plaud_sync.py --notes-desk --check`로 연결을 확인합니다. 계정당 동기화 작업은 하나만 사용하세요. [연동 안내](https://github.com/Wendy-Nam/Plaud-Groq-transcribe/blob/main/README.ko.md#3-notes-desk-연동)

서버에 PLAUD 계정을 연결한 경우, 관리자는 **설정 → 회의 앱 → PLAUD**에서 **지금 동기화**를 실행할 수 있습니다. 한 번에 최대 4건의 새 녹음을 처리하며, 최근 수집 결과를 설정에서 확인할 수 있습니다. **모아노트에서 자동 수집**을 켜고 간격을 저장하면 기존 계정 연결과 수집 이력을 이어받습니다. 모아노트가 일정을 맡으면 함께 제공된 Hermes 동기화 작업은 수집을 건너뜁니다. 모아노트의 실행을 확인한 뒤 기존 일정을 일시 정지하세요. 자동 수집은 관리자 설정 전까지 꺼져 있습니다.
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
4. `verbose_json` 구간 타임스탬프. Whisper가 힌트를 발화처럼 받아쓰는 문제가 있어 프롬프트 없이 전사하고, 누적 용어집(수동 + 자동 학습 인물·직함·상호·용어)은 정제 단계에서 적용
5. 텔레메트리 환각 필터링 (`no_speech_prob`, `avg_logprob`, `compression_ratio` 기반)
6. 발음 오인식 치환표(`glossary.local.yaml` + `glossary.learned.yaml`) 선행 교정 + 누적 인물·상호 컨텍스트 시트 기반 LLM 원문 보정(요약·누락 방지 60% 길이 가드 포함)

### 2. 의미 검색과 전체 노트 질문
- **순수 Python 표준라이브러리 + SQLite 벡터 저장소** (`gemini-embedding-001` 768차원 + SQLite FTS5 BM25 RRF 하이브리드 융합)
- 키워드가 기억나지 않아도 의미·맥락으로 전체 전사본·교재·박제 Q&A를 검색하고, `[1]`, `[2]` 출처(노트·섹션·`[MM:SS]` 오디오 점프) 기반 근거 종합 답변 생성

### 3. 노트 템플릿

- 녹음은 **상세 노트**에서 요약과 본문을 읽고 **스크립트**에서 음성을 함께 들을 수 있습니다. 시간순 기록, 강의, 코칭, 수업 일지, 세일즈, 회의 노트는 필요할 때 추가합니다.
- 자료는 **핵심 요약**, **교재 (표준·입문·심화)**, **논문 분석**, **실행 계획**, **강의안**, **비교 노트**, **복습 카드**로 정리할 수 있습니다. 교재 문제에는 답과 이유를, 비교 노트에는 조건과 근거를 담습니다.
- 템플릿은 원본에 있는 시각이나 쪽수만 인용합니다. 회의·영업 노트에서는 결정과 제안을 구분하고 합의한 일만 체크박스로 정리합니다. **설정**에서 직접 만든 템플릿을 추가할 수 있습니다.

### 4. 통합 문서·영상·레포 인제스트 (`doc_ingest.py`)
- **PDF** (텍스트 추출, 스캔 페이지 로컬 OCR, Vision 모델 도표·슬라이드 해설), **PPTX**, **DOCX**, **Markdown**
- **YouTube URL**. **+ 추가 → 링크로 가져오기**에 공개 영상 주소를 넣으면 **Gemini로 영상 요약**이 기본으로 선택됩니다. 제출할 때 Google에 영상 주소를 보냅니다. 저장된 Gemini API 키 또는 `GEMINI_API_KEY`의 요금제·한도가 적용됩니다. **자막만 가져오기**는 영상 분석을 요청하지 않으며, 공개 자막에는 `yt-dlp`가 필요합니다(Compose 이미지에 포함). Apify 자막 수집은 기본적으로 꺼져 있습니다. 비용이 발생할 수 있으므로 필요한 경우에만 노트 생성 환경에서 `NOTES_DESK_YOUTUBE_APIFY=1`과 Apify 토큰을 함께 설정하세요.
- **GitHub 레포 URL** (README, 디렉토리 구조, `.ipynb` 노트북, 핵심 코드 파싱)
- **웹 아티클 URL**

### 5. 에디토리얼 라이트 UI & Visual Studio (`server.py`, `index.html`, `DESIGN.md`)
- **Tailscale Serve 연동** (`127.0.0.1:8767` → `/notes`), HTTP `Range(206)` 오디오 즉시 탐색 지원
- **시간 링크**: 노트 속 `[MM:SS]`를 누르면 스크립트가 열리고 해당 구간으로 이동합니다.
- **본문 선택 → 질문하기·시각화**. 선택한 구절을 AI 튜터에 인용하거나 도식·그림을 요청할 수 있으며, 튜터 답변은 노트에 저장할 수 있습니다. **시각화 (그림)**에서 학습 포스터를 만드세요. 나란히 비교, 단계별 과정, 구조와 역할, 풀이 예시, 비유 등 12가지 형식을 직접 고르거나 **내용에 맞게**로 맡길 수 있습니다. 노트 템플릿이 생성하는 그림에도 같은 형식을 적용합니다.
- **읽기 편의 UX**: 상단 읽기 진행률 바, 플로팅 목차(TOC), 글자 크기(`-/+`), 집중(Zen) 모드, 인라인 마크다운 편집, SQLite FTS5 + Hybrid RAG 검색, 다중 소스 통합 노트
- **Visual Studio**: Editorial Light HTML/SVG 도해 생성, 본문 시각자료와 독립 비유 이미지 생성, Headless Chromium PDF 출판

## 비공개 데이터

보관함, 오디오, SQLite 인덱스, 자격 증명, 앱의 비공개 설정은 비공개 데이터 루트에 보관하세요. Git은 `.env`, `*.local.yaml`, `*.learned.yaml`, `templates.custom.yaml`, 로컬 작업공간 예시 `.notes-data/`를 무시합니다.

### 회의 앱 연결과 즉시 동기화

**설정 → 회의 앱**에서 Tiro API 키, Callabo 개인 액세스 토큰과 워크스페이스 슬러그, 또는 Readray 읽기 전용 계정을 연결하세요. 처음에는 세 앱 모두 꺼져 있습니다. 가져온 회의는 이 모아노트에 접근할 수 있는 사용자에게 보입니다. Readray는 기본적으로 녹음·회의 유형을 찾습니다. 전용 폴더를 지정하면 그 폴더의 자료를 대상으로 합니다.

원하는 앱을 켜고 시간대, 시작·종료 시각, 실행 간격을 선택하세요. 기본 일정은 서울 시간 09:00~18:00에 30분 간격입니다. 자정을 넘기는 시간대도 지원합니다. **지금 동기화**는 예약 시간과 관계없이 새 회의를 확인합니다. 앱은 목록에서 같은 외부 ID를 만나면 상세 조회를 건너뜁니다. 이미 편집한 노트를 보존하며, 삭제한 노트를 되살리지 않습니다. 서로 다른 앱에서 녹음한 회의는 별도 출처로 관리합니다.

**설정 → 외부 연결**에서는 공개 HTTPS 원격 MCP 서버와 선택적 토큰을 등록할 수 있습니다. 연결을 켠 뒤 **도구 확인**을 누르면 서버가 제공하는 도구 목록을 볼 수 있습니다. 회의 자동 수집에는 위의 앱별 연결을 사용하세요.

### Google Meet 회의록과 전사록 자동 수집

Google Workspace 또는 Hermes의 Composio MCP에 읽기 권한이 있으면 Gemini 회의록과 전사록을 **전사**에서 볼 수 있습니다. 가져온 회의록 요약은 **요약**, 전사록은 **스크립트** 탭에 표시됩니다. **Google Meet 원문**을 누르면 Google 문서가 열립니다. 공식 회의 ID가 같은 요약과 전사록은 한 노트에 모읍니다. 이미 가져온 문서는 건너뛰고 이후 도착한 자료로 비어 있는 탭만 채웁니다. Drive에서만 찾은 자료는 문서 ID로 구분합니다. Meet 기록을 조회할 수 없는 계정은 Drive의 Meet 녹화 폴더에서 접근 가능한 자료를 찾습니다.

Hermes 컨테이너 **안에서** 다음을 실행하세요. 먼저 `--check`로 연결을 확인하고, 명령을 한 번 실행해 실제로 가져옵니다. 계정당 예약 작업은 한 번만 등록하세요.

```bash
profile=${HERMES_HOME:-/opt/data}
app="$profile/apps/notes-desk"
python3 "$app/scripts/google_meet_sync.py" --check
python3 "$app/scripts/google_meet_sync.py"
install -m 755 "$app/scripts/hermes_job.py" "$profile/scripts/google_meet_sync.py"
hermes cron create '*/30 * * * *' --name '모아노트 Google Meet' --script google_meet_sync.py --no-agent --deliver local
```

이전 버전에서 Meet 기록이 **자료**에 들어갔다면, 업데이트 후 앱 디렉터리에서 `python3 scripts/google_meet_sync.py --migrate-existing`을 실행하세요. 보관된 문서에서 회의록과 스크립트를 구분할 수 있는 기록을 기존 링크 그대로 **전사**로 옮깁니다. 결과에 `requires_remote`가 있으면 해당 회의 날짜를 포함하도록 `--days`를 지정해 다시 동기화하세요.

기본 조회 기간은 최근 14일입니다. 처음에 더 오래된 자료까지 가져오려면 `--days 90`을 사용하세요. `--dry-run`은 본문을 읽어 자료 유형과 수량만 확인합니다. Google OAuth 토큰·클라이언트 파일이 기본 위치와 다르면 `NOTES_DESK_GOOGLE_TOKEN_FILE`, `NOTES_DESK_GOOGLE_CLIENT_FILE`을 지정하세요. 연결을 고정하려면 `--provider google` 또는 `--provider composio`를 사용합니다. [Google Meet 자료 안내](https://developers.google.com/workspace/meet/api/guides/artifacts)

기존 PLAUD cron이 `$profile/scripts/plaud_sync.py`를 사용한다면 해당 스크립트를 백업한 후 같은 `hermes_job.py`를 그 이름으로 설치할 수 있습니다. 이후 앱을 업데이트하면 두 예약 작업이 설치된 버전의 수집기를 호출합니다.

### Obsidian 가져오기와 사전 학습

**설정 → 일반 → Obsidian 볼트**에서 워커가 읽는 전사·자료 폴더와 상태를 확인하세요. 관리자는 마운트된 볼트 안에서 가져올 폴더를 바꿀 수 있습니다. 기존 녹음 저장 위치는 유지됩니다. 새 자동학습 항목은 서로 다른 노트 3건에서 중요한 표기와 원문 근거가 확인되어야 활성화됩니다. 한 노트를 반복 처리해도 한 건으로 셉니다. 사전에서 같은 이름으로 저장하면 기존 항목에 별칭과 정보를 합칩니다.

### JEV로 추천과 검색 보정

**설정 → AI 연결 → JEV · 추천과 검색**에서 키를 입력·교체·삭제하고 저장 전에 예시 질문으로 연결을 시험하세요. JEV 보정을 켜고 개인 노트 사용을 허용하면 템플릿 추천과 튜터 검색에 활용합니다. 일반 검색은 원문 일부를 전송합니다. 강한 근거만 요청한 인물 검색은 발화자를 확인하고 구체적인 불이익이 드러나는 후보를 먼저 고른 뒤 익명화한 특징으로 점수를 요청합니다. 조건을 충족하는 후보가 없으면 검색 결과를 비웁니다. 스크립트는 시간순으로 보존됩니다. 기존 Hermes 클라이언트의 비공개 데이터 차단 정책이 우선합니다.

### 프로젝트와 폴더

프로젝트 옆 **+**로 최상위 폴더를 만듭니다. 모든 폴더를 우클릭하거나 **⋯**를 누르면 하위 폴더를 만들거나, 이름을 바꾸거나, 다른 폴더로 이동할 수 있습니다. 폴더 제목을 눌러 바로 편집하고 Enter로 저장하거나 Esc로 취소합니다.

- 폴더를 다른 폴더 위로 드래그하면 그 안으로 이동합니다. **프로젝트** 제목 위에 놓으면 최상위로 이동합니다.
- 폴더 안에서 노트를 끌면 이동합니다. Alt를 누른 채 끌거나 전체 노트에서 끌면 기존 연결을 유지하고 대상 폴더에도 담습니다. 모바일은 **⋯** 메뉴에서 같은 작업을 할 수 있습니다.
- 원본을 복사하거나 옮기지 않습니다. 하위 폴더가 있는 폴더는 하위 폴더를 먼저 옮겨야 삭제할 수 있습니다.
- PDF를 여러 개 선택하면 개별 노트와 통합 노트가 기본입니다. 두 개 이상의 원문이 저장되면 통합할 수 있습니다.

### 기본 요약과 양식 선택

양식 선택 창은 자료 유형에 맞는 네 가지를 먼저 표시합니다. **더보기**로 전체를 펼치거나 바로 검색할 수 있습니다. 사용자 양식과 기존 노트는 그대로 유지됩니다.

서비스 환경 변수 `NOTES_DESK_AUTO_BRIEF=1`을 설정하면 추가 양식을 고르지 않아도 새로 등록한 파일, URL, 영상, 녹음, 개별 Notion 페이지, 통합 노트에 기존 **요약** 양식을 적용합니다. AI 사용료가 발생할 수 있으며, 이미 요약이 있거나 재사용하는 자료는 건너뜁니다. 기존 자료를 일괄 재생성하지 않습니다. Google Meet 제공 요약과 PLAUD 기본 생성 경로는 유지됩니다.

공개 영상의 기본 자막을 찾지 못했을 때 Apify를 사용하려면 토큰을 설정하고 `NOTES_DESK_YOUTUBE_APIFY=1`을 켭니다. 유료 사용량이 발생할 수 있습니다. 서비스는 URL 작업 컨테이너에 활성화 플래그만 전달합니다.
