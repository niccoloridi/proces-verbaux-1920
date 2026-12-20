"""Small, escape-first renderer; OCR is never trusted as HTML."""

import html
import re
from html.parser import HTMLParser

NOTE_TOKEN = re.compile(r"\x01([^\x02]+)\x02")


def strip_marker(md: str, markers: list[dict]) -> str:
    """Replace offset-based printed note markers before interpreting markdown."""
    for marker in sorted(markers, key=lambda item: -item["offset"]):
        a = b = marker["offset"]
        while b < len(md) and (md[b].isdigit() or md[b] in "¹²³⁴⁵⁶⁷⁸⁹⁰*"):
            b += 1
        while b < len(md) and md[b] in ")}$":
            b += 1
        while a > 0 and md[a - 1] in "($^{\\ ":
            a -= 1
        md = md[:a] + f"\x01{marker['note_id']}\x02" + md[b:]
    return md


def inline(value: str) -> str:
    value = html.escape(value, quote=False).replace("#", "&#35;")
    value = re.sub(r"\[tbl-\d+\.md\]\(tbl-\d+\.md\)", "", value)
    value = re.sub(r"\$\^\{?([^}$]*)\}?\$", r"<sup>\1</sup>", value)
    value = value.replace(r"\*", "&#42;")
    value = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", value, flags=re.S)
    value = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<em>\1</em>", value)
    value = re.sub(r"(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])", r"<em>\1</em>", value)
    # Unbalanced OCR delimiters must not leak into the reader.
    return value.replace("**", "").replace("$^", "")


def table_html(md: str) -> str:
    rows = []
    for line in md.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if cells and all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
            continue
        tag = "td" if rows else "th"
        rows.append("<tr>" + "".join(f"<{tag}>{inline(cell)}</{tag}>" for cell in cells) + "</tr>")
    return "<table>" + "".join(rows) + "</table>"


def md_to_html(md: str, markers: list[dict] | None = None, notes: dict | None = None) -> str:
    notes = notes or {}
    md = strip_marker(md, markers or [])
    md = re.sub(r"(?m)^\s*#+\s*", "", md)
    # Preserve prose around embedded tables, and bold spanning title line breaks.
    blocks, pending, in_table = [], [], False
    for line in md.splitlines():
        is_table = line.lstrip().startswith("|")
        if pending and is_table != in_table:
            blocks.append(table_html("\n".join(pending)) if in_table else "<p>" +
                          inline("\x03".join(pending)).replace("\x03", "<br>") + "</p>")
            pending = []
        pending.append(line)
        in_table = is_table
    if pending:
        blocks.append(table_html("\n".join(pending)) if in_table else "<p>" +
                      inline("\x03".join(pending)).replace("\x03", "<br>") + "</p>")

    def reference(match: re.Match) -> str:
        nid = html.escape(match[1], quote=True)
        number = html.escape(str(notes.get(match[1], {}).get("n", "?")))
        return f'<sup><a class="nref" href="#{nid}" id="ref-{nid}">{number}</a></sup>'

    return NOTE_TOKEN.sub(reference, "".join(blocks))


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_endtag(self, tag):
        self.parts.append(" · " if tag in {"td", "th"} else " ")

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.parts.append(" ")


def md_to_text(md: str) -> str:
    md = NOTE_TOKEN.sub("", md)
    # Also accept standalone markdown containing superscript note notation.
    md = re.sub(r"\$\^\{?[^}$]*\}?\$", "", md)
    md = re.sub(r"\(?[¹²³⁴⁵⁶⁷⁸⁹⁰]+\)", "", md)
    # Raw OCR tables must become cell text before the escape-first renderer.
    md = re.sub(r"</t[dh]\s*>\s*(?:<t[dh]\b[^>]*>|</tr\s*>\s*<tr\b[^>]*>\s*<t[dh]\b[^>]*>)",
                " · ", md, flags=re.I)
    md = re.sub(r"</?(?:table|thead|tbody|tr|td|th)\b[^>]*>", " ", md, flags=re.I)
    parser = _Text()
    parser.feed(md_to_html(md))
    text = " ".join("".join(parser.parts).replace("*", "").replace("#", "").split())
    return text.strip(" ·")
