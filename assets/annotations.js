window.NoteAnnotations = (() => {
  const highlightName = "note-annotations";
  const ignored = "svg, button, input, .passage-visual, .inline-visual, .mermaid, .reader-status";
  const blocks = "h1,h2,h3,h4,h5,h6,p,li,pre,blockquote,td,th,.turn-text";
  const contextSize = 64;
  let current;
  let dialog;
  let openedNote;

  function node(tag, text, className) {
    const result = document.createElement(tag);
    if (text) result.textContent = text;
    if (className) result.className = className;
    return result;
  }

  function button(text, fn, className = "btn btn-sm") {
    const control = node("button", text, className);
    control.type = "button";
    control.addEventListener("click", fn);
    return control;
  }

  function textModel(body) {
    const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT, {
      acceptNode(text) {
        return text.length && !text.parentElement.closest(ignored)
          ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
      },
    });
    const segments = [];
    let raw = "";
    let previousBlock = null;
    while (walker.nextNode()) {
      const text = walker.currentNode;
      const block = text.parentElement.closest(blocks);
      if (previousBlock !== block && raw) raw += " ";
      const start = raw.length;
      raw += text.data;
      segments.push({text, start, end: raw.length});
      previousBlock = block;
    }

    const positions = [];
    const chunks = [];
    for (const match of raw.matchAll(/\s+|\S+/g)) {
      const value = match[0];
      if (/^\s/.test(value)) {
        if (chunks.length) {
          chunks.push(" ");
          positions.push(match.index);
        }
      } else {
        chunks.push(value);
        for (let offset = 0; offset < value.length; offset++) positions.push(match.index + offset);
      }
    }
    if (chunks.at(-1) === " ") {
      chunks.pop();
      positions.pop();
    }
    return {text: chunks.join(""), segments, positions};
  }

  function occurrences(text, quote) {
    const positions = [];
    for (let next = text.indexOf(quote); next !== -1; next = text.indexOf(quote, next + 1)) {
      positions.push(next);
    }
    return positions;
  }

  function rangeOffset(model, range, start) {
    const boundary = range.cloneRange();
    boundary.collapse(start);
    const match = model.segments.find(segment => segment.text === boundary.startContainer);
    if (match) return match.start + boundary.startOffset;
    const next = model.segments.find(segment => boundary.comparePoint(segment.text, 0) >= 0);
    return next?.start ?? Infinity;
  }

  function makeAnchor(model, range) {
    const start = rangeOffset(model, range, true);
    const end = rangeOffset(model, range, false);
    let first = model.positions.findIndex(position => position >= start);
    let last = model.positions.findIndex(position => position >= end);
    if (first < 0) return null;
    if (last < 0) last = model.text.length;
    while (first < last && model.text[first] === " ") first++;
    while (last > first && model.text[last - 1] === " ") last--;
    const quote = model.text.slice(first, last);
    if (!quote || quote.length > 4000) return null;
    return {
      quote,
      prefix: model.text.slice(Math.max(0, first - contextSize), first),
      suffix: model.text.slice(last, last + contextSize),
      multiple: occurrences(model.text, quote).length > 1,
    };
  }

  function boundaryAt(model, offset) {
    let left = 0;
    let right = model.segments.length;
    while (left < right) {
      const mid = Math.floor((left + right) / 2);
      if (model.segments[mid].end <= offset) left = mid + 1;
      else right = mid;
    }
    const segment = model.segments[left];
    return [segment.text, offset - segment.start];
  }

  function findRange(model, anchor) {
    const {quote, prefix, suffix, multiple} = anchor;
    const hits = occurrences(model.text, quote);
    const context = at => {
      const end = at + quote.length;
      return [
        prefix && model.text.slice(Math.max(0, at - prefix.length), at) === prefix,
        suffix && model.text.slice(end, end + suffix.length) === suffix,
      ];
    };
    const strong = hits.filter(at => {
      const [before, after] = context(at);
      return (prefix ? before : at === 0) && (suffix ? after : at + quote.length === model.text.length);
    });
    let at;
    if (strong.length === 1) at = strong[0];
    else if (!multiple && hits.length === 1 && context(hits[0]).some(Boolean)) at = hits[0];
    else return null;
    const end = boundaryAt(model, model.positions[at + quote.length - 1]);
    const result = document.createRange();
    result.setStart(...boundaryAt(model, model.positions[at]));
    result.setEnd(end[0], end[1] + 1);
    return result;
  }

  function valid(view) {
    return current === view && view.body.isConnected;
  }

  function clear() {
    if (dialog?.open) dialog.close();
    CSS.highlights?.delete(highlightName);
    current?.panel.remove();
    current = null;
  }

  function formattedTime(ms) {
    const whole = Math.floor(ms / 1000);
    const parts = [Math.floor(whole / 3600), Math.floor(whole / 60) % 60, whole % 60];
    return (parts[0] ? parts : parts.slice(1)).map(value => String(value).padStart(2, "0")).join(":");
  }

  function showRange(range) {
    const target = range.startContainer.parentElement;
    target.scrollIntoView({block: "center"});
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }

  function render(view) {
    if (!valid(view)) return;
    if (view.error) {
      view.entries.replaceChildren(node("p", "메모를 불러오지 못했습니다.", "note-annotation-hint"),
        button("다시 불러오기", () => load(view)));
      return;
    }
    const entries = view.records.filter(record => record.kind === "memo" || record.view_key === view.viewKey);
    entries.sort((a, b) => {
      if (a.time_ms == null && b.time_ms == null) return 0;
      if (a.time_ms == null) return 1;
      if (b.time_ms == null) return -1;
      return a.time_ms - b.time_ms;
    });
    view.label.textContent = entries.length ? `메모·주석 (${entries.length})` : "메모·주석";
    const model = entries.some(record => record.anchor) ? textModel(view.body) : null;
    const ranges = [];
    const cards = entries.map(record => {
      const card = node("li", "", "note-annotation-item");
      const actions = node("div", "", "note-annotation-actions");
      const edit = button("편집", () => openEditor(view, record), "btn btn-ghost btn-sm");
      edit.setAttribute("aria-label", record.kind === "memo" ? "메모 편집" : "주석 편집");
      actions.append(edit);
      if (record.kind === "underline") {
        const range = findRange(model, record.anchor);
        card.append(node("blockquote", record.anchor.quote, "note-annotation-quote"));
        if (range) {
          ranges.push(range);
          actions.prepend(button("구절 보기", () => {
            const freshRange = findRange(textModel(view.body), record.anchor);
            if (freshRange) showRange(freshRange);
          }, "btn btn-ghost btn-sm"));
        } else {
          card.append(node("span", "현재 본문에서 위치를 찾지 못했습니다.", "note-annotation-hint"));
        }
      } else if (record.time_ms != null) {
        const timestamp = formattedTime(record.time_ms);
        card.append(view.seek
          ? button(timestamp, () => view.seek(record.time_ms / 1000), "btn btn-ghost btn-sm note-annotation-time")
          : node("span", timestamp, "note-annotation-time"));
      }
      if (record.text) card.append(node("p", record.text, "note-annotation-text"));
      card.append(actions);
      return card;
    });
    if (CSS.highlights && window.Highlight) CSS.highlights.set(highlightName, new Highlight(...ranges));
    if (cards.length) {
      const list = node("ul", "", "note-annotation-list");
      list.append(...cards);
      view.entries.replaceChildren(list);
    } else {
      view.entries.replaceChildren(node("p", "본문을 선택해 밑줄을 긋거나 메모를 추가하세요.", "note-annotation-hint"));
    }
  }

  async function load(view) {
    const revision = ++view.revision;
    try {
      const {annotations} = await view.request(view.url);
      if (revision !== view.revision) return;
      view.records = annotations;
      view.error = false;
    } catch {
      if (revision !== view.revision) return;
      view.error = true;
    }
    render(view);
  }

  function mount({body, itemId, viewKey, request, toast, seek}) {
    clear();
    if (!body || !itemId || !viewKey) return;
    const panel = node("details", "", "note-annotations-panel");
    const label = node("summary", "메모·주석");
    const entries = node("div", "", "note-annotation-entries");
    const view = {body, itemId, viewKey, panel, label, entries, request, toast, seek, records: [], revision: 0,
      url: `/api/items/${encodeURIComponent(itemId)}/annotations`};
    current = view;
    panel.open = openedNote === itemId;
    panel.addEventListener("toggle", () => {
      if (valid(view)) openedNote = panel.open ? itemId : null;
    });
    panel.append(label, entries, button("메모 추가", () => openEditor(view, {kind: "memo"})));
    body.before(panel);
    load(view);
  }

  function openEditor(view, record) {
    if (!valid(view) || dialog?.open || document.querySelector("dialog[open]")) return;
    dialog = node("dialog", "", "note-annotation-dialog");
    const heading = node("h2", record.kind === "memo" ? (record.id ? "메모 편집" : "메모 추가")
      : (record.id ? "주석 편집" : "밑줄·주석"));
    heading.id = "noteAnnotationTitle";
    dialog.setAttribute("aria-labelledby", heading.id);
    const form = node("form");
    const label = node("label", record.kind === "memo" ? "메모" : "주석 (선택)");
    const field = node("textarea");
    field.rows = 5;
    field.maxLength = 4000;
    field.required = record.kind === "memo";
    field.value = record.text || "";
    label.append(field);
    const error = node("p", "", "note-annotation-error");
    error.setAttribute("role", "status");
    const actions = node("div", "", "note-annotation-dialog-actions");
    const cancel = button("취소", () => dialog.close());
    const save = node("button", "저장", "btn btn-primary");
    save.type = "submit";
    const remove = record.id ? button("삭제", () => {
      if (remove.dataset.confirm === "true") void send({action: "delete", id: record.id});
      else {
        remove.dataset.confirm = "true";
        remove.textContent = "삭제 확인";
        error.textContent = "이 항목을 삭제하려면 한 번 더 눌러 주세요.";
      }
    }) : null;
    if (remove) actions.append(remove);
    actions.append(cancel, save);
    if (record.anchor) form.append(node("blockquote", record.anchor.quote, "note-annotation-quote"));
    form.append(label, error, actions);
    dialog.append(heading, form);
    document.body.append(dialog);
    const editor = dialog;
    editor.addEventListener("close", () => {
      editor.remove();
      if (dialog === editor) dialog = null;
    });
    editor.addEventListener("cancel", event => {
      if (save.disabled) event.preventDefault();
    });
    editor.showModal();
    field.focus();

    async function send(payload) {
      if (!valid(view) || save.disabled) return;
      for (const control of form.elements) control.disabled = true;
      error.textContent = "저장 중…";
      try {
        const {annotations} = await view.request(view.url, {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify(payload),
        });
        if (valid(view)) {
          view.revision++;
          view.records = annotations;
          view.error = false;
          view.panel.open = true;
          render(view);
        }
        editor.close();
      } catch (failure) {
        error.textContent = failure.hasServerMessage ? failure.message : "저장하지 못했습니다. 다시 시도해 주세요.";
        for (const control of form.elements) control.disabled = false;
      }
    }

    form.addEventListener("submit", event => {
      event.preventDefault();
      const text = field.value.trim();
      if (record.kind === "memo" && !text) {
        error.textContent = "메모 내용을 입력해 주세요.";
        field.focus();
        return;
      }
      void send(record.id ? {action: "update", id: record.id, text}
        : {action: "create", kind: record.kind, view_key: view.viewKey, anchor: record.anchor, text});
    });
  }

  function create({itemId, viewKey, body, range}) {
    const view = current;
    if (!view || view.itemId !== itemId || view.viewKey !== viewKey || view.body !== body || !range) return;
    const anchor = makeAnchor(textModel(body), range);
    if (!anchor) {
      view.toast?.("밑줄을 그을 구절을 4,000자 이내로 다시 선택해 주세요.");
      return;
    }
    openEditor(view, {kind: "underline", anchor});
  }

  return {mount, clear, create};
})();
