"""Interim HTML reading edition: data/derived/interim/pv_interim.json -> exports/html/proces-verbaux_interim.html

Single self-contained file (house style of niccoloridi.com essays: Newsreader / Space Grotesk / JetBrains Mono, noir
palette, light/dark). Parallel FR | EN rows, page markers linked to the Internet Archive facsimile, contents sidebar
(meetings + annexes), footnotes linked both ways, full-text search with hit navigation, language toggle, and an
APPROXIMATE speaker filter (capitalised cue at paragraph start, carried forward until the next cue or heading).

  uv run python scripts/render_html.py
"""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "data/derived/interim/pv_interim.json"
OUT = ROOT / "exports/html/proces-verbaux_interim.html"
NOT_IN_BOOK = {1, 6}  # library stamp leaf and Internet Archive digitisation leaf
IA = "https://archive.org/details/procsverbauxof00leaguoft/page/n{n}/mode/1up"

ROSTER = {  # cue surname (caps, accents folded) -> (id, display)
    "PRESIDENT": ("president", "The President"), "DESCAMPS": ("descamps", "Descamps"),
    "ROOT": ("root", "Root"), "PHILLIMORE": ("phillimore", "Phillimore"),
    "LAPRADELLE": ("lapradelle", "de Lapradelle"), "LODER": ("loder", "Loder"), "HAGERUP": ("hagerup", "Hagerup"),
    "ADATCI": ("adatci", "Adatci"), "ALTAMIRA": ("altamira", "Altamira"),
    "RICCI-BUSATTI": ("ricci-busatti", "Ricci-Busatti"), "RICCI BUSATTI": ("ricci-busatti", "Ricci-Busatti"),
    "FERNANDES": ("fernandes", "Fernandes"), "BOURGEOIS": ("bourgeois", "Bourgeois"),
    "KARNEBEEK": ("karnebeek", "van Karnebeek"), "ANZILOTTI": ("anzilotti", "Anzilotti"),
    "HAMMARSKJOLD": ("hammarskjold", "Hammarskjöld"), "SCOTT": ("scott", "Scott"),
}
CUE = re.compile(
    r"^(?:Dès l'ouverture[^,]*,\s*)?(?:Le |The |M\. le |M\. |Mr\. |MR\. |LORD |Lord |Dr\. |Le Docteur |"
    r"M\. le BARON |BARON |M\. le JONKHEER |JONKHEER )*(?:DE |VAN |de |van )?"
    r"(PR[EÉ]SIDENT|[A-ZÀ-Ý][A-ZÀ-Ý'\-]+(?: [A-ZÀ-Ý][A-ZÀ-Ý'\-]+)?)\b")
NOTE_TOKEN = re.compile(r"\x01([^\x02]+)\x02")


def fold(s: str) -> str:
    return s.upper().replace("É", "E").replace("Ö", "O").replace("È", "E")


def speaker_of(text: str) -> str | None:
    m = CUE.match(text)
    if not m:
        return None
    name = fold(m.group(1))
    for k, (sid, _) in ROSTER.items():
        if name == k or name.endswith(" " + k) or name.startswith(k):
            caps = sum(c.isupper() for c in m.group(1) if c.isalpha()) / max(1, sum(c.isalpha() for c in m.group(1)))
            return sid if caps > 0.8 else None
    return None


def strip_marker(md: str, markers: list[dict]) -> str:
    """Replace printed note markers (" 1)", "$^{1)}$", "(¹)", "\\*)") with a token carrying the note id."""
    for mk in sorted(markers, key=lambda m: -m["offset"]):
        o = mk["offset"]
        a, b = o, o
        while b < len(md) and (md[b].isdigit() or md[b] in "¹²³⁴⁵⁶⁷⁸⁹⁰*"):
            b += 1
        while b < len(md) and md[b] in ")}$":
            b += 1
        while a > 0 and md[a - 1] in "($^{\\ ":
            a -= 1
        md = md[:a] + f"\x01{mk['note_id']}\x02" + md[b:]
    return md


def inline(s: str) -> str:
    s = html.escape(s, quote=False)
    s = re.sub(r"\$\^\{?([^}$]*)\}?\$", r"<sup>\1</sup>", s)
    s = s.replace("\\*", "&#42;")
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<em>\1</em>", s)
    s = re.sub(r"(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])", r"<em>\1</em>", s)
    s = re.sub(r"\[tbl-\d+\.md\]\(tbl-\d+\.md\)", "", s)
    return s


def note_link(m: re.Match, notes: dict) -> str:
    nid = m.group(1)
    n = notes.get(nid, {}).get("n", "?")
    return f'<sup class="nref"><a href="#{nid}" id="ref-{nid}">{html.escape(n)}</a></sup>'


def table_html(md: str) -> str:
    rows = [r.strip() for r in md.strip().split("\n") if r.strip().startswith("|")]
    out, first = [], True
    for r in rows:
        cells = [c.strip() for c in r.strip("|").split("|")]
        if all(re.fullmatch(r":?-{3,}:?", c) for c in cells if c):
            continue
        tag = "th" if first else "td"
        out.append("<tr>" + "".join(f"<{tag}>{inline(c)}</{tag}>" for c in cells) + "</tr>")
        first = False
    return f'<div class="tw"><table>{"".join(out)}</table></div>'


def seg_html(seg: dict, notes: dict, lang: str, state: dict) -> str:
    md = strip_marker(seg["md"], seg.get("markers", []))
    if seg["kind"] == "table" or md.lstrip().startswith("|"):
        return table_html(md)
    is_title = seg["kind"] == "title" or md.lstrip().startswith("#")
    md = re.sub(r"^\s*#+\s*", "", md)
    lines = [ln for ln in re.split(r"\s*\n", md) if ln.strip()]
    parts = []
    if is_title:
        body = inline("\x03".join(lines)).replace("\x03", "<br>")  # bold may span the title's line breaks
        state[lang] = None  # a heading ends any running turn
        parts.append(f'<p class="ttl" lang="{lang}">{body}</p>')
    else:
        plain = re.sub(r"[*_#\\]|\$\^\{?[^}$]*\}?\$", "", lines[0] if lines else "")
        spk = speaker_of(plain)
        if spk:
            state[lang] = spk
        cur = state.get(lang)
        attr = f' data-spk="{cur}"' if cur else ""
        cue = ' data-cue="1"' if spk else ""
        cls = "li" if seg["kind"] == "list" else "tx"
        for ln in lines:
            parts.append(f'<p class="{cls}" lang="{lang}"{attr}{cue}>{inline(ln)}</p>')
            cue = ""
    return NOTE_TOKEN.sub(lambda m: note_link(m, notes), "".join(parts))


def main() -> None:
    d = json.loads(SRC.read_text())
    pages = d["pages"]
    sec_of = {}
    for s in d["sections"]:
        for p in range(s["pdf_start"], s["pdf_end"] + 1):
            sec_of[p] = s
    annex_at = {(a["pdf"]): a for s in d["sections"] for a in s.get("annexes", [])}
    body, toc = [], []
    state = {"fr": None, "en": None, "full": None}
    open_sec = None
    for pg in pages:
        s = sec_of.get(pg["pdf"])
        if s and s is not open_sec:
            if open_sec:
                body.append("</section>")
            open_sec = s
            state = {"fr": None, "en": None, "full": None}
            if s["id"].startswith("m"):
                date = s.get("date") or ""
                dd = f"{int(date[8:10])} {'June' if date[5:7] == '06' else 'July'} 1920" if date else ""
                pub = "public" if "(publique" in (s.get("title_fr") or "").lower() else "private"
                head = (f'<h2 id="{s["id"]}"><span class="mn">Meeting {s["n"]}</span> {dd}'
                        f' <span class="pub">{pub}</span></h2>'
                        f'<p class="sub"><span lang="fr">{html.escape(s.get("title_fr") or "")}</span>'
                        f'<span lang="en">{html.escape(s.get("title_en") or "")}</span></p>')
                ann = "".join(f'<li><a href="#{a["anchor"]}">{html.escape(a["label_en"] or a["label_fr"])}</a></li>'
                              for a in s.get("annexes", []))
                toc.append(f'<li><a href="#{s["id"]}"><b>{s["n"]}</b> <span>{dd.replace(" 1920", "")}</span></a>'
                           + (f'<ul>{ann}</ul>' if ann else "") + "</li>")
            else:
                head = f'<h2 id="{s["id"]}">{html.escape(s["label"])}</h2>'
                toc.append(f'<li class="x"><a href="#{s["id"]}">{html.escape(s["label"])}</a></li>')
            body.append(f'<section class="sec" data-sec="{s["id"]}">{head}')
        notes = {n["id"]: n for n in pg["notes"]}
        label = f'p. {pg["printed"]}' if pg["printed"] else "front matter"
        body.append(f'<div class="pg" id="p{pg["pdf"]:04d}"><a href="{IA.format(n=pg["pdf"] - 1)}" target="_blank" '
                    f'rel="noopener">{label} · PDF {pg["pdf"]}{" · blank" if pg["layout"] == "blank" else ""}'
                    f'<span class="fx">facsimile ↗</span></a></div>')
        if pg["layout"] == "blank" or pg["pdf"] in NOT_IN_BOOK:
            continue
        rows = []
        for r in pg["rows"]:
            if r["type"] == "pair":
                fr = "".join(seg_html(x, notes, "fr", state) for x in r["fr"])
                en = "".join(seg_html(x, notes, "en", state) for x in r["en"])
                rows.append(f'<div class="row"><div class="c fr">{fr}</div><div class="c en">{en}</div></div>')
            else:
                lang = "fr" if pg["layout"] != "bilingual" else "fr"
                txt = "".join(seg_html(x, notes, "full", state) for x in r["full"])
                rows.append(f'<div class="row full"><div class="c">{txt}</div></div>')
        body.append(f'<div class="page {pg["layout"]}">{"".join(rows)}</div>')
        if pg["notes"]:
            items = "".join(
                f'<li id="{n["id"]}" class="{n["col"]}" lang="{n["col"] if n["col"] != "full" else "fr"}">'
                f'<a class="back" href="#ref-{n["id"]}">{html.escape(n["n"])})</a> {inline(n["md"])}</li>'
                for n in pg["notes"])
            body.append(f'<ol class="notes">{items}</ol>')
    if open_sec:
        body.append("</section>")
    spk_opts = "".join(f'<option value="{sid}">{disp}</option>' for sid, disp in
                       sorted({v for v in ROSTER.values()}, key=lambda x: x[1].lstrip("Tthe ")))
    tpl = TEMPLATE.replace("__TOC__", "".join(toc)).replace("__BODY__", "\n".join(body))
    tpl = tpl.replace("__SPK__", spk_opts).replace("__STATUS__", html.escape(d["status"]))
    tpl = tpl.replace("__GENERATED__", html.escape(d["generated"][:10])).replace("__STATS__", html.escape(
        f'{d["stats"]["bilingual"]} bilingual · {d["stats"]["mono2col"]} two-column · {d["stats"]["full"]} full-width'
        f' · {d["stats"]["blank"]} blank pages'))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(tpl)
    print(f"{OUT.relative_to(ROOT)}: {OUT.stat().st_size / 1e6:.1f} MB")


TEMPLATE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Procès-verbaux 1920 · interim edition</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Newsreader:ital,opsz,wght@0,6..72,300..700;1,6..72,300..700&family=Space+Grotesk:wght@400;500;600&family=JetBrains+Mono:wght@400;500&display=swap">
<style>
:root{--bg:#0a0a0c;--bg2:#111114;--fg:#ece8df;--muted:#8a8478;--gold:#d7a13b;--line:#26262b;--fr:#6fb3c0;--en:#cf7d92;
--hit:rgba(215,161,59,.35);--gold-a:rgba(215,161,59,.14);--serif:"Newsreader",Georgia,serif;
--sans:"Space Grotesk",system-ui,sans-serif;--mono:"JetBrains Mono",ui-monospace,monospace;color-scheme:dark}
@media (prefers-color-scheme:light){:root:not([data-theme=dark]){--bg:#ece7dc;--bg2:#f4efe5;--fg:#16140f;--muted:#665f52;
--gold:#8a6617;--line:#d3cab6;--fr:#2b7280;--en:#9c3f58;--hit:rgba(154,117,33,.3);--gold-a:rgba(154,117,33,.12);color-scheme:light}}
:root[data-theme=light]{--bg:#ece7dc;--bg2:#f4efe5;--fg:#16140f;--muted:#665f52;--gold:#8a6617;--line:#d3cab6;--fr:#2b7280;
--en:#9c3f58;--hit:rgba(154,117,33,.3);--gold-a:rgba(154,117,33,.12);color-scheme:light}
*{box-sizing:border-box}html{scroll-padding-top:4.5rem}
body{margin:0;background:var(--bg);color:var(--fg);font-family:var(--serif);font-size:1rem;line-height:1.55;font-variant-numeric:oldstyle-nums}
a{color:inherit}
header.top{position:sticky;top:0;z-index:10;background:var(--bg);border-bottom:1px solid var(--line);display:flex;flex-wrap:wrap;gap:.5rem 1rem;align-items:center;padding:.55rem max(16px,env(safe-area-inset-left))}
header.top h1{font-weight:400;font-size:1.15rem;margin:0;white-space:nowrap}header.top h1 em{color:var(--gold)}
.ctl{display:flex;flex-wrap:wrap;gap:.4rem;align-items:center;font-family:var(--sans);font-size:.78rem;margin-left:auto}
.ctl button,.ctl select,.ctl input{font:inherit;background:var(--bg2);color:var(--fg);border:1px solid var(--line);padding:.3rem .55rem;border-radius:2px}
.ctl button[aria-pressed=true]{border-color:var(--gold);color:var(--gold)}
.ctl input{width:12rem}#hits{color:var(--muted);min-width:5.5rem}
.wrap{display:grid;grid-template-columns:15rem minmax(0,1fr);gap:0;max-width:92rem;margin:0 auto}
nav.toc{position:sticky;top:3.2rem;align-self:start;height:calc(100vh - 3.2rem);overflow:auto;border-right:1px solid var(--line);padding:1rem .8rem;font-family:var(--sans);font-size:.8rem}
nav.toc ol{list-style:none;margin:0;padding:0}nav.toc li{margin:.15rem 0}nav.toc a{text-decoration:none;color:var(--fg)}
nav.toc li>a b{display:inline-block;width:1.8rem;color:var(--gold);font-weight:500}nav.toc li>a span{color:var(--muted)}
nav.toc ul{list-style:none;padding-left:1.8rem;margin:.1rem 0 .4rem}nav.toc ul a{color:var(--muted);font-size:.74rem}
nav.toc .x a{color:var(--muted)}nav.toc .lab{font-size:.68rem;letter-spacing:.1em;text-transform:uppercase;color:var(--muted);margin:.4rem 0}
main{padding:1rem max(16px,2vw) 6rem;min-width:0}
.intro{max-width:46rem;color:var(--muted);font-size:.95rem;border-left:2px solid var(--gold);padding-left:1rem;margin:0 0 2rem}
.intro b{color:var(--fg);font-weight:500}
h2{font-weight:400;font-size:1.6rem;margin:2.5rem 0 .2rem;border-top:1px solid var(--line);padding-top:1rem}
h2 .mn{color:var(--gold);font-style:italic}h2 .pub{font-family:var(--sans);font-size:.7rem;letter-spacing:.08em;text-transform:uppercase;color:var(--muted);border:1px solid var(--line);padding:.05rem .4rem;vertical-align:middle}
p.sub{display:grid;grid-template-columns:1fr 1fr;gap:2rem;color:var(--muted);font-size:.85rem;margin:0 0 1rem}
.pg{font-family:var(--mono);font-size:.68rem;color:var(--muted);text-align:right;margin:1.2rem 0 .4rem;border-bottom:1px dashed var(--line)}
.pg a{text-decoration:none}.pg .fx{margin-left:.6rem;color:var(--gold);opacity:0;transition:opacity .15s}.pg:hover .fx,.pg a:focus .fx{opacity:1}
.row{display:grid;grid-template-columns:1fr 1fr;gap:2.2rem}
.row.full{grid-template-columns:1fr}
.c{min-width:0}.c p{margin:.35rem 0;hyphens:auto;text-align:justify}
.c.fr p{border-left:2px solid transparent;padding-left:.5rem;margin-left:-.5rem}
p.ttl{text-align:center!important;font-weight:600;margin:.9rem 0 .5rem!important}
p.li{padding-left:1.4rem!important;text-indent:-1.4rem}
p[data-cue] {}
.nref a{color:var(--gold);text-decoration:none;font-family:var(--sans);font-size:.75em;padding:0 .1em}
ol.notes{list-style:none;font-size:.84rem;color:var(--muted);border-top:1px solid var(--line);margin:.6rem 0 0;padding:.4rem 0 0;display:grid;grid-template-columns:1fr 1fr;gap:.2rem 2.2rem}
ol.notes li.en{grid-column:2}ol.notes li.fr{grid-column:1}ol.notes li.full{grid-column:1/-1}ol.notes a.back{color:var(--gold);text-decoration:none}
:target{background:var(--gold-a)}
.tw{overflow-x:auto;margin:.5rem 0}table{border-collapse:collapse;font-size:.85rem;width:100%}td,th{border:1px solid var(--line);padding:.25rem .45rem;vertical-align:top;text-align:left}th{font-weight:500}
mark{background:var(--hit);color:inherit;padding:0}mark.cur{outline:2px solid var(--gold)}
body.only-fr .c.en,body.only-fr p.sub [lang=en],body.only-fr ol.notes li.en{display:none}
body.only-en .c.fr,body.only-en p.sub [lang=fr],body.only-en ol.notes li.fr{display:none}
body.only-fr .row:not(.full),body.only-en .row:not(.full),body.only-fr p.sub,body.only-en p.sub,body.only-fr ol.notes,body.only-en ol.notes{grid-template-columns:1fr}
body.only-en ol.notes li.en{grid-column:1}
body.spk p[data-spk]:not(.on),body.spk p:not([data-spk]):not(.ttl){opacity:.28}
body.spk p.on{border-left-color:var(--gold)!important}
body.spk p.on[data-cue]::before{content:"▸ ";color:var(--gold)}
@media (max-width:900px){.wrap{grid-template-columns:1fr}nav.toc{position:static;height:auto;max-height:40vh;border-right:0;border-bottom:1px solid var(--line)}.row,p.sub,ol.notes{grid-template-columns:1fr;gap:.2rem}ol.notes li.en{grid-column:1}.ctl input{width:9rem}}
</style></head>
<body>
<header class="top"><h1>Procès-verbaux <em>1920</em></h1>
<div class="ctl" role="toolbar" aria-label="Reading controls">
<button id="bBoth" aria-pressed="true">FR | EN</button><button id="bFr" aria-pressed="false">FR</button><button id="bEn" aria-pressed="false">EN</button>
<select id="spk" aria-label="Highlight a speaker"><option value="">All speakers</option>__SPK__</select>
<input id="q" type="search" placeholder="Search…" aria-label="Search the text"><button id="prev" aria-label="Previous hit">↑</button><button id="next" aria-label="Next hit">↓</button><span id="hits"></span>
<button id="theme" aria-label="Toggle light and dark">◐</button></div></header>
<div class="wrap"><nav class="toc" aria-label="Contents"><div class="lab">Meetings · 1920</div><ol>__TOC__</ol></nav>
<main>
<p class="intro"><b>Interim reading edition</b> (__STATUS__). Text from Mistral OCR 4.1 with the volume's footnotes recovered and linked; French (original) and English (translation; original for Mr. Root) in parallel as printed. Page markers give the printed page and link to the Internet Archive facsimile. The speaker filter is approximate: it follows the capitalised name that opens a paragraph and carries it forward until the next one. __STATS__ · built __GENERATED__.</p>
__BODY__
</main></div>
<script>
const B=document.body,R=document.documentElement;
try{const t=localStorage.getItem("pv-theme");if(t)R.dataset.theme=t}catch(e){}
document.getElementById("theme").onclick=()=>{const c=R.dataset.theme||(matchMedia("(prefers-color-scheme: light)").matches?"light":"dark");R.dataset.theme=c==="dark"?"light":"dark";try{localStorage.setItem("pv-theme",R.dataset.theme)}catch(e){}};
const L={bBoth:"",bFr:"only-fr",bEn:"only-en"};
for(const id in L)document.getElementById(id).onclick=()=>{B.classList.remove("only-fr","only-en");if(L[id])B.classList.add(L[id]);for(const k in L)document.getElementById(k).setAttribute("aria-pressed",k===id)};
document.getElementById("spk").onchange=e=>{const v=e.target.value;document.querySelectorAll("p.on").forEach(p=>p.classList.remove("on"));B.classList.toggle("spk",!!v);if(v){const ps=document.querySelectorAll(`p[data-spk="${v}"]`);ps.forEach(p=>p.classList.add("on"));document.getElementById("hits").textContent=ps.length+" ¶";const f=document.querySelector(`p[data-spk="${v}"][data-cue]`);f&&f.scrollIntoView({block:"center"})}else document.getElementById("hits").textContent=""};
let marks=[],cur=-1;
function clear(){marks.forEach(m=>{const t=document.createTextNode(m.textContent);m.replaceWith(t);t.parentNode.normalize()});marks=[];cur=-1}
function search(q){clear();if(q.length<3){document.getElementById("hits").textContent="";return}
const AC={a:"aàâä",e:"eéèêë",i:"iîï",o:"oôö",u:"uùûü",c:"cç"};
const re=new RegExp([...q.normalize("NFD").replace(/[̀-ͯ]/g,"").toLowerCase()].map(ch=>AC[ch]?`[${AC[ch]}]`:ch.replace(/[.*+?^${}()|[\]\\]/g,"\\$&")).join(""),"gi");
const w=document.createTreeWalker(document.querySelector("main"),NodeFilter.SHOW_TEXT,{acceptNode:n=>n.parentElement.closest(".pg,.intro,script")?NodeFilter.FILTER_REJECT:NodeFilter.FILTER_ACCEPT});
const nodes=[];while(w.nextNode())nodes.push(w.currentNode);
for(const n of nodes){const s=n.nodeValue,f=s;
re.lastIndex=0;let m,last=0,frag=null;while((m=re.exec(f))){frag=frag||document.createDocumentFragment();frag.append(s.slice(last,m.index));const k=document.createElement("mark");k.textContent=s.slice(m.index,m.index+m[0].length);frag.append(k);marks.push(k);last=m.index+m[0].length;if(marks.length>3000)break}
if(frag){frag.append(s.slice(last));n.replaceWith(frag)}if(marks.length>3000)break}
document.getElementById("hits").textContent=marks.length+(marks.length>3000?"+":"")+" hits";go(1)}
function go(d){if(!marks.length)return;marks[cur]?.classList.remove("cur");cur=(cur+d+marks.length)%marks.length;marks[cur].classList.add("cur");marks[cur].scrollIntoView({block:"center"});document.getElementById("hits").textContent=(cur+1)+" / "+marks.length}
let t;document.getElementById("q").oninput=e=>{clearTimeout(t);t=setTimeout(()=>search(e.target.value.trim()),350)};
document.getElementById("q").onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();go(e.shiftKey?-1:1)}};
document.getElementById("next").onclick=()=>go(1);document.getElementById("prev").onclick=()=>go(-1);
</script></body></html>
"""

if __name__ == "__main__":
    main()
