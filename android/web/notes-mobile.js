"use strict";
// Read projection only: never use this normalized text as input to a save or export.
function noteDisplayText(value) {
  if (typeof value !== 'string') return '';
  // Match the generator's terminal timestamped footer, not a user's ordinary “생성:” line.
  return value.replace(/(?:\s*\n[ \t]*---[ \t]*\r?\n|\s+)_?생성[ \t]*[:：][^\r\n·]{1,180}·\s*v\d+[.\d]*\s*·[^\r\n·]{1,200}·\s*\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?_?\s*$/u, '');
}
function notePreview(detail, view, retired) {
  const views = detail.views || {}, title = (detail.meta?.title || '').trim();
  const isBrief = k => /^(?:brief|summary|executive|meeting_summary|google_meet_summary|video_summary)(?:__.*)?$/i.test(k || '');
  if (!view || isBrief(view) || retired(view)) return '';
  const plain = (value) => noteDisplayText(value).slice(0, 20000).replace(/```[\s\S]*?```/g, '').replace(/<!--[\s\S]*?-->/g, '');
  const norm = s => s.normalize('NFC').toLowerCase().replace(/\[(?:p\.?\s*)?\d+(?:[:.-]\d+)*\]/gi,'').replace(/[\s\p{P}\p{S}]+/gu,'');
  const heading = /^(?:한\s*문단\s*요약|한\s*줄\s*요약|(?:전체|핵심|회의|내용|간단|기본|문서|영상)?\s*요약|summary|overview|tl;?dr)\s*[:：]?$/i;
  function lines(value) {
    return plain(value).split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  }
  function clean(line) {
    return line.replace(/\[([^\]]+)\]\([^)]+\)/g,'$1').replace(/\[\d+:\d+(?::\d+)?\]/g,'').replace(/\*\*|__|`/g,'')
      .replace(/^(?:#{1,6}\s+|>\s*|[-+*•]\s+|\d+[.)]\s+)+/,'').replace(/\s+/g,' ').trim();
  }
  const current = views[view] || (view === 'raw' ? detail.raw_text : view === 'refined' ? detail.refined_text : '');
  const opening = lines(current).slice(0,4).map(clean).filter(line=>line && norm(line)!==norm(title));
  if (opening.slice(0,2).some(line => heading.test(line) || /^(?:한 문단 요약|핵심 요약|요약)\s*[:：]/.test(line))) return '';
  const start = norm(opening.join(' ')).slice(0,420);
  const keys = [...new Set(['brief','summary','meeting_summary','google_meet_summary','video_summary','executive',...Object.keys(views).filter(isBrief)])];
  const candidates = keys.filter(k => !retired(k)).map(k=>views[k]);
  candidates.push(detail.meta?.summary);
  for (const source of candidates) {
    if (!source) continue;
    const rows = lines(source);
    for (let i=0;i<rows.length;i++) {
      const raw=rows[i];
      if (/^(?:#{1,6}\s|!\[|\||---|<|```|https?:\/\/|_?생성\s*[:：].*·\s*v\d+)/i.test(raw))continue;
      let text=clean(raw);
      if (heading.test(text) || norm(text)===norm(title) || text.length<12)continue;
      // Treat each line independently. Never concatenate a title or a section label with prose.
      if(title && text.startsWith(title+' ')) text=text.slice(title.length).trim();
      if (/^(?:\*\*|__)[^.!?。]+(?:\*\*|__)$/.test(raw))continue;
      const sentences=text.split(/(?<=[.!?。！？])\s+/).filter(s=>s.length>6 && /(?:[.!?。！？][”’"']?|다|요|함|됨|음|임)$/.test(s));
      const out=[];
      for(const s of sentences.slice(0,3)){
        if(out.includes(s))continue;
        if([...out,s].join(' ').length>220)break;
        out.push(s);
        if(out.join(' ').length>=130)break;
      }
      if(!out.length)continue;
      const lead=norm(out[0]);
      if (lead && (start.includes(lead.slice(0,62)) || norm(title)===lead))return '';
      return out.join(' ');
    }
  }
  return '';
}

// Only the configured personal Tailscale desk uses these controls. No remote HTML.
const NotesMobile = (() => {
  const jobs = new Map();
  const errors = {
    offline: "Tailscale 연결을 확인해 주세요.",
    conflict: "다른 곳에서 수정한 내용이 있어요. 자료를 다시 열어 확인해 주세요.",
    protected: "이 요약은 보호되어 있어요.",
    readonly: "이 주소는 읽기만 지원해요.",
    busy: "앞선 요청이 끝난 뒤 시도해 주세요.",
    denied: "NotesDesk 계정의 접근 권한을 확인하세요.",
    invalid: "입력 내용이나 선택한 양식을 확인해 주세요.",
    unknown: "처리 결과를 확인하지 못했어요. 다시 보내기 전에 자료를 다시 열어 확인하세요.",
    notfound: "대상을 찾지 못했어요. 자료를 다시 확인해 주세요.",
    timeout: "응답이 늦어요. 중복 요청하지 말고 자료를 다시 확인해 주세요.",
  };
  const message = (x) => errors[x.message] || "처리하지 못했어요. NotesDesk에서 상태를 확인해 주세요.";
  const names = {
    brief: "핵심 요약",
    detailed: "상세 요약",
    lecture: "강의 노트",
    meeting: "회의록",
    executive: "한눈에 보기",
    study_guide: "학습 노트",
    video_summary: "영상 요약",
    action_plan: "실행 계획",
    timeline: "타임라인",
  };
  const safe = (v) =>
    /^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,119}$/.test(v) && !["__proto__", "constructor", "prototype"].includes(v);
  const select = (key, title, list, selected) =>
    `<select class="ndSelectOne" id="${key}" aria-label="${title}">${list.map(([k, v]) => `<option value="${e(k)}" ${k === selected ? "selected" : ""}>${e(v)}</option>`).join("")}</select>`;
  const field = (id, hint, n = 4000, v = "") =>
    `<textarea class="input" rows="3" maxlength="${n}" placeholder="${e(hint)}" aria-label="${e(hint)}" id="${id}">${e(v)}</textarea>`;
  const tools = (a, b) => `<div class="ndBar">${a}${b}</div>`;
  // Render a small subset as text + emphasis; no links, images or active markup.
  function prose(value) {
    return e(value)
      .replace(/^#{1,5}\s+(.+)$/gm, '<strong class="ndH">$1</strong>')
      .replace(/\*\*([^\n]+?)\*\*/g, "<strong>$1</strong>")
      .replace(/^[*-] /gm, "• ");
  }
  function open(pane, m, pick) {
    const id = m.id,
      api = (op, data = {}) => Phone.api(op, { id, ...data });
    const undo = new Set();
    let flashLite = false;
    pane.dataset.item = id;
    const transcript = m.meta.kind === "transcript",
      origin = Desk.sourceName({ ...m.meta, id }),
      meet = origin === "Google Meet";
    if (transcript) $("#heading").textContent = "회의·녹음";
    const immutable = (k) => meet && /^(brief|refined|raw)(?:__|$)/i.test(k);
    const tabs = { summary: "요약", text: transcript ? "전사문" : "원문", memo: "메모", ask: "질문" };
    let current = "summary",
      version = 0,
      chosen = "",
      formats = [],
      saving = false,
      memo = "",
      question = "",
      result = null,
      quote = null;
    pane.classList.add("ndMobile");
    pane.innerHTML = `<article><div class="recordMeta"><span>${e(
      [
        origin,
        String(m.meta.recorded_at || "")
          .slice(0, 10)
          .replaceAll("-", ". "),
      ]
        .filter(Boolean)
        .join(" · "),
    )}</span>${btn("deskWeb", "웹에서 열기 ↗", "deskJump")}</div><h3>${e(m.meta.title || "제목 없음")}</h3><div class="readTabs ndTabs">${Object.entries(
      tabs,
    )
      .map(([k, t]) => btn(k + "View", t))
      .join(
        "",
      )}</div><div class="devBody"></div><div class="ndFeedback" role="status"></div>${pick ? btn("useRecord", "연결하기", "primary") : ""}</article>`;
    const body = pane.querySelector(".devBody"),
      feedback = pane.querySelector(".ndFeedback");
    const get = (sel) => pane.querySelector(sel),
      status = (s) => {
        feedback.textContent = s;
      };
    const title = (k) =>
      meet && k === "brief"
        ? "Meet 기본 요약"
        : formats.find((t) => t.id === k)?.name ||
          names[k] ||
          { study_guide__beginner: "학습 노트 · 입문", study_guide__deep: "학습 노트 · 심화" }[k] ||
          k;
    const views = () => Object.keys(m.views || {}).filter((k) => safe(k) && typeof m.views[k] === "string");
    const alive = (t) => pane.isConnected && t === version && Phone.notesTools();
    function bind(k, fn, root = pane) {
      const el = root.querySelector(`[data-act="${k}"]`);
      if (!el) return;
      el.onclick = async (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        if (el.disabled || saving) return;
        const t = version;
        status("");
        el.disabled = true;
        try {
          await fn(el);
        } catch (x) {
          if (alive(t)) {
            status(message(x));
            feedback.scrollIntoView({ block: "nearest" });
          }
        } finally {
          el.disabled = false;
        }
      };
    }
    async function send(op, data, wait) {
      if (saving) throw Error("busy");
      saving = true;
      status(wait);
      body.setAttribute("aria-busy", "true");
      try {
        return await api(op, data);
      } finally {
        saving = false;
        status("");
        body.removeAttribute("aria-busy");
      }
    }
    function flash(text) {
      status(text);
      feedback.scrollIntoView({ block: "nearest" });
    }
    function yes(box, question, label, run) {
      box.innerHTML =
        `<p class="ndPrompt">${e(question)}</p>` + tools(btn("no", "취소"), btn("yes", label, "ndDanger"));
      bind("no", () => box.replaceChildren(), box);
      bind("yes", run, box);
      box.scrollIntoView({ block: "nearest" });
    }
    function render(k = "summary") {
      if (pane.dataset.changed === "true" && get("#editViewBody") && !saving) {
        yes(get("#abortEdit"), "저장하지 않은 수정을 버릴까요?", "버리기", () => {
          delete pane.dataset.changed;
          render(k);
        });
        return;
      }
      delete pane.dataset.changed;
      current = k;
      const t = ++version;
      status("");
      for (const key in tabs) get(`[data-act=${key}View]`).setAttribute("aria-pressed", String(key === k));
      sheet.scrollTop = 0;
      body.replaceChildren();
      if (k === "summary") {
        summary();
        if (jobs.has(id)) checkJob(t);
        return;
      }
      if (k === "text") return original();
      if (k === "ask") return ask();
      return memos(t);
    }
    async function checkJob(t) {
      const pending = jobs.get(id);
      if (!pending) return;
      try {
        for (let n = 0; n < 45 && alive(t); n++) {
          const { status: s } = await Phone.api("job", { id: pending.job });
          if (!alive(t)) return;
          if (s === "done") {
            const fresh = await api("item");
            if (!alive(t)) return;
            jobs.delete(id);
            m = fresh;
            chosen = pending.view;
            render();
            say("새 요약을 불러왔어요.");
            return;
          }
          if (s !== "running") {
            jobs.delete(id);
            render();
            flash("요약을 완료하지 못했어요. NotesDesk에서 상태를 확인하세요.");
            return;
          }
          await new Promise((r) => setTimeout(r, 2500));
        }
      } catch (x) {
        if (!alive(t)) return;
        if (x.message === "notfound") {
          jobs.delete(id);
          render();
          flash("작업 상태를 찾지 못했어요. 자료를 다시 확인하세요.");
          return;
        }
      }
      if (alive(t)) {
        get("#ndPending").innerHTML = btn("checkJob", "진행 상태 다시 확인");
        bind("checkJob", () => render());
      }
    }
    function glance(view) {
      const paragraph = notePreview(m, view, key => !views().includes(key));
      return paragraph ? `<aside class="readGlance"><strong>한 문단 요약</strong>${e(paragraph)}</aside>` : '';
    }
    function summary() {
      const keys = views();
      if (!keys.includes(chosen)) chosen = keys[0] || "";
      const view = chosen,
        text = m.views[view] || "",
        pending = jobs.has(id);
      const selectView =
        keys.length > 1
          ? select(
              "ndView",
              "읽을 요약",
              keys.map((v) => [v, title(v)]),
              view,
            )
          : `<strong>${e(view ? title(view) : "요약")}</strong>`;
      body.innerHTML =
        tools(
          selectView,
          pending
            ? ""
            : '<div class="ndTools">' +
                btn("format", "요약 만들기", "ndLink") +
                btn("actions", "···", "", 'aria-label="편집 및 내보내기"') +
                "</div>",
        ) +
        '<div id="ndConfig"></div>' +
        (pending ? `<div id="ndPending" role="status">${e(title(jobs.get(id).view))} 작성 중…</div>` : "") +
        (undo.has(view) ? btn("undoAi", "AI 수정 되돌리기", "ndLink") : "") +
        (view
          ? glance(view) +
            `<div id="ndCopy" class="devText">${prose(noteDisplayText(text))}</div>` +
            tools(
              btn("quoteMemo", "구절에 메모", "ndLink"),
              !pending && !immutable(view) && m.deletable_views?.includes(view)
                ? btn("dropView", "이 요약 삭제", "ndDanger")
                : "",
            ) +
            '<div id="ndConfirm"></div>'
          : minor("아직 요약이 없어요. 원하는 양식으로 만들어 보세요."));
      listen();
      if (get("#ndView"))
        get("#ndView").onchange = (ev) => {
          if (!saving && pane.dataset.changed !== "true") {
            chosen = ev.target.value;
            render();
          } else ev.target.value = chosen;
        };
      bind("dropView", () =>
        yes(
          get("#ndConfirm"),
          `‘${title(view)}’만 NotesDesk에서 삭제할까요? 원문과 메모는 남아요.`,
          "요약 삭제",
          async () => {
            await send("deleteView", { view, previous: text, confirmed: true }, "삭제 중…");
            delete m.views[view];
            render();
            say("요약을 삭제했어요.");
          },
        ),
      );
      readerExtra(view);
      bind("format", () => {
        if (get("#editViewBody")) return;
        get("#ndCopy")?.removeAttribute("hidden");
        if (!get("#ndFormat")) get("#ndConfig").replaceChildren();
        return configure();
      });
      if (view) {
        let selected = "";
        const copy = get("#ndCopy");
        const remember = () => {
          const s = getSelection();
          if (s && !s.isCollapsed && copy.contains(s.anchorNode) && copy.contains(s.focusNode))
            selected = s.toString().trim();
        };
        copy.onpointerup = remember;
        copy.oncontextmenu = remember;
        get("[data-act=quoteMemo]").onpointerdown = remember;
        bind("quoteMemo", () => {
          remember();
          const anchor = selected,
            at = text.indexOf(anchor);
          if (!anchor || at === -1 || anchor.length > 4000) {
            flash("요약에서 한 구절을 길게 눌러 선택한 뒤 다시 눌러 주세요.");
            return;
          }
          quote = {
            view,
            quote: anchor,
            prefix: text.slice(Math.max(0, at - 64), at),
            suffix: text.slice(at + anchor.length, at + anchor.length + 64),
            multiple: at !== text.lastIndexOf(anchor),
          };
          render("memo");
        });
      }
    }
    function readerExtra(view) {
      const text = m.views[view],
        box = get("#ndConfig");
      const stay = () => {
        get("#ndCopy")?.setAttribute("hidden", "");
        sheet.scrollTop = Math.max(0, box.offsetTop - 125);
      };
      const exit = () => {
        if (get("#editViewBody")?.value !== undefined && get("#editViewBody").value !== text) {
          yes(get("#abortEdit"), "수정 중인 내용을 버릴까요?", "버리기", () => render());
          return;
        }
        render();
      };
      async function persist(op, payload) {
        const r = await send(
          op,
          { view, previous: text, ...payload, confirmed: true },
          "변경을 저장하는 중…",
        );
        delete pane.dataset.changed;
        if (op === "applyProposal") undo.add(view);
        else undo.delete(view);
        box.innerHTML = minor("변경을 저장했어요. 새 내용을 불러오는 중…");
        try {
          m = await api("item");
          if (pane.isConnected) {
            render();
            say(r.obsidian_synced ? "자료와 Obsidian에 저장했어요." : "저장했어요.");
          }
        } catch {
          box.innerHTML = minor("저장했어요. 최신 내용은 자료를 다시 열어 확인하세요.");
        }
      }
      bind("editBody", () => {
        if (!view || text.length > 400000)
          return Study.workspace("reader", { id, study: m.meta.kind === "study", view });
        box.innerHTML =
          tools("<strong>요약 편집</strong>", btn("exitBody", "취소", "ndLink")) +
          field("editViewBody", "요약 본문", 400000, text) +
          btn("saveBody", "저장", "primary") +
          '<div id="abortEdit"></div>';
        const input = get("#editViewBody");
        input.classList.add("editorCopy");
        input.oninput = () => {
          pane.dataset.changed = String(input.value !== text);
        };
        bind("exitBody", exit);
        bind("saveBody", async () => {
          const content = input.value;
          if (!content.trim()) return flash("내용을 입력하세요.");
          if (content === text) return render();
          input.readOnly = true;
          try {
            await persist("saveBody", { content });
          } finally {
            input.readOnly = false;
          }
        });
        stay();
      });
      bind("suggest", () => {
        box.innerHTML =
          tools("<strong>AI 수정 제안</strong>", btn("cancelAi", "닫기", "ndLink")) +
          field("guideAi", "예: 핵심 근거를 표로 정리해 줘", 2000) +
          btn("askAi", "먼저 제안 보기", "primary") +
          '<section id="patches"></section>';
        bind("cancelAi", () => render());
        bind("askAi", async () => {
          const field = get("#guideAi"),
            instruction = field.value.trim();
          if (!instruction) return field.focus();
          const patch = get("#patches");
          patch.replaceChildren();
          field.readOnly = true;
          let data;
          try {
            data = await send("propose", { view, previous: text, instruction }, "수정안을 만들고 있어요.");
          } finally {
            field.readOnly = false;
          }
          if (!patch.isConnected) return;
          patch.innerHTML =
            minor(data.summary || "제안된 변경 사항이 없어요.") +
            (data.edits || [])
              .map(
                (change) =>
                  `<del class="change"><strong>현재</strong>${e(change.before)}</del><ins class="change"><strong>수정안</strong>${e(change.after)}</ins>`,
              )
              .join("");
          if (data.edits?.length) {
            patch.insertAdjacentHTML(
              "beforeend",
              btn("usePatch", "변경 " + data.edits.length + "곳 적용", "primary"),
            );
            bind("usePatch", () =>
              persist("applyProposal", { base_hash: data.base_hash, edits: data.edits }),
            );
          }
          field.oninput = () => patch.replaceChildren();
          patch.scrollIntoView({ block: "nearest" });
        });
        stay();
      });
      bind("undoAi", () =>
        yes(box, "마지막 AI 수정 전으로 되돌릴까요?", "되돌리기", () => persist("undoProposal", {})),
      );
      bind("actions", () => {
        if (get("#editViewBody")) return exit();
        if (box.querySelector(".ndOptions")) return render();
        const more = (k, label) => btn(k, label + ' <span aria-hidden="true">›</span>', "route");
        box.innerHTML =
          '<div class="ndOptions">' +
          (view
            ? (immutable(view)
                ? ""
                : more("editBody", "직접 편집") +
                  (text.length <= 100000 ? more("suggest", "AI 수정 제안") : "")) +
              more("showDiagram", "다이어그램 만들기") +
              more("showPoster", "학습 포스터 만들기") +
              more("pdf", "PDF 내보내기")
            : "") +
          more("readMore", "전체 편집 도구") +
          '<div id="exportStatus"></div></div>';
        const data = { id, study: m.meta.kind === "study", view };
        for (const [k, t] of [
          ["showDiagram", "diagram"],
          ["showPoster", "poster"],
          ["readMore", "reader"],
        ])
          bind(k, () => Study.workspace(t, data));
        bind("pdf", async (b) => {
          const status = get("#exportStatus");
          const r = await send("pdfExport", { view }, "PDF를 만들고 있어요.");
          b.hidden = true;
          const poll = async () => {
            status.textContent = "PDF를 만들고 있어요.";
            try {
              const result = await Study.job(r.job_id, () => status.isConnected);
              if (!status.isConnected) return;
              if (!result.filename) throw Error("failed");
              status.innerHTML = btn("downloadPdf", "완성된 PDF 열기 ↗", "primary");
              bind("downloadPdf", () => api("exportFile", { filename: result.filename }));
            } catch (x) {
              status.innerHTML =
                x.message === "failed"
                  ? minor("PDF를 만들지 못했어요.")
                  : btn("retryPdf", "진행 상태 다시 확인", "link");
              bind("retryPdf", poll);
            }
          };
          await poll();
        });
        readerExtra(view);
        sheet.scrollTop = 0;
      });
    }
    async function configure() {
      const box = get("#ndConfig"),
        t = version;
      if (box.childElementCount) {
        box.replaceChildren();
        return;
      }
      box.innerHTML = minor("양식을 불러오고 있어요.");
      try {
        if (!formats.length) {
          const { templates, flash } = await Phone.api("templates");
          flashLite = !!flash;
          if (!alive(t)) return;
          formats = templates.filter(
            (x) =>
              safe(x.id) &&
              !immutable(x.id) &&
              (x.group === m.meta.kind ||
                (x.group === "custom" && (!x.target || ["both", m.meta.kind].includes(x.target)))),
          );
        }
      } catch (x) {
        box.replaceChildren();
        throw x;
      }
      if (!formats.length) {
        box.innerHTML = minor("이 자료에 쓸 수 있는 양식이 없어요.");
        return;
      }
      const options = formats.map((x) => [x.id, x.name + (views().includes(x.id) ? " · 기존 요약" : "")]);
      const selected = formats.find((x) => !views().includes(x.id))?.id || chosen;
      box.innerHTML =
        '<label class="label">요약 양식' +
        select("ndFormat", "요약 양식", options, selected) +
        '</label><label id="levelBox" class="label">교재 난이도' +
        select(
          "level",
          "교재 난이도",
          [
            ["beginner", "입문 · 비유"],
            ["standard", "표준"],
            ["deep", "심화 · 실무"],
          ],
          "standard",
        ) +
        "</label>" +
        field("ndInstruction", "추가 요청 (선택)", 400) +
        '<details><summary>모델과 시각 자료</summary><label class="label">작성 모델' +
        select(
          "model",
          "작성 모델",
          [["default", "기본 모델"], ...(flashLite ? [["flash_lite", "Flash-Lite"]] : [])],
          "default",
        ) +
        '</label><label class="label">시각 자료' +
        select(
          "visual",
          "시각 자료",
          [
            ["none", "텍스트만"],
            ["auto", "자동"],
            ["diagram", "다이어그램"],
            ["image", "학습 포스터"],
          ],
          "none",
        ) +
        '</label></details><div id="ndSubmit"></div><div id="ndReplace"></div>';
      const update = () => {
        const template = get("#ndFormat").value,
          isBook = template === "study_guide";
        get("#levelBox").hidden = !isBook;
        const level = isBook ? get("#level").value : "standard",
          view = isBook && level !== "standard" ? template + "__" + level : template,
          exists = views().includes(view);
        get("#ndReplace").replaceChildren();
        get("#ndSubmit").innerHTML = btn("generate", exists ? "다시 만들기" : "요약 생성", "primary");
        const go = async () => {
          const instruction = get("#ndInstruction").value.trim();
          const response = await send(
            "generate",
            {
              view,
              template,
              level,
              model: get("#model").value,
              visual: get("#visual").value,
              previous: exists ? m.views[view] : null,
              instruction,
              confirmed: exists,
            },
            "요약을 요청하고 있어요.",
          );
          if (!response.job_id) throw Error("unknown");
          jobs.set(id, { job: response.job_id, view });
          if (pane.isConnected) render();
        };
        bind("generate", () =>
          exists
            ? yes(
                get("#ndReplace"),
                `‘${title(view)}’을 새로 만들면 지금 요약이 바뀌어요. 계속할까요?`,
                "다시 만들기",
                go,
              )
            : go(),
        );
      };
      get("#ndFormat").onchange = get("#level").onchange = update;
      update();
    }
    function listen() {
      if (!transcript || m.has_audio !== true) return;
      const label = ["녹음 재생", m.meta.duration].filter(Boolean).join(" · ");
      body.insertAdjacentHTML("afterbegin", btn("listen", e(label), "ndLink"));
      bind("listen", () => Study.workspace("listen", { id, study: false, view: "refined" }));
    }
    function original() {
      const raw = m.refined_text || m.raw_text || "";
      if (!raw) {
        body.innerHTML = minor(transcript ? "아직 전사문이 없어요." : "원문이 없어요.");
        listen();
        return;
      }
      body.innerHTML = `<div class="ndFind">${pSearch(transcript ? "전사문에서 찾기" : "원문에서 찾기", "", "insideNote")}<span id="ndHits"></span>${btn("ndNext", "다음")}</div><p class="devText"></p>`;
      listen();
      const p = get("p.devText"),
        q = get("#insideNote"),
        hits = get("#ndHits"),
        next = get("[data-act=ndNext]");
      let i = 0,
        matches = [];
      const step = () => {
        if (!matches.length) return;
        const j = i++ % matches.length;
        hits.textContent = j + 1 + " / " + matches.length;
        matches[j].scrollIntoView({ block: "center" });
      };
      const find = () => {
        const v = q.value.trim();
        i = 0;
        p.textContent = "";
        let at = 0;
        if (v) {
          const pattern = new RegExp(v.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "giu");
          for (const item of raw.matchAll(pattern)) {
            const tag = document.createElement("mark");
            tag.textContent = item[0];
            p.append(raw.slice(at, item.index), tag);
            at = item.index + item[0].length;
            if (i++ >= 999) break;
          }
        }
        i = 0;
        p.append(raw.slice(at));
        matches = [...p.querySelectorAll("mark")];
        hits.textContent = v ? matches.length + "곳" : "";
        next.disabled = !matches.length;
      };
      q.oninput = find;
      next.onclick = step;
      q.onkeydown = (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          step();
        }
      };
      find();
    }
    async function memos(t) {
      body.innerHTML =
        (quote
          ? `<blockquote class="ndQuote">${e(quote.quote)}</blockquote>` +
            btn("noQuote", "구절 빼기", "ndLink")
          : "") +
        field("ndMemo", quote ? "메모를 덧붙여 보세요 (선택)" : "이 자료에 메모 남기기", 4000, memo) +
        tools("<span>내 메모</span>", btn("addMemo", quote ? "밑줄 저장" : "메모 저장", "ndLink")) +
        '<div id="ndMemos"></div>';
      const input = get("#ndMemo");
      input.oninput = () => (memo = input.value);
      bind("noQuote", () => {
        quote = null;
        render("memo");
      });
      bind("addMemo", async () => {
        const text = input.value.trim();
        if (!text && !quote) return input.focus();
        await send(quote ? "underline" : "memo", { ...quote, text }, "저장 중…");
        quote = null;
        memo = "";
        render("memo");
        say("NotesDesk에 저장했어요.");
      });
      const list = get("#ndMemos");
      list.innerHTML = minor("불러오는 중…");
      try {
        const { annotations } = await api("annotations");
        if (!alive(t)) return;
        list.innerHTML = annotations.length ? "" : minor("저장한 메모가 없어요.");
        for (const a of annotations) {
          const item = document.createElement("section");
          list.append(item);
          const data = { annotation: a.id, previous: a.text };
          item.innerHTML =
            (a.anchor?.quote ? `<blockquote class="ndQuote">${e(a.anchor.quote)}</blockquote>` : "") +
            `<p class="devText">${e(a.text)}</p>` +
            tools(btn("editMemo", "수정", "ndLink"), btn("deleteMemo", "삭제", "ndDanger")) +
            '<div class="ndEdit"></div>';
          const box = item.querySelector(".ndEdit");
          bind(
            "editMemo",
            () => {
              box.innerHTML =
                field("ndEdit" + e(a.id), "메모 수정", 4000, a.text) +
                tools(btn("cancelMemo", "취소"), btn("keepMemo", "수정 저장", "ndLink"));
              bind("cancelMemo", () => box.replaceChildren(), box);
              bind(
                "keepMemo",
                async () => {
                  const f = box.querySelector("textarea");
                  if (!f.value.trim()) return f.focus();
                  await send("editMemo", { ...data, text: f.value.trim() }, "수정 중…");
                  render("memo");
                },
                box,
              );
              box.querySelector("textarea").focus();
            },
            item,
          );
          bind(
            "deleteMemo",
            () =>
              yes(box, "NotesDesk에서 이 메모를 삭제할까요?", "메모 삭제", async () => {
                await send("deleteMemo", data, "삭제 중…");
                render("memo");
              }),
            item,
          );
        }
      } catch (x) {
        if (alive(t)) list.textContent = message(x);
      }
    }
    function ask() {
      body.innerHTML =
        btn("askLong", "이 자료로 튜터 대화 시작 ›", "link") +
        '<div id="askStarters"></div>' +
        field("ndQuestion", "이 자료에 대해 물어보세요", 4000, question) +
        btn("devAsk", "질문하기", "primary") +
        `<div id="ndAnswer"></div>` +
        (m.qas || [])
          .slice()
          .reverse()
          .map(
            (q) =>
              `<details class="ndQA"><summary>${e(q.question)}</summary><div class="devText">${prose(q.answer)}</div></details>`,
          )
          .join("");
      bind("askLong", () =>
        Study.noteChat({ id, view: chosen, title: m.meta.title, meta: m.meta, draft: question }),
      );
      const input = get("#ndQuestion");
      input.oninput = () => (question = input.value);
      Study.suggest(get("#askStarters"), input, m.meta);
      const show = () => {
        if (!result) return;
        const saved = result;
        get("#ndAnswer").innerHTML =
          `<strong>${e(saved.question)}</strong><div class="devText">${prose(saved.answer)}</div>` +
          btn("pinAnswer", "문답 저장", "ndLink");
        bind("pinAnswer", async () => {
          await send("pin", saved, "문답 저장 중…");
          m.qas = [...(m.qas || []), saved];
          result = null;
          render("ask");
          say("문답을 저장했어요.");
        });
      };
      show();
      bind("devAsk", async () => {
        const question = input.value.trim();
        if (!question) return input.focus();
        const { answer } = await send("ask", { question }, "자료를 읽고 답을 준비하고 있어요.");
        if (!answer) throw Error("unknown");
        result = { question, answer };
        show();
      });
    }
    bind("deskWeb", () => Phone.request("openDeskItem", { id, study: m.meta.kind === "study" }));
    bind("useRecord", () => pick({ deskId: id, title: m.meta.title }));
    for (const k of Object.keys(tabs)) bind(k + "View", () => render(k));
    render();
  }
  return { open, clear: () => jobs.clear() };
})();
