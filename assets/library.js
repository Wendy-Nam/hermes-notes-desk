/* The library is another view of the same notes. No note copies or second editor. */
window.noteLibrary = (() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const icons = {
    book: 'M3 5q4-2 9 0 5-2 9 0v15q-5-2-9 0-5-2-9 0z M12 5v15',
    stack: 'M4 4v16M8 4v16M12 7v13M15 5l5 14',
    star: 'm12 3 2.9 5.8 6.4 1-4.7 4.5 1.1 6.4-5.7-3-5.7 3 1.1-6.4-4.7-4.5 6.4-1z',
    archive: 'M3 4h18v5H3zM5 9v11h14V9M10 13h4',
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
  const expanded = new Set();
  const byId = id => projects.find(p => p.id === id);
  const children = parent => projects.filter(p => (p.parent||'')===parent);
  function ancestors(p) {
    const chain=[];
    while(p && !chain.includes(p)) { chain.unshift(p); p=byId(p.parent); }
    return chain;
  }
  const fullName = p => ancestors(p).map(n=>n.name).join(' / ');
  function reveal(p) { for (const a of ancestors(p).slice(0,-1)) expanded.add(a.id); }
  function folderRows(parent='',depth=0) {
    if(depth>=24)return '';
    return children(parent).map(p=>{
      const id=p.id, nested=projects.some(x=>x.parent===id),open=expanded.has(id);
      const arrow=nested?`<button type="button" class="ft-toggle" data-lib="fold" data-folder="${id}" aria-controls="children-${id}" aria-expanded="${open}" aria-label="${esc(p.name)} ${open?'접기':'펼치기'}">${svg('arrow')}</button>`:'<i class="ft-spacer"></i>';
      return `<div class="ft-row" data-folder="${id}" draggable="true">${arrow}<button type="button" data-lib="scope" data-scope="${id}" title="${esc(fullName(p))}" ${scope===id?'aria-current="page"':''}>${svg('folder')}<span>${esc(p.name)}</span></button><button type="button" class="ft-options" data-lib="folderOptions" aria-label="${esc(p.name)} 폴더 메뉴">${svg('more')}</button></div>`+
        (nested?`<div class="ft-kids" role="group" aria-label="${esc(p.name)}" id="children-${id}" ${open?'':'hidden'}>${open?folderRows(id,depth+1):''}</div>`:'');
    }).join('');
  }
  function paths(exclude){
    return projects.filter(x=>!exclude||!ancestors(x).includes(exclude)).sort((a,b)=>fullName(a).localeCompare(fullName(b),'ko'));
  }
  function moveFolder(p,parent){
    if(parent===(p.parent||''))return dialog.close();
    change({action:'move-folder',project:p.id,parent,rev:p.rev},()=>{
      dialog.close();const moved=byId(p.id);reveal(moved);renderNav();toast('폴더를 옮겼어요.');
    });
  }
  function moveNotes(ids,target,source) {
    if(!target||target===source)return;
    const remove=source?[source]:[];
    change({action:'move-links',ids,add:[target],remove},()=>{
      dialog.close();endSelect();reveal(byId(target));renderNav();draw();toast(source?'노트를 옮겼어요.':'폴더에 담았어요.');
    });
  }
  function destination(p,ids=[],source='') {
    const rows=paths(p).filter(x=>x.id!==(p?p.parent:source));
    modal(p?'폴더 이동':source?'노트 이동':'폴더에 담기',`<label class="lb-input">이동할 위치<input type="search" placeholder="폴더 검색" autofocus></label>`+
      (p?.parent?btn('toRoot','최상위로 이동','stack','lb-action'):'')+
      rows.map(x=>`<button type="button" class="lb-action" data-dest="${x.id}">${svg('folder')}<span>${esc(fullName(x))}</span></button>`).join('')+
      (!rows.length&&!p?.parent?'<p>이동할 다른 폴더가 없어요.</p>':''));
    const list=dialog.querySelectorAll('[data-dest]');
    dialog.querySelector('[type=search]').oninput=e=>list.forEach(b=>b.hidden=!b.innerText.toLowerCase().includes(e.target.value.trim().toLowerCase())&&!b.textContent.toLowerCase().includes(e.target.value.trim().toLowerCase()));
    for(const b of list)b.onclick=()=>p?moveFolder(p,b.dataset.dest):moveNotes(ids,b.dataset.dest,source);
    const top=dialog.querySelector('[data-lib=toRoot]');if(top)top.onclick=()=>moveFolder(p,'');
  }
  function renameHere(p,inRail=false){
    if(!p||busy)return;
    const target=inRail?$(`libNav`).querySelector(`[data-scope="${p.id}"]`):$('libTitle');
    if(!target || target.parentElement.querySelector('.ft-input'))return;
    const input=document.createElement('input');input.className='ft-input';input.value=p.name;input.maxLength=80;input.setAttribute('aria-label','폴더 이름');
    target.hidden=true;target.before(input);const row=target.closest('[draggable]');if(row)row.draggable=false;
    let finished=false;
    function end(save){
      if(finished)return;finished=true;const name=input.value.trim();input.remove();target.hidden=false;if(row)row.draggable=true;
      if(save&&name&&name!==p.name)change({action:'rename',project:p.id,rev:p.rev,name});
      if(!save)target.focus();
    }
    input.onkeydown=e=>{e.stopPropagation();if(e.isComposing||e.keyCode===229)return;if(e.key==='Enter'||e.key==='Escape'){e.preventDefault();end(e.key==='Enter')}};
    input.onblur=()=>end(true);input.focus();input.select();
  }
  function setupTree(){
    const nav=$('libNav');
    $('ftChildren').oncontextmenu=e=>{const p=byId(e.target.closest('[data-child]')?.dataset.child);if(p){e.preventDefault();expanded.add(scope);renderNav();projectMenu(p,true,e)}};
    nav.oncontextmenu=e=>{const p=byId(e.target.closest('.ft-row')?.dataset.folder);if(p){e.preventDefault();projectMenu(p,true,e)}};
    nav.ondblclick=e=>{const p=byId(e.target.closest('[data-scope]')?.dataset.scope);if(p)renameHere(p,true)};
    nav.onkeydown=e=>{
      const row=e.target.closest('.ft-row'),p=byId(row?.dataset.folder);if(!p)return;
      if(e.key==='F2'){e.preventDefault();renameHere(p,true)}
      if(e.key==='ContextMenu'||(e.shiftKey&&e.key==='F10')){e.preventDefault();projectMenu(p,true)}
      if(e.key==='ArrowLeft'||e.key==='ArrowRight'){
        e.preventDefault();const right=e.key==='ArrowRight';
        if(right!==expanded.has(p.id)&&children(p.id).length)row.querySelector('.ft-toggle').click();
        else nav.querySelector(`[data-scope="${right?children(p.id)[0]?.id:p.parent}"]`)?.focus();
      }
    };
    const title=$('libTitle');title.onclick=()=>renameHere(project());
    title.onkeydown=e=>{if(['F2','Enter'].includes(e.key)&&project()){e.preventDefault();renameHere(project())}};
    title.oncontextmenu=e=>{if(project()){e.preventDefault();projectMenu(project(),false,e)}};
  }

  // Generic temporary selection. A broken or empty selection must never become a global question.
  const fragment = new URLSearchParams(location.hash.slice(1));
  const sharedIds = new Set((fragment.get('selection')||'').split(',').filter(id=>/^[a-zA-Z0-9_-][a-zA-Z0-9._-]{0,179}$/.test(id)));
  let sharedAsk = fragment.get('ask')==='1';
  if(fragment.has('selection'))scope='selection';
  const project = () => projects.find((p) => p.id === scope);
  const scopeName = () =>
    ({ archive:'보관함', selection:'선택한 노트', all: '전체 노트', star: '즐겨찾기', loose: '미분류', recent: '최근 본 노트' })[scope] ||
    project()?.name ||
    '전체 노트';
  const current = () =>
    state.currentId && state.detail && !state.deletedItemIds.has(state.currentId)
      ? state.currentId
      : null;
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
    noteClassLabel(r);
  let archived=new Set();
  const selectable = () => records.filter(r=>!state.deletedItemIds.has(r.id) && archived.has(r.id)===(scope==='archive'));
  function archiveNotes(ids) {
    const on=scope!=='archive';
    change({action:'archive',ids,on},()=>{
      dialog.close();endSelect();lastAnswer=null;
      if(on && ids.includes(current())){lastRead=null;$('libResume').hidden=true;}
      refresh();draw();toast(on?'보관함으로 옮겼어요.':'보관을 해제했어요.');
    });
  }
  function scoped() {
    const all = selectable();
    if (scope === 'selection') return all.filter(n=>sharedIds.has(n.id));
    if (scope === 'all'||scope==='archive') return all;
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
    if (sort === 'abc')
      rows.sort((a, b) => noteTitle(a).localeCompare(noteTitle(b), 'ko', { numeric: true }));
    return rows;
  }
  function setOrganizer(data) {
    archived = new Set(data.archived||[]);
    projects = data.projects;
    if(project())reveal(project());
    favorites = new Set(data.favorites);
    available = true;
    if (!project() && !['selection','archive','all', 'loose', 'recent', 'star'].includes(scope)) {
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
      const data = await reqJson('/api/items?library=1'+(scope==='archive'?'&archive=1':''));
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
        const data = await reqJson('/api/items?q=' + encodeURIComponent(q)+(scope==='archive'?'&archive=1':''));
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
    if(scope==='selection' && key!=='selection')history.replaceState(null,'',location.pathname+location.search);
    if(byId(key))reveal(byId(key));
    endSelect();
    clearFilters();
    const switched=(scope==='archive')!==(key==='archive');
    scope = key;
    if(switched){records=[];lastAnswer=null;loaded=false;refresh();}
    sort = 'new';
    renderNav();
    resetRows();
    if (box.classList.contains('drawer')) drawer(false);
  }
  function renderNav() {
    if (!box.isConnected) return;
    const link = (k, name, glyph) =>
      `<button type="button" data-lib="scope" data-scope="${esc(k)}" ${scope === k ? 'aria-current="page"' : ''}>${svg(glyph)}<span>${esc(name)}</span></button>`;
    if($('libNav').querySelector('.ft-input'))return;
    const previousTop = $('libNav').scrollTop;
    $('libNav').innerHTML =
      link('all', '전체 노트', 'stack') +
      link('star', '즐겨찾기', 'star') +
      link('loose', '미분류', 'inbox') + link('archive','보관함','archive') +
      `<div class="lb-section" data-root title="폴더를 여기로 끌면 최상위로 이동해요">프로젝트${available ? btn('new', '', 'plus', 'lb-icon', '새 프로젝트') : ''}</div>` +
      (!available ? connecting ? '' : btn('reload','분류 다시 연결') : folderRows()) +
      (recent.length ? `<div class="lb-recent">${link('recent', '최근 본 노트', 'clock')}</div>` : '');
    $('libNav').scrollTop = previousTop;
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
    const detail = (snip.view_snip || snip.raw_snip || r.series || category(r)).replace(
      /<\/?mark>/g,
      '',
    );
    const date = (r.recorded_at || '').slice(0, 10).replace(/-/g, '.');
    return `<div class="lb-row ${selecting ? 'picking' : ''}" data-row="${id}" ${selecting ? '' : 'draggable="true"'}>
      ${selecting ? `<input type="checkbox" data-lib="pick" aria-label="${esc(title)} 선택" ${checked ? 'checked' : ''}>` : ''}
      <button type="button" class="lb-open" data-lib="open" title="${esc(title)}">
        <span class="lb-name"><strong>${esc(title)}</strong>${preview || matches ? `<small>${esc(detail)}</small>` : ''}</span>
        <span class="lb-source" title="출처: ${esc(source(r))}">${esc(category(r))}</span><time>${esc(date)}</time></button>
      ${selecting ? '' : `<button type="button" data-lib="star" class="lb-icon lb-star" aria-label="${esc(title)} 즐겨찾기" aria-pressed="${fav}" ${available ? '' : 'disabled'}>${svg('star')}</button>${btn('noteMenu', '', 'more', 'lb-icon', '노트 더보기')}`}
    </div>`;
  }
  function draw() {
    if (box.hidden) return;
    const total = scoped().length,
      rows = results();
    $('libTitle').textContent = scopeName();
    $('libTitle').tabIndex = project()?0:-1;
    $('libTitle').title=project()?'클릭해서 폴더 이름 변경':'';
    if(sharedAsk && scope==='selection' && loaded && !loading && !loadError && rows.length && !dialog.open){
      sharedAsk=false;queueMicrotask(()=>{if(scope==='selection' && !dialog.open && !box.hidden) ask()});
    }
    const kids=project() && !selecting && !matches && !kind && !type && !provider && !audio ? children(scope) : [];
    $('ftChildren').innerHTML=kids.map(c=>`<button type="button" data-child="${c.id}" data-lib="scope" data-scope="${c.id}">${svg('folder')}<span>${esc(c.name)}</span></button>`).join('');
    $('ftChildren').hidden=!kids.length;
    $('ftPath').innerHTML=project()?ancestors(project()).slice(0,-1).map(p=>`<button type="button" data-lib="scope" data-scope="${p.id}">${esc(p.name)}</button>`).join(' › '):'';
    $('ftPath').hidden=!project()?.parent;
    $('libProjectMenu').hidden = !project();
    $('libAsk').hidden = scope==='archive'||!total || selecting || syncing || !rows.length || !!loadError;
    const askTitle = project() && total === rows.length ? '프로젝트에 질문' : '질문';
    $('libAsk').innerHTML = svg('spark') + '<span>' + askTitle + '</span>';
    $('libAsk').setAttribute('aria-label', askTitle + ' · ' + rows.length + '개 노트');
    $('libAsk').title = askTitle;
    $('libResume').hidden = !current() || selecting || archived.has(current())!==(scope==='archive');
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
      sort === 'new'
        ? scope === 'recent'
          ? '열람순'
          : '최신순 ↓'
        : sort === 'abc'
          ? '제목순'
          : '오래된순 ↑';
    $('libFeedback').innerHTML = loadError ? esc(loadError) + btn('reload', '다시 시도') : '';
    if (!connecting && !available && loaded && !loadError)
      $('libFeedback').innerHTML =
        '프로젝트와 즐겨찾기를 불러오지 못했어요.' + btn('reload', '다시 시도');
    const empty =
      loading && !loaded
        ? '노트 불러오는 중…'
        : syncing
          ? '검색 중…'
          : total
            ? '조건에 맞는 노트가 없어요.'
            : scope === 'star'
              ? '별표를 누른 노트가 여기에 모여요.'
              : scope === 'archive' ? '직접 보관한 노트가 여기에 모여요.'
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
      : kids.length && !loadError ? '' : `<div class="lb-blank">${esc(empty)}${next}</div>`;
    $('libBatch').hidden = !selecting;
    if (selecting) {
      const n = selected.size;
      $('libBatch').innerHTML =
        btn(
          'selectAll',
          rows.length && rows.every((r) => selected.has(r.id)) ? '선택 해제' : '결과 전체',
        ) +
        `<b>${n}개 선택</b>` +
        (n
          ? btn('archiveSelection',scope==='archive'?'보관 해제':'보관') + (project()?btn('moveSelected','이동'):'') + btn('organize', '담기', 'folder') +
            btn('ask', '함께 질문') +
            (n > 1 ? btn('rollup', '통합 노트', '', 'lb-primary') : '')
          : '');
    }
  }
  // The library and the reader use the same navigation element and scroll position.
  const dock = document.createElement('div');
  dock.id = 'libraryDock';
  const narrow = matchMedia('(max-width:760px)');
  const railKey = 'notes-desk:rail:' + location.pathname.replace(/\/(?:index\.html)?$/, '');
  let folded = false;
  try {
    folded = localStorage.getItem(railKey) === 'collapsed';
  } catch {}
  function placeRail(mobileOpen = false) {
    const rail = $('libRail'),
      reader = box.hidden;
    const parent = reader && !narrow.matches ? dock : box;
    const pos = $('libNav').scrollTop;
    if (rail.parentElement !== parent) parent.prepend(rail);
    const displayed = narrow.matches ? mobileOpen : !folded;
    box.classList.toggle('drawer', narrow.matches && mobileOpen && !reader);
    box.classList.toggle('compact', !narrow.matches && folded);
    dock.hidden = !reader || narrow.matches || folded;
    rail.inert = !displayed;
    $('libStage').inert = narrow.matches && mobileOpen;
    $('libExpand').hidden = narrow.matches || displayed;
    document.documentElement.classList.toggle('lb-docked', !dock.hidden);
    $('libNav').scrollTop = pos;
    if (narrow.matches && mobileOpen) rail.querySelector('button').focus();
  }
  function drawer(show) {
    if (!narrow.matches) {
      folded = !show;
      try {
        localStorage.setItem(railKey, folded ? 'collapsed' : 'open');
      } catch {}
    }
    placeRail(show && narrow.matches);
    if (!narrow.matches) {
      const next = show
        ? $('libRail').querySelector('button')
        : box.hidden
          ? $('libExpand')
          : box.querySelector('[data-lib=expand]');
      next?.focus({ preventScroll: true });
    }
  }
  function toggleRail() {
    if (narrow.matches && box.hidden) openDesk();
    drawer(narrow.matches ? !box.classList.contains('drawer') : folded);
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
    if (id && id !== recent[0]) {
      recent = [id, ...recent.filter((i) => i !== id)].slice(0, 20);
      renderNav();
    }
  }
  function hide() {
    if (box.hidden) return;
    box.hidden = true;
    $('appRoot').inert = false;
    document.documentElement.classList.remove('library-open');
    placeRail();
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
  function openDesk(initialKind) {
    if (typeof initialKind === 'string') kind = initialKind;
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
    placeRail();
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
  function start() {
    placeRail();
    readerTools();
    refreshProjects();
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
  function clearPop(){dialog.classList.remove('ft-popup'); dialog.style.removeProperty('left');dialog.style.removeProperty('top')}
  function modal(title, content, accept = '', submit, alert = false) {
    clearPop();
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
    const rows = paths().map((p) => ({ p, n: ids.filter((id) => p.ids.includes(id)).length }));
    modal(
      ids.length === 1 ? '프로젝트에 담기' : `${ids.length}개 노트 담기`,
      rows
        .map(
          ({ p, n }) =>
            `<label class="lb-option"><input type="checkbox" name="project" value="${p.id}" ${n === ids.length ? 'checked' : ''}><span>${esc(fullName(p))}</span>${n && n !== ids.length ? `<small>${n}개 포함</small>` : ''}</label>`,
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
  function editProject(p = null, ids = [], parent = '') {
    modal(
      p ? '프로젝트 이름 변경' : parent ? '새 하위 폴더' : '새 프로젝트',
      `<label class="lb-input">이름<input name="name" autofocus maxlength="80" required value="${esc(p?.name || '')}" placeholder="프로젝트 이름"></label>`,
      p ? '변경' : ids.length ? '만들고 담기' : '만들기',
      (data) => {
        const name = data.get('name').trim();
        if (!name) return ($('libError').textContent = '이름을 입력해 주세요.');
        change(
          p ? { action: 'rename', name, project: p.id, rev: p.rev } : { action: 'create', name, ids, parent },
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
  function projectMenu(p=project(), inRail=false, event) {
    if (!p) return;
    modal(
      p.name,
      btn('createChild','하위 폴더 만들기','plus','lb-action')+
      btn('attach','기존 노트 담기','folder','lb-action')+
      btn('moveFolder','폴더 이동','','lb-action')+
        btn('rename', '이름 변경', '', 'lb-action') +
        btn('delete', '프로젝트 삭제', '', 'lb-action lb-warn'),
    );
    if(event && !narrow.matches){
      dialog.classList.add('ft-popup');
      dialog.style.left=Math.max(8,Math.min(innerWidth-dialog.offsetWidth-8,event.clientX))+'px';
      dialog.style.top=Math.max(8,Math.min(innerHeight-dialog.offsetHeight-8,event.clientY))+'px';
    }
    dialog.querySelector('[data-lib=rename]').onclick = () => {dialog.close(); renameHere(p,inRail)};
    dialog.querySelector('[data-lib=moveFolder]').onclick=()=>destination(p);
    dialog.querySelector('[data-lib=createChild]').onclick=()=>editProject(null,[],p.id);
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
                  `<label class="lb-option"><input type="checkbox" value="${esc(r.id)}" name="pick"><span>${esc(noteTitle(r))}</span><small>${esc(category(r))}</small></label>`,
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
        btn('archiveNote',scope==='archive'?'보관 해제':'보관함으로 이동','archive','lb-action') +
        (project()?btn('moveNote','다른 폴더로 이동','','lb-action'):'') +
        (project() ? btn('remove', '이 프로젝트에서 빼기', '', 'lb-action') : '') +
        btn(
          'favorite',
          favorites.has(r.id) ? '즐겨찾기 해제' : '즐겨찾기',
          'star',
          'lb-action mobile-star',
        ) +
        btn('deleteOriginal', '원본 노트 삭제', '', 'lb-action lb-warn'),
    );
    dialog.querySelector('[data-lib=archiveNote]').onclick=()=>archiveNotes([r.id]);
    dialog.querySelector('[data-lib=connect]').onclick = () => organize([r.id]);
    dialog.querySelector('[data-lib=favorite]').onclick = () => {
      dialog.close();
      favorite(r.id);
    };
    const p = project();
    if(p)dialog.querySelector('[data-lib=moveNote]').onclick=()=>destination(null,[r.id],p.id);
    if (p)
      dialog.querySelector('[data-lib=remove]').onclick = () =>
        change({ action: 'move-links', ids: [r.id], remove: [p.id] }, () => dialog.close());
    dialog.querySelector('[data-lib=deleteOriginal]').onclick = () => {
      if (current() === r.id && !confirmLeaveInlineEdit()) return;
      dialog.close();
      noteDeleteId = r.id;
      deleteStatus('');
      $('noteDeleteMessage').textContent =
        `‘${noteTitle(r)}’ 원본을 삭제할까요? 다른 프로젝트에서도 사라져요.`;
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
      `<label class="lb-input">분류<select name="type"><option value="">전체</option>${types
        .map(
          (k) =>
            `<optgroup label="${k === 'study' ? '자료' : '회의·녹음'}">${opts(
              libraryFilters[k].options.map(([a, b]) => [k + ':' + a, b]),
              kind + ':' + type,
            )}</optgroup>`,
        )
        .join('')}</select></label>
      <label class="lb-input">출처<select name="provider"><option value="">전체</option>${opts(
        names.map((n) => [n, n]),
        provider,
      )}</select></label>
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
    const archiveSelection=scope==='archive';
    if (archiveSelection && !selecting) return;
    const ids = selecting ? [...selected] : results().map((r) => r.id);
    if (!ids.length || syncing || loadError) return;
    const label =
      (selecting
        ? '직접 고른 노트'
        : scopeName() + (ids.length !== scoped().length ? ' 검색 결과' : '')) +
      ' · ' +
      ids.length +
      '개';
    const key = JSON.stringify([archiveSelection,...[...ids].sort()]);
    modal(
      'AI 튜터',
      `<details class="ask-scope"><summary>${esc(label)}</summary>${records
        .filter((r) => ids.includes(r.id))
        .map((r) => `<p>${esc(noteTitle(r))}</p>`)
        .join('')}</details>
      <section id="libReply" aria-live="polite"></section>
      <div id="scopePrompts" class="nd-prompts"><h3>추천 질문</h3>${(ids.length === 1
        ? ['핵심 내용 세 가지만 알려 줘', '다음에 할 일은 뭐야?']
        : ['공통된 핵심 주제는 뭐야?', '노트마다 달라진 결정은 뭐야?', '남은 일과 담당자를 알려 줘'])
        .map(q=>`<button type="button" data-scope-prompt>${esc(q)}</button>`).join('')}</div>
      <label class="lb-input"><input name="question" autocomplete="off" required autofocus placeholder="${ids.length}개 노트에 질문하기" aria-label="질문"></label>`,
      '질문하기',
      async (data) => {
        const text = data.get('question').trim(),
          pane = $('libReply');
        if (!text || !ids.length || ids.some((id) => state.deletedItemIds.has(id)) || !pane) return;
        const send = dialog.querySelector('button[type=submit]');
        if (send.disabled) return;
        send.disabled = true;
        pane.parentNode.querySelector('#scopePrompts').hidden = true;
        pane.textContent = '선택한 노트에서 근거를 찾고 있어요…';
        try {
          const answer = await postJson('/api/rag/ask', { item_ids: ids, question: text, archive_selection:archiveSelection });
          if (!pane.isConnected || !dialog.open) return;
          lastAnswer = { key, text, answer };
          renderAnswer(pane, lastAnswer);
          if (input.value.trim() === text) input.value = '';
          pane.parentNode.scrollTop = 0;
        } catch (e) {
          pane.textContent = '답변을 가져오지 못했어요. ' + e.message;
        } finally {
          send.disabled = false;
        }
      },
    );
    const input = dialog.querySelector('[name=question]');
    const prompts = $('scopePrompts');
    dialog.querySelector('footer').prepend(input.closest('label'));
    prompts.onclick = event => {
      const trigger = event.target.closest('[data-scope-prompt]');
      if (!trigger || input.value) return;
      input.value = trigger.textContent;
      input.dispatchEvent(new Event('input'));
      input.focus();
    };
    input.oninput = () => { prompts.hidden = !!input.value || !!$('libReply').textContent; };
    prompts.hidden = lastAnswer?.key === key;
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
      case 'fold': {
        const id=trigger.dataset.folder;
        if(expanded.has(id))expanded.delete(id);else expanded.add(id);
        renderNav();$('libNav').querySelector(`[data-lib=fold][data-folder="${id}"]`)?.focus({preventScroll:true});break;
      }
      case 'folderOptions': projectMenu(byId(trigger.closest('.ft-row').dataset.folder),true);break;
      case 'archiveSelection':archiveNotes([...selected]);break;
      case 'moveSelected':destination(null,[...selected],scope);break;
      case 'scope':
        if(trigger.closest('.ft-row') && project() && scope===trigger.dataset.scope&&!box.hidden && !narrow.matches){renameHere(project(),true);break;}
        if (box.hidden) {
          openDesk();
          if (scope === trigger.dataset.scope) break;
        }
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
        openIngestModal(liveRecorder?.isRecording() ? 'record' : 'home');
        break;
      case 'settings':
        if (box.classList.contains('drawer')) drawer(false);
        openSettings();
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
        <header><strong>${svg('book')}모아노트</strong>${btn('collapse', '', 'panel', 'lb-icon', '탐색 접기')}</header>
        <nav id="libNav" aria-label="노트 탐색"></nav>
        <footer>${btn('settings', '설정', 'settings')}</footer>
      </aside><button type="button" class="lb-shade" data-lib="collapse" aria-label="탐색 닫기"></button>
      <main id="libStage">
        <header class="lb-top">${btn('expand', '', 'menu', 'lb-icon', '탐색 열기')}
          <h1 id="libTitle" tabindex="-1">전체 노트</h1>${control('libProjectMenu', 'projectMenu', '', 'more', 'lb-icon', '프로젝트 관리')}
          <span class="lb-gap"></span>${control('libAsk', 'ask', '질문', 'spark')}${btn('ingest', '추가', 'plus', 'lb-primary', '새 노트 추가')}</header>
        <div id="ftPath" hidden></div>
        <div class="lb-search"><label>${svg('search')}<input type="search" id="libSearch" placeholder="제목이나 본문 검색" aria-label="제목이나 본문 검색"></label>${control('libFilter', 'filters', '필터', 'filter', '', '필터 및 보기')}</div>
        <div class="lb-switch"><div id="libTabs" role="group" aria-label="자료 유형"></div>${control('libChoose', 'choose', '선택')}</div>
        <div id="libFeedback" role="status"></div>
        <div class="lb-caption"><span id="libTotal" aria-live="polite"></span><div id="libTags"></div><span class="lb-gap"></span>${control('libResume', 'resume', '이어서 읽기')}${control('libOrder', 'order', '최신순 ↓')}</div>
        <section id="libScroll" aria-label="검색 결과"><div id="ftChildren" hidden></div><div id="libRows"></div></section>
        <footer id="libBatch" hidden></footer>
      </main>`;
    dock.hidden = true;
    document.body.append(box, dialog, dock);
    const strip = $('readingStrip');
    strip.insertAdjacentHTML('afterbegin', control('libBack', 'back', '', 'back', '', '목록으로'));
    strip.insertAdjacentHTML(
      'afterbegin',
      control('libExpand', 'expand', '', 'panel', 'lb-icon', '탐색 열기'),
    );
    $('libBack').insertAdjacentHTML('beforeend', '<span>전체 노트</span>');
    strip
      .querySelector('.nd-space')
      .insertAdjacentHTML(
        'afterend',
        control('libReaderStar', 'readStar', '', 'star', 'lb-icon', '즐겨찾기') +
          control('libReaderFolder', 'readerFolder', '', 'folder', 'lb-icon', '프로젝트에 담기'),
      );
    document.documentElement.classList.add('has-library');
    for (const n of [box, dialog, strip, dock]) n.addEventListener('click', onAction);
    dialog.addEventListener('close',()=>{if(!dialog.open)clearPop()});
    dialog.addEventListener('click',e=>{if(e.target===dialog&&!busy)dialog.close()});
    dialog.oncancel = (e) => {
      if (busy) e.preventDefault();
    };
    const input = $('libSearch');
    input.oninput = (e) => {
      if (!e.isComposing) search();
    };
    input.oncompositionend = search;
    narrow.addEventListener('change', () => placeRail());
    setupTree();
    let dragging, hover, revealTimer;
    const unmark=()=>{clearTimeout(revealTimer); hover?.classList.remove('is-over');hover=null};
    box.ondragstart=e=>{
      const folder=byId(e.target.closest('.ft-row')?.dataset.folder);
      const note=e.target.closest('[data-row]')?.dataset.row;
      if(!available||(!folder&&!note)||busy||selecting)return e.preventDefault();
      dragging=folder?{folder}:{note,from:project()?.id};
      e.dataTransfer.effectAllowed=folder||dragging.from?'copyMove':'copy';
      e.dataTransfer.setData('text/plain',folder?.name||note);
    };
    function dragTarget(e){
      if(!dragging)return null;
      const row=e.target.closest('.ft-row,[data-child]');
      const folder=byId(row?.dataset.folder||row?.dataset.child);
      if(!folder)return dragging.folder?.parent?e.target.closest('[data-root]'):null;
      if(dragging.folder && ancestors(folder).includes(dragging.folder))return null;
      if(dragging.from===folder.id)return null;
      return row;
    }
    box.ondragover=e=>{
      const over=dragTarget(e);
      if(hover!==over)unmark();if(!over)return;
      e.preventDefault();e.dataTransfer.dropEffect=dragging.folder||dragging.from&&!e.altKey?'move':'copy';
      if(hover===over)return;
      hover=over;hover.classList.add('is-over');
      if(over.dataset.folder&&!expanded.has(over.dataset.folder)&&children(over.dataset.folder).length){
        revealTimer=setTimeout(()=>{expanded.add(over.dataset.folder);renderNav();},620);
      }
    };
    box.ondragleave=e=>{if(hover&&!hover.contains(e.relatedTarget))unmark()};
    box.ondragend=()=>{unmark();dragging=null};
    box.ondrop=e=>{
      const dest=dragTarget(e),drag=dragging;box.ondragend();if(!dest)return;
      e.preventDefault();const target=dest.dataset.folder||dest.dataset.child||'';
      if(drag.folder)moveFolder(drag.folder,target);else moveNotes([drag.note],target,e.altKey?'':drag.from);
    };
    document.addEventListener('keydown', (e) => {
      if (box.hidden || document.querySelector('dialog[open],.modal-backdrop.show') || e.isComposing)
        return;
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
  return { init, start, readerTools, openDesk, hide, toggleRail, refresh };
})();

// Settings search only indexes labels and actions. Credentials, draft fields and note text never enter it.
window.noteSettings = (() => {
  'use strict';
  const $ = (id) => document.getElementById(id);

  const menus = [
    ['meetings', '서비스 연동', '회의록 · 녹음 · 외부 자료', 'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5'],
    ['general', '자동 요약', '녹음 · 영상 · 문서 기본값', 'M5 3h10l4 4v14H5z M14 3v5h5M9 12h6M9 16h4'],
    ['templates', '요약 템플릿', '양식 만들기와 복제', 'M3 4h18v16H3zM3 10h18M10 10v10'],
    [
      'glossary',
      '사전과 발음 교정',
      '용어 · 인물 · 조직 · 맥락',
      'M12 6q-5-3-10-1v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14',
    ],
    [
      'sync',
      '검색과 동기화',
      '검색 색인 · Obsidian · 사전 학습',
      'M4 5v5h5M4 10a8 8 0 0 1 14-3M20 19v-5h-5m5 0a8 8 0 0 1-14 3',
    ],
    [
      'connections',
      'AI 튜터와 모델',
      '튜터 설정 · 전사 · API 관리',
      'M10 3q1 8 8 8-7 0-8 9-1-9-8-9 7 0 8-8M18 2v6m-3-3h6M18 15v6m-3-3h6',
    ],
    [
      'mcp',
      'MCP 도구',
      '외부 도구 연결과 관리',
      'm9 15 6-6m-4-3 2-2a5 5 0 0 1 7 7l-2 2m-5 5-2 2a5 5 0 0 1-7-7l2-2',
    ],
  ];
  // task, section, aliases, optional source selector, optional inner tab
  const tasks = [
    [
      'PLAUD 수집 간격·동기화',
      'meetings',
      '플라우드 회의 연동 녹음 자동 수집 로그인 토큰',
      '#plaudCard',
    ],
    [
      'Google Meet 수집 경로',
      'meetings',
      '회의 연동 구글 미트 드라이브 Drive Composio 회의 기간',
      '[data-google-meet-card]',
    ],
    ['Notion 페이지 가져오기', 'meetings', '노션 토큰', '[data-notion-settings]'],
    ['Tiro 자동 수집', 'meetings', '티로 동기화', '[data-meeting-provider=tiro]'],
    ['Callabo 자동 수집', 'meetings', '콜라보', '[data-meeting-provider=callabo]'],
    ['Readray 폴더·자동 수집', 'meetings', '리드레이', '[data-meeting-provider=readray]'],
    ['녹음 추천·상세 노트', 'general', '녹취 추천 노트 자동 생성 요약', '#recommendRecordingTemplate'],
    ['YouTube 기본 템플릿', 'general', '유튜브 영상 요약 자동 생성', '#sdYoutube'],
    ['문서·웹 기본 템플릿', 'general', '자료 PDF 링크 요약 자동 생성', '#sdDocument'],
    ['기본 양식 복제', 'templates', '템플릿 복사', '.template-builtin-group'],
    ['맞춤 템플릿 만들기', 'templates', '추가 생성 프롬프트', '#settingsTemplateNew'],
    ['발음 교정', 'glossary', '오타 이름 표기', '', 'corrections'],
    ['인물 사전', 'glossary', '사람 이름', '', 'people'],
    ['용어 사전', 'glossary', '전문 용어', '', 'terms'],
    ['조직·제품 사전', 'glossary', '회사 이름', '', 'organizations'],
    ['맥락 사전', 'glossary', '컨텍스트', '', 'active_contexts'],
    ['Obsidian 폴더·볼트 동기화', 'sync', '옵시디언 저장 경로 볼트', '#obsidianVaultTask'],
    ['검색 데이터 갱신', 'sync', '검색 색인 RAG 의미 검색', '#settingsSearchStatus'],
    ['사전 자동 학습', 'sync', '누적 노트 용어 이름', '#sdLearn'],
    ['내 튜터 역할과 말투', 'connections', '대화 답변 스타일 이름 역할 서비스', '', 'tutor'],
    ['모델 API·Hermes 연결', 'connections', '인증 주소 키 헤르메스 여울', '', 'model'],
    ['영상·이미지 모델', 'connections', 'Gemini 제미나이 포스터 그림', '', 'gemini'],
    ['크롤링 서비스', 'connections', 'Apify Firecrawl Monid 웹 수집', '', 'youtube'],
    [
      '전사 언어·음성 모델',
      'connections',
      'Groq 한국어 인식 전사 모델 녹음',
      '#connection-PLAUD_LANG',
      'advanced',
    ],
    ['고급 모델 설정', 'connections', '임베딩 OCR 비전 JEV 심층 분석 상세', '', 'advanced'],
  ];
  const order = ['general', 'templates', 'glossary', 'meetings', 'sync', 'connections', 'mcp'];
  menus.sort((a, b) => order.indexOf(a[0]) - order.indexOf(b[0]));
  const titleOf = (k) => menus.find(([id]) => id === k)?.[1];
  const normalize = (t) => t.toLowerCase().replace(/[\s·/\-]/g, '');
  const icon = (path) =>
    `<svg class="ico" aria-hidden="true" viewBox="0 0 24 24"><path d="${path}"/></svg>`;
  let modal,
    nav,
    content,
    input,
    results,
    home,
    last = '',
    ticket = 0;
  function search() {
    const words = input.value.trim().toLowerCase().split(/\s+/).map(normalize).filter(Boolean);
    const hits = tasks
      .map(([name, key, syn], i) => ({ name, key, syn, i }))
      .concat(menus.map(([key, name, syn]) => ({ key, name, syn })))
      .filter((o) => words.every((w) => normalize(o.name + ' ' + o.syn).includes(w)));
    results.hidden = !words.length;
    home.hidden = !!words.length;
    results.innerHTML = !words.length
      ? ''
      : hits.length
        ? hits
            .map(
              (o) =>
                `<button type="button" data-settings="${o.key}" ${o.i === undefined ? '' : `data-task="${o.i}"`}><span>${o.name}</span><small>${o.i === undefined ? '설정 열기' : titleOf(o.key)}</small></button>`,
            )
            .join('')
        : '<p>일치하는 설정이 없어요.</p><button type="button" id="sdReset">모든 설정 보기</button>';
    $('sdClear').hidden = !input.value;
    $('sdCount').textContent = words.length ? `검색 결과 ${hits.length}개` : '';
    $('sdLinks').scrollTop = 0;
  }
  function showIndex(show) {
    modal.classList.toggle('sd-index', show);
    nav.hidden = !show;
    content.hidden = show;
    $('sdBack').hidden = show;
    $('settingsTitle').textContent = show ? '설정' : titleOf(last) || '설정';
  }
  function mark(key) {
    last = key;
    for (const b of home.querySelectorAll('button'))
      b.setAttribute('aria-current', String(b.dataset.settings === key));
    content.dataset.section = key;
    showIndex(false);
  }
  function warnIfDirty() {
    return (
      !content.querySelector('[data-unsaved=true]') ||
      window.confirm('자동 생성 기본값을 아직 저장하지 않았어요. 변경을 취소할까요?')
    );
  }
  async function navigate(key, task, fromURL = false) {
    const target = resolveSettingsTarget(key);
    const reuse =
      target === last && content.children.length && !content.querySelector('#settingsRetry') && !fromURL;
    if (!reuse && !fromURL && !warnIfDirty()) return;
    const token = ++ticket;
    const dest = task?.[3],
      sub = task?.[4];

    const origin = input.value;
    const offset = $('sdLinks').scrollTop;
    searchOrigin = origin;
    scrollOrigin = offset;
    input.value = '';
    search();
    if (sub && !reuse) {
      if (target === 'glossary') activeGlossarySection = sub;
      if (target === 'connections') activeAiTab = sub;
    }
    if (!reuse) await showSettingsSection(key);
    else mark(target);
    if (token !== ticket || !modal.open || target !== last || content.hidden) return;
    content.querySelector('.sd-missing')?.remove();
    const find = (sel) => content.querySelector(sel);
    const tab = sub && find(`[data-glossary-tab="${sub}"],[data-ai-tab="${sub}"]`);
    if (tab && tab.getAttribute('aria-selected') !== 'true') tab.click();
    const node = dest ? find(dest) : null;
    if (node?.matches('.meeting-app')) {
      revealService(node);
      setIntegrationDetailOpen(node, true);
      if (node.id === 'plaudCard' && node.dataset.connectionState === 'disconnected')
        node.querySelector('details').open = true;
    }
    if (node?.matches('details')) node.open = true;
    for (let el = node; el; el = el.parentElement) if (el.matches('details')) el.open = true;
    if (((dest && !node) || (sub && !tab)) && !find('#settingsRetry')) {
      find('.sd-missing')?.remove();
      const notice = document.createElement('p');
      notice.className = 'sd-missing';
      notice.setAttribute('role', 'status');
      notice.textContent = '이 서버나 계정에서 해당 항목을 사용할 수 없어요.';
      content.prepend(notice);
    }
    if (node) {
      const focusNode = node.closest('.settings-task,.field,.settings-switch-row') || node;
      focusNode.scrollIntoView({ block: 'nearest' });
      if (node.matches('.meeting-app'))
        node.querySelector('[data-integration-toggle]')?.focus({ preventScroll: true });
      else {
        if (!focusNode.matches('button,input,summary')) focusNode.tabIndex = -1;
        focusNode.focus({ preventScroll: true });
      }
    } else content.focus({ preventScroll: true });
  }
  let searchOrigin = '',
    scrollOrigin = 0;
  function open(section) {
    searchOrigin = '';
    scrollOrigin = 0;
    input.value = '';
    search();
    if (!section) {
      showIndex(true);
      if (matchMedia('(pointer: fine)').matches) input.focus({ preventScroll: true });
      return;
    }
    return navigate(section, null, true);
  }
  function init() {
    modal = $('settingsModal');
    nav = $('settingsNavigation');
    content = $('settingsContent');
    content.tabIndex = -1;
    const back = document.createElement('button');
    back.id = 'sdBack';
    back.type = 'button';
    back.className = 'icon-btn';
    back.innerHTML = icon('M20 12H4m7-7-7 7 7 7');
    back.setAttribute('aria-label', '설정 목록');
    back.hidden = true;
    $('settingsTitle').before(back);
    nav.innerHTML =
      `<div class="sd-search">${icon('M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0zm-2 5 6 6')}<input type="search" id="sdQuery" placeholder="설정 검색" aria-label="설정 검색" autocomplete="off" spellcheck="false"><button id="sdClear" aria-label="검색 지우기" hidden>${icon('m6 6 12 12M18 6 6 18')}</button></div><span class="sd-sr" aria-live="polite" id="sdCount"></span><div id="sdLinks"><div id="sdHome">` +
      menus
        .map(
          ([key, title, desc, path]) =>
            (key === 'general'
              ? '<h3>노트</h3>'
              : key === 'meetings'
                ? '<h3>가져오기와 동기화</h3>'
                : key === 'connections'
                  ? '<h3>AI와 도구</h3>'
                  : '') +
            `<button type="button" data-settings="${key}">${icon(path)}<span>${title}<small>${desc}</small></span>${icon('m9 5 7 7-7 7')}</button>`,
        )
        .join('') +
      `</div><div id="sdHits" hidden></div></div>`;
    input = $('sdQuery');
    results = $('sdHits');
    home = $('sdHome');
    input.oninput = (e) => {
      if (!e.isComposing) search();
    };
    input.oncompositionend = search;
    nav.onclick = (e) => {
      const btn = e.target.closest('button');
      if (!btn) return;
      if (btn.id === 'sdClear' || btn.id === 'sdReset') {
        input.value = '';
        search();
        input.focus();
        return;
      }
      if (btn.dataset.settings) navigate(btn.dataset.settings, tasks[btn.dataset.task]);
    };
    input.onkeydown = (e) => {
      if (e.isComposing) return;
      if (e.key === 'Enter' && !results.hidden) {
        e.preventDefault();
        results.querySelector('button')?.click();
      }
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        (home.hidden ? results : home).querySelector('button')?.focus();
      }
    };
    const toIndex = () => {
      ++ticket;
      showIndex(true);
      input.value = searchOrigin;
      search();
      $('sdLinks').scrollTop = scrollOrigin;
      (input.value ? input : home.querySelector('[aria-current=true]') || input).focus({
        preventScroll: true,
      });
    };
    back.onclick = toIndex;
    modal.addEventListener('cancel', (e) => {
      if (input.value) {
        e.preventDefault();
        input.value = '';
        search();
        input.focus();
      } else if (!back.hidden) {
        e.preventDefault();
        toIndex();
      } else if (!warnIfDirty()) e.preventDefault();
    });
    modal.querySelector('[aria-label="설정 닫기"]').onclick = () => {
      if (warnIfDirty()) modal.close();
    };
    modal.addEventListener('close', () => {
      if (modal.open) return;
      ++ticket;
      ++settingsLoad;
      // Do not retain connection forms or unsaved tokens after dismissal.
      content.replaceChildren();
    });
  }
  function revealService(row) {
    const list = row.closest('.meeting-apps');
    if (!list) return;
    if (row.dataset.connectionState === 'disconnected') list.classList.add('show-all');
    for (const other of list.querySelectorAll(
      '.meeting-app:has([data-integration-toggle][aria-expanded=true])',
    )) {
      if (row !== other) setIntegrationDetailOpen(other, false);
    }
    list.dispatchEvent(new Event('serviceschange'));
  }
  function integrations(panel) {
    const grid = panel.querySelector('.meeting-apps');
    const more = document.createElement('button');
    more.type = 'button';
    more.className = 'sd-services';
    grid.after(more);
    const refresh = () => {
      const count = grid.querySelectorAll('[data-connection-state=disconnected]').length;
      const expanded = grid.classList.contains('show-all');
      for (const row of grid.querySelectorAll('.meeting-app')) {
        const btn = row.querySelector('[data-integration-toggle]');
        if (btn && btn.getAttribute('aria-expanded') !== 'true')
          btn.textContent = row.dataset.connectionState === 'disconnected' ? '연결' : '관리';
      }
      more.hidden = !count || count === grid.children.length;
      grid.classList.toggle('useful-first', !more.hidden);
      more.setAttribute('aria-expanded', String(expanded));
      more.textContent = expanded ? '연결하지 않은 서비스 접기' : `＋ 서비스 연결하기 (${count})`;
    };
    more.onclick = () => {
      grid.classList.toggle('show-all');
      refresh();
      if (grid.classList.contains('show-all'))
        grid.querySelector('[data-connection-state=disconnected] [data-integration-toggle]')?.focus();
    };
    grid.addEventListener('serviceschange', refresh);
    new MutationObserver(refresh).observe(grid, {
      attributes: true,
      subtree: true,
      attributeFilter: ['data-connection-state'],
    });
    grid.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-integration-toggle]');
      if (btn && btn.getAttribute('aria-expanded') !== 'true')
        revealService(btn.closest('.meeting-app'));
    });
    refresh();
    for (const toggle of panel.querySelectorAll('[data-integration-toggle]')) {
      toggle.textContent =
        toggle.closest('.meeting-app').dataset.connectionState === 'disconnected' ? '연결' : '관리';
      toggle.setAttribute(
        'aria-label',
        toggle.closest('.meeting-app')?.querySelector('h4')?.textContent + ' 연결 관리',
      );
    }
    const row = panel.querySelector('#plaudCard'),
      group = row.querySelector('[data-plaud-token-section]');
    const details = document.createElement('details');
    const label = document.createElement('summary');
    label.id = 'plaudTokenTitle';
    label.dataset.plaudTokenTitle = '';
    label.textContent = '계정 연결';
    group.querySelector('h5').remove();
    group.prepend(details);
    details.append(label, group.querySelector('p'), group.querySelector('form'));
    const sync = row.querySelector('[data-plaud-sync]');
    sync.hidden = true;
    row
      .querySelector('.meeting-app-badges')
      .insertBefore(sync, row.querySelector('[data-integration-toggle]'));
    row.append(row.querySelector('[data-plaud-feedback]'));
  }
  function plaud(row, state, refreshFailed) {
    row.querySelector('[data-plaud-sync]').hidden = !state.configured || refreshFailed;
    const settings = row.querySelector('form');
    settings.hidden = !state.configured;
    const cred = row.querySelector('details');
    if (!state.configured || refreshFailed) cred.open = true;
    else if (!cred.dataset.ready) cred.open = false;
    cred.dataset.ready = '1';
  }
  function defaults(card) {
    const save = card.querySelector('#saveWorkspaceDefaultsBtn');
    const box = card.querySelector('.settings-defaults-box');
    const titles = ['녹음', '기본 요약 양식'];
    [box.querySelector('.settings-switch-row'), box.querySelector('.template-defaults-grid')].forEach(
      (row, i) => {
        const head = document.createElement('h4');
        head.className = 'sd-group';
        head.textContent = titles[i];
        row.before(head);
      },
    );
    save.textContent = '변경 사항 저장';
    const options = [...card.querySelectorAll('.template-defaults-grid>div')];
    const capture = () =>
      Array.from(card.querySelectorAll('input[type=checkbox]'), (n) => (n.checked ? '1' : '0')).join('');
    save.dataset.baseline = capture();
    const update = () => {
      for (const group of options) {
        const items = Array.from(group.querySelectorAll('input:checked'));
        group.querySelector('summary small').textContent = items.length
          ? `${items.map((n) => n.parentNode.textContent.trim()).join(' · ')}  (${items.length}/4)`
          : '선택 안 함';
        for (const n of group.querySelectorAll('input')) n.disabled = items.length >= 4 && !n.checked;
      }
      save.dataset.unsaved = String(save.dataset.baseline !== capture());
      save.disabled = save.dataset.unsaved === 'false';
      if (!save.disabled) $('workspacePreferenceStatus').textContent = '저장 전';
    };
    options.forEach((group, i) => {
      const head = group.querySelector('strong'),
        check = group.querySelector('.template-defaults-checks');
      const detail = document.createElement('details');
      detail.id = i ? 'sdDocument' : 'sdYoutube';
      const summary = document.createElement('summary');
      summary.append(head, document.createElement('small'));
      detail.append(summary, check);
      group.append(detail);
    });
    save._recordSaved = () => {
      save.dataset.baseline = capture();
      update();
    };
    save.closest('section').addEventListener('change', () => {
      $('workspacePreferenceStatus').textContent = '';
      update();
    });
    update();
  }
  function saved(btn) {
    btn._recordSaved?.();
  }
  return { init, open, mark, defaults, saved, integrations, plaud };
})();

// Keep the server-backed view buttons and editor. A document has a single view chooser and a quick return to its source.
window.noteReading = (() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  let lastNote = '',
    lastSummary = '';
  function close() {
    for (const [id, panel] of [
      ['rdInfo', 'rdProperties'],
      ['rdSwitch', 'rdChoices'],
    ]) {
      $(id)?.setAttribute('aria-expanded', 'false');
      if ($(panel)) $(panel).hidden = true;
    }
  }
  function toggle(btn, panel) {
    const show = panel.hidden;
    close();
    closeToolsMenu();
    if (!show) return;
    btn.setAttribute('aria-expanded', 'true');
    panel.hidden = false;
    const first = panel.querySelector('.vtab.active') || panel.querySelector('button');
    if (first) first.focus({ preventScroll: true });
    if (panel.id === 'rdChoices' && first) $('viewTabs').scrollTop = Math.max(0, first.offsetTop - 48);
  }
  function date() {
    if (!$('rdWhen')) return;
    $('rdWhen').textContent = $('docTiming').textContent;
    $('rdInfo').setAttribute(
      'aria-label',
      `노트 정보 · ${$('rdClass').textContent} · ${$('rdWhen').textContent} · 날짜, 분류, 시리즈 편집`,
    );
  }
  function update() {
    const box = $('viewTabs'),
      btn = $('rdSwitch'),
      direct = $('rdSource');
    const keys = [...box.querySelectorAll('[data-view-key]')].map((b) => b.dataset.viewKey);
    const current = state.activeView;
    if (lastNote !== state.currentId) {
      lastNote = state.currentId;
      lastSummary = '';
    }
    const source = keys.find((k) => k === 'refined') || keys.find((k) => k === 'raw');
    if (current !== source && current !== 'raw' && current !== 'refined' && keys.includes(current))
      lastSummary = current;
    const summary = keys.includes(lastSummary)
      ? lastSummary
      : keys.find((k) => k !== 'raw' && k !== 'refined') || keys.find((k) => k !== source);
    const next = current === source ? summary : source;
    btn.firstElementChild.textContent = current ? viewLabel(current) : '양식 선택';
    btn.setAttribute('aria-label', `${btn.firstElementChild.textContent} · 보기 전환 및 요약 만들기`);
    direct.hidden = !next;
    if (next) {
      direct.textContent = viewLabel(next);
      direct.title = direct.textContent;
      direct.onclick = () => selectView(next);
    }
  }
  function mount(header) {
    close();
    closeToolsMenu();
    date();
    update();
    const info = $('rdInfo'),
      switcher = $('rdSwitch');
    if (info) info.onclick = () => toggle(info, $('rdProperties'));
    switcher.onclick = () => toggle(switcher, $('rdChoices'));
    $('createBtn').onclick = () => close();
  }
  function annotations(card) {
    const entry = card.querySelector('.note-annotations-entry-bar');
    if (entry) $('itemControls').prepend(entry);
  }
  document.addEventListener(
    'pointerdown',
    (e) => {
      if (!e.target.closest('.rd-info,#rdSwitch,#rdChoices,#viewContextMenu,#noteTimingDialog')) close();
    },
    true,
  );
  document.addEventListener(
    'keydown',
    (e) => {
      if (
        e.key !== 'Escape' ||
        document.querySelector('dialog[open]') ||
        (typeof viewMenuTarget !== 'undefined' && viewMenuTarget)
      )
        return;
      const trigger =
        $('rdInfo')?.getAttribute('aria-expanded') === 'true'
          ? $('rdInfo')
          : $('rdSwitch')?.getAttribute('aria-expanded') === 'true'
            ? $('rdSwitch')
            : $('toolsMenu')?.classList.contains('show')
              ? $('toolsBtn')
              : null;
      if (trigger) {
        e.preventDefault();
        e.stopPropagation();
        close();
        closeToolsMenu();
        trigger.focus({ preventScroll: true });
      }
    },
    true,
  );
  document.addEventListener('focusin', (e) => {
    if (!e.target.closest('#rdChoices,#rdSwitch,.rd-info,#viewContextMenu,dialog')) close();
  });
  return { mount, annotations, update, close, date };
})();

// Reader popups follow the actual trigger, including in short desktop windows.
(() => {
  const controls = [['rdSwitch','rdChoices'],['rdInfo','rdProperties'],['toolsBtn','toolsMenu']];
  let frame = 0;
  function position() {
    frame = 0;
    const gutter = 12, gap = 5, viewport = window.visualViewport;
    const left = (viewport?.offsetLeft ?? 0) + gutter;
    const top = (viewport?.offsetTop ?? 0) + gutter;
    const right = left + (viewport?.width ?? document.documentElement.clientWidth) - 2*gutter;
    const bottom = top + (viewport?.height ?? innerHeight) - 2*gutter;
    for (const [trigger, id] of controls) {
      const button = document.getElementById(trigger), menu = document.getElementById(id);
      if (!button || !menu || button.getAttribute('aria-expanded') !== 'true' || !menu.getClientRects().length) continue;
      const box = button.getBoundingClientRect();
      const below = bottom - box.bottom - gap, above = box.top - gap - top;
      const up = below < Math.min(200, menu.scrollHeight) && above > below;
      menu.style.setProperty('--pop-height', `${Math.max(0, up ? above : below)}px`);
      menu.style.setProperty('--pop-width', `${Math.max(0, right-left)}px`);
      const anchor = id === 'toolsMenu' ? box.right - menu.offsetWidth : box.left;
      const x = Math.max(left, Math.min(anchor, right - menu.offsetWidth));
      const y = up ? box.top - gap - menu.offsetHeight : box.bottom + gap;
      menu.style.setProperty('--pop-x', `${x}px`);
      menu.style.setProperty('--pop-y', `${Math.max(top, Math.min(y, bottom-menu.offsetHeight))}px`);
    }
  }
  function schedule() {
    if (!frame) frame = requestAnimationFrame(position);
  }
  function sync() {
    const visible = controls.some(([trigger]) => document.getElementById(trigger)?.getAttribute('aria-expanded') === 'true');
    const listen = visible ? 'addEventListener' : 'removeEventListener';
    document[listen]('scroll', schedule, true);
    window[listen]('resize', schedule);
    window.visualViewport?.[listen]('resize', schedule);
    window.visualViewport?.[listen]('scroll', schedule);
    if (visible) position();
  }
  new MutationObserver((events) => {
    if (events.some(({target}) => controls.some(([trigger]) => trigger === target.id))) sync();
  }).observe(document.documentElement,{attributes:true,attributeFilter:['aria-expanded'],subtree:true});
})();
