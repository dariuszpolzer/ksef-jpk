import hashlib
import json
from types import SimpleNamespace

from ksef2jpk.main import write_jpk_manifest


def test_manifest_records_source_batch_date_and_invoice_hash(tmp_path):
    batch = tmp_path / "batch"
    batch.mkdir()
    invoice = batch / "invoice.xml"
    invoice.write_text("<Faktura/>", encoding="utf-8")
    batch_manifest = {
        "period": {
            "date_from": "2026-10-01T00:00:00+00:00",
            "date_to": "2026-11-01T00:00:00+00:00",
            "label": "2026-10",
        },
        "batch": {
            "batch_id": "batch-1",
            "created_at": "2026-11-02T09:00:00+00:00",
            "invoice_count": 1,
            "exports": {"purchase": {"invoice_count": 1}},
        },
    }
    (batch / "manifest.json").write_text(json.dumps(batch_manifest), encoding="utf-8")
    xml = tmp_path / "jpk.xml"
    html = tmp_path / "jpk.html"
    csv = tmp_path / "quality.csv"
    for path in (xml, html, csv):
        path.write_text("test", encoding="utf-8")

    path = write_jpk_manifest(
        output_xml=str(xml), html_file=str(html), quality_csv_path=csv,
        year=2026, month=10, input_dir=str(batch), batch_dir=batch,
        batch_manifest=batch_manifest, carryover_batch_dir=None,
        parsed_records=[{
            "path": str(invoice),
            "faktura": SimpleNamespace(nr_ksef="KSEF-1", meta={"numer": "FV/1", "typ": "zakup"}),
        }],
        carryover_paths=[], skipped_by_date=[], parse_errors=[], map_errors=[],
        duplicate_files=[], row_count=1, reports_dir=tmp_path / "reports",
    )

    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert manifest["source"]["downloaded_at"] == "2026-11-02T09:00:00+00:00"
    assert manifest["source"]["period"]["label"] == "2026-10"
    assert manifest["source"]["manifest_sha256"] == hashlib.sha256((batch / "manifest.json").read_bytes()).hexdigest()
    assert manifest["included_invoices"][0]["sha256"] == hashlib.sha256(invoice.read_bytes()).hexdigest()
    assert list((tmp_path / "reports" / "jpk_manifests").glob("*.json"))


def test_manifest_identifies_carryover_batch(tmp_path):
    previous = tmp_path / "previous"
    previous.mkdir()
    invoice = previous / "old.xml"
    invoice.write_text("<Faktura/>", encoding="utf-8")
    previous_manifest = {
        "schema_version": 1, "tool": {}, "inputs": {}, "outputs": {},
        "checks": {}, "hashes": {}, "status": "prepared",
        "period": {"label": "2026-10"},
        "batch": {"batch_id": "october", "created_at": "2026-11-02T09:00:00+00:00", "invoice_count": 1},
    }
    (previous / "manifest.json").write_text(json.dumps(previous_manifest), encoding="utf-8")
    xml, html, csv = (tmp_path / name for name in ("jpk.xml", "jpk.html", "quality.csv"))
    for path in (xml, html, csv):
        path.write_text("test", encoding="utf-8")

    path = write_jpk_manifest(
        output_xml=str(xml), html_file=str(html), quality_csv_path=csv,
        year=2026, month=11, input_dir=str(tmp_path), batch_dir=None,
        batch_manifest=None, carryover_batch_dir=str(previous),
        parsed_records=[{
            "path": str(invoice),
            "faktura": SimpleNamespace(nr_ksef="KSEF-1", meta={"numer": "FV/1", "typ": "zakup"}),
        }],
        carryover_paths=[str(invoice)], skipped_by_date=[], parse_errors=[], map_errors=[],
        duplicate_files=[], row_count=1, reports_dir=tmp_path / "reports",
    )

    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert manifest["carryover_source"]["batch_id"] == "october"
    assert manifest["carryover_source"]["downloaded_at"] == "2026-11-02T09:00:00+00:00"
    assert manifest["included_invoices"][0]["carryover"] is True
    assert manifest["counts"]["carryover_invoices"] == 1
