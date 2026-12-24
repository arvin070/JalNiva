"""M29 document organizer. All files are SYNTHETIC test documents generated here."""

import io
import uuid
import zipfile

import pytest

from app.documents import extract as ex
from app.documents import service as svc
from app.models.auth import Role
from app.models.compliance import ComplianceDocument
from app.rules import engine
from app.services.ingest import store_for

A = "/api/v1"
RULES = engine.builtin_versions("document_organizer")["2026.1"]


def pdf_bytes(text: str) -> bytes:
    from fpdf import FPDF
    p = FPDF()
    p.add_page()
    p.set_font("Helvetica", size=11)
    p.multi_cell(0, 6, text)
    p.set_title("Synthetic test PDF")
    return bytes(p.output())


def docx_bytes(text: str, title: str) -> bytes:
    import docx
    d = docx.Document()
    d.add_paragraph(text)
    d.core_properties.title = title
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def png_bytes() -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), "white").save(buf, "PNG")
    return buf.getvalue()


def test_rules_valid_and_classifier():
    assert svc.validate_rules(RULES) == []
    c = svc.classify(RULES, "பட்டா நகல்", "patta.pdf", "சிட்டா அடங்கல் புல எண் 12")
    assert c["doc_type"] == "land_record" and c["folder"] == "05"
    c = svc.classify(RULES, "Detailed estimate", "est.pdf", "Abstract of cost; schedule of rates")
    assert c["doc_type"] == "cost_boq" and c["confidence"] in ("high", "medium")
    assert svc.classify(RULES, "x", "map.kml", "")["doc_type"] == "gis_map"
    none = svc.classify(RULES, "misc", "a.bin", "lorem ipsum")
    assert none["doc_type"] is None and none["confidence"] == "none"


def test_extract_pdf_docx_text_and_image(tmp_path):
    p = tmp_path / "a.pdf"
    p.write_bytes(pdf_bytes("Rainfall and runoff analysis of the catchment."))
    x = ex.extract(p, "a.pdf", want_ocr=False)
    assert "runoff" in x["text"] and x["text_method"] == "embedded"
    assert x["metadata"]["pages"] == 1 and x["metadata"]["title"] == "Synthetic test PDF"
    d = tmp_path / "b.docx"
    d.write_bytes(docx_bytes("Level book readings at the site.", "Field survey"))
    x = ex.extract(d, "b.docx")
    assert "Level book" in x["text"] and x["metadata"]["title"] == "Field survey"
    i = tmp_path / "c.png"
    i.write_bytes(png_bytes())
    x = ex.extract(i, "c.png", want_ocr=False)
    assert x["metadata"]["width"] == 40 and x["extraction"]["ocr"]["available"] in (True,
                                                                                   False)


def test_ocr_status_is_reported_not_faked(monkeypatch):
    monkeypatch.setattr(ex, "ocr_languages", lambda: ())
    st = ex.ocr_status()
    assert st["available"] is False and st["reason"]


@pytest.mark.skipif(not ex.ocr_status()["available"], reason="Tesseract eng/tam data absent")
def test_ocr_reads_an_image(tmp_path):
    from PIL import Image, ImageDraw
    im = Image.new("L", (900, 120), 255)
    ImageDraw.Draw(im).text((10, 40), "TECHNICAL SANCTION ORDER", fill=0)
    big = im.resize((2700, 360))
    path = tmp_path / "scan.png"
    big.save(path)
    x = ex.extract(path, "scan.png")
    assert x["text_method"] == "ocr" and "SANCTION" in x["text"].upper()


def _up(api, pid, h, name, data, **form):
    return api.post(f"{A}/projects/{pid}/documents", headers=h,
                    files={"file": (name, data)}, data=form)


def test_document_organizer_api(api, db, make, settings):
    org = make.org()
    admin = make.login(make.user(org, Role.ADMINISTRATOR))
    sv_user = make.user(org, Role.FIELD_SURVEYOR)
    pid = make.project(org, admin)["id"]
    api.post(f"{A}/projects/{pid}/members", headers=admin,
             json={"user_id": str(sv_user.id), "role": "field_surveyor"})
    sv = make.login(sv_user)
    f = api.get(f"{A}/projects/{pid}/documents/folders", headers=admin).json()
    assert [x["path"] for x in f["folders"][:2]] == ["01 Project Summary",
                                                    "02 Location and GIS Maps"]
    assert len(f["folders"]) == 12 and "available" in f["ocr"]

    est = _up(api, pid, admin, "estimate.pdf",
              pdf_bytes("Detailed estimate. Abstract of cost. Schedule of rates 2026."))
    assert est.status_code == 201, est.text
    est = est.json()
    assert est["folder"] == "08 Cost and BOQ" and est["doc_type"] == "cost_boq"
    assert est["current"]["text_method"] == "embedded" and len(est["current"]["sha256"]) == 64
    land = _up(api, pid, admin, "patta.docx",
               docx_bytes("பட்டா எண் 45, சிட்டா, அடங்கல் — synthetic", "Patta copy"),
               title="பட்டா நகல் (synthetic)").json()
    assert land["folder_code"] == "05" and land["access_level"] == "restricted"
    # field roles cannot see restricted land records anywhere
    assert api.get(f"{A}/projects/{pid}/documents/{land['id']}", headers=sv).status_code == 404
    assert all(d["id"] != land["id"] for d in
               api.get(f"{A}/projects/{pid}/documents", headers=sv).json())
    assert api.get(f"{A}/projects/{pid}/documents/search", headers=sv,
                   params={"q": "பட்டா"}).json() == []
    hit = api.get(f"{A}/projects/{pid}/documents/search", headers=admin,
                  params={"q": "சிட்டா"}).json()
    assert hit and hit[0]["id"] == land["id"] and "சிட்டா" in hit[0]["snippet"]
    # surveyor uploads a field photo into the field survey folder
    ph = _up(api, pid, sv, "site.png", png_bytes(), folder_code="03",
             title="Site photograph (synthetic)").json()
    assert ph["doc_type"] == "field_survey" and ph["current"]["metadata"]["width"] == 40
    assert _up(api, pid, sv, "x.png", png_bytes(), access_level="officers").status_code == 403
    bad = _up(api, pid, admin, "e2.pdf", pdf_bytes("x"), expected_sha256="0" * 64)
    assert bad.status_code == 422 and "Checksum" in bad.text
    unf = _up(api, pid, admin, "notes.txt", b"lorem ipsum").json()
    assert unf["folder"].startswith("00") and unf["classification"]["confidence"] == "none"

    # versions and checksum verification
    did = est["id"]
    v2 = api.post(f"{A}/projects/{pid}/documents/{did}/versions", headers=admin,
                  files={"file": ("estimate_r2.pdf", pdf_bytes("Revised detailed estimate"))},
                  data={"note": "revised after review"}).json()
    assert v2["current_version"] == 2 and len(v2["versions"]) == 2
    same = api.post(f"{A}/projects/{pid}/documents/{did}/versions", headers=admin,
                    files={"file": ("again.pdf", pdf_bytes("Revised detailed estimate"))},
                    data={"note": "same file again"})
    assert same.status_code == 422
    assert api.post(f"{A}/projects/{pid}/documents/{did}/versions", headers=sv,
                    files={"file": ("x.pdf", pdf_bytes("y"))},
                    data={"note": "not mine"}).status_code == 403
    ok = api.post(f"{A}/projects/{pid}/documents/{did}/verify", headers=admin).json()
    assert ok["all_ok"]
    from app.models.documents import DocumentVersion
    v1 = db.query(DocumentVersion).filter_by(version=1).filter(
        DocumentVersion.document_id == uuid.UUID(did)).one()
    store_for(settings).resolve(v1.storage_uri).write_bytes(b"tampered")
    bad = api.post(f"{A}/projects/{pid}/documents/{did}/verify", headers=admin).json()
    assert not bad["all_ok"] and bad["versions"][0]["status"] == "MISMATCH"
    dl = api.get(f"{A}/projects/{pid}/documents/{did}/versions/2/download", headers=admin)
    assert dl.status_code == 200 and dl.content.startswith(b"%PDF")

    # packages, missing attachments and exports
    db.add(ComplianceDocument(project_id=pid, registry_version="2026.1", rule_id="R1",
                              document_id="D1", title="Panchayat resolution (synthetic)",
                              reference="synthetic ref"))
    db.commit()
    pk = api.get(f"{A}/projects/{pid}/documents/packages/technical_review",
                 headers=admin).json()
    assert not pk["complete"]
    missing = {m["doc_type"] for m in pk["missing_required"]}
    assert {"project_summary", "gis_map", "hydrology_report", "design"} <= missing
    assert "cost_boq" not in missing and "field_survey" not in missing
    assert pk["permission_records_without_file"][0]["title"].startswith("Panchayat")
    lv = api.get(f"{A}/projects/{pid}/documents/packages/land_verification", headers=sv).json()
    assert any(m["doc_type"] == "land_record" and "cannot read" in m["reason"]
               for m in lv["missing_required"])
    z = api.get(f"{A}/projects/{pid}/documents/packages/technical_review/download.zip",
                headers=admin)
    zf = zipfile.ZipFile(io.BytesIO(z.content))
    names = zf.namelist()
    assert "08 Cost and BOQ/estimate_r2.pdf" in names and "index.csv" in names
    assert "MISSING REQUIRED ATTACHMENTS" in zf.read("README.txt").decode()
    allz = zipfile.ZipFile(io.BytesIO(api.get(f"{A}/projects/{pid}/documents/export.zip",
                                              headers=sv).content))
    assert not any(n.startswith("05 ") for n in allz.namelist())  # restricted withheld
    assert any(n.startswith("03 Field Survey/") for n in allz.namelist())
    idx = api.get(f"{A}/projects/{pid}/documents/index.csv", headers=admin).content.decode()
    assert "sha256" in idx.splitlines()[0] and "estimate_r2.pdf" in idx
    ma = api.get(f"{A}/projects/{pid}/documents/missing-attachments", headers=admin).json()
    assert not ma["packages"]["budget_sanction"]["complete"] and ma["unfiled_documents"]
    ed = api.put(f"{A}/projects/{pid}/documents/{unf['id']}", headers=admin,
                 json={"folder_code": "11", "doc_type": "report", "reason": "filed"}).json()
    assert ed["folder"] == "11 Project Reports" and ed["history"][-1]["changed"]
    assert api.delete(f"{A}/projects/{pid}/documents/{unf['id']}", headers=admin,
                      params={"reason": "duplicate"}).json()["status"] == "archived"
