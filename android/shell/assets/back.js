(page => {
  if (location.origin + location.pathname !== page) return 'exit';
  const el = id => document.getElementById(id);
  const visible = id => el(id)?.getClientRects().length > 0;
  const dialog = [...document.querySelectorAll('dialog[open]')].at(-1);
  const recordingNow = typeof liveRecorder !== 'undefined' && (liveRecorder?.isRecording() || liveRecorder?.isDraft());
  if (dialog) {
    if (dialog.id === 'ingestModal' && visible('intakeBack') && !recordingNow) el('intakeBack').click();
    else if (dialog.requestClose) dialog.requestClose();
    else if (dialog.dispatchEvent(new Event('cancel',{cancelable:true}))) dialog.close();
    return 'handled';
  }
  const box = el('libraryDesk');
  const library = box && !box.hidden;
  const escape = () => document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true}));
  if (document.querySelector('.modal-backdrop.show') || ['rdProperties','rdChoices','toolsMenu','viewContextMenu','citationPreview'].some(visible)) {
    escape(); return 'handled';
  }
  if (typeof state === 'undefined') return 'exit';
  if (state.chatOpen) { toggleChat(false); return 'handled'; }
  if (library && (box.classList.contains('drawer') || visible('libBatch'))) { escape(); return 'handled'; }
  if (library && el('libSearch')?.value) {
    el('libSearch').value = '';
    el('libSearch').dispatchEvent(new Event('input',{bubbles:true}));
    return 'handled';
  }
  if (!library && window.noteLibrary && el('libBack')) { el('libBack').click(); return 'handled'; }
  return recordingNow || state.editMode || (typeof ingestFiles !== 'undefined' && ingestFiles.length) || el('ingestUrl')?.value ||
    (typeof recording !== 'undefined' && recording.file && !recording.jobId) ? 'confirm' : 'exit';
})
