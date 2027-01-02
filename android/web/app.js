"use strict";
const $ = (sel) => document.querySelector(sel),
  sheet = $("#sheet");
const e = (s) =>
  String(s).replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );
const btn = (act, title, cls = "", attrs = "") =>
  `<button type="button" data-act="${act}" class="${cls}" ${attrs}>${title}</button>`;
const minor = (msg) => `<p class="finePrint">${e(msg)}</p>`;
const pSearch = (label, v, id) =>
  `<label class="psFind"><input type="search" aria-label="${e(label)}" placeholder="${e(label)}" value="${e(v)}" id="${id}"></label>`;
let toastTimer;
function say(msg) {
  const el = $("#toast");
  (sheet.open ? sheet : document.body).append(el);
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), 2500);
}
const Phone = {
  api: (op, d = {}) => Desk.request(op, d),
  request: (op, d) => Desk.request(op, d),
  notesTools: () => true,
};
const Desk = (() => {
  const icons = {
    play: "M9 5l10 7-10 7V5z",
    voice: "M4 10v4m4-8v12m4-15v18m4-14v10m4-7v4",
    pdf: "M5 15V4a1 1 0 0 1 1-1h8l5 5v12a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1zM14 3v5h5M9 12h6m-6 4h4",
    video: "M5 5h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2zM10 9v6l5-3z",
    web: "M10 7l2-2a5 5 0 0 1 7 7l-2 2M14 17l-2 2a5 5 0 0 1-7-7l2-2m2 5 6-6",
    doc: "M5 3h14v18H5zM9 8h6m-6 4h6m-6 4h3",
    sort: "M6 9l6 6 6-6",
    reload: "M20 7a9 9 0 1 0 .5 9M20 3v5h-5",
    close: "M6 6l12 12M6 18 18 6",
  };
  const icon = (k) => `<svg aria-hidden="true" viewBox="0 0 24 24"><path d="${icons[k]}"/></svg>`;
  const groups = {
    transcript: {
      lecture: "강의",
      coaching_in: "멘토링",
      tutoring_out: "컨설팅",
      sales: "세일즈",
      meeting: "회의",
      interview: "면접",
      conversation: "대화",
      memo: "기타",
    },
    study: {
      document: "문서",
      slides: "슬라이드",
      pdf: "PDF",
      text: "텍스트",
      video: "영상",
      repo: "저장소",
      web: "웹 글",
      rollup: "통합 노트",
    },
  };
  const tabs = { all: "전체", voice: "회의·녹음", doc: "문서", video: "영상", web: "링크" };
  const requests = new Map();
  let seq = 0,
    turn = 0,
    items = [],
    filter = "all",
    sort = 0,
    searchTimer,
    ready = false,
    processing = false,
    job = null,
    queued = null;
  const sortNames = ["최신순", "오래된순", "제목순"];
  const err = (x) =>
    ({
      pdf: "8MB 이하의 PDF 파일을 선택해 주세요.",
      invalid: "공개 HTTPS 링크나 PDF 파일을 확인해 주세요.",
      unknown: "접수 여부를 확인하지 못했어요. 다시 보내기 전에 목록을 새로고침해 주세요.",
      denied: "NotesDesk에 접근할 수 없어요. Tailscale 계정을 확인하세요.",
      busy: "이미 요청을 처리하고 있어요.",
    })[x.message] || "NotesDesk에 연결할 수 없어요. Tailscale을 켠 뒤 다시 시도하세요.";
  function request(op, d = {}) {
    return new Promise((resolve, reject) => {
      const id = ++seq;
      const timer = setTimeout(
        () => {
          requests.delete(id);
          reject(Error("unknown"));
        },
        ["ask", "reply", "compare", "propose"].includes(op) ? 201000 : 95000,
      );
      requests.set(id, (r) => {
        clearTimeout(timer);
        if (r.error) reject(Error(r.error));
        else resolve(r);
      });
      DeskNative.request(id, op, JSON.stringify(d));
    });
  }
  function receive(id, r) {
    if (id === -3) return Study.connect(r.server, r.error);
    if (id === -2) {
      if (
        sheet.open &&
        ([...sheet.querySelectorAll("input,textarea")].some((f) => f.value.trim()) ||
          sheet.querySelector("[aria-busy=true]") ||
          sheet.querySelector("[data-act=submit]"))
      ) {
        queued = { target: r.id || "" };
        say("현재 화면을 닫으면 연결한 자료가 열려요.");
        return;
      }
      if (sheet.open) back();
      if (r.id) open(r.id);
      else load();
      return;
    }
    if (id === -1) {
      if (sheet.open || processing || job) {
        queued = r;
        say("공유한 자료가 대기 중이에요.");
        return;
      }
      return add(r);
    }
    const cb = requests.get(id);
    requests.delete(id);
    cb?.(r);
  }
  function back() {
    if (sheet.open) {
      if (sheet.querySelector(".pairing[aria-busy=true],.devBody[aria-busy=true],#intake[aria-busy=true]")) {
        say("저장이나 요청이 끝날 때까지 잠시 기다려 주세요.");
        return true;
      }
      if (sheet.querySelector("[data-changed=true]")) {
        const abort = $("#abortEdit");
        abort.innerHTML =
          minor("수정한 내용을 저장하지 않고 닫을까요?") + btn("leaveBody", "저장하지 않고 닫기", "danger");
        abort.querySelector("button").onclick = () => {
          delete $("#recordView").dataset.changed;
          back();
        };
        abort.scrollIntoView({ block: "nearest" });
        return true;
      }
      document.body.append($("#toast"));
      sheet.close();
      sheet.replaceChildren();
      if (queued && !processing && !job) {
        const r = queued;
        queued = null;
        if ("target" in r) {
          if (r.target) open(r.target);
          else load();
        } else add(r);
      }
      return true;
    }
    if (Study.back()) return true;
    if ($("#search").value || filter !== "all") {
      $("#search").value = "";
      filter = "all";
      load();
      return true;
    }
    return false;
  }
  function modal(title, html) {
    document.body.append($("#toast"));
    sheet.innerHTML =
      `<div class="head"><h2 id="heading">${e(title)}</h2>${btn("back", icon("close"), "", 'aria-label="닫기"')}</div>` +
      html;
    sheet.querySelector("button").onclick = back;
    if (!sheet.open) sheet.showModal();
    sheet.scrollTop = 0;
  }
  const category = (m) => (m.kind === "transcript" ? m.category : m.source_category);
  const kind = (m) =>
    m.kind === "transcript"
      ? "voice"
      : m.source_category === "video"
        ? "video"
        : ["web", "repo"].includes(m.source_category)
          ? "web"
          : "doc";
  const sources = { all: "전체", plaud: "PLAUD", google_meet: "Google Meet", other: "기타" };
  let provider = "all",
    audioOnly = false;
  // Older indexes omit source_type. Use the stable importer namespaces, never titles or paths.
  function source(m) {
    if (m.kind !== "transcript") return "";
    const type = m.source_type || m.source_category;
    if (m.plaud_id || type === "plaud") return "plaud";
    if (type === "google_meet") return type;
    if (type) return "other";
    if (/^plaud_/.test(m.id)) return "plaud";
    if (/^meet_/.test(m.id)) return "google_meet";
    return "other";
  }
  function sourceName(m) {
    const id = source(m);
    return id && id !== "other" ? sources[id] : "";
  }
  function renderNav() {
    const nav = $("#controls nav"),
      voice = Study.section() === "voice";
    nav.setAttribute("aria-label", voice ? "회의 출처" : "자료 종류");
    nav.innerHTML = Object.entries(voice ? sources : tabs)
      .filter(([id]) => id !== "voice")
      .map(([id, label]) => btn(id, label, "", `aria-pressed="${(voice ? provider : filter) === id}"`))
      .join("");
    nav.querySelectorAll("button").forEach(
      (b) =>
        (b.onclick = () => {
          if (voice) provider = b.dataset.act;
          else filter = b.dataset.act;
          paint();
          scrollTo(0, 0);
        }),
    );
    $("#audioOnly").setAttribute("aria-pressed", String(audioOnly));
    $("#filters").classList.toggle("active", filter.includes(":"));
    $("#sort").innerHTML = sortNames[sort] + icon("sort");
  }
  function paint() {
    renderNav();
    Study.paint();
    if (!ready) return;
    const voice = Study.section() === "voice";
    const view = items
      .filter((m) =>
        voice
          ? m.kind === "transcript" &&
            (provider === "all" || source(m) === provider) &&
            (!audioOnly || m.has_audio === true)
          : filter === "all" || filter === kind(m) || filter === m.kind + ":" + category(m),
      )
      .sort((a, b) =>
        sort === 2
          ? a.title.localeCompare(b.title, "ko")
          : (sort === 1 ? 1 : -1) * String(a.recorded_at || "").localeCompare(String(b.recorded_at || "")),
      );
    const [k, c] = filter.split(":");
    $("#reload").innerHTML = e((c ? groups[k][c] + " · " : "") + view.length + "개") + icon("reload");
    const query = !!$("#search").value.trim(),
      empty = query || !["all", "voice"].includes(filter);
    let title = "첫 자료를 추가해 보세요",
      hint = "문서나 링크를 추가하면 여기서 읽고 질문할 수 있어요.",
      cta = btn("firstAdd", "자료 추가", "link");
    if (voice) {
      title = "아직 회의 기록이 없어요";
      hint = "PLAUD나 Google Meet을 연결하거나 직접 녹음해 보세요.";
      cta = btn("addMeeting", "회의·녹음 추가", "link");
      if (provider !== "all") {
        title = `${sources[provider]} 기록이 없어요`;
        hint =
          provider === "other"
            ? "직접 녹음하거나 음성 파일을 전사해 보세요."
            : "서버의 연결과 가져오기 상태를 확인하세요.";
        if (provider !== "other") cta = btn("connectMeeting", "연결 설정 보기", "link");
      }
      if (audioOnly) {
        title = "재생 가능한 음성이 없어요";
        hint = "음성 파일이 없는 회의도 요약이나 전사문을 읽을 수 있어요.";
        cta = btn("resetAudio", "재생 필터 해제", "link");
      }
    }
    if (empty) {
      title = "검색 결과가 없어요";
      hint = "다른 검색어나 분류를 선택해 보세요.";
      cta = btn("emptyReset", "검색 조건 지우기", "link");
    }
    $("#items").innerHTML =
      view.slice(0, 80).map(row).join("") ||
      `<section class="result"><h2>${e(title)}</h2><p>${e(hint)}</p>${cta}</section>`;
    const emptyAction = $("#items .result button");
    if (emptyAction)
      emptyAction.onclick = {
        emptyReset: () => resetList(voice ? "voice" : "all"),
        firstAdd: () => add(),
        addMeeting: () => $("#meetingAdd").click(),
        connectMeeting: () => Study.workspace("meetings"),
        resetAudio: () => $("#audioOnly").click(),
      }[emptyAction.dataset.act];
    let count = 80;
    if (view.length > count) {
      const more = document.createElement("button");
      more.className = "link";
      more.textContent = "더 보기";
      $("#items").append(more);
      more.onclick = () => {
        more.insertAdjacentHTML(
          "beforebegin",
          view
            .slice(count, count + 80)
            .map(row)
            .join(""),
        );
        count += 80;
        if (count >= view.length) more.remove();
      };
    }
  }
  function row(m) {
    const cat = category(m),
      type = kind(m),
      badge = cat === "pdf" ? "pdf" : type;
    const hasAudio = type === "voice" && m.has_audio === true;
    const meta = [
      groups[m.kind]?.[cat] || sourceName(m) || tabs[type],
      groups[m.kind]?.[cat] ? sourceName(m) : "",
      String(m.recorded_at || "")
        .slice(0, 10)
        .replaceAll("-", ". "),
      type === "voice" ? (hasAudio ? "재생 가능" : "") : m.duration,
    ]
      .filter(Boolean)
      .join("  ·  ");
    return `<button class="doc"${Study.picked(m.id)} data-item="${e(m.id)}"><span class="mark ${hasAudio ? "audible" : badge}">${icon(hasAudio ? "play" : badge)}</span><span class="text"><strong>${e(m.title || "제목 없음")}</strong><small>${e(meta)}</small></span></button>`;
  }
  async function load() {
    clearTimeout(searchTimer);
    const mine = ++turn;
    const host = $("#items");
    ready = false;
    items = [];
    renderNav();
    Study.paint();
    $("#reload").innerHTML = icon("reload");
    host.setAttribute("aria-busy", "true");
    host.innerHTML = '<div class="wait" role="status">자료를 불러오고 있어요.</div>';
    try {
      const r = await request("items", { q: $("#search").value.trim() });
      if (mine !== turn) return;
      items = r.items.filter((m) => m && typeof m.title === "string" && /^[a-zA-Z0-9_.-]{1,120}$/.test(m.id));
      ready = true;
      paint();
    } catch (x) {
      if (mine !== turn) return;
      host.innerHTML =
        '<section class="result"><h2>자료를 불러오지 못했어요</h2><p>' +
        e(err(x)) +
        "</p>" +
        btn("retry", "다시 시도", "primary") +
        btn("checkHost", "서버 주소 확인", "link") +
        "</section>";
      host.querySelector("[data-act=retry]").onclick = load;
      host.querySelector("[data-act=checkHost]").onclick = () => Study.connect();
    } finally {
      if (mine === turn) host.removeAttribute("aria-busy");
    }
  }
  async function open(id) {
    modal("자료", '<div id="recordView">' + minor("불러오는 중…") + "</div>");
    const pane = $("#recordView");
    try {
      const item = await request("item", { id });
      if (pane.isConnected) NotesMobile.open(pane, { ...item, id });
    } catch (x) {
      if (pane.isConnected) {
        pane.innerHTML = minor(err(x)) + btn("retry", "다시 확인", "link");
        pane.querySelector("button").onclick = () => open(id);
      }
    }
  }
  function choose() {
    modal(
      "세부 분류",
      `<div class="options">${btn("all", "모든 자료", "", 'aria-pressed="' + (filter === "all") + '"')}</div>` +
        Object.entries(groups)
          .map(
            ([k, names]) =>
              `<h3 class="section">${k === "study" ? "문서와 링크" : "회의·녹음"}</h3><div class="options">${Object.entries(
                names,
              )
                .map(([c, n]) => btn(k + ":" + c, n, "", 'aria-pressed="' + (filter === k + ":" + c) + '"'))
                .join("")}</div>`,
          )
          .join(""),
    );
    sheet.querySelectorAll(".options button").forEach(
      (b) =>
        (b.onclick = () => {
          filter = b.dataset.act;
          back();
          paint();
          scrollTo(0, 0);
        }),
    );
  }
  async function progress() {
    const id = job;
    if (!id) return;
    const box = $("#pending");
    box.textContent = "자료 처리 중…";
    try {
      for (let n = 0; n < 50; n++) {
        const r = await request("job", { id });
        if (job !== id) return;
        if (r.status === "done") {
          job = null;
          if (queued && !sheet.open) {
            const r = queued;
            queued = null;
            if ("target" in r) {
              if (r.target) open(r.target);
            } else add(r);
          }
          box.replaceChildren();
          $("#search").value = "";
          filter = "all";
          sort = 0;
          await load();
          say("자료가 추가됐어요.");
          return;
        }
        if (!["running", "queued", "pending"].includes(r.status)) {
          job = null;
          box.textContent = "처리를 마치지 못했어요. 원본을 확인하세요.";
          return;
        }
        await new Promise((next) => setTimeout(next, 2500));
      }
    } catch (x) {
      if (x.message === "notfound") {
        job = null;
        box.textContent = "작업을 찾지 못했어요. 목록을 새로고침해 주세요.";
        return;
      }
    }
    box.innerHTML = btn("check", "추가 상태 다시 확인");
    box.querySelector("button").onclick = progress;
  }
  function parseSource(value) {
    try {
      const u = new URL(value);
      if (
        !/^https:\/\//i.test(value) ||
        /\s/.test(value) ||
        u.username ||
        u.password ||
        u.port ||
        !/^[a-z0-9.-]+\.[a-z]{2,24}$/.test(u.hostname) ||
        /\.(local|internal|lan|localhost|ts\.net)$/.test(u.hostname)
      )
        return null;
      return {
        youtube: [
          "youtube.com",
          "www.youtube.com",
          "m.youtube.com",
          "music.youtube.com",
          "youtube-nocookie.com",
          "www.youtube-nocookie.com",
          "youtu.be",
        ].includes(u.hostname),
      };
    } catch {
      return null;
    }
  }
  function add(data = {}) {
    if (job || processing) {
      if (data.text || data.token) queued = data;
      say("이전 자료를 처리하고 있어요.");
      return;
    }
    if (data.error) {
      say(err(Error(data.error)));
      return;
    }
    const url = (data.text || "").match(/https:\/\/[^\s<>"']+/i)?.[0] || "";
    const picked = !!data.token;
    const route = (id, ico, label, detail = "") =>
      btn(
        id,
        icon(ico) +
          `<span>${label}${detail ? `<small>${detail}</small>` : ""}</span><span aria-hidden="true">›</span>`,
        "intakePath",
      );
    modal(
      "자료 추가",
      `<section id="intake">
      ${
        picked
          ? `<div class="pickedSource">${icon("pdf")}<strong>${e(data.name || "PDF")}</strong>${btn("reset", icon("close"), "", 'aria-label="파일 선택 취소"')}</div>`
          : `<label for="url">링크로 가져오기</label><div class="addressField">${icon("web")}<input type="url" id="url" maxlength="2048" placeholder="웹 · YouTube · Notion" value="${e(url)}" autocomplete="off" spellcheck="false">${btn("clearUrl", icon("close"), "", 'aria-label="링크 지우기"')}</div>
         <fieldset id="videoChoice" hidden><legend>YouTube 가져오기 방식</legend>
           <label><input name="videoMode" type="radio" value="gemini" checked>Gemini로 영상 요약</label>
           <label><input name="videoMode" type="radio" value="captions">자막만 가져오기</label>
           <small id="videoTerms"></small></fieldset>
         <div id="intakePaths">${route("pick", "pdf", "PDF 선택", "8MB 이하")}${route("otherFile", "doc", "여러 파일 · 문서 · 영상", "대용량 PDF와 음성 파일 포함")}${route("recordNow", "voice", "직접 녹음")}${route("discover", "web", "웹에서 자료 찾기")}</div>`
      }
      <div id="issue" role="alert"></div>${btn("submit", picked ? "PDF 가져오기" : "링크 가져오기", "primary")}
    </section>`,
    );
    const at = (k) => sheet.querySelector(`[data-act="${k}"]`),
      go = at("submit"),
      issue = $("#issue"),
      input = $("#url");
    const wantsVideo = () =>
      !picked &&
      parseSource(input.value.trim())?.youtube === true &&
      sheet.querySelector("[name=videoMode]:checked").value === "gemini";
    function paintIntake() {
      if (picked) return;
      const value = input.value.trim(),
        source = parseSource(value);
      $("#videoChoice").hidden = !source?.youtube;
      $("#videoTerms").textContent = wantsVideo()
        ? "영상 주소를 Google에 보내요. 연결된 키의 요금제와 한도가 적용돼요."
        : "공개 자막을 가져와요. 영상 분석은 요청하지 않아요.";
      at("clearUrl").hidden = !input.value;
      $("#intakePaths").hidden = !!source;
      go.hidden = go.disabled = !source;
      go.textContent = source?.youtube ? (wantsVideo() ? "Gemini로 요약" : "자막 가져오기") : "링크 가져오기";
      issue.textContent = value && !source ? "공개된 https:// 주소를 확인해 주세요." : "";
      input.setAttribute("aria-invalid", String(!!issue.textContent));
    }
    if (picked) at("reset").onclick = () => add();
    else {
      input.oninput = paintIntake;
      $("#videoChoice").onchange = paintIntake;
      at("clearUrl").onclick = () => {
        input.value = "";
        paintIntake();
        input.focus();
      };
      for (const [key, tool] of [
        ["otherFile", "file"],
        ["recordNow", "record"],
        ["discover", "discover"],
      ])
        at(key).onclick = () => {
          back();
          Study.workspace(tool);
        };
      at("pick").onclick = async () => {
        try {
          const file = await request("pick");
          if (go.isConnected) add(file);
        } catch (x) {
          if (x.message !== "cancel") issue.textContent = err(x);
        }
      };
      paintIntake();
    }
    go.onclick = async () => {
      if (processing || job || go.disabled || go.hidden) return;
      const link = input?.value.trim();
      if (!picked && !parseSource(link)) return paintIntake();
      const payload = picked ? { token: data.token } : { url: link, analyze_video: wantsVideo() };
      const panel = $("#intake"),
        controls = panel.querySelectorAll("button,input");
      const label = go.textContent;
      processing = true;
      panel.setAttribute("aria-busy", "true");
      controls.forEach((el) => (el.disabled = true));
      go.textContent = "보내는 중…";
      issue.textContent = "";
      try {
        const r = await request(picked ? "upload" : "link", payload);
        if (!r.job_id) throw Error("unknown");
        job = r.job_id;
        panel.removeAttribute("aria-busy");
        if (go.isConnected) back();
        progress();
      } catch (x) {
        if (go.isConnected) issue.textContent = err(x);
        else say(err(x));
      } finally {
        processing = false;
        panel.removeAttribute("aria-busy");
        controls.forEach((el) => (el.disabled = false));
        go.textContent = label;
      }
    };
  }
  function start() {
    sheet.oncancel = (ev) => {
      ev.preventDefault();
      back();
    };
    $("#add").onclick = () => add();
    $("#audioOnly").onclick = () => {
      audioOnly = !audioOnly;
      paint();
      scrollTo(0, 0);
    };
    $("#filters").onclick = choose;
    $("#reload").onclick = load;
    $("#sort").onclick = () => {
      sort = (sort + 1) % sortNames.length;
      paint();
    };
    $("#items").onclick = (ev) => {
      const b = ev.target.closest("[data-item]");
      if (b && !Study.toggle(b.dataset.item, b.querySelector("strong").textContent, b)) open(b.dataset.item);
    };
    const search = (ev) => {
      clearTimeout(searchTimer);
      turn++;
      if (!ev.isComposing) searchTimer = setTimeout(load, 300);
    };
    $("#search").oninput = search;
    $("#search").oncompositionend = search;
    $("#search").onkeydown = (ev) => {
      if (ev.key === "Enter" && !ev.isComposing) {
        ev.preventDefault();
        ev.target.blur();
        load();
      }
    };
    Study.init();
    if (Study.address()) load();
    else Study.connect();
    DeskNative.ready();
  }
  function resetList(next) {
    provider = "all";
    audioOnly = false;
    filter = next;
    $("#search").value = "";
    load();
  }
  function returned() {
    if ($("#catalog").hidden) return;
    load();
    const pane = $("#recordView");
    if (pane && pane.dataset.item && !pane.querySelector("input,textarea,[aria-busy=true]"))
      open(pane.dataset.item);
  }
  return { start, sourceName, request, receive, back, open, modal, paint, resetList, returned };
})();
Desk.start();
