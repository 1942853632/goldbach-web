'use strict';
// Generated from ES Modules in deploy/src/js/ by tools/build_assets.py — do not edit directly.
(() => {

const _EMBEDDED_LATEX_VERSIONS = {"css":"bc58ad36","js":"068d0b72"};

// --- deploy/src/js/latex.mjs ---
/*
 * 【模块职责】前端 LaTeX 定界符解析、按需懒加载 KaTeX 与安全 DOM 渲染（latex.mjs）
 * 【设计意图】统一处理 `$...$`、`$$...$$`、`\(...\)`、`\[...\]` 四种标准定界符，避免误伤货币金额（如 `$100`）、
 *            Lean 代码块（`<pre>`/`<code>`）与提示词复制区（`.join-prompt`）；未检测到公式时零请求、零开销，
 *            检测到公式时基于 `document.currentScript` 自动命中 CDN 不可变目录并支持同源回退。
 * 【核心实现】导出 `hasLatex`、`tokenizeLatex`、`resolveLatexAssetUrls`、`initLatexAssets`、`loadKatex` 与 `renderMathIn`。
 */

const EXCLUDED_TAGS = new Set([
  'PRE', 'CODE', 'KBD', 'SAMP', 'SCRIPT', 'STYLE',
  'TEXTAREA', 'INPUT', 'SELECT', 'OPTION', 'SVG', 'MATH', 'NOSCRIPT',
]);
const EXCLUDED_SELECTOR = 'pre, code, kbd, samp, script, style, textarea, input, select, option, svg, math, noscript, .katex, .katex-display, .join-prompt, [data-no-math]';
const CURRENCY_PROSE_RE = /^\d[\d,]*(?:\.\d+)?\s+[A-Za-z\u4e00-\u9fff]/;
const CDN_BUNDLE_RE = /\/assets\/site\/[0-9a-f]{64}\//;

const KATEX_RENDER_OPTIONS = {
  throwOnError: true,
  strict: false,
  trust: false,
  maxExpand: 200,
  maxSize: 100,
};

let assetUrls = { js: null, css: null, fallbackJs: null, fallbackCss: null };
let loadPromise = null;
let katexReady = false;
let styleFailed = false;
const pendingTargets = new Map();

function hasLatex(text) {
  if (typeof text !== 'string' || text.length < 3) return false;
  return text.includes('$') || text.includes('\\(') || text.includes('\\[');
}

function findClosing(text, from, close) {
  const len = text.length;
  const clen = close.length;
  for (let j = from; j <= len - clen; j++) {
    if (text[j] === '\\' && j + 1 < len) {
      if (clen === 2 && close[0] === '\\' && text[j + 1] === close[1]) return j;
      j += 1;
      continue;
    }
    if (text.startsWith(close, j)) return j;
  }
  return -1;
}

function findSingleDollarClose(text, from) {
  const len = text.length;
  for (let j = from; j < len; j++) {
    const ch = text[j];
    if (ch === '\\' && j + 1 < len) {
      j += 1;
      continue;
    }
    if (ch === '\n' && text[j + 1] === '\n') return -1;
    if (ch === '$') {
      const next = text[j + 1] || '';
      if (next >= '0' && next <= '9') return -1;
      return j;
    }
  }
  return -1;
}

function tokenizeLatex(text) {
  if (typeof text !== 'string' || !text) return [];
  if (!hasLatex(text)) return [{ type: 'text', value: text }];

  const rawTokens = [];
  const len = text.length;
  let i = 0;
  let textStart = 0;
  let hasMath = false;

  const pushText = (end) => {
    if (end > textStart) rawTokens.push({ type: 'text', value: text.slice(textStart, end) });
  };

  while (i < len) {
    const ch = text[i];
    if (ch === '\\' && i + 1 < len) {
      const nxt = text[i + 1];
      if (nxt === '\\') {
        i += 2;
        continue;
      }
      if (nxt === '$') {
        pushText(i);
        rawTokens.push({ type: 'escaped-dollar', value: '$', raw: '\\$' });
        i += 2;
        textStart = i;
        continue;
      }
      if (nxt === '[' || nxt === '(') {
        const display = nxt === '[';
        const close = display ? '\\]' : '\\)';
        const end = findClosing(text, i + 2, close);
        if (end !== -1) {
          const expr = text.slice(i + 2, end);
          if (expr.trim()) {
            pushText(i);
            rawTokens.push({ type: 'math', value: expr, display, raw: text.slice(i, end + 2) });
            hasMath = true;
            i = end + 2;
            textStart = i;
            continue;
          }
        }
        i += 2;
        continue;
      }
      i += 1;
      continue;
    }

    if (ch === '$') {
      if (text[i + 1] === '$') {
        const end = findClosing(text, i + 2, '$$');
        if (end !== -1) {
          const expr = text.slice(i + 2, end);
          if (expr.trim()) {
            pushText(i);
            rawTokens.push({ type: 'math', value: expr, display: true, raw: text.slice(i, end + 2) });
            hasMath = true;
            i = end + 2;
            textStart = i;
            continue;
          }
        }
        i += 2;
        continue;
      }

      const next = text[i + 1] || '';
      if (next && !/\s/.test(next)) {
        const end = findSingleDollarClose(text, i + 1);
        if (end !== -1) {
          const expr = text.slice(i + 1, end);
          if (expr.trim() && !CURRENCY_PROSE_RE.test(expr)) {
            pushText(i);
            rawTokens.push({ type: 'math', value: expr, display: false, raw: text.slice(i, end + 1) });
            hasMath = true;
            i = end + 1;
            textStart = i;
            continue;
          }
        }
      }
      i += 1;
      continue;
    }

    i += 1;
  }

  pushText(len);
  if (!hasMath) return [{ type: 'text', value: text }];

  const merged = [];
  for (const token of rawTokens) {
    if (token.type === 'math') {
      merged.push(token);
      continue;
    }
    const piece = token.value;
    if (merged.length && merged[merged.length - 1].type === 'text') {
      merged[merged.length - 1].value += piece;
    } else {
      merged.push({ type: 'text', value: piece });
    }
  }
  return merged;
}

function resolveLatexAssetUrls(scriptSrc, siteScript, versions, baseURI = 'https://www.goldbach.tech/') {
  const ver = versions && typeof versions === 'object' ? versions : {};
  const withVersion = (name, key, base, immutable) => {
    const query = !immutable && ver[key] ? `?v=${encodeURIComponent(ver[key])}` : '';
    return new URL(name + query, base).href;
  };
  const primaryBase = scriptSrc ? new URL(scriptSrc, baseURI) : new URL(baseURI);
  const immutable = CDN_BUNDLE_RE.test(primaryBase.pathname);
  const js = withVersion('katex.js', 'js', primaryBase, immutable);
  const css = withVersion('katex.css', 'css', primaryBase, immutable);

  let fallbackJs = null;
  let fallbackCss = null;
  if (siteScript) {
    try {
      const originBase = new URL(siteScript, baseURI);
      const originImmutable = CDN_BUNDLE_RE.test(originBase.pathname);
      const candJs = withVersion('katex.js', 'js', originBase, originImmutable);
      const candCss = withVersion('katex.css', 'css', originBase, originImmutable);
      if (candJs !== js) fallbackJs = candJs;
      if (candCss !== css) fallbackCss = candCss;
    } catch {
      // Ignore invalid fallback hints.
    }
  }
  return { js, css, fallbackJs, fallbackCss };
}

function initLatexAssets() {
  if (typeof document === 'undefined') return assetUrls;
  const script = document.currentScript;
  const embedded = typeof _EMBEDDED_LATEX_VERSIONS !== 'undefined' ? _EMBEDDED_LATEX_VERSIONS : null;
  const baseURI = document.baseURI || (typeof window !== 'undefined' ? window.location?.href : 'https://www.goldbach.tech/');
  assetUrls = resolveLatexAssetUrls(script?.src || '', script?.dataset?.siteScript || '', embedded, baseURI);
  return assetUrls;
}

function loadStylesheet(primary, fallback) {
  return new Promise(resolve => {
    if (!primary) {
      resolve(false);
      return;
    }
    if (document.querySelector('link[data-katex-style="loaded"]')) {
      resolve(true);
      return;
    }
    const existing = document.querySelector('link[data-katex-style]');
    if (existing) {
      existing.addEventListener('load', () => resolve(true), { once: true });
      existing.addEventListener('error', () => resolve(false), { once: true });
      return;
    }
    const attach = (href, retryHref) => {
      const link = document.createElement('link');
      link.rel = 'stylesheet';
      link.href = href;
      link.dataset.katexStyle = 'loading';
      link.addEventListener('load', () => {
        link.dataset.katexStyle = 'loaded';
        resolve(true);
      }, { once: true });
      link.addEventListener('error', () => {
        link.remove();
        if (retryHref) attach(retryHref, null);
        else resolve(false);
      }, { once: true });
      document.head.append(link);
    };
    attach(primary, fallback);
  });
}

function loadScript(primary, fallback) {
  return new Promise(resolve => {
    if (globalThis.katex?.render) {
      resolve(globalThis.katex);
      return;
    }
    if (!primary) {
      resolve(null);
      return;
    }
    const attach = (src, retrySrc) => {
      const script = document.createElement('script');
      script.src = src;
      script.async = true;
      script.dataset.katexScript = 'loading';
      script.addEventListener('load', () => {
        script.dataset.katexScript = 'loaded';
        resolve(globalThis.katex?.render ? globalThis.katex : null);
      }, { once: true });
      script.addEventListener('error', () => {
        script.remove();
        if (retrySrc) attach(retrySrc, null);
        else resolve(null);
      }, { once: true });
      document.head.append(script);
    };
    attach(primary, fallback);
  });
}

function loadKatex() {
  if (katexReady && globalThis.katex?.render) {
    return Promise.resolve(globalThis.katex);
  }
  if (loadPromise) return loadPromise;
  if (!assetUrls.js) initLatexAssets();
  styleFailed = false;
  loadPromise = Promise.all([
    loadStylesheet(assetUrls.css, assetUrls.fallbackCss),
    loadScript(assetUrls.js, assetUrls.fallbackJs),
  ]).then(([cssOk, katex]) => {
    if (!cssOk || !katex?.render) {
      styleFailed = !cssOk;
      loadPromise = null;
      return null;
    }
    katexReady = true;
    return katex;
  });
  return loadPromise;
}

function isExcludedNode(node, root) {
  let el = node.parentElement;
  if (!el) return true;
  if (typeof el.closest === 'function' && el.closest(EXCLUDED_SELECTOR)) return true;
  while (el) {
    if (EXCLUDED_TAGS.has(el.tagName)) return true;
    if (el.classList?.contains('katex') || el.classList?.contains('join-prompt')) return true;
    if (el.hasAttribute?.('data-no-math')) return true;
    if (el === root) break;
    el = el.parentElement;
  }
  return false;
}

function collectMathTextNodes(root) {
  const hits = [];
  const walker = document.createTreeWalker(root, 4);
  let node;
  while ((node = walker.nextNode())) {
    const value = node.nodeValue;
    if (!hasLatex(value) || isExcludedNode(node, root)) continue;
    const tokens = tokenizeLatex(value);
    if (tokens.some(t => t.type === 'math')) hits.push([node, tokens]);
  }
  return hits;
}

function plainTextOf(el) {
  if (!el) return '';
  return el.dataset?.mathSource ?? el.textContent ?? '';
}

function applyKatexTokens(katex, hits, inlineOnly) {
  const markedParents = new Set();
  for (const [textNode] of hits) {
    const parent = textNode.parentElement;
    if (parent && !markedParents.has(parent)) {
      markedParents.add(parent);
      if (parent.dataset && parent.dataset.mathSource === undefined) {
        parent.dataset.mathSource = parent.textContent;
      }
    }
  }
  for (const [textNode, tokens] of hits) {
    if (!textNode.parentNode) continue;
    const frag = document.createDocumentFragment();
    for (const token of tokens) {
      if (token.type === 'text') {
        frag.append(document.createTextNode(token.value));
        continue;
      }
      const host = document.createElement('span');
      const displayMode = !inlineOnly && token.display;
      try {
        katex.render(token.value, host, { ...KATEX_RENDER_OPTIONS, displayMode });
        frag.append(...host.childNodes);
      } catch {
        frag.append(document.createTextNode(token.raw));
      }
    }
    textNode.parentNode.replaceChild(frag, textNode);
  }
}

function flushPending() {
  const entries = [...pendingTargets.entries()];
  pendingTargets.clear();
  for (const [target, opts] of entries) {
    if (target.isConnected) renderMathIn(target, opts);
  }
}

function renderMathIn(root, options = {}) {
  if (!root || typeof document === 'undefined' || typeof document.createTreeWalker !== 'function') return false;
  if (EXCLUDED_TAGS.has(root.tagName) || root.classList?.contains('katex') || root.classList?.contains('join-prompt')) {
    return false;
  }
  const hits = collectMathTextNodes(root);
  if (!hits.length) return false;

  const inlineOnly = Boolean(options.inlineOnly);
  const katex = globalThis.katex;
  if (katex?.render && (katexReady || (!loadPromise && !styleFailed))) {
    applyKatexTokens(katex, hits, inlineOnly);
    return true;
  }

  pendingTargets.set(root, { inlineOnly });
  loadKatex().then(loaded => {
    if (loaded) flushPending();
  });
  return true;
}

// --- deploy/src/js/latex-boot.mjs ---
/*
 * 【模块职责】猜想目录页等独立页面的轻量 LaTeX 引导脚本（latex-boot.mjs）
 * 【设计意图】复用 `latex.mjs` 单一真源，在不引入完整 `site.js` 业务代码的页面（如 `/problems/` 目录页）
 *            按需懒加载 KaTeX 并渲染公式卡片与标题/描述中的标准 LaTeX 定界符。
 * 【核心实现】同步记录 `document.currentScript` 后，在 DOM 就绪时扫描 `<main>` 区域渲染数学公式。
 */


function bootDirectoryLatex() {
  const main = document.querySelector('main');
  if (!main) return;
  for (const el of main.querySelectorAll('.problem-formula, .topic-formula')) {
    renderMathIn(el);
  }
  for (const el of main.querySelectorAll('h1, h2, p')) {
    renderMathIn(el, { inlineOnly: true });
  }
}

if (typeof document !== 'undefined') {
  initLatexAssets();
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bootDirectoryLatex, { once: true });
  } else {
    bootDirectoryLatex();
  }
}

})();
