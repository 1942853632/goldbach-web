#!/usr/bin/env python3
"""Build self-contained deploy/katex.js and deploy/katex.css from an official KaTeX npm tarball.

Why inline WOFF2 fonts into deploy/katex.css?
- deploy/web/oss_cdn.py enforces flat lowercase .js/.css/.png/.jpg/.jpeg/.webp/.svg asset keys.
- ops/serve_sqlite_3db.py enforces `font-src 'self' data:` CSP on local/read-only previews.
- Mirror hosts (www.movan.tech) avoid cross-origin @font-face CORS failures against static.goldbach.tech.
- KaTeX JS and CSS are lazy-loaded only on pages that actually contain LaTeX delimiters, so
  non-LaTeX pages (such as the Goldbach home page) pay zero bytes.

Usage:
    python3 tools/vendor_katex.py /path/to/katex-x.y.z.tgz
"""

import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import tarfile

ROOT = Path(__file__).resolve().parents[1]

_FONT_SRC_RE = re.compile(
    r'src:url\(fonts/([A-Za-z0-9_-]+\.woff2)\)\s*format\("woff2"\)'
    r'(?:,url\(fonts/[A-Za-z0-9_-]+\.woff\)\s*format\("woff"\))?'
    r'(?:,url\(fonts/[A-Za-z0-9_-]+\.ttf\)\s*format\("truetype"\))?'
)

GOLDBACH_MATH_CSS = """
/* === Goldbach math typography & layout overrides === */
.katex { font-size: 1.04em; color: inherit; }
.katex-display { overflow-x: auto; overflow-y: hidden; max-width: 100%; margin: .55em 0; padding-block: .12em; }
.katex-display > .katex { text-align: center; }
.detail-question { font-family: var(--sans); font-size: .95rem; line-height: 1.65; }
.detail-context ul .katex-display,
.detail-dependencies .katex-display { display: inline-block; margin: .15em .25em; vertical-align: middle; }
.topic-formula .katex,
.problem-formula .katex { font-size: .88em; color: inherit; }
.math-formula-wrap { display: inline-flex; flex-wrap: wrap; align-items: baseline; justify-content: center; gap: .25em .45em; max-width: 100%; font-style: normal; }
.math-formula-wrap.math-formula-multi { font-size: .56em; line-height: 1.5; }
.problem-card .problem-formula .katex { max-width: 100%; overflow-x: auto; overflow-y: hidden; }
.wordmark .katex { font-size: .92em; color: inherit; }
.wordmark .math-formula-wrap.math-formula-multi { font-size: .72em; }
.statement-link .katex,
.roadmap-tasks a .katex,
.research-map-v4 .row .statement .katex { font-size: 1em; }
""".strip()


def _read_tarball(tgz_path: Path) -> tuple[str, bytes, bytes, dict[str, bytes]]:
    fonts: dict[str, bytes] = {}
    pkg_raw = js_raw = css_raw = None
    with tarfile.open(tgz_path, "r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            name = member.name.removeprefix("package/")
            if name == "package.json":
                pkg_raw = tf.extractfile(member).read()
            elif name == "dist/katex.min.js":
                js_raw = tf.extractfile(member).read()
            elif name == "dist/katex.min.css":
                css_raw = tf.extractfile(member).read()
            elif name.startswith("dist/fonts/") and name.endswith(".woff2"):
                fonts[Path(name).name] = tf.extractfile(member).read()
    if not pkg_raw or not js_raw or not css_raw or not fonts:
        raise ValueError(f"Incomplete KaTeX archive: {tgz_path}")
    version = json.loads(pkg_raw.decode("utf-8"))["version"]
    return version, js_raw, css_raw, fonts


def build_from_tarball(tgz_path: Path, out_dir: Path) -> None:
    version, js_raw, css_raw, fonts = _read_tarball(tgz_path)
    tgz_sha = hashlib.sha256(tgz_path.read_bytes()).hexdigest()
    banner = (
        f"/* KaTeX v{version} | MIT License | Copyright (c) 2013-2020 Khan Academy and other contributors\n"
        f" * Vendored from katex-{version}.tgz (sha256: {tgz_sha}) by tools/vendor_katex.py */\n"
    )

    js_text = js_raw.decode("utf-8").strip()
    out_js = out_dir / "katex.js"
    out_js.write_text(banner + js_text + "\n", encoding="utf-8", newline="\n")

    css_text = css_raw.decode("utf-8").strip()
    inlined_fonts: set[str] = set()

    def _replace_font(match: re.Match[str]) -> str:
        font_name = match.group(1)
        if font_name not in fonts:
            raise KeyError(f"Missing WOFF2 font in tarball: {font_name}")
        inlined_fonts.add(font_name)
        encoded = base64.b64encode(fonts[font_name]).decode("ascii")
        return f'src:url("data:font/woff2;base64,{encoded}") format("woff2")'

    inlined_css = _FONT_SRC_RE.sub(_replace_font, css_text)
    if "fonts/KaTeX_" in inlined_css:
        raise ValueError("Unreplaced font URL remains in generated katex.css")
    if len(inlined_fonts) != len(fonts):
        missing = sorted(set(fonts) - inlined_fonts)
        raise ValueError(f"Some WOFF2 fonts were not referenced in CSS: {missing}")

    out_css = out_dir / "katex.css"
    out_css.write_text(
        banner + inlined_css + "\n" + GOLDBACH_MATH_CSS + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(
        f"Vendored KaTeX v{version}: "
        f"{out_js.relative_to(ROOT)} ({out_js.stat().st_size} bytes), "
        f"{out_css.relative_to(ROOT)} ({out_css.stat().st_size} bytes, {len(inlined_fonts)} WOFF2 fonts inlined)"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tarball", type=Path, help="Path to official katex-<version>.tgz")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "deploy", help="Output directory (default: deploy/)")
    args = parser.parse_args()
    build_from_tarball(args.tarball, args.out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
