(() => {
  function repairFlowchart(source) {
    if (!/^\s*(?:%%[^\r\n]*[\r\n]+\s*)*(?:flowchart|graph)\s+(?:TB|TD|BT|RL|LR)\b/i.test(source)) return source;
    // Generated labels can double the opening quote or close it before a parenthetical suffix.
    return source
      .replace(/\["{1,2}([^"\r\n]*)"(?:[ \t]*\\n[ \t]*|[ \t]+)(\([^"\r\n]*\))"\]/g, '["$1 $2"]')
      .replace(/\[("[^"\[\]\r\n]*")[ \t]+(-->|---)/g, '[$1] $2');
  }

  function inferFlowchart(source) {
    // Older generated mermaid fences may contain only node/edge statements.
    // Never guess for directives, prose, sequence arrows or other declared diagrams.
    const lines = source.split(/\r?\n/).map(t => t.trim()).filter(Boolean);
    if (!lines.length || !lines.some(line => /(?:-->|==>|-\.->)(?!>)/.test(line))) return source;
    if (!lines.every(line => /^[A-Za-z_][\w-]*(?:\s*(?:\[|\(|\{|-->(?!>)|==>|-\.->))/.test(line)
        && !/^(?:click|style|classDef|linkStyle|subgraph|end|sequenceDiagram)\b/i.test(line)
        && !/-->>|%%|<script/i.test(line))) return source;
    return 'flowchart TD\n' + source;
  }

  async function render(id, source, mount) {
    let candidate = inferFlowchart(source.trim());
    try {
      await window.mermaid.parse(candidate);
    } catch (error) {
      const repaired = repairFlowchart(candidate);
      if (repaired === candidate) throw error;
      await window.mermaid.parse(repaired);
      candidate = repaired;
    }
    return window.mermaid.render(id, candidate, mount);
  }
  window.notesDeskMermaid = { render };
})();

(async () => {
  const body = document.querySelector("body[data-print-state]");
  if (!body) return;
  const figures = document.querySelectorAll("figure.mermaid-diagram");
  const sourceImages = Array.from(document.images);
  let diagramFailures = document.querySelectorAll(".diagram-error").length;
  const typeface = 'Arial, "Liberation Sans", "DejaVu Sans", "Noto Sans CJK KR", "Apple SD Gothic Neo", "Malgun Gothic", sans-serif';

  try {
    if (document.readyState !== "complete") {
      await new Promise((resolve) => window.addEventListener("load", resolve, { once: true }));
    }
    await document.fonts.ready;
    if (figures.length) {
      window.mermaid.initialize({
        startOnLoad: false,
        securityLevel: "strict",
        suppressErrorRendering: true,
        deterministicIds: true,
        deterministicIDSeed: "notes-desk-print",
        theme: "base",
        fontFamily: typeface,
        themeVariables: {
          fontFamily: typeface,
          primaryColor: "#f5f2eb",
          primaryBorderColor: "#8a7254",
          primaryTextColor: "#211f1b",
          lineColor: "#5e655e",
          secondaryColor: "#e6eee8",
          tertiaryColor: "#f8f8f4",
        },
        flowchart: { htmlLabels: false, useMaxWidth: false },
        maxTextSize: 60000,
      });
    }

    for (const [index, figure] of figures.entries()) {
      const id = `notes-print-diagram-${index + 1}`;
      const mount = document.createElement("div");
      mount.className = "mermaid-render-area";
      body.append(mount);
      try {
        const source = figure.querySelector("pre").textContent;
        const { svg } = await window.notesDeskMermaid.render(id, source, mount);
        const image = new Image();
        image.alt = "Mermaid 도표";
        image.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg);
        figure.replaceChildren(image);
      } catch {
        diagramFailures += 1;
        const message = document.createElement("p");
        message.className = "diagram-error";
        message.textContent = "Mermaid 문법을 확인하세요. 이 도표를 인쇄하지 못했습니다.";
        figure.replaceChildren(message);
      } finally {
        mount.remove();
        document.getElementById("d" + id)?.remove();
      }
    }

    for (const image of sourceImages) {
      if (!image.complete || !image.naturalWidth) {
        diagramFailures += 1;
        const message = document.createElement("p");
        message.className = "diagram-error";
        message.textContent = "이 시각 자료를 인쇄하지 못했습니다.";
        image.replaceWith(message);
      }
    }

    body.dataset.diagramFailures = String(diagramFailures);
    body.dataset.printState = "ready";
  } catch {
    body.dataset.printState = "failed";
  } finally {
    for (const script of Array.from(document.scripts)) script.remove();
  }
})();
