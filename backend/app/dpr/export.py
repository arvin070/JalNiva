"""M32 DOCX and PDF rendering of a compiled DPR version.

Every page carries the status line. Anything other than an approved version is marked
"PRELIMINARY DRAFT — NOT APPROVED". An approved version is still labelled a preliminary
DPR that is not a technical sanction or an administrative approval.
"""

import io

from app.ingest.storage import ObjectStore
from app.letters.export import find_font


def status_line(meta: dict) -> str:
    if meta["status"] == "approved":
        return (f"PRELIMINARY DPR v{meta['version']} — reviewed and approved for circulation "
                f"by {meta.get('reviewer_designation') or 'the reviewing officer'} on "
                f"{(meta.get('reviewed_at') or '')[:10]}. Not a technical sanction or "
                "administrative approval.")
    return (f"PRELIMINARY DRAFT — NOT APPROVED (v{meta['version']}, status: "
            f"{meta['status']}). For internal review only.")


def _image(store: ObjectStore, b: dict) -> bytes | None:
    from app.ingest.storage import sha256_file
    try:
        p = store.resolve(b["uri"])
        return p.read_bytes() if sha256_file(p) == b["sha256"] else None
    except (FileNotFoundError, ValueError):
        return None


def to_docx(content: dict, meta: dict, store: ObjectStore) -> bytes:
    import docx
    from docx.enum.text import WD_COLOR_INDEX
    from docx.shared import Pt, RGBColor

    d = docx.Document()
    d.core_properties.title = content["title"]
    d.core_properties.comments = f"sha256 {meta['content_sha256']}"
    st = d.styles["Normal"]
    st.font.name, st.font.size = "Noto Sans", Pt(10)
    for sec in d.sections:
        hp = sec.header.paragraphs[0]
        r = hp.add_run(status_line(meta))
        r.font.size, r.font.bold = Pt(8), True
        r.font.color.rgb = RGBColor(0x9C, 0x2A, 0x1A)
    d.add_heading("Preliminary Detailed Project Report", 0)
    d.add_paragraph(content["title"])
    t = d.add_table(rows=0, cols=2)
    t.style = "Light Grid Accent 1"
    for k, v in (("Project", f"{content['project']['name']} ({content['project']['code']})"),
                 ("Version", str(meta["version"])), ("Review status", meta["status"]),
                 ("Compiled", content["compiled_at"][:19].replace("T", " ") + " UTC"),
                 ("Content SHA-256", meta["content_sha256"]),
                 ("Gaps marked", str(content["gap_count"])),
                 ("Demonstration data used", "yes" if content["uses_demonstration_data"]
                  else "no")):
        row = t.add_row().cells
        row[0].text, row[1].text = k, v
    for s in content["sections"]:
        d.add_heading(f"{s['number']}. {s['title']}", 1)
        for b in s["blocks"]:
            k = b["type"]
            if k in ("para", "gap", "warning"):
                p = d.add_paragraph()
                r = p.add_run(b["text"])
                if k == "gap":
                    r.font.highlight_color = WD_COLOR_INDEX.YELLOW
                if k == "warning":
                    r.font.bold = True
                    r.font.color.rgb = RGBColor(0x9C, 0x2A, 0x1A)
            elif k == "list":
                for it in b["items"]:
                    d.add_paragraph(it, style="List Bullet")
            elif k in ("kv", "table"):
                cols = b.get("columns") or ["Item", "Value"]
                tb = d.add_table(rows=1, cols=len(cols))
                tb.style = "Light Grid Accent 1"
                for i, c in enumerate(cols):
                    tb.rows[0].cells[i].text = c
                for row in b["rows"]:
                    cells = tb.add_row().cells
                    for i, v in enumerate(row):
                        cells[i].text = v
            elif k == "image":
                data = _image(store, b)
                if data:
                    d.add_picture(io.BytesIO(data), width=docx.shared.Cm(14))
                    d.add_paragraph(b["caption"]).runs[0].italic = True
                else:
                    d.add_paragraph("Figure unavailable (file missing or checksum changed)")
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def to_pdf(content: dict, meta: dict, store: ObjectStore) -> bytes:
    from fpdf import FPDF
    from fpdf.fonts import FontFace

    latin, latin_b = find_font("NotoSans-Regular.ttf"), find_font("NotoSans-Bold.ttf")
    tamil = find_font("NotoSansTamil-Regular.ttf")
    line = status_line(meta)

    class Doc(FPDF):
        def header(self):
            self.set_font(fam, "B", 7)
            self.set_text_color(156, 42, 26)
            self.multi_cell(0, 4, enc(line), new_x="LMARGIN", new_y="NEXT")
            self.set_text_color(0, 0, 0)
            self.ln(2)

        def footer(self):
            self.set_y(-12)
            self.set_font(fam, "", 7)
            self.cell(0, 5, enc(f"{content['project']['code']} · DPR v{meta['version']} · "
                                f"page {self.page_no()}"), align="C")

    pdf = Doc(format="A4")
    if latin:
        pdf.add_font("body", "", str(latin))
        pdf.add_font("body", "B", str(latin_b or latin))
        fam = "body"
        if tamil:
            pdf.add_font("tamil", "", str(tamil))
            pdf.set_fallback_fonts(["tamil"])
        pdf.set_text_shaping(True)
    else:
        fam = "Helvetica"

    def enc(s: str) -> str:
        return s if fam != "Helvetica" else s.encode("latin-1", "replace").decode("latin-1")

    pdf.set_margins(18, 16, 18)
    pdf.set_auto_page_break(True, 16)
    pdf.add_page()
    pdf.set_font(fam, "B", 18)
    pdf.multi_cell(0, 9, enc("Preliminary Detailed Project Report"), new_x="LMARGIN",
                   new_y="NEXT")
    pdf.set_font(fam, "", 12)
    pdf.multi_cell(0, 7, enc(content["title"]), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    pdf.set_font(fam, "", 9)
    for k, v in (("Project", f"{content['project']['name']} ({content['project']['code']})"),
                 ("Version / status", f"{meta['version']} / {meta['status']}"),
                 ("Compiled", content["compiled_at"][:19].replace("T", " ") + " UTC"),
                 ("Content SHA-256", meta["content_sha256"]),
                 ("Gaps marked", str(content["gap_count"]))):
        pdf.multi_cell(0, 5, enc(f"{k}: {v}"), new_x="LMARGIN", new_y="NEXT")
    for s in content["sections"]:
        pdf.ln(3)
        pdf.set_font(fam, "B", 12)
        pdf.multi_cell(0, 7, enc(f"{s['number']}. {s['title']}"), new_x="LMARGIN",
                       new_y="NEXT")
        pdf.set_font(fam, "", 9)
        for b in s["blocks"]:
            k = b["type"]
            if k in ("para", "gap", "warning"):
                if k == "gap":
                    pdf.set_fill_color(255, 240, 150)
                if k == "warning":
                    pdf.set_text_color(156, 42, 26)
                pdf.multi_cell(0, 5, enc(b["text"]), new_x="LMARGIN", new_y="NEXT",
                               fill=k == "gap")
                pdf.set_text_color(0, 0, 0)
                pdf.set_fill_color(255, 255, 255)
                pdf.ln(1)
            elif k == "list":
                for it in b["items"]:
                    pdf.multi_cell(0, 5, enc(f"• {it}"), new_x="LMARGIN", new_y="NEXT")
            elif k in ("kv", "table"):
                cols = b.get("columns") or ["Item", "Value"]
                pdf.set_font(fam, "", 7.5 if len(cols) > 4 else 8.5)
                with pdf.table(headings_style=FontFace(emphasis="BOLD", fill_color=(220, 232, 240)),
                               line_height=4.2, first_row_as_headings=True,
                               text_align="LEFT") as tb:
                    hr = tb.row()
                    for c in cols:
                        hr.cell(enc(c))
                    for row in b["rows"]:
                        r = tb.row()
                        for v in row:
                            r.cell(enc(v[:300]))
                pdf.set_font(fam, "", 9)
                pdf.ln(2)
            elif k == "image":
                data = _image(store, b)
                if data:
                    pdf.image(io.BytesIO(data), w=120)
                    pdf.set_font(fam, "", 8)
                    pdf.multi_cell(0, 4, enc(b["caption"]), new_x="LMARGIN", new_y="NEXT")
                    pdf.set_font(fam, "", 9)
                else:
                    pdf.multi_cell(0, 5, "Figure unavailable (file missing or checksum "
                                   "changed)", new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())
