(() => {
  "use strict";

  const languages = [["ko", "한국어"], ["en", "영어"], ["ja", "일본어"], ["zh", "중국어"],
    ["es", "스페인어"], ["fr", "프랑스어"], ["de", "독일어"], ["vi", "베트남어"]];
  const formats = [["audio/webm;codecs=opus", "webm"], ["audio/mp4", "m4a"], ["audio/ogg;codecs=opus", "ogg"]];
  const limit = 256 * 1024 * 1024;
  const maxRecordingMs = 4 * 60 * 60 * 1000;
  const speakOptions = '<option value="">자동 감지</option>' + languageOptions();
  const translateOptions = '<option value="">번역 안 함</option>' + languageOptions();

  function languageOptions() {
    return languages.map(([code, name]) => `<option value="${code}">${name}</option>`).join("");
  }

  function timestamp(ms) {
    const seconds = Math.floor(ms / 1000);
    const parts = [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60];
    return (parts[0] ? parts : parts.slice(1)).map(part => String(part).padStart(2, "0")).join(":");
  }

  function asWav(pcm) {
    const header = new ArrayBuffer(44);
    const view = new DataView(header);
    const waveHeader = new Uint8Array(header);
    for (const [offset, name] of [[0, "RIFF"], [8, "WAVEfmt "], [36, "data"]]) {
      for (let i = 0; i < name.length; i++) waveHeader[offset + i] = name.charCodeAt(i);
    }
    view.setUint32(4, 36 + pcm.byteLength, true);
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, 16000, true);
    view.setUint32(28, 32000, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    view.setUint32(40, pcm.byteLength, true);
    return new Blob([header, pcm], {type: "audio/wav"});
  }

  function workQueue(run, onOverflow) {
    let active = 0;
    const pending = [];
    function drain() {
      while (active < 2 && pending.length) {
        active++;
        run(pending.shift()).finally(() => { active--; drain(); });
      }
    }
    return item => {
      if (pending.length >= 4) {
        onOverflow(pending.shift());
      }
      pending.push(item);
      drain();
    };
  }

  function mount(root, {request, assetUrl, storageKey, onOpenNote, onStatus, onStage} = {}) {
    if (!root) return null;
    root.classList.add("live-recorder");
    root.innerHTML = `
      <label class="live-field">제목 <input type="text" maxlength="180" data-title placeholder="제목 (선택)"></label>
      <div class="live-options">
        <label class="live-field">녹음 언어 <select data-source-language>${speakOptions}</select></label>
        <label class="live-field">자막 번역 <select data-target-language>${translateOptions}</select></label>
      </div>
      <label class="live-caption-check"><input type="checkbox" data-captions checked> 실시간 자막</label>
      <p class="live-hint">실시간 자막을 켜면 녹음 일부를 Groq에, 번역을 선택하면 자막을 연결된 AI 모델에 전송합니다.</p>
      <div class="live-controls">
        <button type="button" class="btn btn-primary" data-main>녹음 시작</button>
        <span class="live-timer" data-timer aria-label="녹음 시간">00:00</span>
        <span class="live-controls-spacer"></span>
        <button type="button" class="btn live-icon-btn" data-download hidden aria-label="음성 다운로드" title="음성 다운로드"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m7 10 5 5 5-5"/><path d="M12 15V3"/></svg></button>
        <button type="button" class="btn live-icon-btn" data-reset hidden aria-label="현재 녹음 폐기" title="현재 녹음 폐기"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M10 11v6"/><path d="M14 11v6"/></svg></button>
      </div>
      <p class="live-status" role="status" data-status hidden></p>
      <section class="live-pane" data-live-pane hidden>
        <h4>실시간 자막</h4>
        <p class="live-hint" role="status" data-caption-status></p>
        <ol class="live-lines" data-lines aria-label="실시간 자막"></ol>
      </section>
      <section class="live-pane" data-memo-pane hidden>
        <h4>녹음 메모</h4>
        <label class="live-field">현재 시점에 남기기 <textarea data-memo maxlength="4000" rows="2"></textarea></label>
        <button type="button" class="btn" data-add-memo>메모 추가</button>
        <ul class="live-memos" data-memos aria-label="녹음 메모"></ul>
      </section>`;
    const ui = Object.fromEntries(["title", "source-language", "target-language", "captions", "main", "timer",
      "download", "reset", "status", "live-pane", "caption-status", "lines", "memo-pane", "memo",
      "add-memo", "memos"].map(id => [id, root.querySelector(`[data-${id}]`)]));
    const supported = Boolean(navigator.mediaDevices?.getUserMedia && window.MediaRecorder);
    const AudioContext = window.AudioContext || window.webkitAudioContext;
    const canCaption = Boolean(AudioContext && window.AudioWorkletNode);
    const stages = {
      idle: ["녹음 시작", ""],
      starting: ["마이크 연결 중…", "마이크 연결 중"],
      recording: ["녹음 종료", "녹음 중"],
      stopping: ["녹음 마무리 중…", "녹음 저장 대기"],
      draft: ["전사 시작", "녹음 완료 · 변환 대기"],
      uploading: ["녹음 업로드 중…", "녹음 전사 중"],
      processing: ["전사 중…", "녹음 전사 중"],
      paused: ["전사 상태 확인", "녹음 전사 상태 확인"],
      memo: ["메모 저장 재시도", "녹음 메모 저장 대기"],
      done: ["완성된 노트 보기", "녹음 전사 완료"],
    };

    let stage = "idle";
    let capture = null;
    let file = null;
    let media = null;
    let jobId = "";
    let itemId = "";
    let memos = [];
    let memosSaved = false;
    let elapsed = 0;
    let uploadLanguage = "";
    let lastIndicator = "";

    function render(next, message = "") {
      stage = next;
      onStage?.(next);
      const [label, indicator] = stages[next];
      const capturing = stage === "recording";
      ui.main.textContent = label;
      ui.main.disabled = !supported && stage === "idle" || ["starting", "stopping", "uploading", "processing"].includes(stage);
      ui.main.hidden = stage === "draft";
      ui.status.textContent = message;
      ui.status.hidden = !message;
      ui.download.hidden = !file;
      ui.reset.hidden = !["draft", "paused", "memo", "done"].includes(stage);
      ui.title.disabled = !["idle", "recording", "draft"].includes(stage);
      ui["source-language"].disabled = stage !== "idle";
      ui["target-language"].disabled = !canCaption || !ui.captions.checked;
      ui.captions.disabled = !canCaption || stage !== "idle";
      ui["memo-pane"].hidden = !(stage === "recording" || stage === "draft");
      ui.memo.disabled = !(capturing || stage === "draft") || memos.length >= 200;
      ui["add-memo"].disabled = ui.memo.disabled || !ui.memo.value.trim();
      if (indicator !== lastIndicator) {
        lastIndicator = indicator;
        onStatus?.(indicator);
      }
    }

    function persist() {
      try {
        if (jobId || itemId) sessionStorage.setItem(storageKey, JSON.stringify({jobId, itemId, memos, memosSaved}));
        else sessionStorage.removeItem(storageKey);
      } catch {}
    }

    function renderMemos() {
      ui.memos.replaceChildren(...memos.map(memo => {
        const li = document.createElement("li");
        const time = document.createElement("time");
        time.textContent = timestamp(memo.time_ms);
        li.append(time, document.createTextNode(memo.text));
        return li;
      }));
    }

    function captionStatus(c, message) {
      if (capture === c) ui["caption-status"].textContent = message;
    }

    const enqueueTranslation = workQueue(async ({c, line, text, language}) => {
      if (c !== capture) return;
      try {
        const result = await request("/api/live-caption/translation", {
          method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({text, language}), signal: c.requests.signal,
        });
        if (c === capture && line.isConnected) line.textContent = result.text;
      } catch (error) {
        if (c === capture && !c.requests.signal.aborted) line.textContent = error.message || "번역을 받지 못했습니다.";
      }
    }, ({line}) => { line.textContent = "번역 요청이 지연되어 이 구간을 건너뛰었습니다."; });

    const enqueueCaption = workQueue(async ({c, pcm, start, target}) => {
      if (c !== capture || c.captionDisabled) return;
      const params = new URLSearchParams({language: c.language});
      try {
        const result = await request(`/api/live-caption?${params}`, {
          method: "POST", headers: {"Content-Type": "audio/wav"}, body: asWav(pcm), signal: c.requests.signal,
        });
        if (c !== capture || c.captionDisabled) return;
        if (!result.text) return;
        const list = ui.lines;
        const item = document.createElement("li");
        const time = document.createElement("time");
        const text = document.createElement("span");
        item.dataset.start = String(start);
        time.textContent = timestamp(start);
        text.textContent = result.text;
        item.append(time, text);
        const following = Array.from(list.children).find(line => Number(line.dataset.start) > start);
        const autoScroll = list.scrollHeight - list.scrollTop - list.clientHeight < 56;
        list.insertBefore(item, following || null);
        if (list.children.length > 160) list.firstElementChild.remove();
        if (autoScroll) list.scrollTop = list.scrollHeight;
        captionStatus(c, "");
        if (target) {
          const line = document.createElement("span");
          line.className = "live-translation";
          line.textContent = "번역 중…";
          item.append(line);
          enqueueTranslation({c, line, text: result.text, language: target});
        }
      } catch (error) {
        if (c !== capture || c.requests.signal.aborted) return;
        captionStatus(c, error.message || "실시간 자막을 받지 못했습니다. 녹음은 계속됩니다.");
        if (error.status === 400) c.captionDisabled = true;
      }
    }, ({c}) => captionStatus(c, "실시간 자막이 지연되어 일부 구간을 건너뛰었습니다. 원본 녹음은 계속됩니다."));

    async function startCaptions(c) {
      if (!c.context) return;
      try {
        await c.context.audioWorklet.addModule(assetUrl);
        if (capture !== c || stage !== "recording") return;
        const source = c.context.createMediaStreamSource(c.stream);
        const processor = new AudioWorkletNode(c.context, "notes-desk-pcm", {outputChannelCount: [1]});
        const mute = c.context.createGain();
        mute.gain.value = 0;
        c.processor = processor;
        let start = performance.now() - c.startedAt;
        let pending = [], pendingBytes = 0, pendingStart = start;
        processor.port.onmessage = ({data}) => {
          if (data === "flushed") return c.flush?.();
          if (capture !== c || c.captionDisabled || !(data instanceof ArrayBuffer)) return;
          if (!pendingBytes) pendingStart = start;
          pending.push(data); pendingBytes += data.byteLength;
          start += data.byteLength / 32;
          if (pendingBytes < 32000) return;
          const merged = new Uint8Array(pendingBytes);
          let offset = 0;
          for (const part of pending) { merged.set(new Uint8Array(part), offset); offset += part.byteLength; }
          pending = []; pendingBytes = 0;
          const samples = new Int16Array(merged.buffer, merged.byteOffset, merged.byteLength >> 1);
          let peak = 0;
          for (let i = 0; i < samples.length; i++) { const v = Math.abs(samples[i]); if (v > peak) peak = v; }
          if (peak > 100) enqueueCaption({c, pcm: merged.buffer, start: pendingStart, target: ui["target-language"].value});
        };
        processor.onprocessorerror = () => {
          c.captionDisabled = true;
          captionStatus(c, "이 브라우저에서 실시간 자막을 처리하지 못했습니다. 원본 녹음은 계속됩니다.");
        };
        source.connect(processor).connect(mute).connect(c.context.destination);
        await c.context.resume();
      } catch {
        captionStatus(c, "이 브라우저에서 실시간 자막을 시작하지 못했습니다. 원본 녹음은 계속됩니다.");
      }
    }

    function releaseMedia(c) {
      c.stream?.getTracks().forEach(track => track.stop());
      if (c.context && c.context.state !== "closed") c.context.close().catch(() => {});
    }

    async function begin() {
      render("starting", "마이크 사용을 허용해 주세요.");
      const c = {parts: [], bytes: 0, startedAt: 0, language: ui["source-language"].value,
        requests: new AbortController(), captionDisabled: false};
      capture = c;
      uploadLanguage = c.language;
      ui.lines.replaceChildren();
      ui["live-pane"].hidden = !ui.captions.checked;
      captionStatus(c, "음성이 들어오면 자막을 표시합니다.");
      try {
        if (canCaption && ui.captions.checked) {
          try {
            c.context = new AudioContext();
            c.context.resume().catch(() => {});
          } catch {
            captionStatus(c, "실시간 자막을 시작하지 못했습니다. 원본 녹음은 계속됩니다.");
          }
        }
        c.stream = await navigator.mediaDevices.getUserMedia({audio: true});
        const mime = formats.find(([type]) => MediaRecorder.isTypeSupported(type))?.[0];
        c.recorder = mime ? new MediaRecorder(c.stream, {mimeType: mime}) : new MediaRecorder(c.stream);
        c.recorder.ondataavailable = ({data}) => {
          if (!data.size) return;
          c.parts.push(data);
          c.bytes += data.size;
          if (stage === "recording" && c.bytes >= limit - 2 * 1024 * 1024) stop();
        };
        c.recorder.onstop = () => finish(c);
        c.recorder.onerror = () => {
          c.failed = true;
          if (stage === "recording") stop();
        };
        c.startedAt = performance.now();
        c.recorder.start(1000);
        render("recording");
        c.timer = setInterval(() => {
          elapsed = performance.now() - c.startedAt;
          ui.timer.textContent = timestamp(elapsed);
          if (elapsed >= maxRecordingMs - 3000) stop();
        }, 250);
        startCaptions(c);
      } catch (error) {
        releaseMedia(c);
        c.requests.abort();
        capture = null;
        ui["live-pane"].hidden = true;
        render("idle", error?.name === "NotAllowedError" ? "브라우저에서 마이크를 허용한 뒤 다시 시작해 주세요."
          : "마이크를 시작하지 못했습니다. 마이크 연결을 확인해 주세요.");
      }
    }

    function addMemo() {
      const text = ui.memo.value.trim();
      if (!text || !(stage === "recording" || stage === "draft") || memos.length >= 200) return;
      const time_ms = stage === "recording" ? Math.round(performance.now() - capture.startedAt) : Math.round(elapsed);
      const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), x => x.toString(16).padStart(2, "0")).join("");
      memos.push({id, time_ms, text});
      ui.memo.value = "";
      renderMemos();
      render(stage);
      if (!ui.memo.disabled) ui.memo.focus();
    }

    function stop() {
      if (stage !== "recording") return;
      if (ui.memo.value.trim()) addMemo();
      render("stopping");
      if (capture.recorder.state !== "inactive") capture.recorder.stop();
    }

    async function finish(c) {
      if (capture !== c) return;
      if (stage === "recording") {
        if (ui.memo.value.trim()) addMemo();
        render("stopping");
      }
      clearInterval(c.timer);
      elapsed = performance.now() - c.startedAt;
      ui.timer.textContent = timestamp(elapsed);
      c.stream.getTracks().forEach(track => track.stop());
      if (c.processor) {
        await new Promise(resolve => {
          const timeout = setTimeout(resolve, 200);
          c.flush = () => { clearTimeout(timeout); resolve(); };
          c.processor.port.postMessage("flush");
        });
      }
      releaseMedia(c);
      const type = (c.recorder.mimeType || c.parts[0]?.type || "").split(";")[0].toLowerCase();
      const ext = ({ "audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "m4a" })[type];
      if (!c.bytes || !ext) {
        memos = [];
        render("idle", "사용 가능한 녹음 파일을 만들지 못했습니다. 마이크와 브라우저를 확인해 주세요.");
        return;
      }
      const suffix = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
      file = new File(c.parts, `브라우저 녹음 ${suffix}.${ext}`, {type});
      c.parts.length = 0;
      render("draft", c.failed || file.size > limit
        ? "녹음이 중단됐습니다. 저장한 부분을 내려받거나 가능한 경우 전사해 주세요."
        : "녹음이 끝났습니다. 전사하거나 폐기할 수 있습니다.");
    }

    async function saveMemos() {
      if (memos.length && !memosSaved) {
        try {
          await request(`/api/items/${encodeURIComponent(itemId)}/annotations`, {
            method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({memos}),
          });
        } catch (error) {
          render("memo", `음성 전사는 끝났지만 메모를 저장하지 못했습니다. ${error.message}`);
          return;
        }
        memosSaved = true;
        persist();
      }
      render("done", "전사가 완료됐습니다.");
    }

    async function monitor() {
      render("processing", "전사와 노트 생성을 시작했습니다. 이 창을 닫아도 계속됩니다.");
      let failures = 0;
      while (jobId) {
        let job;
        try {
          ({job} = await request(`/api/jobs/${encodeURIComponent(jobId)}`));
          failures = 0;
        } catch (error) {
          if (error.status === 404) {
            jobId = "";
            persist();
            render(file ? "draft" : "idle", "전사 작업을 찾을 수 없습니다. 전사 목록을 확인해 주세요.");
            return;
          }
          if (++failures === 3) {
            render("paused", "연결을 복구한 뒤 상태를 다시 확인할 수 있습니다.");
            return;
          }
        }
        if (job?.status === "error" || job?.status === "done" && !job.result?.item_id) {
          jobId = "";
          persist();
          render(file ? "draft" : "idle", job.error || job.result?.error || "전사를 완료하지 못했습니다.");
          return;
        }
        if (job?.status === "done") {
          itemId = job.result.item_id;
          jobId = "";
          persist();
          await saveMemos();
          return;
        }
        await new Promise(resolve => setTimeout(resolve, 2500));
      }
    }

    async function submit() {
      if (!file || jobId || stage === "uploading") return;
      if (file.size > limit) {
        render("draft", "256MB 이하인 녹음만 전사할 수 있습니다. 먼저 음성을 내려받아 주세요.");
        return;
      }
      render("uploading", "녹음 원본을 업로드하는 중입니다.");
      const headers = {"Content-Type": "application/octet-stream", "X-Notes-Filename": encodeURIComponent(file.name),
        "X-Notes-Audio-Language": uploadLanguage};
      if (ui.title.value.trim()) headers["X-Notes-Title"] = encodeURIComponent(ui.title.value.trim());
      try {
        const result = await request("/api/ingest/audio", {method: "POST", headers, body: file});
        if (!result.job_id) throw new Error("전사 작업 번호를 받지 못했습니다.");
        jobId = result.job_id;
        persist();
      } catch (error) {
        render("draft", error instanceof TypeError ? "네트워크에 다시 연결되면 전사를 재시도해 주세요." : error.message);
        return;
      }
      await monitor();
    }

    function reset() {
      capture?.requests.abort();
      capture = null;
      if (media) URL.revokeObjectURL(media);
      media = null;
      file = null;
      jobId = "";
      itemId = "";
      elapsed = 0;
      memos = [];
      memosSaved = false;
      ui.title.value = "";
      ui.memo.value = "";
      ui.timer.textContent = "00:00";
      ui.lines.replaceChildren();
      ui["live-pane"].hidden = true;
      persist();
      renderMemos();
      render("idle");
    }

    ui.main.onclick = async () => {
      if (stage === "idle") return begin();
      if (stage === "recording") return stop();
      if (stage === "draft") return submit();
      if (stage === "paused") return monitor();
      if (stage === "memo") return saveMemos();
      if (stage === "done" && await onOpenNote?.(itemId) !== false) reset();
    };
    ui.reset.onclick = () => {
      const losesUnsaved = stage !== "done";
      const message = jobId
        ? "전사 작업이 서버에서 계속 진행됩니다. 완료된 전사는 전사 목록에 올라갑니다. 새 녹음을 시작할까요?"
        : "현재 녹음을 버릴까요? 버린 녹음은 복구할 수 없습니다.";
      if (!losesUnsaved || window.confirm(message)) reset();
    };
    ui.download.onclick = async () => {
      if (!file || ui.download.disabled) return;
      const type = (file.type || "").toLowerCase();
      const convert = type.includes("webm") || type.includes("ogg");
      const originalHTML = ui.download.innerHTML;
      let blob = file;
      let name = file.name;
      if (convert) {
        ui.download.disabled = true;
        ui.download.textContent = "변환 중…";
        try {
          const base = assetUrl.endsWith("/assets/recording-pcm.js") ? assetUrl.slice(0, -"/assets/recording-pcm.js".length) : "";
          const response = await fetch(`${base}/api/audio/convert`, {
            method: "POST",
            headers: {"Content-Type": "application/octet-stream", "X-Notes-Filename": encodeURIComponent(file.name)},
            body: file,
          });
          if (!response.ok) throw new Error("convert failed");
          blob = await response.blob();
          name = file.name.replace(/\.[^.]+$/, ".m4a");
        } catch {
          blob = file;
          name = file.name;
        } finally {
          ui.download.disabled = false;
          ui.download.innerHTML = originalHTML;
        }
      }
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    };
    ui.captions.onchange = () => render(stage, ui.status.textContent);
    ui["add-memo"].onclick = addMemo;
    ui.memo.oninput = () => { ui["add-memo"].disabled = memos.length >= 200 || !ui.memo.value.trim(); };
    ui.memo.onkeydown = event => {
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && !event.isComposing) {
        event.preventDefault();
        addMemo();
      }
    };
    window.addEventListener("beforeunload", event => {
      if (!["starting", "recording", "stopping", "draft", "uploading"].includes(stage)) return;
      event.preventDefault();
      event.returnValue = "";
    });

    if (!canCaption) ui.captions.checked = false;
    render("idle", !supported ? "이 페이지에서 마이크를 사용할 수 없습니다. HTTPS로 접속하거나 녹음 파일을 올려 주세요."
      : !canCaption ? "이 브라우저에서는 실시간 자막을 사용할 수 없습니다. 녹음 후 전사는 가능합니다." : "");
    try {
      const saved = JSON.parse(sessionStorage.getItem(storageKey));
      if (saved?.jobId || saved?.itemId) {
        ({jobId, itemId, memos, memosSaved} = saved);
        renderMemos();
        if (jobId) monitor();
        else saveMemos();
      }
    } catch {}
    return {setVisible: visible => { root.hidden = !visible; }, isRecording: () => stage === "recording", isDraft: () => stage === "draft", submitDraft: () => { if (stage === "draft") return submit(); }};
  }

  window.notesDeskRecording = {mount};
})();
