(() => {
  "use strict";

  const tokenKey = "NOTES_DESK_NOTION_API_KEY";
  const hosts = new Set(["notion.so", "www.notion.so", "notion.com", "www.notion.com", "app.notion.com", "notion.site"]);

  function isNotionUrl(value) {
    try {
      const {hostname} = new URL(value);
      return hosts.has(hostname) || hostname.endsWith(".notion.site");
    } catch {
      return false;
    }
  }

  function settingsMarkup(config) {
    const stored = Boolean(config?.configured?.[tokenKey]);
    return `<article class="meeting-app integration-row" data-notion-settings data-connection-state="${stored ? "connected" : "disconnected"}" aria-labelledby="notionSettingsTitle">
      <div class="meeting-app-header">
        <div class="meeting-app-brand">
          <span class="meeting-app-mark" aria-hidden="true"><strong>N</strong></span><h4 id="notionSettingsTitle">Notion</h4>
        </div>
        <div class="meeting-app-badges"><span class="meeting-app-badge" data-notion-status>${stored ? "토큰 저장됨" : "연결 안 됨"}</span>
        <button type="button" class="btn btn-sm integration-toggle" data-integration-toggle aria-expanded="false" aria-controls="notion-detail">연결 설정</button></div>
      </div>
      <p class="meeting-app-status">페이지와 AI 회의록을 링크로 가져오기</p>
      <div class="integration-detail" data-integration-detail id="notion-detail" hidden>
        <form data-notion-form autocomplete="off">
          <p class="settings-note">Notion에서 읽기 권한이 있는 내부 연결을 만들고, 가져올 페이지를 그 연결에 추가해 주세요.
            <a href="https://www.notion.com/help/add-and-manage-connections-with-the-api" target="_blank" rel="noopener noreferrer">Notion 연결 안내</a>
          </p>
          <div class="field">
            <label for="notionKey">Notion 연결 토큰</label>
            <input id="notionKey" type="password" name="token" autocomplete="new-password" maxlength="8192" autocapitalize="off" spellcheck="false"/>
          </div>
          <div class="connection-actions">
            <button type="submit" class="btn btn-primary btn-sm">저장</button>
            <button type="button" class="btn btn-ghost btn-sm" data-notion-remove ${stored ? "" : "hidden"}>토큰 제거</button>
          </div>
          <p class="settings-note" data-notion-feedback role="status"></p>
        </form>
      </div>
    </article>`;
  }

  function bindSettings(panel, {settingsJson, settingsMessage, sortCards}) {
    const card = panel.querySelector("[data-notion-settings]");
    if (!card) return;
    const form = card.querySelector("[data-notion-form]");
    const field = form.elements.token;
    const save = form.querySelector('button[type="submit"]');
    const remove = form.querySelector("[data-notion-remove]");
    const status = form.querySelector("[data-notion-feedback]");
    const badge = card.querySelector("[data-notion-status]");
    let pending = false;
    async function update(clear) {
      if (pending) return;
      if (!clear && !field.value.trim()) {
        settingsMessage("Notion 연결 토큰을 입력해 주세요.", true, status);
        field.focus();
        return;
      }
      const payload = clear ? {clear: [tokenKey]} : {values: {[tokenKey]: field.value.trim()}};
      pending = field.disabled = save.disabled = remove.disabled = true;
      settingsMessage("저장 중…", false, status);
      try {
        const saved = await settingsJson("/api/settings/connections", {
          method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
        });
        if (!card.isConnected) return;
        const stored = Boolean(saved.configured?.[tokenKey]);
        card.dataset.connectionState = stored ? "connected" : "disconnected";
        badge.textContent = stored ? "토큰 저장됨" : "연결 안 됨";
        remove.hidden = !stored;
        field.value = "";
        sortCards();
        settingsMessage(stored ? "토큰을 저장했습니다. + 추가의 링크 탭에서 가져올 수 있습니다."
          : "Notion 연결 토큰을 제거했습니다.", false, status);
      } catch (error) {
        if (card.isConnected) settingsMessage(error.message, true, status);
      } finally {
        pending = field.disabled = save.disabled = remove.disabled = false;
      }
    }
    form.addEventListener("submit", event => {
      event.preventDefault();
      update(false);
    });
    remove.addEventListener("click", () => update(true));
  }

  window.NotionImport = {isNotionUrl, settingsMarkup, bindSettings};
})();
