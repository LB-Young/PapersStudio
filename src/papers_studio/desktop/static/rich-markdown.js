// Capture TeX before Markdown processes escapes, emphasis and line breaks.
function paperMath(md) {
  md.inline.ruler.before("escape", "paper_math", (state, silent) => {
    const { src, pos, posMax } = state;
    const pair = src.slice(pos, pos + 2);
    const close = { "$$": "$$", "\\(": "\\)", "\\[": "\\]" }[pair] || (src[pos] === "$" ? "$" : null);
    if (!close) return false;
    const start = pos + close.length;
    if (close === "$" && /\s/.test(src[start])) return false;
    let end = start;
    while (end < posMax && !src.startsWith(close, end)) {
      if (close === "$" && src[end] === "\n") return false;
      end += src[end] === "\\" ? 2 : 1;
    }
    if (end === start || end + close.length > posMax) return false;
    if (close === "$" && (/\s/.test(src[end - 1]) || /\d/.test(src[end + 1]))) return false;
    if (!silent) {
      const token = state.push("paper_math", "", 0);
      token.content = src.slice(start, end);
      token.block = close === "$$" || close === "\\]";
    }
    state.pos = end + close.length;
    return true;
  });
  md.renderer.rules.paper_math = (tokens, index) => {
    const { content, block } = tokens[index];
    return katex.renderToString(content, {
      displayMode: block, throwOnError: false, strict: "ignore", trust: false, maxSize: 20,
    });
  };
}

let diagramLibrary;
let diagramId = 0;
function loadDiagrams() {
  if (!diagramLibrary) {
    diagramLibrary = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "/static/mermaid.min.js";
      script.onload = resolve;
      script.onerror = reject;
      document.head.append(script);
    }).then(() => mermaid.initialize({
      startOnLoad: false, securityLevel: "strict", htmlLabels: false, suppressErrorRendering: true,
      flowchart: { useMaxWidth: false },
    }));
  }
  return diagramLibrary;
}

// Reuse completed diagrams while later paragraphs stream into the same message.
const diagramCaches = new WeakMap();
function renderPaperMarkdown(root, source) {
  root.innerHTML = markdown.render(source);
  const cache = diagramCaches.get(root) || new Map();
  const current = new Map();
  for (const code of root.querySelectorAll("pre > code.language-mermaid")) {
    const graph = code.textContent.trim();
    if (!graph) continue;
    const result = current.get(graph) || cache.get(graph) || loadDiagrams().then(async () => {
      const { svg } = await mermaid.render("paperGraph" + ++diagramId, graph);
      // Render as an inert image, keeping diagram markup out of the document.
      return "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg);
    });
    current.set(graph, result);
    result.then(src => {
      if (!root.contains(code)) return;
      const image = new Image();
      image.className = "paper-img paper-diagram";
      image.alt = "Mermaid 流程图";
      image.tabIndex = 0;
      image.setAttribute("role", "button");
      image.setAttribute("aria-haspopup", "dialog");
      image.onload = () => code.parentElement?.replaceWith(image);
      image.src = src;
    }).catch(() => {
      // Preserve the escaped source for incomplete or malformed diagrams.
      code.title = "流程图未能渲染，显示 Mermaid 源码";
    });
  }
  diagramCaches.set(root, current);
}
