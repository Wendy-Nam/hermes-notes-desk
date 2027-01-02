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
    if (conversation && $("#utterance")?.value.trim()) {
      confirmLeave(() => go(k));
      return;
    }
    conversation = null;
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
    else threads();
    scrollTo(0, 0);
  }
  function confirmLeave(next) {
    Desk.modal("입력한 질문을 지울까요?", btn("discard", "지우고 이동", "primary"));
    action(sheet, "discard", () => {
      $("#utterance").value = "";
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
      wrongServer: "NotesDesk 화면의 ‘앱 연결’에서 주소를 다시 복사하세요.",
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
    const content = `<form class="pairing" novalidate><p>${entry ? "웹에서 사용하던 자료와 대화를 그대로 이어 보세요." : "연결에 성공하면 새 서버의 자료가 열려요. 기존 서버의 자료는 옮기거나 지우지 않아요."}</p><label>NotesDesk 서버 주소<input aria-describedby="addressHint" class="input" id="address" type="url" inputmode="url" autocomplete="off" spellcheck="false" placeholder="https://서버이름.ts.net/notes" value="${e(candidate || original)}" maxlength="400"></label><div id="addressHint" class="hint"></div><button class="primary" id="connectButton" type="submit"></button><details><summary>서버 주소는 어디서 찾나요?</summary><p>웹의 왼쪽 아래에서 ‘앱 연결’을 누르세요. 같은 휴대폰이면 ‘앱에서 열기’, 다른 기기라면 ‘주소 복사’를 쓰세요.</p><p>Tailscale을 쓰고 있다면 웹과 같은 계정으로 연결하세요. 아직 서버가 없다면 관리자에게 주소를 요청하세요.</p></details></form>`;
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
  async function threads() {
    conversation = null;
    const p = root();
    p.innerHTML =
      "<h1>AI 튜터</h1>" +
      btn("newChat", "새 대화", "primary") +
      option("sourceSearch", "자료에서 근거 찾기") +
      '<h3 class="eyebrow">이전 대화</h3><section id="conversations">불러오는 중…</section>';
    action(p, "newChat", () => talk());
    action(p, "sourceSearch", () => talk({ kind: "search" }));
    const list = $("#conversations");
    try {
      const r = await api("threads");
      if (!list.isConnected) return;
      list.innerHTML =
        r.sessions
          .map((c, i) =>
            option(
              "thread" + i,
              c.title || c.note_title || "새 대화",
              [c.kind === "search" ? "검색" : c.note_title || "전체 자료", fmt(c.updated_at)].join(" · "),
            ),
          )
          .join("") || minor("첫 질문을 보내면 이곳에서 이어갈 수 있어요.");
      r.sessions.forEach((s, i) =>
        action(list, "thread" + i, async () => {
          const detail = await api("thread", { session: s.id });
          if (list.isConnected) talk(detail);
        }),
      );
    } catch (x) {
      list.innerHTML = minor(msg(x)) + btn("again", "다시 불러오기", "link");
      action(list, "again", threads);
    }
  }
  function talk({ kind = "tutor", session = null, messages = [], note = null } = {}) {
    if (session) kind = session.kind;
    const search = kind === "search",
      p = root(),
      c = (conversation = { session, messages, client: uid(), busy: false, pending: null });
    const scope = note ? "note" : session?.scope || "all",
      label = note?.title || session?.note_title || (search ? "근거 찾기" : "전체 자료");
    p.innerHTML =
      `<div class="rail">${btn("toChats", "‹ 이전 대화", "link")}${btn("delChat", "대화 삭제", "danger")}</div><h2>${e(label)}</h2><section id="turns"></section><div id="replyBox"><div id="tutorHint" role="status"></div>` +
      (search
        ? ""
        : `<select aria-label="답변 방식" id="replyMode"><option value="auto">자동</option><option value="free">자유 질문</option>${scope === "note" ? '<option value="analogy">비유</option><option value="work">실무 예시</option><option value="evidence">근거</option><option value="quiz">퀴즈</option>' : ""}</select>`) +
      `<textarea maxlength="6000" class="input" id="utterance" rows="2" aria-label="질문" placeholder="${search ? "어떤 내용을 찾을까요?" : "무엇이 궁금하세요?"}"></textarea>${btn("submitTurn", search ? "검색하기" : "질문 보내기", "primary")}</div>`;
    const input = $("#utterance"),
      mode = $("#replyMode"),
      hint = $("#tutorHint"),
      del = $("[data-act=delChat]"),
      send = $("[data-act=submitTurn]"),
      area = $("#turns");
    const draw = () => {
      del.hidden = !c.session;
      area.innerHTML =
        c.messages
          .map(
            (m) =>
              `<div class="turn ${m.role === "user" ? "mine" : "theirs"}"><small>${m.role === "user" ? "나" : search ? "검색 결과" : "튜터"}</small><p class="devText">${e(m.content || (!m.citations?.length ? "찾은 자료가 없어요." : ""))}</p>${cite(m.citations)}</div>`,
          )
          .join("") ||
        minor(
          search
            ? "검색어와 일치하는 근거를 찾아요."
            : scope === "note"
              ? "지금 읽던 자료로 대화를 시작해요."
              : "전체 자료를 바탕으로 대화를 이어가요.",
        );
      refs(area);
    };
    action(p, "toChats", () => {
      if (!c.busy) go("tutor");
    });
    action(p, "delChat", () => {
      if (c.busy || !c.session) return;
      Desk.modal(
        "이 대화를 삭제할까요?",
        minor("웹에서도 대화가 삭제돼요. 원본 자료는 남아요.") +
          btn("confirmDeleteChat", "대화 삭제", "primary"),
      );
      action(sheet, "confirmDeleteChat", async () => {
        await api("removeThread", { session: c.session.id, confirmed: true });
        if (c === conversation) {
          Desk.back();
          threads();
        }
      });
    });
    if (session?.note_available === false) {
      hint.textContent = "이 대화에 연결된 자료를 사용할 수 없어요.";
      send.disabled = input.disabled = true;
    }
    action(p, "submitTurn", async () => {
      const question = input.value.trim();
      if (!question) return input.focus();
      const method = search ? "search" : mode.value;
      if (c.pending?.question !== question || c.pending?.mode !== method)
        c.pending = { turn: uid(), mode: method, question };
      input.disabled = c.busy = true;
      if (mode) mode.disabled = true;
      hint.textContent = search ? "검색 중…" : "답을 준비하고 있어요.";
      try {
        if (!c.session) {
          const n = await api("newThread", { scope, kind, client: c.client, id: note?.id, view: note?.view });
          c.session = n.session;
          del.hidden = false;
        }
        const response = await api("reply", { session: c.session.id, ...c.pending });
        if (c !== conversation) return;
        c.messages = response.messages;
        c.session = response.session;
        c.pending = null;
        input.value = "";
        hint.textContent = "";
        draw();
        area.lastElementChild?.scrollIntoView({ block: "start" });
      } catch (x) {
        hint.textContent = msg(x);
      } finally {
        c.busy = input.disabled = false;
        if (mode) mode.disabled = false;
      }
    });
    draw();
    scrollTo(0, 0);
  }
  function noteChat(note) {
    Desk.back();
    if (sheet.open) return;
    go("tutor");
    talk({ note });
  }
  function back() {
    if (conversation || section !== "shelf" || selecting) {
      go(conversation ? "tutor" : "shelf");
      return true;
    }
    return false;
  }
  return {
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
