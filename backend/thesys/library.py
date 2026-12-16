"""Reference-library document types and local HTML text extraction."""
import re
from html.parser import HTMLParser

SOURCE_KINDS = ("article", "relatorio_institucional", "documento_oficial", "pagina_web", "livro")
INDEXED_KINDS = (*SOURCE_KINDS, "thesis")
INDEXED_KIND_SQL = "(" + ",".join(f"'{kind}'" for kind in INDEXED_KINDS) + ")"
CHAT_KNOWLEDGE_KIND_SQL = "('article','thesis')"
SOURCE_KIND_SQL = "(" + ",".join(f"'{kind}'" for kind in SOURCE_KINDS) + ")"


class WebText(HTMLParser):
    ignored = {"script", "style", "template", "noscript", "head", "svg", "nav", "footer"}
    blocks = {"p", "div", "article", "section", "li", "tr", "br", "h1", "h2", "h3", "h4", "blockquote"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag in self.ignored:
            self.hidden.append(tag)
        if not self.hidden and tag in self.blocks:
            self.text.append("\n\n")

    def handle_endtag(self, tag):
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()
        if not self.hidden and tag in self.blocks:
            self.text.append("\n\n")

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(re.sub(r"\s+", " ", data))

    def paragraphs(self):
        return "\n\n".join(part.strip() for part in "".join(self.text).split("\n\n") if part.strip())


def html_text(path):
    raw = path.read_bytes()
    parser = WebText()
    try:
        parser.feed(raw.decode("utf-8-sig"))
    except UnicodeDecodeError:
        parser = WebText()
        parser.feed(raw.decode("windows-1252", errors="replace"))
    parser.close()
    return parser.paragraphs()
