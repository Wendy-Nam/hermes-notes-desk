/* The library is another view of the same notes. No note copies or second editor. */
window.noteLibrary = (() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const icons = {
    book: 'M3 5q4-2 9 0 5-2 9 0v15q-5-2-9 0-5-2-9 0z M12 5v15',
    stack: 'M4 4v16M8 4v16M12 7v13M15 5l5 14',
    star: 'm12 3 2.9 5.8 6.4 1-4.7 4.5 1.1 6.4-5.7-3-5.7 3 1.1-6.4-4.7-4.5 6.4-1z',
    inbox: 'M3 13 6 5h12l3 8v6H3z M3 13h5l1.5 2h5l1.5-2h5',
    folder: 'M3 20V5h7l2 3h9v12z',
    plus: 'M5 12h14M12 5v14',
    filter: 'M3 7h3m4 0h11M3 17h11m4 0h3M6 4v6h4V4zM14 14v6h4v-6z',
    menu: 'M3 6h18M3 12h18M3 18h18',
    search: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0zm-2 5 6 6',
    back: 'M4 12h16M11 5l-7 7 7 7',
    close: 'M6 6l12 12M18 6 6 18',
    spark: 'M10 4q0 8 8 8-8 0-8 8 0-8-8-8 8 0 8-8M18 2v6M15 5h6',
    settings: 'M3 6h18M3 12h18M3 18h18M8 4v4m8 2v4m-8 2v4',
    panel: 'M3 4h18v16H3z M9 4v16',
    more: 'M5 12h.5M12 12h.5M19 12h.5',
    arrow: 'M6 10l6 6 6-6',
    sort: 'M8 3v18m-4-4 4 4 4-4M16 4h5m-5 5h4m-4 5h2',
    clock: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0zM12 7v5l3 2',
  };
  const svg = (k) =>
    `<svg class="ico n-${k}" aria-hidden="true" viewBox="0 0 24 24"><path d="${icons[k]}"/></svg>`;
  const esc = (s) => escapeHtml(String(s ?? ''));
  const btn = (action, text, icon = '', cls = '', title = '') =>
    `<button type="button" data-lib="${action}" class="${cls}" ${title ? `title="${esc(title)}" aria-label="${esc(title)}"` : ''}>${icon ? svg(icon) : ''}${esc(text)}</button>`;
  const box = document.createElement('section'),
    dialog = document.createElement('dialog');
  box.id = 'libraryDesk';
  box.hidden = true;
  box.setAttribute('aria-label', '노트 목록');
  dialog.id = 'libraryDialog';
  dialog.setAttribute('aria-labelledby', 'libHeading');
  let scope = 'all',
    kind = '',
    type = '',
    provider = '',
    audio = false,
    sort = 'new',
    selecting = false,
    preview = false;
  let records = [],
    matches = null,
    projects = [],
    favorites = new Set(),
    recent = [],
    selected = new Set();
  let loaded = false,
    available = false,
    connecting = false,
    loading = false,
    busy = false,
    loadError = '',
    deferred,
    libraryRequest = 0,
    organizeRequest = 0,
    searchRequest = 0;
  let visible = 48,
    lastRead = null,
    lastAnswer,
    syncing = false,
    warming = false;
  const project = () => projects.find((p) => p.id === scope);
  const scopeName = () =>
    ({ all: '전체 노트', star: '즐겨찾기', loose: '미분류', recent: '최근 본 노트' })[scope] ||
    project()?.name ||
    '전체 노트';
  const current = () =>
    state.currentId && state.detail && !state.deletedItemIds.has(state.currentId) ? state.currentId : null;
  const noteTitle = (r) => (r ? listTitle(r) || '제목 없는 노트' : '제목 없는 노트');
  const source = (r) =>
    r.plaud_id || r.source_type === 'plaud'
      ? 'PLAUD'
      : meetingSourceName(r.source_type) ||
        (r.source_category === 'google_meet'
          ? 'Google Meet'
          : r.kind === 'study'
            ? MATERIAL_TYPES[r.source_category] || '자료'
            : '녹음');
  const category = (r) =>
    r.kind === 'study' ? MATERIAL_TYPES[r.source_category] || '자료' : CAT_NAMES[r.category] || '기타';
  const selectable = () => records.filter((r) => !state.deletedItemIds.has(r.id));
  function scoped() {
    const all = selectable();
    if (scope === 'all') return all;
    if (scope === 'star') return all.filter((r) => favorites.has(r.id));
    if (scope === 'recent') return recent.map((id) => all.find((r) => r.id === id)).filter(Boolean);
    const keys = new Set(scope === 'loose' ? projects.flatMap((p) => p.ids) : project()?.ids || []);
    return all.filter((r) => keys.has(r.id) !== (scope === 'loose'));
  }
  function results() {
    const rows = scoped().filter(
      (r) =>
        (!matches || matches.has(r.id)) &&
        (!kind || kind === r.kind) &&
        (!type || type === (r.kind === 'study' ? r.source_category : r.category)) &&
        (!provider || source(r) === provider) &&
        (!audio || r.has_audio),
    );
    if (sort === 'old') rows.reverse();
    if (sort === 'abc') rows.sort((a, b) => noteTitle(a).localeCompare(noteTitle(b), 'ko', { numeric: true }));
    return rows;
  }
  function setOrganizer(data) {
    projects = data.projects;
    favorites = new Set(data.favorites);
    available = true;
    if (!project() && !['all', 'loose', 'recent', 'star'].includes(scope)) {
      scope = 'all';
      endSelect();
    }
    renderNav();
    draw();
    readerTools();
  }
  async function refreshProjects() {
    if (busy || !readingLayout.active()) return;
    const seq = ++organizeRequest;
    connecting = true;
    try {
      const data = await reqJson('/api/organizer');
      if (seq === organizeRequest) {
        connecting = false;
        setOrganizer(data);
      }
    } catch (e) {
      if (seq !== organizeRequest) return;
      connecting = false;
      available = false;
      renderNav();
      draw();
      readerTools();
    }
  }
  async function change(payload, done) {
    if (busy) return;
    busy = true;
    connecting = false;
    ++organizeRequest;
    const form = dialog.querySelector('form');
    if (form) form.setAttribute('aria-busy', 'true');
    try {
      const data = await postJson('/api/organizer', payload);
      setOrganizer(data);
      if (done) done(data);
    } catch (e) {
      if (dialog.open && $('libError')) $('libError').textContent = e.message;
      else toast(e.message);
      if (e.status === 409) setTimeout(refreshProjects, 0);
    } finally {
      busy = false;
      form?.removeAttribute('aria-busy');
    }
  }
  async function refresh() {
    const seq = ++libraryRequest;
    loading = true;
    loadError = '';
    if (!loaded) draw();
    try {
      const data = await reqJson('/api/items?library=1');
      if (seq !== libraryRequest) return;
      records = data.items;
      loaded = true;
      const ids = new Set(selectable().map((r) => r.id));
      selected = new Set([...selected].filter((id) => ids.has(id)));
    } catch (e) {
      if (seq === libraryRequest) loadError = '노트를 불러오지 못했어요.';
    } finally {
      if (seq === libraryRequest) {
        loading = false;
        draw();
      }
    }
  }
  function search() {
    clearTimeout(deferred);
    const q = $('libSearch').value.trim(),
      seq = ++searchRequest;
    if (!q) {
      matches = null;
      syncing = false;
      if (loaded) loadError = '';
      resetRows();
      return;
    }
    syncing = true;
    draw();
    deferred = setTimeout(async () => {
      try {
        const data = await reqJson('/api/items?q=' + encodeURIComponent(q));
        if (seq !== searchRequest) return;
        matches = new Map(data.items.map((r) => [r.id, r]));
        loadError = '';
      } catch (_) {
        if (seq === searchRequest) {
          matches = new Map();
          loadError = '검색에 실패했어요.';
        }
      } finally {
        if (seq === searchRequest) {
          syncing = false;
          resetRows();
        }
      }
    }, 240);
  }
  function endSelect() {
    selected.clear();
    selecting = false;
  }
  function clearFilters() {
    ++searchRequest;
    clearTimeout(deferred);
    matches = null;
    syncing = false;
    kind = type = provider = '';
    audio = false;
    $('libSearch').value = '';
    if (loaded) loadError = '';
  }
  function visit(key) {
    endSelect();
    clearFilters();
    scope = key;
    sort = 'new';
    renderNav();
    resetRows();
    if (box.classList.contains('drawer')) drawer(false);
  }
  function renderNav() {
    if (!box.isConnected) return;
    const link = (k, name, glyph) =>
      `<button type="button" data-lib="scope" data-scope="${esc(k)}" ${scope === k ? 'aria-current="page"' : ''}>${svg(glyph)}<span>${esc(name)}</span></button>`;
    $('libNav').innerHTML =
      link('all', '전체 노트', 'stack') +
      link('star', '즐겨찾기', 'star') +
      link('loose', '미분류', 'inbox') +
      `<div class="lb-section">프로젝트${available && projects.length ? btn('new', '', 'plus', 'lb-icon', '새 프로젝트') : ''}</div>` +
      (!available
        ? connecting
          ? ''
          : btn('reload', '분류 다시 연결')
        : projects.map((p) => link(p.id, p.name, 'folder')).join('') ||
          btn('new', '첫 프로젝트 만들기', '', 'lb-empty-link')) +
      (recent.length ? `<div class="lb-recent">${link('recent', '최근 본 노트', 'clock')}</div>` : '');
  }
  function resetRows() {
    visible = 48;
    $('libScroll').scrollTop = 0;
    draw();
  }
  function rowHtml(r) {
    const id = esc(r.id),
      checked = selected.has(r.id),
      fav = favorites.has(r.id),
      title = noteTitle(r);
    const snip = matches?.get(r.id) || r;
    const detail = (snip.view_snip || snip.raw_snip || r.series || category(r)).replace(/<\/?mark>/g, '');
    const date = (r.recorded_at || '').slice(0, 10).replace(/-/g, '.');
    return `<div class="lb-row ${selecting ? 'picking' : ''}" data-row="${id}" ${selecting ? '' : 'draggable="true"'}>
      ${selecting ? `<input type="checkbox" data-lib="pick" aria-label="${esc(title)} 선택" ${checked ? 'checked' : ''}>` : ''}
      <button type="button" class="lb-open" data-lib="open" title="${esc(title)}">
        <span class="lb-name"><strong>${esc(title)}</strong>${preview || matches ? `<small>${esc(detail)}</small>` : ''}</span>
        <span class="lb-source">${esc(source(r))}</span><time>${esc(date)}</time></button>
      ${selecting ? '' : `<button type="button" data-lib="star" class="lb-icon lb-star" aria-label="${esc(title)} 즐겨찾기" aria-pressed="${fav}" ${available ? '' : 'disabled'}>${svg('star')}</button>${btn('noteMenu', '', 'more', 'lb-icon', '노트 더보기')}`}
    </div>`;
  }
  function draw() {
    if (box.hidden) return;
    const total = scoped().length,
      rows = results();
    $('libTitle').textContent = scopeName();
    $('libProjectMenu').hidden = !project();
    $('libAsk').hidden = !total || selecting || syncing || !rows.length || !!loadError;
    const askTitle = project() && total === rows.length ? '프로젝트에 질문' : '질문';
    $('libAsk').innerHTML = svg('spark') + '<span>' + askTitle + '</span>';
    $('libAsk').setAttribute('aria-label', askTitle + ' · ' + rows.length + '개 노트');
    $('libAsk').title = askTitle;
    $('libResume').hidden = !current() || selecting;
    $('libFilter').setAttribute(
      'aria-pressed',
      String(!!(provider || type || audio || sort !== 'new' || preview)),
    );
    $('libTabs').innerHTML = [
      ['', '전체'],
      ['transcript', '회의·녹음'],
      ['study', '자료'],
    ]
      .map(
        ([k, t]) =>
          `<button type="button" data-lib="kind" data-kind="${k}" aria-pressed="${k === kind}">${t}</button>`,
      )
      .join('');
    $('libChoose').textContent = selecting ? '취소' : '선택';
    $('libChoose').disabled = !selecting && !rows.length;
    const tags = [
      provider,
      type && (kind === 'study' ? MATERIAL_TYPES[type] : CAT_NAMES[type]),
      audio && '재생 가능',
    ].filter(Boolean);
    $('libTags').innerHTML = tags.length
      ? btn('clearExtra', tags.join(' · '), 'close', 'lb-hint', '세부 조건 해제')
      : '';
    $('libTotal').textContent = syncing ? '검색 중…' : `노트 ${rows.length}`;
    $('libOrder').textContent =
      sort === 'new' ? (scope === 'recent' ? '열람순' : '최신순 ↓') : sort === 'abc' ? '제목순' : '오래된순 ↑';
    $('libFeedback').innerHTML = loadError ? esc(loadError) + btn('reload', '다시 시도') : '';
    if (!connecting && !available && loaded && !loadError)
      $('libFeedback').innerHTML = '프로젝트와 즐겨찾기를 불러오지 못했어요.' + btn('reload', '다시 시도');
    const empty =
      loading && !loaded
        ? '노트 불러오는 중…'
        : syncing
          ? '검색 중…'
          : total
            ? '조건에 맞는 노트가 없어요.'
            : scope === 'star'
              ? '별표를 누른 노트가 여기에 모여요.'
              : scope === 'loose'
                ? '분류할 노트가 없어요.'
                : project()
                  ? '아직 담은 노트가 없어요.'
                  : '아직 노트가 없어요.';
    const next =
      loadError || !loaded || syncing
        ? ''
        : total
          ? btn('reset', '검색 조건 지우기')
          : project() || scope !== 'all'
            ? btn('all', '전체 노트에서 찾기')
            : btn('ingest', '첫 노트 추가', 'plus');
    $('libRows').innerHTML = rows.length
      ? rows.slice(0, visible).map(rowHtml).join('') +
        (rows.length > visible ? btn('more', '더 보기', '', 'lb-next') : '')
      : `<div class="lb-blank">${esc(empty)}${next}</div>`;
    $('libBatch').hidden = !selecting;
    if (selecting) {
      const n = selected.size;
      $('libBatch').innerHTML =
        btn('selectAll', rows.length && rows.every((r) => selected.has(r.id)) ? '선택 해제' : '결과 전체') +
        `<b>${n}개 선택</b>` +
        (n
          ? btn('organize', '담기', 'folder') +
            btn('ask', '함께 질문') +
            (n > 1 ? btn('rollup', '통합 노트', '', 'lb-primary') : '')
          : '');
    }
  }
  function drawer(show) {
    const narrow = matchMedia('(max-width:760px)').matches;
    box.classList.toggle('drawer', narrow && show);
    box.classList.toggle('compact', !narrow && !show);
    $('libRail').inert = narrow ? !show : !show;
    $('libStage').inert = narrow && show;
    if (narrow && show) $('libRail').querySelector('button').focus();
  }
  function readerTools() {
    if (!$('libBack')) return;
    const id = current();
    $('libBack').querySelector('span').textContent = scopeName();
    $('libBack').title = '목록으로 · ' + scopeName();
    $('libReaderStar').hidden = $('libReaderFolder').hidden = !id || !available;
    $('libReaderStar').setAttribute('aria-pressed', String(favorites.has(id)));
    $('libReaderFolder').title =
      projects
        .filter((p) => p.ids.includes(id))
        .map((p) => p.name)
        .join(' · ') || '프로젝트에 담기';
    if (id && id !== recent[0]) recent = [id, ...recent.filter((i) => i !== id)].slice(0, 20);
  }
  function hide() {
    if (box.hidden) return;
    box.hidden = true;
    $('appRoot').inert = false;
    drawer(false);
    document.documentElement.classList.remove('library-open');
  }
  function leaveToReader() {
    hide();
    readerTools();
    if (lastRead?.id === current())
      requestAnimationFrame(() => {
        $('readerWrap').scrollTop = lastRead.scroll;
      });
    $('libBack').focus({ preventScroll: true });
  }
  function openDesk() {
    if (!readingLayout.active() || !box.hidden) return;
    if (state.chatOpen) toggleChat(false);
    closeToolsMenu();
    closeMobileSidebar();
    lastRead = current() ? { id: current(), scroll: $('readerWrap').scrollTop } : null;
    $('libResume').hidden = !lastRead;
    $('libResume').textContent = lastRead ? (state.editMode ? '편집 계속' : '이어서 읽기') : '';
    $('libResume').title = lastRead ? noteTitle(state.detail.meta) : '';
    box.hidden = false;
    $('appRoot').inert = true;
    document.documentElement.classList.add('library-open');
    drawer(innerWidth > 760);
    renderNav();
    draw();
    if (!connecting) refreshProjects();
    refresh();
    $('libTitle').focus({ preventScroll: true });
    if (lastRead) {
      const el = [...$('libRows').children].find((n) => n.dataset.row === lastRead.id);
      el?.querySelector('button')?.focus({ preventScroll: true });
    }
  }
  function switchLayout(on) {
    if (!on) {
      hide();
      if (!state.detail && !state.openingItemId && !state.items.length)
        switchNav('transcript', null, null, true);
    } else if (box.isConnected) {
      readerTools();
      refreshProjects();
    }
  }
  async function read(id, view) {
    if (!id || state.deletedItemIds.has(id) || state.openingItemId) return;
    if (current() === id && !view) {
      leaveToReader();
      return;
    }
    const ok = await openItem(id, view);
    if (ok) {
      hide();
      readerTools();
      $('libBack').focus({ preventScroll: true });
    } else if (ok === false && !current()) {
      hide();
      readerTools();
    }
  }
  // Each dialog captures its own scope. A refresh in a second tab must not change
  // the set of notes being sent, or promote an empty selection to a global query.
  function modal(title, content, accept = '', submit, alert = false) {
    dialog.innerHTML = `<form><header><h2 id="libHeading">${esc(title)}</h2>${btn('close', '', 'close', 'lb-icon', '닫기')}</header>
      <div class="lb-body">${content}</div><p id="libError" role="alert"></p>
      ${accept ? `<footer>${btn('close', '취소')}<button class="lb-primary ${alert ? 'lb-danger' : ''}" type="submit">${esc(accept)}</button></footer>` : ''}</form>`;
    const form = dialog.firstElementChild;
    form.onsubmit = async (e) => {
      e.preventDefault();
      if (!busy && submit) await submit(new FormData(form));
    };
    if (!dialog.open) dialog.showModal();
    (dialog.querySelector('[autofocus]') || dialog.querySelector('header button')).focus();
  }
  function organize(ids) {
    if (!ids.length || !available) return toast('분류를 다시 연결해 주세요.');
    const rows = projects.map((p) => ({ p, n: ids.filter((id) => p.ids.includes(id)).length }));
    modal(
      ids.length === 1 ? '프로젝트에 담기' : `${ids.length}개 노트 담기`,
      rows
        .map(
          ({ p, n }) =>
            `<label class="lb-option"><input type="checkbox" name="project" value="${p.id}" ${n === ids.length ? 'checked' : ''}><span>${esc(p.name)}</span>${n && n !== ids.length ? `<small>${n}개 포함</small>` : ''}</label>`,
        )
        .join('') +
        btn('newWithNotes', '새 프로젝트', 'plus', 'lb-action') +
        '<small>체크를 풀면 프로젝트에서만 빠져요.</small>',
      rows.length ? '저장' : '',
      () => {
        const add = [],
          remove = [];
        dialog.querySelectorAll('input[name=project]').forEach((c, i) => {
          if (c.indeterminate) return;
          if (c.checked && rows[i].n !== ids.length) add.push(c.value);
          if (!c.checked && rows[i].n) remove.push(c.value);
        });
        if (!add.length && !remove.length) return dialog.close();
        change({ action: 'move-links', ids, add, remove }, () => {
          dialog.close();
          endSelect();
          draw();
          toast('프로젝트를 정리했어요.');
        });
      },
    );
    dialog.querySelectorAll('input[name=project]').forEach((c, i) => {
      c.indeterminate = !!rows[i].n && rows[i].n !== ids.length;
    });
    dialog.querySelector('[data-lib=newWithNotes]').onclick = () => editProject(null, ids);
  }
  function editProject(p = null, ids = []) {
    modal(
      p ? '프로젝트 이름 변경' : '새 프로젝트',
      `<label class="lb-input">이름<input name="name" autofocus maxlength="80" required value="${esc(p?.name || '')}" placeholder="프로젝트 이름"></label>`,
      p ? '변경' : ids.length ? '만들고 담기' : '만들기',
      (data) => {
        const name = data.get('name').trim();
        if (!name) return ($('libError').textContent = '이름을 입력해 주세요.');
        change(
          p ? { action: 'rename', name, project: p.id, rev: p.rev } : { action: 'create', name, ids },
          (result) => {
            dialog.close();
            if (!ids.length && !p) visit(result.created);
            if (ids.length) {
              endSelect();
              draw();
              toast(`‘${name}’에 담았어요.`);
            }
          },
        );
      },
    );
  }
  function projectMenu() {
    const p = project();
    if (!p) return;
    modal(
      p.name,
      btn('attach', '기존 노트 담기', 'plus', 'lb-action') +
        btn('rename', '이름 변경', '', 'lb-action') +
        btn('delete', '프로젝트 삭제', '', 'lb-action lb-warn'),
    );
    dialog.querySelector('[data-lib=rename]').onclick = () => editProject(p);
    dialog.querySelector('[data-lib=attach]').onclick = () => pickExisting(p);
    dialog.querySelector('[data-lib=delete]').onclick = () =>
      modal(
        '프로젝트 삭제',
        `<p>‘${esc(p.name)}’ 분류만 지웁니다. 원본 노트와 다른 프로젝트는 그대로 남아요.</p>`,
        '프로젝트 삭제',
        () =>
          change({ action: 'delete', project: p.id, rev: p.rev }, () => {
            dialog.close();
            visit('all');
          }),
        true,
      );
  }
  function pickExisting(p) {
    const items = selectable().filter((r) => !p.ids.includes(r.id));
    modal(
      `${p.name}에 담기`,
      items.length
        ? `<input id="libPickerSearch" type="search" autofocus placeholder="제목 검색" aria-label="담을 노트 검색">` +
            items
              .map(
                (r) =>
                  `<label class="lb-option"><input type="checkbox" value="${esc(r.id)}" name="pick"><span>${esc(noteTitle(r))}</span><small>${esc(source(r))}</small></label>`,
              )
              .join('')
        : '추가할 노트가 없어요.',
      items.length ? '담기' : '',
      (form) => {
        const ids = form.getAll('pick');
        if (!ids.length) return ($('libError').textContent = '노트를 먼저 선택하세요.');
        change({ action: 'move-links', ids, add: [p.id] }, () => {
          dialog.close();
          clearFilters();
          resetRows();
        });
      },
    );
    if ($('libPickerSearch'))
      $('libPickerSearch').oninput = (e) =>
        dialog.querySelectorAll('.lb-option').forEach((n, i) => {
          n.hidden = !noteTitle(items[i]).toLowerCase().includes(e.target.value.toLowerCase().trim());
        });
  }
  function noteMenu(r) {
    modal(
      noteTitle(r),
      btn('connect', '프로젝트에 담기', 'folder', 'lb-action') +
        (project() ? btn('remove', '이 프로젝트에서 빼기', '', 'lb-action') : '') +
        btn('favorite', favorites.has(r.id) ? '즐겨찾기 해제' : '즐겨찾기', 'star', 'lb-action mobile-star') +
        btn('deleteOriginal', '원본 노트 삭제', '', 'lb-action lb-warn'),
    );
    dialog.querySelector('[data-lib=connect]').onclick = () => organize([r.id]);
    dialog.querySelector('[data-lib=favorite]').onclick = () => {
      dialog.close();
      favorite(r.id);
    };
    const p = project();
    if (p)
      dialog.querySelector('[data-lib=remove]').onclick = () =>
        change({ action: 'move-links', ids: [r.id], remove: [p.id] }, () => dialog.close());
    dialog.querySelector('[data-lib=deleteOriginal]').onclick = () => {
      if (current() === r.id && !confirmLeaveInlineEdit()) return;
      dialog.close();
      noteDeleteId = r.id;
      deleteStatus('');
      $('noteDeleteMessage').textContent = `‘${noteTitle(r)}’ 원본을 삭제할까요? 다른 프로젝트에서도 사라져요.`;
      noteDeleteDialog.returnValue = '';
      noteDeleteDialog.showModal();
      noteDeleteCancel.focus();
    };
  }
  function favorite(id) {
    if (id) change({ action: 'favorite', ids: [id], on: !favorites.has(id) });
  }
  function filters() {
    const opts = (arr, value) =>
      arr
        .map(([k, t]) => `<option value="${esc(k)}" ${k === value ? 'selected' : ''}>${esc(t)}</option>`)
        .join('');
    const names = [
      ...new Set(
        scoped()
          .filter((r) => !kind || r.kind === kind)
          .map(source),
      ),
    ];
    const types = kind ? [kind] : ['transcript', 'study'];
    modal(
      '필터 및 보기',
      `<label class="lb-input">출처<select name="provider"><option value="">전체</option>${opts(
        names.map((n) => [n, n]),
        provider,
      )}</select></label>
      <label class="lb-input">분류<select name="type"><option value="">전체</option>${types
        .map(
          (k) =>
            `<optgroup label="${k === 'study' ? '자료' : '회의·녹음'}">${opts(
              libraryFilters[k].options.map(([a, b]) => [k + ':' + a, b]),
              kind + ':' + type,
            )}</optgroup>`,
        )
        .join('')}</select></label>
      <label class="lb-input">정렬<select name="sort">${opts(
        [
          ['new', '최신순'],
          ['old', '오래된순'],
          ['abc', '제목순'],
        ],
        sort,
      )}</select></label>
      <label class="lb-option"><input name="audio" type="checkbox" ${audio ? 'checked' : ''}>재생 가능한 녹음만</label>
      <label class="lb-option"><input name="preview" type="checkbox" ${preview ? 'checked' : ''}>내용 미리보기</label>`,
      '적용',
      (data) => {
        const pair = data.get('type').split(':');
        if (pair[0]) kind = pair[0];
        type = pair[1] || '';
        provider = data.get('provider');
        sort = data.get('sort');
        audio = data.has('audio');
        preview = data.has('preview');
        dialog.close();
        resetRows();
      },
    );
  }
  function ask() {
    const ids = selecting ? [...selected] : results().map((r) => r.id);
    if (!ids.length || syncing || loadError) return;
    const label =
      (selecting ? '직접 고른 노트' : scopeName() + (ids.length !== scoped().length ? ' 검색 결과' : '')) +
      ' · ' +
      ids.length +
      '개';
    const key = JSON.stringify([...ids].sort());
    modal(
      '함께 질문',
      `<details><summary>${esc(label)}</summary>${records
        .filter((r) => ids.includes(r.id))
        .map((r) => `<p>${esc(noteTitle(r))}</p>`)
        .join('')}</details>
      <section id="libReply" aria-live="polite"></section><label class="lb-input"><input name="question" autocomplete="off" required autofocus placeholder="이 노트들에서 무엇을 찾을까요?" aria-label="질문"></label>`,
      '질문하기',
      async (data) => {
        const text = data.get('question').trim(),
          pane = $('libReply');
        if (!text || !ids.length || ids.some((id) => state.deletedItemIds.has(id)) || !pane) return;
        const send = dialog.querySelector('button[type=submit]');
        if (send.disabled) return;
        send.disabled = true;
        pane.textContent = '선택한 노트에서 근거를 찾고 있어요…';
        try {
          const answer = await postJson('/api/rag/ask', { item_ids: ids, question: text });
          if (!pane.isConnected) return;
          lastAnswer = { key, text, answer };
          renderAnswer(pane, lastAnswer);
        } catch (e) {
          pane.textContent = '답변을 가져오지 못했어요. ' + e.message;
        } finally {
          send.disabled = false;
        }
      },
    );
    if (lastAnswer?.key === key) renderAnswer($('libReply'), lastAnswer);
    function renderAnswer(pane, { text, answer }) {
      pane.innerHTML = `<h3>${esc(text)}</h3><p>${esc(answer.answer)}</p>`;
      for (const c of answer.citations || []) {
        if (!ids.includes(c.item_id)) continue;
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'lb-action';
        b.textContent = `[${c.num}] ${c.title} ${c.timestamp || ''}`;
        b.title = c.snippet || '';
        b.onclick = () => {
          dialog.close();
          openCitationSource(c);
        };
        pane.append(b);
      }
    }
  }
  function rollup() {
    const ids = [...selected];
    if (!ids.length) return;
    const title = project()?.name || noteTitle(records.find((r) => r.id === ids[0]));
    modal(
      '통합 노트',
      `<label class="lb-input">${ids.length}개 노트로 새 자료 만들기<input name="title" autofocus required maxlength="160" value="${esc(title + ' 정리')}"></label>`,
      '만들기',
      async (data) => {
        const title = data.get('title').trim();
        if (!title || warming) return;
        warming = true;
        dialog.close();
        try {
          await createRollup(ids, title);
          endSelect();
          draw();
        } catch (e) {
          toast('통합 노트를 만들지 못했어요. ' + e.message, 6000);
        } finally {
          warming = false;
        }
      },
    );
  }
  function onAction(e) {
    const trigger = e.target.closest('[data-lib]');
    if (!trigger) return;
    const a = trigger.dataset.lib,
      id = trigger.closest('[data-row]')?.dataset.row;
    switch (a) {
      case 'close':
        if (!busy) dialog.close();
        break;
      case 'scope':
        visit(trigger.dataset.scope);
        break;
      case 'all':
        if (project()) pickExisting(project());
        else visit('all');
        break;
      case 'kind':
        kind = trigger.dataset.kind;
        provider = type = '';
        audio = false;
        resetRows();
        break;
      case 'filters':
        filters();
        break;
      case 'clearExtra':
        provider = type = '';
        audio = false;
        resetRows();
        break;
      case 'reset':
        clearFilters();
        resetRows();
        break;
      case 'projectMenu':
        projectMenu();
        break;
      case 'new':
        editProject();
        break;
      case 'noteMenu':
        noteMenu(records.find((r) => r.id === id));
        break;
      case 'star':
        favorite(id || current());
        break;
      case 'open':
        if (!selecting) {
          read(id);
          break;
        }
      // fall through: tapping anywhere on a row toggles selection in pick mode.
      case 'pick':
        selected.has(id) ? selected.delete(id) : selected.add(id);
        draw();
        break;
      case 'selectAll': {
        const ids = results().map((r) => r.id),
          remove = ids.every((i) => selected.has(i));
        ids.forEach((i) => (remove ? selected.delete(i) : selected.add(i)));
        draw();
        break;
      }
      case 'choose':
        if (selecting) endSelect();
        else selecting = true;
        draw();
        break;
      case 'organize':
        organize([...selected]);
        break;
      case 'readerFolder':
        organize([current()]);
        break;
      case 'more':
        visible += 48;
        draw();
        break;
      case 'order':
        sort = sort === 'new' ? 'old' : 'new';
        resetRows();
        break;
      case 'back':
        openDesk();
        break;
      case 'resume':
        if (current()) leaveToReader();
        break;
      case 'expand':
        drawer(true);
        break;
      case 'collapse':
        drawer(false);
        break;
      case 'reload':
        loadError = '';
        refreshProjects();
        refresh();
        search();
        break;
      case 'ingest':
        openIngestModal(liveRecorder?.isRecording() ? 'record' : kind === 'transcript' ? 'audio' : 'file');
        break;
      case 'settings':
        if (box.classList.contains('drawer')) drawer(false);
        openSettings();
        break;
      case 'options':
        modal(
          '보기 및 연결',
          btn('classic', '기존 화면으로 전환', '', 'lb-action') +
            (document.querySelector('.nd-remember').hidden
              ? ''
              : btn('remember', '집중 읽기를 기본으로 설정', '', 'lb-action')) +
            btn('pair', '모바일 앱 연결', '', 'lb-action'),
        );
        break;
      case 'classic':
      case 'remember':
        dialog.close();
        document.querySelector(a === 'classic' ? '.nd-exit' : '.nd-remember').click();
        break;
      case 'pair':
        dialog.close();
        $('openAndroid').click();
        break;
      case 'readStar':
        favorite(current());
        break;
      case 'rollup':
        rollup();
        break;
      case 'ask':
        ask();
        break;
    }
  }
  function init() {
    const control = (id, action, text, icon = '', cls = '', label = '') =>
      btn(action, text, icon, cls, label).replace('<button ', `<button id="${id}" `);
    box.innerHTML = `<aside id="libRail">
        <header><strong>${svg('book')}Notes Desk</strong>${btn('collapse', '', 'panel', 'lb-icon', '탐색 접기')}</header>
        <nav id="libNav" aria-label="노트 탐색"></nav>
        <footer>${btn('settings', '설정', 'settings')}${btn('options', '', 'more', 'lb-icon', '보기 및 연결')}</footer>
      </aside><button type="button" class="lb-shade" data-lib="collapse" aria-label="탐색 닫기"></button>
      <main id="libStage">
        <header class="lb-top">${btn('expand', '', 'menu', 'lb-icon', '탐색 열기')}
          <h1 id="libTitle" tabindex="-1">전체 노트</h1>${control('libProjectMenu', 'projectMenu', '', 'more', 'lb-icon', '프로젝트 관리')}
          <span class="lb-gap"></span>${control('libAsk', 'ask', '질문', 'spark')}${btn('ingest', '추가', 'plus', 'lb-primary', '새 노트 추가')}</header>
        <div class="lb-search"><label>${svg('search')}<input type="search" id="libSearch" placeholder="제목이나 본문 검색" aria-label="제목이나 본문 검색"></label>${control('libFilter', 'filters', '필터', 'filter', '', '필터 및 보기')}</div>
        <div class="lb-switch"><div id="libTabs" role="group" aria-label="자료 유형"></div>${control('libChoose', 'choose', '선택')}</div>
        <div id="libFeedback" role="status"></div>
        <div class="lb-caption"><span id="libTotal" aria-live="polite"></span><div id="libTags"></div><span class="lb-gap"></span>${control('libResume', 'resume', '이어서 읽기')}${control('libOrder', 'order', '최신순 ↓')}</div>
        <section id="libScroll" aria-label="검색 결과"><div id="libRows"></div></section>
        <footer id="libBatch" hidden></footer>
      </main>`;
    document.body.append(box, dialog);
    const strip = $('readingStrip');
    strip.insertAdjacentHTML('afterbegin', control('libBack', 'back', '', 'back', '', '목록으로'));
    $('libBack').insertAdjacentHTML('beforeend', '<span>전체 노트</span>');
    strip
      .querySelector('.nd-space')
      .insertAdjacentHTML(
        'afterend',
        control('libReaderStar', 'readStar', '', 'star', 'lb-icon', '즐겨찾기') +
          control('libReaderFolder', 'readerFolder', '', 'folder', 'lb-icon', '프로젝트에 담기'),
      );
    document.documentElement.classList.add('has-library');
    for (const n of [box, dialog, strip]) n.addEventListener('click', onAction);
    dialog.oncancel = (e) => {
      if (busy) e.preventDefault();
    };
    const input = $('libSearch');
    input.oninput = (e) => {
      if (!e.isComposing) search();
    };
    input.oncompositionend = search;
    const narrow = matchMedia('(max-width:760px)');
    narrow.addEventListener('change', () => drawer(!narrow.matches));
    let dragging = '';
    box.ondragstart = (e) => {
      const id = e.target.closest('[data-row]')?.dataset.row;
      if (!id || selecting || !available) return;
      dragging = id;
      e.dataTransfer.effectAllowed = 'copy';
      e.dataTransfer.setData('text/plain', id);
    };
    const dragTarget = (e) => {
      const n = e.target.closest('[data-scope]');
      return dragging && n && projects.some((p) => p.id === n.dataset.scope) ? n : null;
    };
    box.ondragover = (e) => {
      const n = dragTarget(e);
      if (n) {
        e.preventDefault();
        n.classList.add('is-over');
      }
    };
    box.ondragleave = (e) => e.target.closest('[data-scope]')?.classList.remove('is-over');
    box.ondragend = () => {
      dragging = '';
      box.querySelectorAll('.is-over').forEach((n) => n.classList.remove('is-over'));
    };
    box.ondrop = (e) => {
      const n = dragTarget(e);
      if (!n) return;
      e.preventDefault();
      change({ action: 'move-links', ids: [dragging], add: [n.dataset.scope] }, () =>
        toast('프로젝트에 담았어요.'),
      );
      box.ondragend();
    };
    document.addEventListener('keydown', (e) => {
      if (box.hidden || document.querySelector('dialog[open],.modal-backdrop.show') || e.isComposing) return;
      if (e.key === 'Escape') {
        if (box.classList.contains('drawer')) drawer(false);
        else if (selecting) {
          endSelect();
          draw();
        } else if (e.target !== input && current()) leaveToReader();
      }
      if (e.key === '/' && !e.metaKey && !e.ctrlKey && e.target !== input) {
        e.preventDefault();
        input.focus();
      }
    });
    $('noteDeleteDialog').addEventListener('close', () => {
      if ($('noteDeleteDialog').returnValue === 'deleted') {
        for (const id of state.deletedItemIds) selected.delete(id);
        $('libResume').hidden = !current();
        readerTools();
        draw();
      }
    });
    let timer;
    const revisit = () => {
      clearTimeout(timer);
      if (!document.hidden && readingLayout.active()) timer = setTimeout(refreshProjects, 120);
    };
    window.addEventListener('focus', revisit);
    document.addEventListener('visibilitychange', revisit);
  }
  return { init, switchLayout, readerTools, openDesk, hide };
})();
