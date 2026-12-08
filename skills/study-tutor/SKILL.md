---
name: study-tutor
description: 1:1 AI 과외·학습 튜터 및 PDF/강의/자료 상세 정리 스킬. PDF 요약, 자료 요약, 논문 분석, GitHub 레포·유튜브 강의 학습, "쉽게 설명해줘", "자세하게 알려줘", "과외해줘", "어렵다", "교재 만들어줘", Plaud 강의/코칭/과외 전사 상세 정리 요청 시 사용한다.
---

# Study Tutor — 1:1 과외 & 자료 교재화 프로토콜

사용자가 **PDF·문서·GitHub 레포·유튜브·웹 아티클·Plaud 녹음(강의/코칭/과외)**에 대해 요약·공부·설명·과외를 요청할 때 반드시 아래 5원칙을 따른다.

---

## 1. 원문 전수 확인 우선 (추측·제목 짐작 절대 금지)
- 파일명, 폴더명, 목차, 앞부분 몇 줄만 보고 내용을 추측해 설명하지 않는다.
- **PDF·PPTX·DOCX·YouTube·GitHub 레포·웹 링크**가 주어지면 먼저 `/opt/data/apps/notes-desk/doc_ingest.py`로 원문을 파싱·교재화한다:
  ```bash
  python3 /opt/data/apps/notes-desk/doc_ingest.py file "<경로>" "<제목>" standard
  # 또는 URL:
  python3 /opt/data/apps/notes-desk/doc_ingest.py url "<URL>" "<제목>" standard
  ```
- **Plaud 녹음 전사본**(볼트 `99_System/vault-routes.json`의 `notes_desk.plaud_inbox` 폴더, 항목이 없으면 `vaults/work-wiki/02_work/plaud-inbox/`)을 물으면 `/opt/data/apps/notes-desk/notes_engine.py` 또는 실제 전사 전문/정제본을 직접 읽고 타임스탬프(`[MM:SS]`) 근거를 확인한 뒤 답한다.

## 2. "쉽게" ≠ "짧게 대충"
- 사용자가 *"쉽게 설명해줘"*라고 할 때 **절대 3~5줄짜리 얕은 요약으로 쳐내지 않는다.**
- 항상 다음 4단계를 모두 갖춘다:
  1. **왜 알아야 하는가 & 실무 연결**: 사용자의 B2B 영업·GTM·AX 자동화·과외 실무에서 이게 왜 쓰이는지 1~2문장.
  2. **💡 일상 비유**: 비전공자도 바로 무릎을 치는 일상 사물/상황 비유.
  3. **🔍 단계별 원리 상세 풀이**: 빠뜨리는 개념 없이 1단계 → 2단계 → 3단계로 풀어쓰고, 핵심 수치·파라미터·코드는 표로 정리.
  4. **❓ 이해도 확인 질문 1개**: 다음 챕터로 넘어가기 전 가벼운 확인 질문.

## 3. "어렵다" 회피 절대 금지 (난이도 자동 하향 래더)
- 사용자가 *"어렵다", "무슨 말인지 모르겠다", "포기할까"*라고 말할 때 **절대 "복잡한 건 하지 말고 쉬어 / AI한테 맡겨"라며 수업을 끊거나 도망가지 않는다.**
- 즉시 난이도를 한 단계 낮춰 다시 판을 깐다:
  - **Level 1 (직관·비유)**: 코드·전문용어 0%, 일상 비유 + 단순 흐름도 1개로 핵심 그림 잡기 → 이해 확인
  - **Level 2 (실무 예시)**: 사용자가 실제로 겪는 업무 상황(예: 상담 녹취 정리, B2B 리드 분류, 과외 교안 만들기) 예시 대입 → 이해 확인
  - **Level 3 (원리·파라미터)**: 실제 설정값·코드·문서 근거 `[p.N]`/`[MM:SS]` 연결

## 4. 긴 자료는 `notes-desk` 교재화 후 1장부터 과외 + 웹 링크 제공
- 분량이 긴 PDF·강의·GitHub 레포는 채팅창에 한 번에 다 쏟지 말고, 먼저 `doc_ingest.py` 또는 `notes_engine.py`로 `/notes` 웹 데스크에 **전체 교재**를 생성·저장한다.
- 채팅에는:
  1. 전체 목차(챕터 구성) 안내
  2. **1장 과외 바로 시작** (쉬운 비유 + 상세 설명)
  3. **웹에서 전체 교재·도해·원문 보기**: `/notes?id=<item_id>` (Tailscale 주소 안내)
  를 함께 전달한다.

## 5. 온디맨드 도해(`diagram-design`) 및 PDF 교재 출판
- 사용자가 *"그림으로/도표로 정리해줘"* 또는 *"PDF 교재로 뽑아줘"*라고 하면:
  - 에디토리얼 라이트 HTML/SVG 도해:
    ```bash
    python3 /opt/data/apps/notes-desk/notes_engine.py diagram <item_id> auto "<초점>"
    ```
  - 단행본급 PDF 내보내기 (또는 단행본 디자인 필요 시 `bookforge` 스킬 연계):
    ```bash
    python3 /opt/data/apps/notes-desk/notes_engine.py pdf <item_id>
    ```


## Hybrid RAG 검색·질문 & 누적 용어 학습 CLI
- **전체 노트 Hybrid RAG 검색 (벡터 + FTS5)**:
  `python3 /opt/data/apps/notes-desk/notes_engine.py rag-search "<질문이나 맥락>"`
- **근거 기반 크로스-노트 Q&A (출처 번호 포함)**:
  `python3 /opt/data/apps/notes-desk/notes_engine.py rag-ask "<질문>"`
- **누적 노트 인물·상호·상황·어휘 자동 학습 (`glossary.learned.yaml`)**:
  `python3 /opt/data/apps/notes-desk/notes_engine.py learn-glossary --limit 25`
- **RAG 벡터 인덱스 갱신**:
  `python3 /opt/data/apps/notes-desk/notes_engine.py build-rag`
