// Invoked only on the selected NotesDesk page. Stage a draft, never submit it.
((packet) => {
  if (location.origin + location.pathname !== packet.page) return 'blocked';
  const el = id => document.getElementById(id);
  if (typeof openIngestModal !== 'function' || typeof setImportFiles !== 'function' || !el('ingestUrl')) return 'wait';
  const busy = () => !!document.querySelector('dialog[open],.modal-backdrop.show') ||
    (typeof liveRecorder !== 'undefined' && (liveRecorder?.isRecording() || liveRecorder?.isDraft()));
  if (busy()) return 'busy';
  const input = el('ingestUrl');
  const text = packet.text.trim();
  const url = !packet.files.length && (typeof sharedDeskLink === 'function'
    ? sharedDeskLink(text) : (!/\s/.test(text) && validImportLink(text) ? text : ''));
  const occupied = () => url ? (input.value && input.value !== url) :
    (ingestFiles.length || (!!recording.file && !recording.jobId));
  if (occupied()) {
    openIngestModal(url ? 'url' : recording.file ? 'audio' : 'file');
    return 'busy';
  }
  if (url) {
    input.value = url;
    openIngestModal('url');
    return 'done';
  }
  const result = {id:packet.id, status:'loading'};
  window.ndSharedDraft = result;
  (async () => {
    const files = [];
    for (const item of packet.files) {
      const response = await fetch(item.url, {cache:'no-store', redirect:'error', credentials:'omit', referrerPolicy:'no-referrer'});
      if (!response.ok || response.headers.get('X-Notes-Share') !== packet.id) throw Error('Unavailable');
      const blob = await response.blob();
      if (!blob.size || (item.size >= 0 && blob.size !== item.size)) throw Error('Incomplete');
      files.push(new File([blob], item.name, {type:item.mime, lastModified:Date.now()+files.length}));
    }
    if (!files.length && text) files.push(new File([packet.text], '공유한 글.txt', {type:'text/plain;charset=utf-8'}));
    if (!files.length) throw Error('Empty');
    if (busy() || occupied()) { result.status = 'busy'; return; }
    openIngestModal('file');
    setImportFiles(files);
    result.status = 'done';
  })().catch(() => { result.status = 'error'; });
  return result.status;
})
