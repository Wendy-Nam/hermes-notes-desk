"use strict";
// The mobile controls use the same private sessions and job IDs as the web app.
const Study = (() => {
  const api = (op, data) => Phone.api(op, data);
  const icons = {
    shelf: "M3 5v15M7 4v16M11 6v14M15 5l5 14",
    voice: "M4 10v4m4-8v12m4-16v20m4-16v12m4-8v4",
    tutor: "M8 19H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2h-6l-5 3zM8 10h8m-8 4h4",
    settings:
      "M4 6h5m4 0h7M4 17h10m4 0h2M13 6a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0M18 17a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0",
  };
  const uid = () =>
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (x) => x.toString(16).padStart(2, "0")).join("");
  const msg = (x) =>
    ({
      invalid: "입력 내용을 확인해 주세요.",
      offline: "Tailscale 연결을 확인해 주세요.",
      notfound: "서버에서 찾을 수 없어요.",
      denied: "계정의 접근 권한을 확인하세요.",
      conflict: "다른 곳에서 바뀐 내용이 있어요. 새로고침해 주세요.",
      unknown: "응답을 확인하지 못했어요. 다시 보내기 전에 기록을 확인하세요.",
    })[x.message] || "처리하지 못했어요. 연결을 확인해 주세요.";
  const workspace = (tool, data = {}) => api("workspace", { tool, ...data }).catch((x) => say(msg(x)));
  const option = (action, title, sub = "") =>
    btn(
      action,
      `<span>${e(title)}${sub ? `<small>${e(sub)}</small>` : ""}</span><span aria-hidden="true">›</span>`,
      "route",
    );
  const root = () => $("#subpage");
  const action = (el, key, fn) => {
    const b = el.querySelector(`[data-act="${key}"]`);
    if (b)
      b.onclick = async () => {
        if (b.disabled) return;
        b.disabled = true;
        try {
          await fn(b);
        } catch (x) {
          say(msg(x));
        } finally {
          b.disabled = false;
        }
      };
  };
  const choices = (el) =>
    el
      .querySelectorAll('[data-act^="tool:"]')
      .forEach((b) => (b.onclick = () => workspace(b.dataset.act.slice(5))));
  let section = "shelf",
    conversation = null,
    selecting = false;
  const picked = new Map();
  const fmt = (t) =>
    String(t || "")
      .slice(0, 10)
      .replaceAll("-", ". ");
  const cite = (list) =>
    (list || [])
      .filter((c) => c && /^[a-zA-Z0-9_.-]{1,120}$/.test(c.item_id || ""))
      .map(
        (c) =>
          `<button class="sourceLink" data-ref="${e(c.item_id)}">${e(c.title || c.note_title || c.item_title || c.item_id)} ↗</button>`,
      )
      .join("");
  function refs(host) {
    host.querySelectorAll("[data-ref]").forEach((b) => (b.onclick = () => Desk.open(b.dataset.ref)));
  }
  function init() {
    const titles = { shelf: "자료", voice: "회의·녹음", tutor: "AI 튜터", settings: "설정" };
    $("#dock").innerHTML = Object.keys(titles)
      .map((k) =>
        btn(
          k,
          `<svg aria-hidden="true" viewBox="0 0 24 24"><path d="${icons[k]}"/></svg>${titles[k]}`,
          "",
          `aria-current="${section === k ? "page" : "false"}"`,
        ),
      )
      .join("");
    $("#dock").onclick = (ev) => {
      const b = ev.target.closest("button");
      if (b) go(b.dataset.act);
    };
    $("#selectDocs").onclick = () => {
      selecting = !selecting;
      picked.clear();
      Desk.paint();
    };
    $("#selection").onclick = () => pack();
    $("#meetingAdd").onclick = () => {
      Desk.modal(
        "회의·녹음 추가",
        option("tool:meetings", "회의 서비스 연결", "PLAUD · Google Meet 등") +
          option("tool:record", "새 녹음") +
          option("tool:audio", "음성 파일 전사"),
      );
      sheet.querySelectorAll('[data-act^="tool:"]').forEach(
        (b) =>
          (b.onclick = () => {
            Desk.back();
            workspace(b.dataset.act.slice(5));
          }),
      );
    };
  }
  function go(k) {
    if (conversation && conversation.busy) {
      say("답을 받고 있어요.");
      return;
    }
    if (conversation && k === "tutor") return;
    if (hasDraft()) {
      confirmLeave(() => go(k));
      return;
    }
    resetChats();
    section = k;
    selecting = false;
    picked.clear();
    $("#dock")
      .querySelectorAll("button")
      .forEach((b) => b.setAttribute("aria-current", b.dataset.act === k ? "page" : "false"));
    const list = ["shelf", "voice"].includes(k);
    $("#catalog").hidden = !list;
    root().hidden = list;
    root().replaceChildren();
    $("#meetingAdd").hidden = $("#audioOnly").hidden = k !== "voice";
    $("#add").hidden = k === "voice";
    $("#brandText").textContent = k === "voice" ? "회의·녹음" : "NotesDesk";
    $("#brandMark").toggleAttribute("hidden", k === "voice");
    $("#search").placeholder = k === "voice" ? "제목이나 전사문 검색" : "제목이나 본문으로 검색";
    $("#filters").hidden = k === "voice";
    $("#selection").hidden = true;
    if (list) Desk.resetList(k === "voice" ? "voice" : "all");
    else if (k === "settings") settings();
    else talk();
    scrollTo(0, 0);
  }
  function confirmLeave(next) {
    Desk.modal("입력한 질문을 지울까요?", btn("discard", "지우고 이동", "primary"));
    action(sheet, "discard", () => {
      resetChats();
      Desk.back();
      next();
    });
  }
  const address = () => DeskNative.origin();
  function connect(candidate, problem) {
    const original = address(),
      entry = !original;
    const hints = {
      address: "https://로 시작하는 서버 주소만 입력하세요. 계정이나 비밀번호는 넣지 마세요.",
      offline: "서버에 닿지 않았어요. Tailscale과 인터넷 연결을 확인하세요.",
      wrongServer: "브라우저 주소창에서 NotesDesk 기본 주소를 확인하세요.",
      notfound: "서버 경로를 찾지 못했어요. 주소 끝의 /notes를 확인하세요.",
      denied: "접근 권한이 없어요. 서버에서 허용한 계정으로 Tailscale에 로그인하세요.",
      storage: "연결을 저장하지 못했어요. 기기 저장 공간을 확인하세요.",
      busy: "다른 작업이 끝난 뒤 다시 시도해 주세요.",
    };
    if (!entry && candidate === original) {
      say("이미 연결된 서버예요.");
      return;
    }
    if (!entry && sheet.open) {
      say("지금 작업을 마친 뒤 설정에서 서버를 변경하세요.");
      return;
    }
    const content = `<form class="pairing" novalidate><p>${entry ? "웹에서 사용하던 자료와 대화를 그대로 이어 보세요." : "연결에 성공하면 새 서버의 자료가 열려요. 기존 서버의 자료는 옮기거나 지우지 않아요."}</p><label>NotesDesk 서버 주소<input aria-describedby="addressHint" class="input" id="address" type="url" inputmode="url" autocomplete="off" spellcheck="false" placeholder="https://서버이름.ts.net/notes" value="${e(candidate || original)}" maxlength="400"></label><div id="addressHint" class="hint"></div><button class="primary" id="connectButton" type="submit"></button><details><summary>서버 주소는 어디서 찾나요?</summary><p>브라우저에서 NotesDesk를 열고 주소창의 기본 주소를 복사하세요. 예: https://example.org/notes · ? 또는 # 뒤의 내용은 제외하세요.</p><p>Tailscale을 쓰고 있다면 웹과 같은 계정으로 연결하세요. 아직 서버가 없다면 관리자에게 주소를 요청하세요.</p></details></form>`;
    if (entry) {
      $("#catalog").hidden = $("#dock").hidden = $("#subpage").hidden = true;
      const box = $("#setup");
      box.hidden = false;
      box.innerHTML =
        '<div class="brand">' +
        $("#brandMark").outerHTML.replace('id="brandMark"', "") +
        "NotesDesk</div><h1>내 서버에 연결하기</h1>" +
        content;
    } else Desk.modal("서버 연결", content);
    const input = $("#address"),
      hint = $("#addressHint"),
      submit = $("#connectButton"),
      form = input.form;
    const issue = (why) => {
      input.setAttribute("aria-invalid", !!why);
      hint.setAttribute("role", why ? "alert" : "status");
      hint.textContent = why ? hints[why] || hints.wrongServer : "비밀번호나 API 키는 필요 없어요.";
    };
    const label = () => {
      submit.textContent = entry
        ? "연결하기"
        : input.value.trim() === original
          ? "연결 확인"
          : "새 서버로 변경";
      issue();
    };
    label();
    if (problem) issue(problem);
    input.oninput = label;
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      if (submit.disabled) return;
      const value = input.value.trim();
      if (!value) {
        issue("address");
        input.focus();
        return;
      }
      try {
        let url = new URL(value.includes("://") ? value : "https://" + value);
        if (
          url.protocol !== "https:" ||
          url.username ||
          url.password ||
          url.search ||
          url.hash ||
          !url.hostname.includes(".") ||
          url.port ||
          url.pathname.includes("/../")
        )
          throw Error();
      } catch {
        issue("address");
        input.focus();
        return;
      }
      const close = sheet.querySelector("[data-act=back]");
      if (close) close.disabled = true;
      form.setAttribute("aria-busy", "true");
      input.readOnly = submit.disabled = true;
      issue();
      hint.textContent = "입력한 주소에서 NotesDesk를 확인하고 있어요.";
      submit.textContent = "확인 중…";
      try {
        await api("connect", { server: value, confirmed: true });
        form.removeAttribute("aria-busy");
        if (!entry && sheet.open) Desk.back();
        say("서버에 연결했어요.");
        if (entry) {
          $("#setup").hidden = true;
          $("#setup").replaceChildren();
          $("#dock").hidden = false;
          go("shelf");
        } else if (section === "shelf" || section === "voice")
          Desk.resetList(section === "voice" ? "voice" : "all");
      } catch (x) {
        label();
        issue(x.message);
      } finally {
        if (close) close.disabled = false;
        input.readOnly = submit.disabled = false;
        form.removeAttribute("aria-busy");
      }
    };
  }
  function settings() {
    const p = root();
    p.innerHTML =
      '<h1>설정</h1><h3 class="eyebrow">작성과 학습</h3>' +
      option("tool:templates", "요약 템플릿", "기본 양식 · 내 양식 만들기") +
      option("tool:glossary", "개인 사전", "용어 · 발음 교정 · 인물 · 조직") +
      option("tool:general", "작업 환경", "기본값 · 검색 색인 · Obsidian") +
      '<h3 class="eyebrow">연결</h3>' +
      option("tool:connections", "AI 모델과 튜터") +
      option("tool:integrations", "외부 서비스", "PLAUD · Google Meet · MCP") +
      option("tool:desk", "전체 작업 공간") +
      '<h3 class="eyebrow">내 서버</h3>' +
      option("connect", "서버 연결", address());
    choices(p);
    action(p, "connect", () => connect());
  }
  function paint() {
    $("#selectDocs").textContent = selecting ? "취소" : "선택";
    $("#selection").hidden = !selecting;
    $("#selection").disabled = picked.size < 2;
    $("#selection").textContent =
      picked.size < 2 ? "자료를 두 개 이상 선택하세요" : picked.size + "개로 질문 · 통합 노트";
    $("#items").classList.toggle("picking", selecting);
  }
  function toggle(id, title, b) {
    if (!selecting) return false;
    if (picked.has(id)) picked.delete(id);
    else if (picked.size >= 30) {
      say("한 번에 30개까지 선택할 수 있어요.");
      return true;
    } else picked.set(id, title);
    b.setAttribute("aria-pressed", String(picked.has(id)));
    paint();
    return true;
  }
  const sleep = (ms) => new Promise((ok) => setTimeout(ok, ms));
  async function job(id, alive) {
    if (!id) throw Error("unknown");
    for (let i = 0; i < 75 && alive(); i++) {
      const r = await api("job", { id });
      if (r.status === "done") return r;
      if (r.status !== "running") throw Error("failed");
      await sleep(2200);
    }
    throw Error("unknown");
  }
  function pack() {
    if (picked.size < 2) return;
    const ids = [...picked.keys()];
    Desk.modal(
      `선택한 자료 ${ids.length}개`,
      `<div id="bundle"><ul>${[...picked.values()].map((t) => `<li>${e(t)}</li>`).join("")}</ul><div class="options">${btn("qaMode", "비교 질문")}${btn("mixMode", "통합 노트")}</div><div id="bundleForm"></div></div>`,
    );
    const box = $("#bundleForm"),
      q = $("[data-act=qaMode]"),
      r = $("[data-act=mixMode]");
    let question = "",
      title = "";
    function mode(mix) {
      q.setAttribute("aria-pressed", !mix);
      r.setAttribute("aria-pressed", mix);
      box.innerHTML = mix
        ? `<label class="label">노트 제목<input class="input" maxlength="180" id="bundleTitle" value="${e(title)}"></label>` +
          minor("선택한 자료는 그대로 두고 새 노트를 만들어요.") +
          btn("doMix", "통합 노트 만들기", "primary")
        : `<textarea class="input" id="compareText" maxlength="4000" aria-label="비교 질문" rows="3" placeholder="자료마다 공통점과 차이점은 무엇이야?">${e(question)}</textarea>` +
          btn("doMix", "선택한 자료로 질문하기", "primary");
      const f = box.querySelector("textarea,input");
      f.oninput = () => {
        if (mix) title = f.value;
        else question = f.value;
      };
      if (!mix) {
        const start = document.createElement("div");
        box.prepend(start);
        suggest(start, f, null, true);
      }
      const answer = document.createElement("section");
      box.append(answer);
      action(box, "doMix", async (button) => {
        if (!f.value.trim()) return f.focus();
        q.disabled = r.disabled = f.disabled = true;
        box.setAttribute("aria-busy", "true");
        answer.textContent = mix ? "노트를 만들고 있어요." : "자료를 비교하고 있어요.";
        try {
          if (mix) {
            const data = await api("rollup", { ids, title: title.trim(), confirmed: true });
            button.hidden = true;
            const poll = async () => {
              answer.textContent = "통합 노트를 만드는 중…";
              try {
                const result = await job(data.job_id, () => box.isConnected);
                if (!box.isConnected) return;
                Desk.back();
                go("shelf");
                if (result.item_id) Desk.open(result.item_id);
                else say("통합 노트를 추가했어요.");
              } catch (x) {
                answer.innerHTML =
                  minor(x.message === "failed" ? "통합 노트를 만들지 못했어요." : msg(x)) +
                  (x.message === "failed" ? "" : btn("checkRollup", "상태 다시 확인", "link"));
                action(answer, "checkRollup", poll);
              }
            };
            await poll();
          } else {
            const data = await api("compare", { ids, question: question.trim() });
            answer.innerHTML =
              `<p class="devText">${e(data.answer || "답을 받지 못했어요.")}</p>` + cite(data.citations);
            refs(answer);
          }
        } catch (x) {
          answer.textContent = msg(x);
        } finally {
          q.disabled = r.disabled = f.disabled = false;
          box.removeAttribute("aria-busy");
        }
      });
    }
    q.onclick = () => mode(false);
    r.onclick = () => mode(true);
    mode(false);
  }
  // A suggestion fills the editor; only the submit button can start a paid request.
  function promptChoices(meta, multi = false) {
    if (multi)
      return ["노트마다 달라진 결정은 뭐야?", "공통점과 차이를 정리해 줘", "담당자별로 남은 일을 알려 줘"];
    if (!meta)
      return [
        "여러 노트에서 반복된 주제는 뭐야?",
        "지난 회의에서 남은 일을 찾아 줘",
        "서로 다른 의견과 근거를 비교해 줘",
      ];
    if (meta.category === "lecture")
      return ["핵심 개념 세 가지만 알려 줘", "예시를 들어 쉽게 설명해 줘", "복습 문제 세 개를 내 줘"];
    if (meta.category === "interview")
      return ["반복해서 나온 불편은 뭐야?", "인상적인 답변을 원문과 함께 찾아 줘", "후속 질문을 추천해 줘"];
    if (["youtube", "video"].includes(meta.source_type) || meta.source_category === "video")
      return ["이 영상의 핵심은 뭐야?", "다시 볼 만한 구간과 시점을 알려 줘", "실제로 적용할 방법을 알려 줘"];
    if (meta.kind === "transcript")
      return ["이번에 결정된 건 뭐야?", "담당자별 할 일과 기한을 알려 줘", "아직 정해지지 않은 건 뭐야?"];
    return [
      "핵심 내용을 세 줄로 알려 줘",
      "주요 주장과 근거를 짚어 줘",
      "실제로 적용할 수 있는 예를 들어 줘",
    ];
  }
  function suggest(host, field, meta, multi = false) {
    const menu = document.createElement("div");
    menu.className = "starterQuestions";
    menu.innerHTML =
      "<h3>추천 질문</h3>" +
      promptChoices(meta, multi)
        .map((q) => btn("suggest", e(q) + '<span aria-hidden="true">↗</span>'))
        .join("");
    const refresh = () => (menu.hidden = !!field.value || field.disabled);
    menu.onclick = (ev) => {
      const b = ev.target.closest("button");
      if (!b || field.value || field.disabled) return;
      field.value = b.firstChild.textContent;
      field.dispatchEvent(new Event("input", { bubbles: true }));
      field.focus();
    };
    host.append(menu);
    field.addEventListener("input", refresh);
    refresh();
  }
  const emptyThread = (kind = "tutor", note = null) => ({
    kind,
    note,
    session: null,
    messages: [],
    draft: "",
    mode: "auto",
    busy: false,
    client: uid(),
    pending: null,
  });
  let chats = {};
  const hasDraft = () => Object.values(chats).some((t) => t.draft.trim());
  function resetChats() {
    chats = {};
    conversation = null;
  }
  function startFresh() {
    if (conversation?.busy) return;
    const active = conversation?.kind || "tutor";
    const fresh = () => {
      chats[active] = emptyThread(active, conversation?.note);
      talk(active);
    };
    if (conversation?.draft.trim()) {
      Desk.modal("쓰던 내용을 지울까요?", btn("replaceDraft", "지우고 새로 시작", "primary"));
      action(sheet, "replaceDraft", () => {
        Desk.back();
        if (!sheet.open) fresh();
      });
    } else fresh();
  }
  async function historyPanel() {
    if (conversation?.busy) return;
    Desk.modal(
      "대화 기록",
      `<input id="historyFilter" class="input" type="search" placeholder="대화 제목이나 노트 이름 검색" aria-label="대화 기록 검색" autocomplete="off"><section id="conversations">불러오는 중…</section>`,
    );
    const list = $("#conversations"),
      field = $("#historyFilter");
    try {
      const { sessions } = await api("threads");
      if (!list.isConnected) return;
      const render = () => {
        const term = field.value.trim().normalize("NFC").toLowerCase();
        list.innerHTML =
          sessions
            .map((s, i) => {
              if (![s.title, s.note_title].join(" ").normalize("NFC").toLowerCase().includes(term)) return "";
              return option(
                "thread" + i,
                s.title || s.note_title || "새 대화",
                [s.kind === "search" ? "원문 검색" : s.note_title || "전체 자료", fmt(s.updated_at)].join(
                  " · ",
                ),
              );
            })
            .join("") ||
          minor(term ? "일치하는 대화가 없어요." : "첫 질문을 보내면 여기에서 이어갈 수 있어요.");
        sessions.forEach((s, i) =>
          action(list, "thread" + i, async () => {
            if (field.disabled) return;
            field.disabled = true;
            try {
              const result = await api("thread", { session: s.id });
              if (!list.isConnected) return;
              const kind = result.session.kind === "search" ? "search" : "tutor";
              const open = () => {
                chats[kind] = { ...emptyThread(kind), session: result.session, messages: result.messages };
                Desk.back();
                if (!sheet.open) talk(kind);
              };
              if (chats[kind]?.draft.trim()) {
                Desk.modal(
                  "작성 중인 내용을 지우고 대화를 열까요?",
                  btn("replaceDraft", "지우고 열기", "primary"),
                );
                action(sheet, "replaceDraft", open);
              } else open();
            } finally {
              field.disabled = false;
            }
          }),
        );
      };
      field.oninput = render;
      render();
    } catch (x) {
      if (list.isConnected) {
        list.innerHTML = minor(msg(x)) + btn("again", "다시 불러오기", "link");
        action(list, "again", historyPanel);
      }
    }
  }
  function talk(kind = "tutor") {
    if (conversation?.busy) return;
    const c = (conversation = chats[kind] ??= emptyThread(kind)),
      p = root(),
      search = kind === "search";
    const scope = c.note ? "note" : c.session?.scope || "all";
    const label = c.note?.title || c.session?.note_title || (scope === "note" ? "이전 자료" : "전체 자료");
    const blocked = c.session?.note_available === false;
    const modes =
      scope === "note"
        ? [
            ["auto", "자동"],
            ["free", "자유 질문"],
            ["analogy", "비유"],
            ["work", "실무 예시"],
            ["evidence", "근거"],
            ["quiz", "퀴즈"],
          ]
        : [
            ["auto", "자동"],
            ["free", "자유 질문"],
          ];
    p.innerHTML = `<div id="tutorRoom">
      <header class="chatTop"><h1>AI 튜터</h1>${btn("toChats", "기록", "link", 'aria-label="대화 기록"')}${btn("newChat", '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M13 5H6a2 2 0 0 0-2 2v11a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-7M11 14l-2 1 .5-2.5L18 4l2 2-9 8z"/></svg>', "", 'aria-label="새 대화"')}</header>
      <div class="chatTabs">${btn("questionMode", "질문", "", `aria-pressed="${!search}"`)}${btn("sourceSearch", "원문 검색", "", `aria-pressed="${search}"`)}${btn("moreChat", "•••", "", 'aria-label="대화 관리"')}</div>
      <div class="targetLabel">${e(label)}${scope === "note" ? " · 이 자료만" : ""}</div>
      <section id="turns" aria-live="polite"></section>
      <div id="replyBox"><div id="tutorHint" role="status"></div>
        <div class="chatEntry"><textarea maxlength="6000" class="input" id="utterance" rows="1" aria-label="${search ? "검색어" : "질문"}" placeholder="${search ? "원문에서 찾기" : scope === "note" ? "이 자료에 질문하기" : "전체 자료에 질문하기"}"></textarea>
        <div>${search ? "<span></span>" : `<select aria-label="답변 방식" id="replyMode">${modes.map(([key, t]) => `<option value="${key}">${t}</option>`).join("")}</select>`}
        ${btn("submitTurn", search ? "검색" : "보내기", "sendTurn")}</div></div></div></div>`;
    const input = $("#utterance"),
      mode = $("#replyMode"),
      hint = $("#tutorHint"),
      send = $("[data-act=submitTurn]"),
      area = $("#turns");
    const more = $("[data-act=moreChat]");
    input.value = c.draft;
    input.disabled = blocked;
    if (mode) {
      mode.value = c.mode;
      mode.onchange = () => (c.mode = mode.value);
    }
    function edit() {
      c.draft = input.value;
      send.disabled = blocked || c.busy || !c.draft.trim();
      input.style.height = "auto";
      input.style.height = Math.min(input.scrollHeight, 100) + "px";
    }
    input.oninput = edit;
    function draw() {
      more.hidden = !c.session;
      area.innerHTML = c.messages
        .map((m, i) => {
          const mine = m.role === "user";
          return `<div class="turn ${mine ? "mine" : "theirs"}"><small>${mine ? "나" : search ? "검색 결과" : "튜터"}</small><p class="devText">${e(m.content || (!m.citations?.length ? "찾은 자료가 없어요." : ""))}</p>${cite(m.citations)}${!mine && m.content ? btn("copy" + i, "복사", "copyResult") : ""}</div>`;
        })
        .join("");
      refs(area);
      c.messages.forEach((m, i) =>
        action(area, "copy" + i, async () => {
          try {
            await navigator.clipboard.writeText(m.content);
            say("답변을 복사했어요.");
          } catch {
            say("본문을 길게 눌러 복사해 주세요.");
          }
        }),
      );
      if (!c.messages.length && !blocked) {
        if (search) area.innerHTML = minor("단어나 문장을 검색하면 일치하는 원문을 열 수 있어요.");
        else suggest(area, input, scope === "note" ? c.note?.meta || {} : null);
      }
      const last = area.lastElementChild;
      if (c.messages.length && last)
        area.scrollTop += last.getBoundingClientRect().top - area.getBoundingClientRect().top;
    }
    action(p, "toChats", historyPanel);
    action(p, "newChat", startFresh);
    action(p, "sourceSearch", () => {
      if (!search) talk("search");
    });
    action(p, "questionMode", () => {
      if (search) talk("tutor");
    });
    action(p, "moreChat", () => {
      if (c.busy || !c.session) return;
      Desk.modal(
        "이 대화를 삭제할까요?",
        minor("웹에서도 삭제돼요. 원본 자료는 남아요.") + btn("confirmDeleteChat", "대화 삭제", "danger"),
      );
      action(sheet, "confirmDeleteChat", async () => {
        await api("removeThread", { session: c.session.id, confirmed: true });
        if (c !== conversation) return;
        delete chats[kind];
        Desk.back();
        if (!sheet.open) talk(kind);
      });
    });
    if (blocked) hint.textContent = "이 대화에 연결된 자료를 사용할 수 없어요.";
    send.onclick = async () => {
      const question = input.value.trim();
      if (blocked || !question || c.busy) return;
      const method = search ? "search" : mode.value;
      if (c.pending?.question !== question || c.pending?.mode !== method)
        c.pending = { turn: uid(), mode: method, question };
      input.disabled = send.disabled = c.busy = true;
      if (mode) mode.disabled = true;
      hint.textContent = search ? "검색 중…" : "답을 준비하고 있어요.";
      try {
        if (!c.session) {
          const n = await api("newThread", {
            scope,
            kind,
            client: c.client,
            id: c.note?.id,
            view: c.note?.view,
          });
          c.session = n.session;
          more.hidden = false;
        }
        const response = await api("reply", { session: c.session.id, ...c.pending });
        if (c !== conversation) return;
        c.messages = response.messages;
        c.session = { ...c.session, ...response.session };
        c.pending = null;
        input.value = "";
        hint.textContent = "";
        edit();
        draw();
      } catch (x) {
        hint.textContent = msg(x);
      } finally {
        c.busy = input.disabled = false;
        if (mode) mode.disabled = false;
        edit();
      }
    };
    edit();
    draw();
    scrollTo(0, 0);
  }
  function noteChat(note) {
    if (conversation?.busy) return say("답을 받고 있어요.");
    Desk.back();
    if (sheet.open) return;
    const enter = () => {
      resetChats();
      go("tutor");
      chats.tutor = { ...emptyThread("tutor", note), draft: note.draft || "" };
      talk();
    };
    if (hasDraft()) confirmLeave(enter);
    else enter();
  }
  function back() {
    if (section !== "shelf" || selecting) {
      go("shelf");
      return true;
    }
    return false;
  }
  return {
    suggest,
    init,
    connect,
    address,
    go,
    paint,
    toggle,
    workspace,
    job,
    noteChat,
    back,
    section: () => section,
    picked: (id) => (selecting ? ` aria-pressed="${picked.has(id)}"` : ""),
    selecting: () => selecting,
  };
})();
