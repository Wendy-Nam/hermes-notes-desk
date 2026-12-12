window.NoteAnnotations = (() => {
  const highlightName = "note-annotations";
  const ignored = "svg, button, input, .passage-visual, .inline-visual, .mermaid, .reader-status";
  const blocks = "h1,h2,h3,h4,h5,h6,p,li,pre,blockquote,td,th,.turn-text";
  const contextSize = 64;
  let current;
  let dialog;
  let openedNote;
  let mountSeq = 0;
  const commentIcon = '<svg class="note-annotations-entry-icon" aria-hidden="true" focusable="false" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"/></svg>';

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

  function hasComment(record) {
    return !!(record?.text && record.text.trim());
  }

  function isNarrowViewport() {
    let narrow = window.innerWidth < 1024;
    try {
      if (window.matchMedia) narrow = narrow || window.matchMedia("(max-width: 1023px)").matches;
    } catch {}
    return narrow;
  }

  async function postAnnotations(view, payload) {
    const {annotations} = await view.request(view.url, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    });
    return annotations;
  }

  async function deleteRecord(view, record) {
    const annotations = await postAnnotations(view, {action: "delete", id: record.id});
    if (!valid(view)) return;
    view.revision++;
    view.records = annotations;
    view.error = false;
    render(view);
  }

  function wireDeleteConfirmation(deleteButton, status, armedLabel, run) {
    const label = deleteButton.textContent;
    deleteButton.addEventListener("click", async () => {
      if (deleteButton.disabled) return;
      if (deleteButton.dataset.confirm !== "true") {
        deleteButton.dataset.confirm = "true";
        deleteButton.textContent = armedLabel;
        if (status) status.textContent = "이 항목을 삭제하려면 한 번 더 눌러 주세요.";
        return;
      }
      deleteButton.disabled = true;
      if (status) status.textContent = "삭제 중…";
      try {
        await run();
      } catch (failure) {
        deleteButton.disabled = false;
        deleteButton.removeAttribute("data-confirm");
        deleteButton.textContent = label;
        if (status) status.textContent = failure?.hasServerMessage ? failure.message : "저장하지 못했습니다. 다시 시도해 주세요.";
      }
    });
  }

  function focusBack(el, fallback) {
    const target = el?.isConnected ? el : fallback;
    if (!target) return;
    try {
      if (target.getAttribute && !target.getAttribute("tabindex") && !["BUTTON", "A", "INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)) target.setAttribute("tabindex", "-1");
      target.focus?.({preventScroll: true});
    } catch {}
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
    if (current) {
      closeFloating(current);
      if (current._onDocClick) document.removeEventListener("click", current._onDocClick);
      if (current._onScrollClose) {
        document.removeEventListener("scroll", current._onScrollClose, true);
        window.removeEventListener("resize", current._onScrollClose);
      }
      if (current.flashTimer) clearTimeout(current.flashTimer);
      if (current._onKeydown) document.removeEventListener("keydown", current._onKeydown);
      if (current._onBodyClick) current.body?.removeEventListener("click", current._onBodyClick);
      current.entryBar?.remove();
      current.backdrop?.remove();
      current.rail?.remove();
      current.panel?.remove();
    }
    current = null;
  }

  function focusCard(view, index) {
    const card = view.cardsByIndex?.[index];
    if (!card) return;
    requestAnimationFrame(() => {
      if (!valid(view)) return;
      const scroller = view.entries;
      if (scroller) {
        const er = scroller.getBoundingClientRect();
        const cr = card.getBoundingClientRect();
        const target = scroller.scrollTop + (cr.top - er.top) - Math.max(0, (er.height - cr.height) / 2);
        scroller.scrollTo({top: Math.max(0, target), behavior: "smooth"});
      }
      for (const el of view.entries.querySelectorAll(".note-annotation-item--flash")) el.classList.remove("note-annotation-item--flash");
      card.classList.add("note-annotation-item--flash");
      if (view.flashTimer) clearTimeout(view.flashTimer);
      view.flashTimer = setTimeout(() => card.classList.remove("note-annotation-item--flash"), 2600);
      card.focus?.({preventScroll: true});
    });
  }

  function openRail(view, {invoker = null, focusIndex = null, focus = true} = {}) {
    if (!valid(view) || !view.rail) return;
    closeFloating(view);
    if (invoker) view.returnFocusTo = invoker;
    view.railOpen = true;
    openedNote = view.itemId;
    view.backdrop.hidden = false;
    view.rail.hidden = false;
    view.rail.classList.remove("is-open");
    view.backdrop.classList.remove("is-open");
    void view.rail.offsetWidth;
    view.rail.classList.add("is-open");
    view.backdrop.classList.add("is-open");
    view.entryButton?.setAttribute("aria-expanded", "true");
    if (focusIndex != null) focusCard(view, focusIndex);
    else if (focus) view.closeButton?.focus?.({preventScroll: true});
  }

  function closeRail(view, {returnFocus = true} = {}) {
    if (!valid(view)) return;
    closeFloating(view);
    view.railOpen = false;
    if (openedNote === view.itemId) openedNote = null;
    view.rail?.classList.remove("is-open");
    view.backdrop?.classList.remove("is-open");
    if (view.rail) view.rail.hidden = true;
    if (view.backdrop) view.backdrop.hidden = true;
    view.entryButton?.setAttribute("aria-expanded", "false");
    if (returnFocus) {
      const target = view.returnFocusTo;
      view.returnFocusTo = null;
      focusBack(target, view.entryButton);
    }
  }

  function caretRangeAt(x, y) {
    if (document.caretRangeFromPoint) return document.caretRangeFromPoint(x, y);
    if (document.caretPositionFromPoint) {
      const pos = document.caretPositionFromPoint(x, y);
      if (!pos) return null;
      const range = document.createRange();
      range.setStart(pos.offsetNode, pos.offset);
      range.collapse(true);
      return range;
    }
    return null;
  }

  function rangeContainsPoint(range, x, y) {
    const caret = caretRangeAt(x, y);
    if (caret?.startContainer) {
      try {
        if (range.comparePoint(caret.startContainer, caret.startOffset) === 0) return true;
      } catch {}
    }
    try {
      for (const rect of range.getClientRects()) {
        if (x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom) return true;
      }
    } catch {}
    return false;
  }

  function closeFloating(view, {returnFocus = false} = {}) {
    if (!view) return;
    const el = view.floatingEl;
    view.floatingEl = null;
    view._floatingEvent = null;
    if (view._onDocClick) document.removeEventListener("click", view._onDocClick);
    if (view._onScrollClose) {
      document.removeEventListener("scroll", view._onScrollClose, true);
      window.removeEventListener("resize", view._onScrollClose);
    }
    el?.remove();
    const target = view.floatingReturnFocusTo;
    view.floatingReturnFocusTo = null;
    if (returnFocus) focusBack(target, view.entryButton);
  }

  function highlightRect(range, event) {
    const rects = range.getClientRects ? [...range.getClientRects()] : [];
    const hit = event
      ? rects.find(rect => event.clientX >= rect.left && event.clientX <= rect.right && event.clientY >= rect.top && event.clientY <= rect.bottom)
      : null;
    return hit || rects[0] || range.getBoundingClientRect();
  }

  function placeFloating(el, rect) {
    const margin = 12;
    const gap = 8;
    const viewportWidth = window.innerWidth || document.documentElement.clientWidth;
    const viewportHeight = window.innerHeight || document.documentElement.clientHeight;
    const width = el.offsetWidth;
    const height = el.offsetHeight;
    const left = Math.max(margin, Math.min(rect.left, Math.max(margin, viewportWidth - margin - width)));
    let top = rect.bottom + gap;
    let placement = "below";
    if (top + height > viewportHeight - margin && rect.top - gap - height >= margin) {
      top = rect.top - gap - height;
      placement = "above";
    } else if (top + height > viewportHeight - margin) {
      top = Math.max(margin, viewportHeight - margin - height);
    }
    el.style.left = `${left}px`;
    el.style.top = `${top}px`;
    el.dataset.placement = placement;
  }

  function openFloating(view, el, hit, invoker, event) {
    closeFloating(view);
    view.floatingEl = el;
    view.floatingReturnFocusTo = invoker || null;
    view._floatingEvent = event || null;
    document.body.append(el);
    placeFloating(el, highlightRect(hit.range, event));
    document.addEventListener("click", view._onDocClick);
    document.addEventListener("scroll", view._onScrollClose, {capture: true, passive: true});
    window.addEventListener("resize", view._onScrollClose);
    try {
      el.focus?.({preventScroll: true});
    } catch {}
  }

  function buildMiniBar(view, record) {
    const bar = node("div", "", "note-annotations-mini-bar");
    bar.tabIndex = -1;
    bar.setAttribute("role", "dialog");
    bar.setAttribute("aria-label", "하이라이트");
    const status = node("p", "", "note-annotation-error");
    status.setAttribute("role", "status");
    const add = button("주석 추가", () => {
      closeFloating(view);
      openEditor(view, record);
    }, "btn btn-primary btn-sm");
    const remove = node("button", "하이라이트 삭제", "btn btn-ghost btn-sm note-annotations-mini-delete");
    remove.type = "button";
    remove.addEventListener("click", async () => {
      if (remove.disabled) return;
      remove.disabled = true;
      status.textContent = "삭제 중…";
      try {
        await deleteRecord(view, record);
        closeFloating(view);
      } catch (failure) {
        remove.disabled = false;
        status.textContent = failure?.hasServerMessage ? failure.message : "저장하지 못했습니다. 다시 시도해 주세요.";
      }
    });
    bar.append(add, remove, status);
    return bar;
  }

  function openMiniBar(view, hit, invoker, event) {
    openFloating(view, buildMiniBar(view, hit.record), hit, invoker, event);
  }

  function buildPopover(view, hit) {
    const popover = node("div", "", "note-annotations-popover");
    popover.tabIndex = -1;
    popover.setAttribute("role", "dialog");
    popover.setAttribute("aria-label", "주석");
    const card = buildCard(view, hit.record, {
      index: hit.index,
      range: hit.range,
      showDelete: true,
      onEdit: () => closeFloating(view),
      onSeek: () => closeFloating(view),
      onDelete: () => closeFloating(view),
    });
    const list = node("ul", "", "note-annotation-list");
    list.append(card);
    popover.append(list);
    return popover;
  }

  function openPopover(view, hit, invoker, event) {
    openFloating(view, buildPopover(view, hit), hit, invoker, event);
  }

  function onBodyClick(view, event) {
    if (!valid(view) || !view.ranges?.length || dialog?.open) return;
    if (event.target.closest?.("button, a, input, textarea, select, svg, .passage-visual, .inline-visual, .mermaid")) return;
    const selection = window.getSelection?.();
    if (selection && !selection.isCollapsed && selection.toString()) return;
    const hit = view.ranges.find(({range}) => rangeContainsPoint(range, event.clientX, event.clientY));
    if (!hit) return;
    const invoker = hit.range.startContainer.parentElement?.closest?.("p, li, h1, h2, h3, h4, h5, h6, blockquote, td, th, .turn-text") || hit.range.startContainer.parentElement || view.body;
    if (!hasComment(hit.record)) {
      openMiniBar(view, hit, invoker, event);
      return;
    }
    if (isNarrowViewport()) {
      openRail(view, {invoker, focusIndex: hit.index});
      return;
    }
    openPopover(view, hit, invoker, event);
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

  function buildCard(view, record, {index = null, range = null, showDelete = false, onEdit = null, onSeek = null, onDelete = null} = {}) {
    const card = node("li", "", "note-annotation-item");
    if (index != null) card.dataset.annotationIndex = String(index);
    if (record.id) card.dataset.annotationId = record.id;
    card.tabIndex = -1;
    const actions = node("div", "", "note-annotation-actions");
    const edit = button("편집", () => {
      onEdit?.();
      openEditor(view, record);
    }, "btn btn-ghost btn-sm");
    edit.setAttribute("aria-label", record.kind === "memo" ? "메모 편집" : "주석 편집");
    actions.append(edit);
    let deleteStatus = null;
    if (showDelete && record.id) {
      deleteStatus = node("p", "", "note-annotation-error");
      deleteStatus.setAttribute("role", "status");
      const remove = node("button", "삭제", "btn btn-ghost btn-sm note-annotation-delete");
      remove.type = "button";
      remove.setAttribute("aria-label", record.kind === "memo" ? "메모 삭제" : "주석 삭제");
      wireDeleteConfirmation(remove, deleteStatus, "삭제 확인", async () => {
        await deleteRecord(view, record);
        onDelete?.();
      });
      actions.append(remove);
    }
    if (record.kind === "underline") {
      card.append(node("blockquote", record.anchor.quote, "note-annotation-quote"));
      if (range) {
        actions.prepend(button("구절 보기", () => {
          const freshRange = findRange(textModel(view.body), record.anchor);
          if (freshRange) showRange(freshRange);
          onSeek?.();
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
    if (hasComment(record)) card.append(node("p", record.text, "note-annotation-text"));
    if (deleteStatus) card.append(deleteStatus);
    card.append(actions);
    return card;
  }

  function render(view) {
    if (!valid(view)) return;
    closeFloating(view);
    if (view.error) {
      view.ranges = [];
      view.cardsByIndex = [];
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
    view.label.textContent = entries.length ? `메모 ${entries.length}` : "메모";
    if (view.railTitle) view.railTitle.textContent = entries.length ? `메모 (${entries.length})` : "메모";
    view.entryButton?.setAttribute("aria-label", entries.length ? `메모 ${entries.length}개 보기` : "메모 보기");
    const model = entries.some(record => record.anchor) ? textModel(view.body) : null;
    const ranges = [];
    const hits = [];
    const cards = entries.map((record, index) => {
      let range = null;
      if (record.kind === "underline") {
        range = findRange(model, record.anchor);
        if (range) {
          ranges.push(range);
          hits.push({range, record, index});
        }
      }
      return buildCard(view, record, {index, range});
    });
    view.ranges = hits;
    view.cardsByIndex = cards;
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
    const railId = `note-annotations-rail-${++mountSeq}`;
    const entryBar = node("div", "", "note-annotations-entry-bar");
    const entryButton = node("button", "", "btn btn-ghost btn-sm note-annotations-entry-btn");
    entryButton.type = "button";
    entryButton.innerHTML = commentIcon;
    const label = node("span", "메모", "note-annotations-entry-label");
    entryButton.append(label);
    entryButton.setAttribute("aria-controls", railId);
    entryButton.setAttribute("aria-expanded", "false");
    entryButton.setAttribute("aria-haspopup", "dialog");
    entryButton.setAttribute("aria-label", "메모 보기");
    entryBar.append(entryButton);
    const entries = node("div", "", "note-annotation-entries note-annotations-rail-body");
    const backdrop = node("div", "", "note-annotations-backdrop");
    backdrop.hidden = true;
    const rail = node("aside", "", "note-annotations-rail");
    rail.id = railId;
    rail.hidden = true;
    rail.tabIndex = -1;
    rail.setAttribute("aria-label", "메모");
    const railHead = node("div", "", "note-annotations-rail-head");
    const railTitle = node("h2", "메모", "note-annotations-rail-title");
    const view = {body, itemId, viewKey, entryBar, entryButton, label, entries, backdrop, rail, railTitle,
      closeButton: null, request, toast, seek, records: [], revision: 0, ranges: [], cardsByIndex: [],
      railOpen: false, returnFocusTo: null, floatingEl: null, floatingReturnFocusTo: null, _floatingEvent: null,
      flashTimer: null, _onBodyClick: null, _onKeydown: null, _onDocClick: null, _onScrollClose: null,
      url: `/api/items/${encodeURIComponent(itemId)}/annotations`};
    const addButton = button("메모 추가", () => openEditor(view, {kind: "memo"}), "btn btn-primary btn-sm note-annotations-rail-add");
    const closeButton = button("×", () => closeRail(view), "btn btn-ghost btn-sm note-annotations-rail-close");
    closeButton.setAttribute("aria-label", "메모 닫기");
    view.closeButton = closeButton;
    railHead.append(railTitle, addButton, closeButton);
    rail.append(railHead, entries);
    current = view;
    entryButton.addEventListener("click", () => openRail(view, {invoker: entryButton}));
    backdrop.addEventListener("click", () => closeRail(view));
    view._onBodyClick = event => onBodyClick(view, event);
    body.addEventListener("click", view._onBodyClick);
    view._onDocClick = event => {
      if (!valid(view) || !view.floatingEl) return;
      if (event === view._floatingEvent) {
        view._floatingEvent = null;
        return;
      }
      if (view.floatingEl.contains(event.target)) return;
      closeFloating(view);
    };
    view._onScrollClose = () => {
      if (valid(view)) closeFloating(view);
    };
    view._onKeydown = event => {
      if (event.key !== "Escape" || !valid(view) || dialog?.open) return;
      if (view.floatingEl) {
        event.preventDefault();
        closeFloating(view, {returnFocus: true});
        return;
      }
      if (view.railOpen) closeRail(view);
    };
    document.addEventListener("keydown", view._onKeydown);
    body.before(entryBar);
    document.body.append(backdrop, rail);
    if (openedNote === itemId) openRail(view, {focus: false});
    load(view);
  }

  function openEditor(view, record) {
    if (!valid(view) || dialog?.open || document.querySelector("dialog[open]")) return;
    closeFloating(view);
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
    const save = node("button", "저장", "btn btn-primary btn-sm");
    save.type = "submit";
    const remove = record.id && record.text?.trim() ? node("button", "삭제", "btn btn-sm") : null;
    if (remove) {
      remove.type = "button";
      wireDeleteConfirmation(remove, error, "삭제 확인", () => send({action: "delete", id: record.id}));
    }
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
        const annotations = await postAnnotations(view, payload);
        if (valid(view)) {
          view.revision++;
          view.records = annotations;
          view.error = false;
          render(view);
          openRail(view, {focus: false});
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

  function anchorFor({itemId, viewKey, body, range}) {
    const view = current;
    if (!view || view.itemId !== itemId || view.viewKey !== viewKey || view.body !== body || !range) return null;
    const anchor = makeAnchor(textModel(body), range);
    if (!anchor) {
      view.toast?.("밑줄을 그을 구절을 4,000자 이내로 다시 선택해 주세요.");
      return null;
    }
    return {view, anchor};
  }

  function create(target) {
    const resolved = anchorFor(target);
    if (!resolved) return;
    openEditor(resolved.view, {kind: "underline", anchor: resolved.anchor});
  }

  async function createHighlight(target) {
    const resolved = anchorFor(target);
    if (!resolved) return;
    const {view, anchor} = resolved;
    try {
      const annotations = await postAnnotations(view, {
        action: "create", kind: "underline", view_key: view.viewKey, anchor, text: "",
      });
      if (!valid(view)) return;
      view.revision++;
      view.records = annotations;
      view.error = false;
      render(view);
    } catch (failure) {
      if (valid(view)) view.toast?.(failure.hasServerMessage ? failure.message : "저장하지 못했습니다. 다시 시도해 주세요.");
    }
  }

  return {mount, clear, create, createHighlight};
})();
