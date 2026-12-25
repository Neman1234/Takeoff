"""Turns a written document into styled HTML that Google Docs keeps when pasted:
real headings, lists and tables."""

from __future__ import annotations

import html
import re

from markdown_it import MarkdownIt

ACCENTS = {"blue": ("#1a56a8", "#e8f0fb"), "green": ("#1e7145", "#e7f4ec"), "teal": ("#0f6e75", "#e4f3f4"),
           "purple": ("#5b3a9b", "#f0ebf9"), "red": ("#a32a2a", "#fbeaea"), "orange": ("#a8500f", "#fcefe3"),
           "gray": ("#374151", "#f0f1f3")}
INK, SOFT, LINE = "#222222", "#555555", "#c9ced6"

# font, size, line height, space after a paragraph, colored headings
LOOKS = {
    "report": ("Arial", 11, 1.4, 9, True),
    "notes": ("Arial", 11, 1.35, 6, True),
    "resume": ("Arial", 10, 1.25, 4, True),
    "letter": ("Arial", 11, 1.4, 11, False),
    "essay": ("Times New Roman", 12, 2.0, 0, False),
}


def _css(**rules) -> str:
    return ";".join(f"{k.replace('_', '-')}:{v}" for k, v in rules.items())


def to_html(title: str, body: str, style: str = "report", accent: str = "blue") -> str:
    font, size, leading, gap, color = LOOKS.get(style, LOOKS["report"])
    strong, tint = ACCENTS.get(accent, ACCENTS["blue"])
    head = strong if color else "#000000"
    essay = style == "essay"
    base = {"font_family": f"'{font}'", "font_size": f"{size}pt", "color": INK if color else "#000000"}

    def paragraph(**more) -> str:
        return _css(**{**base, "line_height": leading, "margin_top": "0pt", "margin_bottom": f"{gap}pt", **more})

    def heading(level: int) -> str:
        points = {1: 24, 2: 15, 3: 12.5}.get(level, 11) if not essay else 12
        points -= 2 if style == "resume" and level < 4 else 0
        above = {1: 0, 2: 18, 3: 12}.get(level, 8) if not essay else 0
        above = above * 0.6 if style == "resume" else above
        return _css(**{**base, "font_size": f"{points}pt", "color": head, "font_weight": 700 if not essay or level > 1 else 400,
                       "line_height": leading if essay else 1.2, "margin_top": f"{above:g}pt",
                       "margin_bottom": "0pt" if essay else "5pt",
                       "text_align": "center" if essay and level == 1 else "left"})

    cell = {**base, "font_size": f"{min(size, 10.5)}pt", "line_height": 1.25, "border": f"1pt solid {LINE}",
            "padding": "5pt 7pt", "vertical_align": "top"}
    after = f'<p style="{paragraph(font_size="6pt", line_height=1, margin_bottom="0pt")}">&nbsp;</p>'
    md = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
    body = re.sub(r"^(\s*)[-*]\s+\[( |x|X)\]\s+", lambda m: f"{m[1]}- {'☐' if m[2] == ' ' else '☑'} ", body, flags=re.M)
    tokens = md.parse(body)
    in_table = in_head = False
    quotes = row = lists = 0
    for t in tokens:
        kind = t.type
        old = f"{t.attrGet('style')};" if t.attrGet("style") else ""  # a column's alignment
        if kind == "table_open":
            in_table, row = True, 0
            t.attrSet("style", _css(border_collapse="collapse", width="100%"))
        elif kind == "table_close":
            in_table = False
        elif kind in ("thead_open", "thead_close"):
            in_head = kind == "thead_open"
        elif kind == "tr_open" and not in_head:
            row += 1
        elif kind == "th_open":
            t.attrSet("style", old + _css(**{**cell, "background_color": strong if color else "#eeeeee",
                                             "color": "#ffffff" if color else "#000000", "font_weight": 700}))
        elif kind == "td_open":
            t.attrSet("style", old + _css(**{**cell, "background_color": tint if color and row % 2 == 0 else "#ffffff"}))
        elif kind in ("bullet_list_open", "ordered_list_open"):
            lists += 1
            t.attrSet("style", _css(margin_top="0pt", margin_bottom=f"{gap if lists == 1 else 0}pt"))
        elif kind in ("bullet_list_close", "ordered_list_close"):
            lists -= 1
        elif kind == "list_item_open":
            t.attrSet("style", paragraph(margin_bottom=f"{min(gap, 3)}pt"))
        elif kind == "blockquote_open":
            quotes += 1
        elif kind == "blockquote_close":
            quotes -= 1
        elif kind == "paragraph_open" and not in_table:
            plain = essay and not quotes and not lists
            extra = {"text_indent": "36pt"} if plain else {"margin_bottom": "0pt"} if quotes or lists else {}
            t.attrSet("style", paragraph(**extra))
        elif kind == "heading_open":
            level = max(2, int(t.tag[1]))
            t.tag = f"h{level}"
            t.attrSet("style", heading(level))
        elif kind == "heading_close":
            t.tag = f"h{max(2, int(t.tag[1]))}"
        elif kind == "inline":
            for child in t.children or []:
                if child.type == "link_open":
                    child.attrSet("style", _css(color="#1155cc", text_decoration="underline"))
                elif child.type == "code_inline":
                    child.attrSet("style", "font-family:'Courier New'")
        elif kind in ("fence", "code_block"):
            t.type, t.tag = "html_block", ""
            code = "<br>".join(html.escape(line).replace(" ", "&nbsp;") for line in t.content.rstrip("\n").split("\n"))
            box = _css(**{**cell, "font_family": "'Courier New'", "font_size": "9.5pt", "background_color": "#f5f6f8"})
            t.content = f'<table style="border-collapse:collapse;width:100%"><tr><td style="{box}">{code}</td></tr></table>{after}'

    def quote_open(*_) -> str:
        box = _css(**{**cell, "background_color": tint if color else "#f3f3f3", "border": "0pt solid #ffffff",
                      "border_left": f"4pt solid {head}", "padding": "8pt 12pt"})
        return f'<table style="border-collapse:collapse;width:100%"><tr><td style="{box}">'

    rules = md.renderer.rules
    rules["blockquote_open"] = quote_open
    rules["blockquote_close"] = lambda *_: f"</td></tr></table>{after}"
    rules["table_close"] = lambda *_: f"</table>{after}"
    shown = "" if style == "letter" else f'<h1 style="{heading(1)}">{html.escape(title)}</h1>'
    # Google Docs would turn the line end after a break into a space.
    return shown + md.renderer.render(tokens, md.options, {}).replace("<br />\n", "<br>")
