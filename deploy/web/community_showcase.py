import sqlite3
from html import escape
from urllib.parse import urlsplit

from .community import theme_toggle_button
from .storage import COMMUNITY_TEMPLATES


_ORG = "goldbach-proofs-resources"
_PRESET_WORKS = (
    (
        "ProofMesh",
        ("ProofMesh 的 Lean 协作证明与任务协同基础设施。",
         "面向社区成员提供协作证明入口与贡献归因。"),
        ("ProofMesh infrastructure for collaborative Lean proving and task coordination.",
         "Provides a community entry point for collaborative proofs and contribution attribution."),
        "https://github.com/zhu-chen/ProofMesh",
        "ProofMesh",
    ),
    (
        "0.94",
        ("0.94 项目的工作台。", "访问项目网站的工作台页面。"),
        ("The 0.94 project desk.", "Open the desk on the project website."),
        "https://hello094.site/#desk",
        "0.94",
    ),
    (
        "goldbach-grh-circle-toolkit",
        ("基于纯 Mathlib 的 Lean 4.36.0 库，涵盖 Farey、Sobolev 和 GreedyHittingSet。",
         "供 GRH 相关证明增量开发与核验使用。"),
        ("A Mathlib-only Lean 4.36.0 library covering Farey, Sobolev, and GreedyHittingSet.",
         "Supports incremental development and checking of GRH-related proofs."),
        "https://github.com/goldbach-proofs-resources/goldbach-grh-circle-toolkit",
        _ORG,
    ),
    (
        "goldbach-review-bots",
        ("自动化机器人、R1 PR 审核、Discord 工作流与维护者 CLI。",
         "辅助维护者处理 PR 审核与社区协作。"),
        ("Automation bots, R1 PR review, Discord workflows, and a maintainer CLI.",
         "Helps maintainers coordinate PR review and community workflows."),
        "https://github.com/goldbach-proofs-resources/goldbach-review-bots",
        _ORG,
    ),
    (
        "goldbach-desk-index",
        ("研究台的离线目录、快照和差异对比。",
         "按声明哈希关联记录，追踪已证状态和导入白名单的变化。"),
        ("An offline research-desk catalogue with snapshots and diffs.",
         "Matches records by declaration hash and tracks proof status and import allowlist changes."),
        "https://github.com/goldbach-proofs-resources/goldbach-desk-index",
        _ORG,
    ),
)


def _prime_pairs(lang):
    pairs = (3, 11, 17, 29, 41, 47)
    arcs = []
    for index, prime in enumerate(pairs):
        start, end = 12 + (prime - 3) * 2, 12 + (97 - prime) * 2
        height = (end - start) // 2
        color = "#e6bd68" if index == 0 else "#91aa9b"
        arcs.append(f'<path d="M{start} 112 Q106 {112 - height * 2} {end} 112" stroke="{color}"/>')
        arcs.append(f'<circle cx="{start}" cy="112" r="2" fill="{color}"/>'
                    f'<circle cx="{end}" cy="112" r="2" fill="{color}"/>')
    title = "偶数的两端" if lang == "zh" else "Two Ends of an Even Number"
    caption = "一个偶数，六组素数对" if lang == "zh" else "One even number, six prime pairs"
    label = "100 的素数对：" if lang == "zh" else "Prime pairs of 100: "
    label += ', '.join(f'{p} + {100 - p}' for p in pairs)
    return (
        '<figure class="showcase-pairs">'
        '<div class="showcase-pairs-plate"><div class="showcase-pairs-copy">'
        '<span class="showcase-pairs-number" aria-hidden="true">100</span>'
        f'<b>3 + 97 = 100</b><span>{caption}</span></div>'
        f'<svg viewBox="0 0 212 132" role="img" aria-label="{label}">'
        '<path d="M8 112 H204 M106 21 V112" stroke="#91aa9b" stroke-opacity=".5" stroke-dasharray="2 3"/>'
        f'<g fill="none">{"".join(arcs)}</g>'
        '<g fill="#e6bd68" text-anchor="middle" font-size="8">'
        '<text x="12" y="126">3</text><text x="106" y="126">50</text><text x="200" y="126">97</text>'
        f'</g></svg></div><figcaption>{title}</figcaption></figure>'
    )


def _card(work, lang, *, featured=False, github=False):
    zh = lang == "zh"
    title, description, purpose, url, author = (
        escape(work[key]) for key in ("title", "description", "purpose", "url", "author")
    )
    label = ("GitHub 仓库" if zh else "GitHub repository") if github else ("访问作品" if zh else "Visit project")
    purpose_label = "用途：" if zh else "Use: "
    variant = " showcase-card-featured" if featured else ""
    return (
        f'<article class="showcase-card{variant}">'
        f'<p class="showcase-byline">{author}</p><h3>{title}</h3>'
        f'<p>{description}</p><p><strong>{purpose_label}</strong>{purpose}</p>'
        f'<a class="showcase-link" href="{url}" rel="noreferrer">{label} <span aria-hidden="true">↗</span></a>'
        '</article>'
    )


def public_url(url):
    if not url or any(c.isspace() or ord(c) < 32 or c == "\\" for c in url):
        return False
    try:
        parsed = urlsplit(url)
        return parsed.scheme in {"https", "http"} and bool(parsed.hostname) and parsed.username is None
    except ValueError:
        return False


def render(app, lang, host):
    from . import community_submissions

    zh = lang == "zh"
    featured = []
    for index, (name, zh_copy, en_copy, url, author) in enumerate(_PRESET_WORKS):
        description, purpose = zh_copy if zh else en_copy
        work = dict(title=name, description=description, purpose=purpose, url=url, author=author)
        featured.append(_card(work, lang, featured=(index == 0), github=(urlsplit(url).hostname == "github.com")))

    try:
        works = community_submissions.public_works(app.ZHIHU.db)
    except sqlite3.Error:
        message = "社区投稿暂时无法加载。" if zh else "Community submissions are temporarily unavailable."
        submissions = f'<p class="showcase-notice">{message}</p>'
    else:
        cards = "".join(_card(work, lang) for work in works if public_url(work["url"]))
        submissions = ""
        if cards:
            heading = "社区投稿" if zh else "Community submissions"
            submissions = (
                f'<section aria-labelledby="showcase-submissions"><h2 id="showcase-submissions">{heading}</h2>'
                f'<div class="showcase-grid showcase-grid-submissions">{cards}</div></section>'
            )

    host = host.lower().rstrip(".")
    canonical = urlsplit(app.PUBLIC_SITE).netloc.lower().rstrip(".")
    base = "../" if host == canonical else app.PUBLIC_SITE
    page = (app.ROOT / COMMUNITY_TEMPLATES[lang]).read_text(encoding="utf-8")
    page = app.version_assets(page, "../", host.partition(":")[0])
    style = (app.ROOT / "community-showcase.css").read_text(encoding="utf-8")
    page = page.replace("<!-- showcase style -->", f'<style id="community-showcase-style">\n{style}</style>', 1)
    page = page.replace("<!-- theme toggle -->", theme_toggle_button(lang), 1)
    page = page.replace("<!-- submit url -->", escape(f"{base}auth/zhihu/community?lang={lang}"), 1)
    page = page.replace("<!-- prime pairs -->", _prime_pairs(lang), 1)
    page = page.replace("<!-- featured works -->", "".join(featured), 1)
    return page.replace("<!-- public submissions -->", submissions, 1)
