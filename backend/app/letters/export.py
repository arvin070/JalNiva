"""M30 DOCX and PDF export. Missing values are highlighted yellow (DOCX) / red (PDF) and
values to verify turquoise / amber. Drafts carry a 'DRAFT — NOT FOR DISPATCH' banner;
authorised letters an 'UNSIGNED' banner. No signature image or seal is ever produced."""

import io
from pathlib import Path

from app.core.exceptions import DependencyUnavailableError

FONT_DIRS = ("/usr/share/fonts/noto", "/usr/share/fonts/truetype/noto",
             "/usr/share/fonts/opentype/noto", "/usr/share/fonts/google-noto")


def find_font(name: str) -> Path | None:
    for d in FONT_DIRS:
        p = Path(d) / name
        if p.exists():
            return p
    return None


def banner(status: str, lang: str) -> str:
    if status in ("authorized", "sent"):
        return ("AUTHORISED FOR DISPATCH — UNSIGNED COPY: to be signed by the authorised officer"
                if lang == "en" else
                "அனுப்ப அங்கீகரிக்கப்பட்டது — கையொப்பமிடப்படாத நகல்: அங்கீகரிக்கப்பட்ட "
                "அலுவலர் கையொப்பமிட வேண்டும்")
    return ("DRAFT — NOT FOR DISPATCH (requires review and authorisation)" if lang == "en"
            else "வரைவு — அனுப்புவதற்கு அல்ல (ஆய்வு மற்றும் அங்கீகாரம் தேவை)")


def _lines(b: dict) -> list[tuple[str, list[dict]]]:
    """Flatten blocks to (style, spans) lines in letter order."""
    L = b["labels"]
    out: list[tuple[str, list[dict]]] = [("label", [{"text": L["from"]}])]
    out += [("text", s) for s in b["from"]]
    out += [("gap", []), ("label", [{"text": L["to"]}])]
    out += [("text", s) for s in b["to"]]
    out += [("gap", []), ("text", [{"text": f"{L['ref']}: "}, *b["reference"],
                                   {"text": f"    {L['date']}: "}, *b["date"]])]
    out += [("gap", []), ("subject", [{"text": f"{L['subject']}: "}, *b["subject"]])]
    if b["references"]:
        out.append(("text", [{"text": f"{L['references']}:"}]))
        out += [("text", [{"text": f"  {i}. "}, *r]) for i, r in
                enumerate(b["references"], start=1)]
    out += [("gap", []), ("text", [{"text": b["salutation"]}])]
    for p in b["body"]:
        out += [("para", p)]
    out += [("para", b["request"]), ("gap", []),
            ("right", [{"text": b["closing"]}]), ("gap", []),
            ("right", [{"text": b["signature"], "mark": "note"}]),
            ("right", b["signature_designation"])]
    out += [("gap", []), ("label", [{"text": f"{L['annexures']}:"}])]
    out += [("text", a) for a in b["annexures"]] or [("text", [{"text": L["none"]}])]
    if b["copy_to"]:
        out += [("gap", []), ("label", [{"text": f"{L['copy_to']}:"}])]
        out += [("text", c) for c in b["copy_to"]]
    return out


def to_docx(letter: dict) -> bytes:
    import docx
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_COLOR_INDEX
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor
    lang, b = letter["language"], letter["content"]["blocks"]
    font = "Noto Sans Tamil" if lang == "ta" else "Calibri"
    d = docx.Document()
    st = d.styles["Normal"]
    st.font.name, st.font.size = font, Pt(11)
    st.element.rPr.rFonts.set(qn("w:cs"), font)
    hdr = d.sections[0].header.paragraphs[0]
    r = hdr.add_run(banner(letter["status"], lang))
    r.bold, r.font.color.rgb = True, RGBColor(0x9C, 0x2A, 0x1A)
    p = None
    for style, spans in _lines(b):
        if style == "gap":
            d.add_paragraph()
            continue
        p = d.add_paragraph()
        if style == "right":
            p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        if style == "para":
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            p.paragraph_format.first_line_indent = Pt(28)
        for s in spans:
            run = p.add_run(s["text"])
            run.font.cs_bold = run.bold = style in ("label", "subject")
            if s.get("mark") == "missing":
                run.font.highlight_color, run.bold = WD_COLOR_INDEX.YELLOW, True
            elif s.get("mark") == "unverified":
                run.font.highlight_color = WD_COLOR_INDEX.TURQUOISE
            elif s.get("mark") == "note":
                run.italic = True
    cp = d.core_properties
    cp.title, cp.comments = letter["title"], "Generated draft (JALNIVA); not signed"
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def to_pdf(letter: dict) -> bytes:
    from fpdf import FPDF
    lang, b = letter["language"], letter["content"]["blocks"]
    latin = find_font("NotoSans-Regular.ttf")
    latin_b = find_font("NotoSans-Bold.ttf")
    tamil = find_font("NotoSansTamil-Regular.ttf")
    tamil_b = find_font("NotoSansTamil-Bold.ttf")
    if lang == "ta" and not tamil:
        raise DependencyUnavailableError("Tamil PDF export needs the Noto Sans Tamil font "
                                      "(package fonts-noto-core)")
    pdf = FPDF(format="A4")
    pdf.set_margins(20, 18, 20)
    pdf.set_auto_page_break(True, 18)
    if latin:
        pdf.add_font("body", "", str(latin))
        pdf.add_font("body", "B", str(latin_b or latin))
        fam = "body"
    else:
        fam = "Helvetica"
    if tamil:
        pdf.add_font("tamil", "", str(tamil))
        pdf.add_font("tamil", "B", str(tamil_b or tamil))
        if lang == "ta":
            fam = "tamil"
            if latin:
                pdf.set_fallback_fonts(["body"])
        elif latin:
            pdf.set_fallback_fonts(["tamil"])
    pdf.set_text_shaping(bool(latin or tamil))
    pdf.add_page()

    def enc(s: str) -> str:
        return s if fam != "Helvetica" else s.encode("latin-1", "replace").decode("latin-1")

    pdf.set_font(fam, "B", 9)
    pdf.set_text_color(156, 42, 26)
    pdf.multi_cell(0, 5, enc(banner(letter["status"], lang)), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)
    def md(spans: list[dict]) -> str:
        out = ""
        for s in spans:
            t = enc(s["text"]).replace("**", "*").replace("__", "_").replace("--", "-")
            out += f"**{t}**" if s.get("mark") == "missing" else t
        return out

    for style, spans in _lines(b):
        if style == "gap":
            pdf.ln(3)
            continue
        bold = "B" if style in ("label", "subject") else ""
        pdf.set_font(fam, bold, 10.5)
        missing = any(s.get("mark") == "missing" for s in spans)
        pdf.set_text_color(*((150, 20, 20) if missing and style != "para" else
                             (90, 90, 90) if any(s.get("mark") == "note" for s in spans)
                             else (0, 0, 0)))
        if style == "right":
            pdf.set_x(pdf.l_margin + 85)
        pdf.multi_cell(0, 5.5, md(spans), markdown=not bold,
                       align="J" if style == "para" else "L",
                       new_x="LMARGIN", new_y="NEXT")
        if style == "para":
            pdf.ln(1.5)
    pdf.set_text_color(0, 0, 0)
    return bytes(pdf.output())
