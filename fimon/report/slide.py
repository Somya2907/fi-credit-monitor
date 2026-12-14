"""One-slide summary of the day (python-pptx).

Every number on the slide comes from the same tool functions the agents call, run on the same
engine state, so it matches the brief's evidence. The three takeaways are the published brief's
summary bullets, used only if every claim in them passed the verifier; otherwise the slide says
there are no verified takeaways. Nothing on the slide is written by an LLM at build time.

    python -m fimon.cli slide --date 2026-12-11      # writes reports/<date>/summary.pptx
"""
from __future__ import annotations

import re
from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

from ..agents import tools as T

INK = RGBColor(0x1F, 0x2A, 0x44)        # titles and values
BODY = RGBColor(0x2B, 0x31, 0x3B)       # text
MUTED = RGBColor(0x5B, 0x64, 0x72)      # labels, captions
TILE = RGBColor(0xF1, 0xF3, 0xF6)       # tile and table-header fill
RULE = RGBColor(0xD5, 0xD9, 0xE0)       # table row lines
FONT_HEAD, FONT_BODY = "Cambria", "Calibri"
RULE_CODES = {"debt/EBITDA > 4x": "L", "EBIT/interest < 3x": "C", "debt/EBITDA up > 1x YoY": "ΔL"}
RULE_KEY = "Rules hit: L debt/EBITDA > 4x · C EBIT/interest < 3x · ΔL debt/EBITDA up > 1x YoY"


def _signed(x: float, fmt: str = "{:.2f}") -> str:
    return ("+" if x > 0 else "−" if x < 0 else "") + fmt.format(abs(x))


def _money_mm(x: float) -> str:
    """+$1.09mm, −$0.71mm, $0.00mm."""
    sign = "+" if x > 0 else "−" if x < 0 else ""
    return f"{sign}${abs(x):,.2f}mm"


def _bullet(paragraph) -> None:
    """A real bulleted paragraph (hanging indent), not a typed bullet character."""
    from pptx.oxml.ns import qn
    ppr = paragraph._p.get_or_add_pPr()
    ppr.set("marL", str(Inches(0.22)))
    ppr.set("indent", str(-Inches(0.22)))
    for tag in ("a:buNone", "a:buChar", "a:buAutoNum"):
        for el in ppr.findall(qn(tag)):
            ppr.remove(el)
    bu = ppr.makeelement(qn("a:buChar"), {"char": "•"})
    ppr.append(bu)


def takeaways(brief_md: str | None, run: dict | None, n: int = 3) -> list[str]:
    """The first n summary bullets of a published brief whose claims all verified, without the
    [E#] citations. Empty if the brief wasn't published."""
    if not brief_md or not run or run.get("status") != "published":
        return []
    m = re.search(r"\*\*Summary\*\*\s*\n(.*?)(?:\n\s*\*\*|\n---|\Z)", brief_md, re.S)
    if not m:
        return []
    bullets = [b.strip()[2:].strip() for b in m[1].splitlines() if b.strip().startswith("- ")]
    claims = run.get("claims", [])
    ok = [b for b in bullets
          if all(c.get("status") == "verified" for c in claims if c.get("sentence") and c["sentence"] in b)]
    return [re.sub(r"\s*\[E\d+(?:,\s*E\d+)*\]", "", b).strip() for b in ok[:n]]


def slide_data(st, brief_md: str | None = None, run: dict | None = None, footer: str = "") -> dict:
    """Everything the slide shows, from tool outputs. Plain data, so it can be tested."""
    summary, pnl = T.get_portfolio_summary(st), T.get_pnl_attribution(st)
    movers = T.top_spread_movers(st, by="issuer", n=3)
    scenarios = [T.run_scenario(st, name=s.name) for s in T.STANDARD_SCENARIOS]
    hedge = T.get_hedge(st)
    watch = T.get_credit_watchlist(st).get("watchlist", []) if st.credit else []
    alloc = " + ".join(f"${v / 1e6:,.0f}mm {k}" for k, v in st.allocation.items())
    return {
        "title": f"Daily portfolio brief · {st.as_of}",
        "subtitle": f"Model portfolio of real iShares holdings ({alloc}); changes since {st.prev}",
        "tiles": [("Day P&L", _money_mm(pnl["portfolio"]["total_usd_mm"])),
                  ("Market value", f"${summary['market_value_usd_mm']:,.1f}mm"),
                  ("DV01 (full reval)", f"${summary['dv01_full_reval_usd'] / 1e3:,.1f}k"),
                  ("CS01", f"${summary['cs01_usd'] / 1e3:,.1f}k"),
                  ("Yield", f"{summary['yield_pct']:.2f}%"),
                  ("Mod. duration", f"{summary['mod_duration_y']:.2f}y")],
        "scenarios": [(s["scenario"], _signed(s["pnl_usd_mm"]), _signed(s["pnl_of_mv_pct"]) + "%") for s in scenarios],
        "hedge": [(k, f"{v:,.1f}") for k, v in hedge["bucket_short_face_usd_mm"].items()],
        "movers": [(_short(m["issuer"]), _signed(m["change_bp"], "{:.1f}"), _signed(m["spread_pnl_usd_mm"], "{:.3f}"))
                   for m in movers["widest"] + movers["tightest"][:2]],
        "n_wideners": len(movers["widest"]),
        "watchlist": [(w.get("ticker") or w["issuer"][:12], _x(w["debt_to_ebitda_x"]), _x(w["interest_coverage_x"]),
                       " ".join(RULE_CODES.get(r, r) for r in w["rules_hit"])) for w in watch],
        "takeaways": takeaways(brief_md, run),
        "footer": footer,
        "source": f"Numbers: engine tool outputs for {st.as_of}. Takeaways: the published brief's summary, "
                  f"every claim verified against cited tool outputs"
                  + (f" (run {run['run_id']})" if run and run.get("run_id") else "") + ".",
    }


def _short(name: str, n: int = 26) -> str:
    """Issuer names fit one table row; the brief and the tool output keep the full name."""
    return name if len(name) <= n else name[:n - 1].rstrip() + "…"


def _x(v) -> str:
    return f"{v:.2f}x".replace("-", "−") if isinstance(v, (int, float)) else "n/a"


def _text(slide, x, y, w, h, text, size, color=BODY, bold=False, font=FONT_BODY, align=PP_ALIGN.LEFT,
          anchor=MSO_ANCHOR.TOP, name=None):
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    if name:
        box.name = name
    tf = box.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = anchor
    runs = text if isinstance(text, list) else [text]
    for i, line in enumerate(runs):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        r = p.add_run()
        r.text = line
        r.font.size, r.font.bold, r.font.name = Pt(size), bold, font
        r.font.color.rgb = color
    return box


def _table(slide, x, y, w, col_w, rows, header, size=11, row_h=0.27, align=None, name=None):
    shape = slide.shapes.add_table(len(rows) + 1, len(header), Inches(x), Inches(y), Inches(w),
                                   Inches(row_h * (len(rows) + 1)))
    if name:
        shape.name = name
    table = shape.table
    tbl_pr = shape._element.graphic.graphicData.tbl.tblPr
    tbl_pr.set("firstRow", "1")
    tbl_pr.set("bandRow", "0")
    style = tbl_pr.find("{http://schemas.openxmlformats.org/drawingml/2006/main}tableStyleId")
    if style is not None:
        style.text = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"      # "No Style, No Grid"
    for i, cw in enumerate(col_w):
        table.columns[i].width = Inches(cw)
    align = align or [PP_ALIGN.LEFT] + [PP_ALIGN.RIGHT] * (len(header) - 1)
    for r, values in enumerate([header, *rows]):
        table.rows[r].height = Inches(row_h)
        for c, value in enumerate(values):
            cell = table.cell(r, c)
            cell.margin_left = cell.margin_right = Inches(0.06)
            cell.margin_top = cell.margin_bottom = Inches(0.02)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.fill.solid()
            cell.fill.fore_color.rgb = TILE if r == 0 else RGBColor(0xFF, 0xFF, 0xFF)
            p = cell.text_frame.paragraphs[0]
            p.alignment = align[c]
            run = p.add_run()
            run.text = str(value)
            run.font.size, run.font.name, run.font.bold = Pt(size), FONT_BODY, r == 0
            run.font.color.rgb = MUTED if r == 0 else BODY
    return shape


def build(data: dict, path: Path) -> Path:
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    slide = prs.slides.add_slide(prs.slide_layouts[6])               # blank
    L, W, ROW, HEAD = 0.5, 12.333, 0.3, 0.32                         # margins, table row, section-header gap

    _text(slide, L, 0.35, W, 0.5, data["title"], 26, INK, bold=True, font=FONT_HEAD, name="Title")
    _text(slide, L, 0.85, W, 0.28, data["subtitle"], 12, MUTED, name="Subtitle")

    gap, n = 0.2, len(data["tiles"])
    tw = (W - gap * (n - 1)) / n
    for i, (label, value) in enumerate(data["tiles"]):
        x = L + i * (tw + gap)
        tile = slide.shapes.add_shape(5, Inches(x), Inches(1.3), Inches(tw), Inches(0.82))   # rounded rectangle
        tile.name = f"Tile {label}"
        tile.adjustments[0] = 0.08
        tile.fill.solid()
        tile.fill.fore_color.rgb = TILE
        tile.line.fill.background()
        tile.shadow.inherit = False
        _text(slide, x + 0.15, 1.38, tw - 0.3, 0.22, label, 11, MUTED)
        _text(slide, x + 0.15, 1.62, tw - 0.3, 0.4, value, 20, INK, bold=True)

    top, cw = 2.35, (W - 2 * 0.35) / 3
    xs = [L + i * (cw + 0.35) for i in range(3)]
    table_y = top + HEAD
    rows_h = lambda n_rows: ROW * (n_rows + 1)

    # Column 1: scenarios, then the bucket hedge
    _text(slide, xs[0], top, cw, 0.28, "Scenarios: full revaluation", 14, INK, bold=True, font=FONT_HEAD)
    _table(slide, xs[0], table_y, cw, [cw - 2.0, 1.1, 0.9], data["scenarios"], ["Scenario", "P&L $mm", "% MV"],
           size=10.5, row_h=ROW, name="Scenarios")
    hy = table_y + rows_h(len(data["scenarios"])) + 0.2
    _text(slide, xs[0], hy, cw, 0.28, "Bucket hedge: short par Treasuries, $mm", 14, INK, bold=True, font=FONT_HEAD)
    _text(slide, xs[0], hy + HEAD, cw, 0.25, "   ·   ".join(f"{k}  {v}" for k, v in data["hedge"]), 11, BODY,
          name="Hedge")
    col1_end = hy + HEAD + 0.25

    # Column 2: spread movers
    _text(slide, xs[1], top, cw, 0.28, "Spread movers, net of Treasury basis", 14, INK, bold=True, font=FONT_HEAD)
    _table(slide, xs[1], table_y, cw, [cw - 1.6, 0.6, 1.0], data["movers"], ["Issuer", "bp", "P&L $mm"],
           size=10.5, row_h=ROW, name="Movers")
    note_y = table_y + rows_h(len(data["movers"])) + 0.1
    _text(slide, xs[1], note_y, cw, 0.4,
          f"Top {data['n_wideners']} wideners, then the largest tighteners; spread P&L. Issuer grouping is approximate.",
          10, MUTED)

    # Column 3: watchlist
    _text(slide, xs[2], top, cw, 0.28, "Credit watchlist (latest 10-K)", 14, INK, bold=True, font=FONT_HEAD)
    if data["watchlist"]:
        _table(slide, xs[2], table_y, cw, [cw - 2.85, 1.1, 0.85, 0.9], data["watchlist"],
               ["Issuer", "Debt/EBITDA", "Coverage", "Rules"], size=10.5, row_h=ROW, name="Watchlist")
        _text(slide, xs[2], table_y + rows_h(len(data["watchlist"])) + 0.1, cw, 0.4, RULE_KEY, 10, MUTED)
    else:
        _text(slide, xs[2], table_y, cw, 0.3, "Credit fundamentals not computed for this date.", 12, MUTED)

    ty = max(col1_end, 5.55) + 0.25
    _text(slide, L, ty, W, 0.28, "Verified takeaways", 14, INK, bold=True, font=FONT_HEAD)
    lines = data["takeaways"] or ["No verified takeaways: the brief for this date was not published."]
    box = _text(slide, L, ty + HEAD, W, 0.95, lines, 12, BODY, name="Takeaways")
    for p in box.text_frame.paragraphs:
        p.space_after = Pt(2)
        if data["takeaways"]:
            _bullet(p)
    _text(slide, L, 6.95, W, 0.2, data["footer"], 10, MUTED, name="Run health")
    _text(slide, L, 7.15, W, 0.2, data["source"], 10, MUTED, name="Source")
    path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(path)
    return path
