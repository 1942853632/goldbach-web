/*
 * 【模块职责】猜想目录页等独立页面的轻量 LaTeX 引导脚本（latex-boot.mjs）
 * 【设计意图】复用 `latex.mjs` 单一真源，在不引入完整 `site.js` 业务代码的页面（如 `/problems/` 目录页）
 *            按需懒加载 KaTeX 并渲染公式卡片与标题/描述中的标准 LaTeX 定界符。
 * 【核心实现】同步记录 `document.currentScript` 后，在 DOM 就绪时扫描 `<main>` 区域渲染数学公式。
 */

import { initLatexAssets, renderMathIn } from './latex.mjs';

export function bootDirectoryLatex() {
  const main = document.querySelector('main');
  if (!main) return;
  for (const el of main.querySelectorAll('.problem-formula, .topic-formula')) {
    renderMathIn(el, { wholeFormula: true });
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
