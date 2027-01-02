window.bad = [];
addEventListener("error", (ev) => bad.push(ev.message));
addEventListener("unhandledrejection", (ev) => bad.push(String(ev.reason)));
window.trail = [];
const state = (window.temp = {
  meta: {
    id: "unit",
    title: "창가의 빛을 기록하는 방법",
    recorded_at: "2027-01-02",
    kind: "study",
    source_category: "pdf",
  },
  views: {
    brief:
      "## 시간대에 따라 달라지는 빛\n창가에 놓인 종이를 오전과 오후에 한 번씩 찍는다. 두 사진은 같은 위치에서 같은 구도로 찍어야 빛이 달라진 방향을 읽기 쉽다.\n\n## 사진을 고를 때\n**그림자 끝**과 종이가 맞닿은 부분을 본다. 마음에 드는 한 장을 고르고, 다음 촬영 때 바꿔 보고 싶은 점을 한 줄로 남긴다.",
    executive: "직접 걸어본 거리와 그림자의 크기를 비교해 본다.",
  },
  deletable_views: ["executive"],
  qas: [],
  annotations: [],
  refined_text: "창가에 놓인 흰 종이.\n\n가장 눈에 띄는 빛의 차이는 창가의 그림자에서 볼 수 있다.",
});
const items = [
  state.meta,
  { ...state.meta, id: "unit2", title: "작은 전시를 여는 순서", source_category: "video" },
  {
    ...state.meta,
    id: "unit3",
    title: "작품을 설명하는 짧은 문장 쓰기",
    kind: "transcript",
    category: "lecture",
    duration: "38:19",
  },
  { ...state.meta, id: "unit4", title: "공간과 사물 사이의 거리", source_category: "web" },
];
// Fictitious meeting notes for the offline preview. No provider calls.
const meetingRows = [
  {
    id: "meet_demo",
    title: "봄 전시 오프닝 일정과 작품 배치",
    recorded_at: "2027-01-04",
    kind: "transcript",
    category: "meeting",
    has_audio: false,
  },
  {
    id: "plaud_demo",
    title: "작가 인터뷰 · 사진을 고르는 기준",
    recorded_at: "2027-01-03",
    kind: "transcript",
    category: "interview",
    has_audio: true,
    duration: "32:14",
  },
  {
    id: "plaud_text",
    title: "인쇄소 미팅과 다음 교정 일정",
    recorded_at: "2027-01-02",
    kind: "transcript",
    category: "meeting",
    has_audio: false,
  },
  {
    id: "demo_explicit",
    title: "리허설 시간과 관람 동선 확인",
    recorded_at: "2027-01-01",
    kind: "transcript",
    category: "meeting",
    has_audio: false,
    source_type: "google_meet",
  },
  {
    id: "demo_voice",
    title: "공간에 따라 달라지는 빛과 구도",
    recorded_at: "2026-12-29",
    kind: "transcript",
    category: "lecture",
    has_audio: true,
    duration: "49:52",
    source_type: "audio_upload",
  },
];
if (new URL(location).searchParams.has("meetings")) items.splice(0, items.length, ...meetingRows, state.meta);
function sampleMeeting(row) {
  const meet = row.source_type === "google_meet" || row.id.startsWith("meet_");
  return {
    meta: { ...row, ...(meet ? { source_type: "google_meet" } : {}) },
    has_audio: row.has_audio,
    views: meet
      ? {
          brief:
            "## 확정한 일정\n전시는 3월 첫 토요일에 열기로 했어요. 오후 두 시에 작가와 함께 전시장을 둘러봅니다.\n\n## 작품 배치\n입구에는 봄 아침에 촬영한 사진을 걸고, 안쪽 벽에는 해 질 무렵의 풍경 세 점을 나란히 배치해요.\n\n## 다음 할 일\n- 수요일까지 작품 설명 정리\n- 금요일에 조명 각도 확인",
          meeting: "## 회의록\n오프닝과 리허설 시간을 정리했습니다.",
        }
      : {
          brief:
            "## 인터뷰 요약\n아침 빛이 비치는 작업실에서 사진을 고르는 기준을 들었어요.\n\n## 다음 할 일\n- 인쇄할 사진 세 장 고르기",
        },
    refined_text: meet
      ? "진행자  이번 전시는 언제 여는 게 좋을까요?\n\n작가  3월 첫 토요일이면 좋을 것 같아요."
      : "진행자  어떤 사진을 전시에 넣나요?\n\n작가  한 장씩 잘 나온 사진보다 함께 펼쳐 봤을 때 이야기가 자연스럽게 이어지는 사진을 골라요.\n\n진행자  그럼 첫 장은 어떤 사진으로 정하셨어요?\n\n작가  이른 아침에 창가에서 찍은 사진이에요. 햇빛이 길게 들어와서 뒤에 오는 장면들과 잘 이어지거든요.",
    deletable_views: meet ? ["meeting"] : [],
    annotations: [],
    qas: [],
  };
}
let server = new URL(location).searchParams.has("fresh") ? "" : "https://demo.example.org/notes";
window.DeskNative = {
  origin: () => server,
  ready() {},
  request(id, op, s) {
    const d = JSON.parse(s);
    trail.push(op);
    let res = {};
    switch (op) {
      case "connect":
        if (d.server.includes("offline")) res = { error: "offline" };
        else server = d.server;
        break;
      case "workspace":
        window.tool = d;
        break;
      case "threads":
        res = {
          sessions: [
            { id: "a".repeat(32), title: "그림자로 구도 잡는 법", scope: "all", updated_at: "2027-01-02" },
          ],
        };
        break;
      case "thread":
        res = {
          session: { id: d.session, scope: "all" },
          messages: [
            { role: "user", content: "그림자의 방향은 어떻게 잡지?" },
            {
              role: "assistant",
              content:
                "오전과 오후에 같은 물건을 놓고 찍어 보세요. 빛이 움직이면 그림자도 반대쪽으로 길어져요.",
              citations: [{ item_id: "unit", title: "창가의 빛을 기록하는 방법" }],
            },
          ],
        };
        break;
      case "newThread":
        res = { session: { id: "c".repeat(32) } };
        break;
      case "reply":
        res = {
          session: { id: d.session },
          messages: [
            { role: "user", content: d.question },
            { role: "assistant", content: "두 사진의 그림자 길이를 비교해 보세요." },
          ],
        };
        break;
      case "removeThread":
        break;
      case "compare":
        res = { answer: "두 자료 모두 작품을 놓는 위치에 따라 보이는 빛이 다르다고 말해요." };
        window.matchIds = d.ids;
        break;
      case "rollup":
        res = { job_id: "r1" };
        break;
      case "saveBody":
        state.views[d.view] = d.content;
        break;
      case "propose":
        res = {
          summary: "제목을 짧게 다듬었어요.",
          edits: [{ before: "시간대에 따라 달라지는 빛", after: "창가의 빛" }],
          base_hash: "1".repeat(64),
        };
        break;
      case "applyProposal":
        state.undo = state.views[d.view];
        state.views[d.view] = "## 창가의 빛";
        break;
      case "undoProposal":
        state.views[d.view] = state.undo;
        break;
      case "items":
        res = { items: items.filter((x) => !d.q || x.title.includes(d.q)) };
        break;
      case "item":
        const row = meetingRows.find((m) => m.id === d.id);
        res = row ? sampleMeeting(row) : state;
        break;
      case "templates":
        res = {
          templates: [
            { id: "brief", group: "study", name: "핵심 요약" },
            { id: "detailed", group: "study", name: "상세 요약" },
            { id: "lecture", name: "강의", group: "transcript" },
            { id: "own", group: "custom", name: "개인 양식".repeat(80), target: "both" },
          ],
        };
        break;
      case "ask":
        res = { answer: "빛이 들어오는 방향과 시간을 같게 두고 비교해 보세요." };
        break;
      case "pin":
        state.qas.push(d);
        break;
      case "generate":
        state.views[d.view] = "새로 만든 요약";
        res = { job_id: "demo" };
        break;
      case "job":
        res = { status: "done" };
        break;
      case "deleteView":
        delete state.views[d.view];
        break;
      case "annotations":
        res = { annotations: state.annotations };
        break;
      case "memo":
      case "underline":
        state.annotations.push({
          id: "a".repeat(32),
          text: d.text,
          anchor: d.quote ? { quote: d.quote } : null,
        });
        break;
      case "editMemo":
        state.annotations[0].text = d.text;
        break;
      case "deleteMemo":
        state.annotations = [];
        break;
      case "pick":
        res = { token: "demo", name: "demo.pdf" };
        break;
      case "link":
      case "upload":
        res = { job_id: "tmp" };
        break;
      case "openDeskItem":
        window.lastJump = d;
        break;
      default:
        throw Error(op);
    }
    setTimeout(() => Desk.receive(id, { ok: true, ...res }), 15);
  },
};
