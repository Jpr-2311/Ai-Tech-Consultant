"""Turn one help-center HTML page into a clean, structured Article.

Why: raw HTML is full of menus, footers and ads that would pollute search.
We keep only the article: title, sections (heading + text), and images with
the text around them (a screenshot is much less useful without its context).
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from urllib.parse import urljoin

from bs4 import BeautifulSoup, NavigableString, Tag

NOISE_TAGS = ["script", "style", "nav", "footer", "header", "aside", "form",
              "noscript", "svg", "iframe"]
ROOT_SELECTORS = ["article", "main", "[role=main]", "#article-content",
                  ".article-body", ".kb-article", "#content", ".content"]
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
TEXT_BLOCKS = {"p", "li", "pre", "blockquote", "dd", "dt", "figcaption"}
MIN_IMAGE_SIZE = 33  # skip tiny icons (width or height <= 32 px)


@dataclass
class ImageRef:
    url: str
    alt: str
    section: str
    before: str  # text just before the image
    after: str = ""  # text just after the image


@dataclass
class Section:
    heading: str
    level: int
    text: str


@dataclass
class Article:
    url: str
    title: str
    sections: list[Section] = field(default_factory=list)
    images: list[ImageRef] = field(default_factory=list)
    body_text: str = ""
    content_hash: str = ""


def _clean(text: str) -> str:
    return " ".join(text.split())


def _find_root(soup: BeautifulSoup) -> Tag:
    for selector in ROOT_SELECTORS:
        found = soup.select_one(selector)
        if found and len(_clean(found.get_text())) > 40:
            return found
    return soup.body or soup


def _small_image(img: Tag) -> bool:
    for attr in ("width", "height"):
        value = str(img.get(attr, "")).replace("px", "").strip()
        if value.isdigit() and int(value) < MIN_IMAGE_SIZE:
            return True
    return False


class _Builder:
    def __init__(self, url: str, title: str):
        self.url, self.title = url, title
        self.sections: list[dict] = [{"heading": title, "level": 1, "lines": []}]
        self.images: list[ImageRef] = []
        self.last_text = ""
        self.waiting: list[ImageRef] = []  # images still needing 'after' text

    def heading(self, text: str, level: int):
        if text and not (text == self.title and not self.sections[0]["lines"]):
            self.sections.append({"heading": text, "level": level, "lines": []})

    def text(self, text: str):
        text = _clean(text)
        if not text:
            return
        self.sections[-1]["lines"].append(text)
        for image in self.waiting:
            image.after = text
        self.waiting = []
        self.last_text = text

    def image(self, img: Tag):
        src = img.get("src") or img.get("data-src") or ""
        if not src or src.startswith("data:") or _small_image(img):
            return
        ref = ImageRef(url=urljoin(self.url, src), alt=_clean(img.get("alt", "")),
                       section=self.sections[-1]["heading"], before=self.last_text)
        self.images.append(ref)
        self.waiting.append(ref)


def _walk(node: Tag, b: _Builder) -> None:
    for child in node.children:
        if isinstance(child, NavigableString):
            b.text(str(child))
        elif not isinstance(child, Tag):
            continue
        elif child.name in HEADINGS:
            b.heading(_clean(child.get_text()), int(child.name[1]))
        elif child.name == "img":
            b.image(child)
        elif child.name == "table":
            rows = [" | ".join(_clean(c.get_text()) for c in tr.find_all(["th", "td"]))
                    for tr in child.find_all("tr")]
            b.text("\n".join(r for r in rows if r.strip(" |")))
        elif child.name in TEXT_BLOCKS:
            b.text(child.get_text(" "))
            for img in child.find_all("img"):
                b.image(img)
        else:
            _walk(child, b)  # div, ul, ol, section, a, span ...


def parse_article(html: str, url: str) -> Article:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(NOISE_TAGS):
        tag.decompose()
    root = _find_root(soup)

    h1 = root.find("h1")
    title = _clean(h1.get_text()) if h1 else ""
    if not title and soup.title:
        title = _clean(soup.title.get_text())
    title = title or url

    builder = _Builder(url, title)
    _walk(root, builder)

    sections = [Section(s["heading"], s["level"], "\n".join(s["lines"]))
                for s in builder.sections if s["lines"] or s is builder.sections[0]]
    body = "\n\n".join(f"{s.heading}\n{s.text}".strip() for s in sections if s.text)
    digest = hashlib.sha256(
        "\n".join([title, body, *(i.url for i in builder.images)]).encode()
    ).hexdigest()
    return Article(url=url, title=title, sections=sections, images=builder.images,
                   body_text=body, content_hash=digest)
