import argparse
import csv
import glob
import hashlib
import json
import os
import re
import sys
import tempfile
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ksef2jpk.adapter.jpk_adapter import dict_to_jpk_model
from ksef2jpk.builder.jpk_builder import JPKBuilderPROPlus
from ksef2jpk.classifier.jpk_flags import JPKFlagsClassifier
from ksef2jpk.classifier.overrides import ClassificationOverrides
from ksef2jpk.generator.jpk_generator import JPKGeneratorPRO
from ksef2jpk.mapper.jpk_mapper import JPKMapperPRO
from ksef2jpk.parser.ksef_parser import KSeFParser
from ksef2jpk.utils.batch_loader import get_invoices_dir, load_batch_manifest
from ksef2jpk.utils.dedup import get_document_dedup_key
from ksef2jpk.utils.jpk2html import JPK2HTML
from ksef2jpk.utils.policz_xml_w_katalogu import policz_xml_w_katalogu
from ksef2jpk.utils.string_tools import safe_filename
from ksef2jpk.validation import (
    build_skipped_invoice_report,
    is_candidate_input_xml,
    validate_runtime_config,
)
from ksef2jpk.validator.validate_jpk import validate_jpk

# ------------------------------------------------------------

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG_PATH = os.path.abspath(os.path.join(BASE_DIR, "..", "config.json"))
TAX_RUNTIME_DIR = Path(os.getenv("TAX_RUNTIME_DIR", str(Path.home() / "Documents" / "tax-runtime")))


def load_config(config_path: str) -> dict:
    if not os.path.exists(config_path):
        raise FileNotFoundError(f"Brak pliku konfiguracyjnego: {config_path}")

    with open(config_path, encoding="utf-8") as f:
        return json.load(f)


def configure_console_encoding() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="KSeF2JPK - generator JPK z faktur KSeF")

    parser.add_argument(
        "command",
        nargs="?",
        choices=["build", "validate"],
        default="build",
        help="Komenda: build generuje JPK, validate sprawdza konfigurację i źródło faktur.",
    )
    parser.add_argument("--year", type=int, help="Rok JPK, np. 2026")
    parser.add_argument("--month", type=int, help="Miesiąc JPK, np. 4")
    parser.add_argument("--input-dir", help="Katalog z fakturami XML")
    parser.add_argument("--batch-dir", help="Katalog batch z ksef-sync")
    parser.add_argument("--config", help="Ścieżka do config.json")
    parser.add_argument("--overrides", help="Ścieżka do pliku YAML z ręcznymi override'ami GTU/procedur")
    parser.add_argument("--no-date-filter", action="store_true", help="Wyłącz filtr daty")
    parser.add_argument("--preview", action="store_true", help="Utwórz roboczy JPK z bieżącej, niepełnej paczki")
    parser.add_argument("--preview-dir", help="Osobny katalog na roboczy JPK (wymagany z --preview)")
    parser.add_argument("--carryover-batch-dir", help="Batch KSeF z poprzedniego miesiąca dla zaległych zakupów")
    parser.add_argument(
        "--carryover-id",
        action="append",
        default=[],
        help="NrKSeF zakupu do odliczenia w bieżącym miesiącu; można powtórzyć",
    )

    return parser.parse_args(argv)


def build_runtime_config(args):
    config_path = os.path.abspath(args.config) if args.config else DEFAULT_CONFIG_PATH
    config = load_config(config_path)

    if os.getenv("KSEF_JPK_XML_DIR"):
        config["xml_dir"] = os.getenv("KSEF_JPK_XML_DIR")

    if os.getenv("KSEF_JPK_HTML_DIR"):
        config["html_dir"] = os.getenv("KSEF_JPK_HTML_DIR")

    if args.input_dir:
        config["input_dir"] = args.input_dir
        config["batch_dir"] = None

    if args.batch_dir:
        config["batch_dir"] = args.batch_dir
        config["input_dir"] = None

    if args.overrides:
        config["overrides_path"] = os.path.abspath(args.overrides)

    return config_path, config


def resolve_overrides_path(config_path: str, config: dict) -> str | None:
    configured_path = config.get("overrides_path")
    if configured_path:
        return configured_path

    default_path = Path(config_path).parent / "config" / "overrides.yaml"
    if default_path.exists():
        return str(default_path)

    return None


def resolve_input_source(config: dict):
    """
    Obsługuje dwa tryby:
    1. batch_dir z ksef-sync
    2. klasyczne input_dir
    """
    if config.get("batch_dir"):
        batch_root = Path(config["batch_dir"])
        input_dir = get_invoices_dir(batch_root)

        batch_dir = input_dir.parent
        manifest_path = batch_dir / "manifest.json"

        manifest = None
        if manifest_path.exists():
            with open(manifest_path, encoding="utf-8") as f:
                manifest = json.load(f)

        return str(input_dir), batch_dir, manifest

    if config.get("input_dir"):
        return config["input_dir"], None, None

    raise RuntimeError("Brak input_dir albo batch_dir w config.json")


# ------------------------------------------------------------
# HELPER: WYDRUK SEKCJI
# ------------------------------------------------------------


def print_section(title: str) -> None:
    print("\n" + "=" * 80)
    print(title)
    print("=" * 80)


# ------------------------------------------------------------
# HELPER: ZAKRES OKRESU JPK
# ------------------------------------------------------------


def get_period_bounds(year: int, month: int):
    from calendar import monthrange

    start = datetime(year, month, 1)
    end = datetime(year, month, monthrange(year, month)[1])
    return start, end


def parse_iso_date(date_txt: str):
    if not date_txt:
        return None
    try:
        return datetime.fromisoformat(date_txt[:10])
    except ValueError:
        return None


def get_filter_date_for_invoice(faktura):
    """
    Data używana do kwalifikacji do okresu JPK.
    - sprzedaż: data_sprzedazy, fallback data_wystawienia
    - zakup: data_wplywu, fallback data_wystawienia
    """
    typ = faktura.meta.get("typ")

    if typ == "sprzedaz":
        return faktura.meta.get("data_sprzedazy") or faktura.meta.get("data_wystawienia")

    if typ == "zakup":
        return faktura.meta.get("data_wplywu") or faktura.meta.get("data_wystawienia")

    return faktura.meta.get("data_wystawienia")


def invoice_in_period(faktura, start_dt: datetime, end_dt: datetime) -> bool:
    date_txt = get_filter_date_for_invoice(faktura)
    dt = parse_iso_date(date_txt)
    if dt is None:
        return False
    return start_dt <= dt <= end_dt


def prepare_carryover_paths(args, parser, year: int, month: int, current_paths: list[str]) -> list[str] | None:
    """Resolve only explicitly selected previous-month purchases after confirmation."""
    if not args.carryover_id and not args.carryover_batch_dir:
        return []
    if not args.carryover_id or not args.carryover_batch_dir:
        raise ValueError("Przeniesienie wymaga --carryover-batch-dir i co najmniej jednego --carryover-id.")

    previous_day = datetime(year, month, 1) - timedelta(days=1)
    previous_start, previous_end = get_period_bounds(previous_day.year, previous_day.month)
    batch_dir = Path(args.carryover_batch_dir)
    manifest = load_batch_manifest(batch_dir)
    expected_period = f"{previous_day.year}-{previous_day.month:02d}"
    if manifest.get("period", {}).get("label") != expected_period:
        raise ValueError(f"Batch przeniesionych zakupów musi dotyczyć okresu {expected_period}.")
    source_dir = get_invoices_dir(batch_dir)
    current_names = {Path(path).stem for path in current_paths}
    selected_paths = []
    selected_ids = list(dict.fromkeys(args.carryover_id))
    descriptions = []

    for nr_ksef in selected_ids:
        if not re.fullmatch(r"\d{10}-\d{8}-[A-F0-9]{12}-[A-F0-9]{2}", nr_ksef):
            raise ValueError(f"Nieprawidłowy numer KSeF: {nr_ksef}")
        path = source_dir / f"{nr_ksef}.xml"
        if not path.is_file() or not is_candidate_input_xml(str(path)):
            raise ValueError(f"Nie znaleziono faktury w poprzednim batchu: {nr_ksef}")
        if nr_ksef in current_names:
            raise ValueError(f"Faktura jest już w bieżącej paczce: {nr_ksef}")
        invoice = parser.parse(str(path))
        invoice_date = parse_iso_date(get_filter_date_for_invoice(invoice))
        if invoice.nr_ksef != nr_ksef or invoice.meta.get("typ") != "zakup":
            raise ValueError(f"Przeniesienie dotyczy wyłącznie wskazanej faktury zakupowej: {nr_ksef}")
        if invoice_date is None or not previous_start <= invoice_date <= previous_end:
            raise ValueError(f"Faktura nie pochodzi z poprzedniego miesiąca: {nr_ksef}")
        selected_paths.append(str(path))
        descriptions.append(f"{invoice.meta.get('numer') or '(brak numeru faktury)'} | {nr_ksef}")

    print("\nZakupy z poprzedniego miesiąca proponowane do JPK " f"{year}-{month:02d}:")
    for description in descriptions:
        print(f"  {description}")
    print("Potwierdź prawo do odliczenia VAT i brak wcześniejszego odliczenia tych faktur.")
    try:
        consent = input("Wpisz TAK, aby włączyć je do JPK: ").strip()
    except EOFError:
        consent = ""
    if consent != "TAK":
        print("[ANULOWANO] Nie włączono przeniesionych zakupów.")
        return None
    return selected_paths


def init_quality_stats() -> dict:
    return {
        "nr_ksef_xml": 0,
        "nr_ksef_filename": 0,
        "nr_ksef_missing": 0,
        "with_gtu": 0,
        "with_procedury": 0,
        "sum_warning": 0,
        "korekty": 0,
        "input_xml_skipped": 0,
        "input_validation_warning": 0,
        "duplicates_skipped": 0,
    }


def update_quality_stats(stats: dict, faktura) -> None:
    nr_ksef_source = faktura.meta.get("nr_ksef_source", "none")

    if nr_ksef_source == "xml":
        stats["nr_ksef_xml"] += 1
    elif nr_ksef_source == "filename":
        stats["nr_ksef_filename"] += 1
    else:
        stats["nr_ksef_missing"] += 1

    if faktura.meta.get("gtu"):
        stats["with_gtu"] += 1

    if faktura.meta.get("procedury"):
        stats["with_procedury"] += 1

    kontrola_sum = faktura.meta.get("kontrola_sum", {})
    if kontrola_sum and not kontrola_sum.get("all_ok", True):
        stats["sum_warning"] += 1

    if faktura.meta.get("is_korekta"):
        stats["korekty"] += 1

    walidacja = faktura.meta.get("walidacja_wejscia", {})
    if walidacja and not walidacja.get("ok", True):
        stats["input_validation_warning"] += 1


def write_quality_csv(output_path, parsed_records, mapped_rows):
    """
    Raport jakości danych po parsowaniu i mapowaniu.
    parsed_records = []

    parsed_records.append(
        {
            "filename": filename,
            "faktura": faktura,
        }
    )

    mapped_rows: lista WierszEwidencji
    """

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    rows_by_document = {}
    for row in mapped_rows:
        rows_by_document.setdefault(row.dokument, []).append(row)

    def rounded(value):
        if value == "":
            return ""
        return round(float(value or 0), 2)

    def join_sources(sources: dict[str, str], keys: list[str]) -> str:
        return ",".join(f"{key}:{sources[key]}" for key in keys if sources.get(key))

    fieldnames = [
        "filename",
        "numer",
        "nr_ksef",
        "typ",
        "rodzaj_faktury",
        "data_wystawienia",
        "data_sprzedazy",
        "kontrahent_nip",
        "kontrahent_nazwa",
        "netto",
        "vat",
        "jpk_netto",
        "jpk_vat",
        "pozycje_netto",
        "pozycje_vat",
        "naglowek_netto",
        "naglowek_vat",
        "kontrola_sum_tryb",
        "gtu",
        "gtu_source",
        "procedury",
        "procedury_source",
        "mpp_source",
        "classification_notes",
        "is_korekta",
        "kontrola_sum_ok",
        "walidacja_ok",
        "ostrzezenia",
    ]

    with output_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, delimiter=";")
        writer.writeheader()

        for record in parsed_records:
            filename = record["filename"]
            faktura = record["faktura"]
            meta = faktura.meta or {}

            numer = meta.get("numer") or faktura.nr_ksef or "BRAK"
            related_rows = rows_by_document.get(numer, [])

            kontrola_sum = meta.get("kontrola_sum", {})
            walidacja = meta.get("walidacja_wejscia", {})
            flags_debug = meta.get("flags_debug", {})
            procedure_sources = dict(flags_debug.get("procedure_sources", {}))

            if related_rows:
                netto = sum(float(r.netto or 0) for r in related_rows)
                vat = sum(float(r.vat or 0) for r in related_rows)
                gtu = sorted({r.gtu for r in related_rows if r.gtu})
                procedury = sorted({proc for r in related_rows for proc in (r.procedury or []) if proc})
            else:
                netto = meta.get("netto_razem", 0)
                vat = meta.get("vat_razem", 0)
                gtu = []
                procedury = meta.get("procedury", [])

            gtu_source = flags_debug.get("gtu_source", "")
            if gtu and not gtu_source:
                gtu_source = "pozycje_opis"

            for proc in procedury:
                procedure_sources.setdefault(proc, "parser")

            mpp_source = procedure_sources.get("MPP", "") if "MPP" in procedury else ""

            if meta.get("typ") == "sprzedaz":
                kontrahent_nip = meta.get("nip_nabywcy", "")
                kontrahent_nazwa = meta.get("nazwa_nabywcy", "")
            elif meta.get("typ") == "zakup":
                kontrahent_nip = meta.get("nip_sprzedawcy", "")
                kontrahent_nazwa = meta.get("nazwa_sprzedawcy", "")
            else:
                kontrahent_nip = ""
                kontrahent_nazwa = ""

            writer.writerow(
                {
                    "filename": filename,
                    "numer": meta.get("numer", ""),
                    "nr_ksef": faktura.nr_ksef or meta.get("nr_ksef", ""),
                    "typ": meta.get("typ", ""),
                    "rodzaj_faktury": meta.get("rodzaj_faktury", ""),
                    "data_wystawienia": meta.get("data_wystawienia", ""),
                    "data_sprzedazy": meta.get("data_sprzedazy", ""),
                    "kontrahent_nip": kontrahent_nip,
                    "kontrahent_nazwa": kontrahent_nazwa,
                    "netto": rounded(netto),
                    "vat": rounded(vat),
                    "jpk_netto": rounded(kontrola_sum.get("jpk_netto", netto)),
                    "jpk_vat": rounded(kontrola_sum.get("jpk_vat", vat)),
                    "pozycje_netto": rounded(kontrola_sum.get("pozycje_netto", "")),
                    "pozycje_vat": rounded(kontrola_sum.get("pozycje_vat", "")),
                    "naglowek_netto": rounded(kontrola_sum.get("naglowek_netto", "")),
                    "naglowek_vat": rounded(kontrola_sum.get("naglowek_vat", "")),
                    "kontrola_sum_tryb": kontrola_sum.get("mode", ""),
                    "gtu": ",".join(gtu),
                    "gtu_source": gtu_source,
                    "procedury": ",".join(procedury),
                    "procedury_source": join_sources(procedure_sources, procedury),
                    "mpp_source": mpp_source,
                    "classification_notes": " | ".join(flags_debug.get("notes", [])),
                    "is_korekta": bool(meta.get("is_korekta")),
                    "kontrola_sum_ok": kontrola_sum.get("all_ok", ""),
                    "walidacja_ok": walidacja.get("ok", ""),
                    "ostrzezenia": " | ".join(walidacja.get("warnings", [])),
                }
            )

    print(f"[OK] Raport jakości CSV: {output_path}")


# ------------------------------------------------------------
# MAIN
# ------------------------------------------------------------


def print_validation_report(report) -> None:
    print("\nWALIDACJA KSEF2JPK")

    for item in report.info:
        print(f"OK {item}")

    for warning in report.warnings:
        print(f"WARN {warning}")

    for error in report.errors:
        print(f"ERROR {error}")

    if report.ok:
        print("\n=== VALIDATION OK ===")
    else:
        print("\n=== VALIDATION FAILED ===")


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_jpk_manifest(
    *, output_xml: str, html_file: str, quality_csv_path: Path,
    year: int, month: int, input_dir: str, batch_dir: Path | None,
    batch_manifest: dict | None, carryover_batch_dir: str | None,
    parsed_records: list[dict], carryover_paths: list[str],
    skipped_by_date: list, parse_errors: list, map_errors: list,
    duplicate_files: list[str], row_count: int, reports_dir: Path,
    preview: bool = False,
) -> Path:
    """Persist provenance separately from the tax authority's JPK XML schema."""
    generated_at = datetime.now(timezone.utc)
    xml_path = Path(output_xml).resolve()
    manifest_path = xml_path.with_suffix(".manifest.json")

    def batch_source(directory: Path, manifest: dict) -> dict:
        manifest_file = directory / "manifest.json"
        return {
            "type": "ksef_batch",
            "path": str(directory.resolve()),
            "batch_id": manifest.get("batch", {}).get("batch_id"),
            "downloaded_at": manifest.get("batch", {}).get("created_at"),
            "period": manifest.get("period"),
            "manifest_path": str(manifest_file.resolve()),
            "manifest_sha256": sha256_file(manifest_file),
            "invoice_count": manifest.get("batch", {}).get("invoice_count"),
            "sales_export_count": manifest.get("batch", {}).get("exports", {}).get("sales", {}).get("invoice_count"),
            "purchase_export_count": manifest.get("batch", {}).get("exports", {}).get("purchase", {}).get("invoice_count"),
        }

    source = batch_source(batch_dir, batch_manifest) if batch_dir and batch_manifest else {
        "type": "input_dir", "path": str(Path(input_dir).resolve()),
        "downloaded_at": None, "period_verified": False,
    }
    carryover_source = None
    if carryover_paths and carryover_batch_dir:
        previous_dir = Path(carryover_batch_dir)
        carryover_source = batch_source(previous_dir, load_batch_manifest(previous_dir))

    included = []
    carryover_set = set(carryover_paths)
    for record in parsed_records:
        invoice = record["faktura"]
        path = Path(record["path"])
        included.append({
            "file": str(path.resolve()),
            "sha256": sha256_file(path),
            "nr_ksef": invoice.nr_ksef,
            "invoice_number": invoice.meta.get("numer"),
            "type": invoice.meta.get("typ"),
            "carryover": str(path) in carryover_set,
        })

    manifest = {
        "schema_version": 1,
        "mode": "preview" if preview else "final",
        "do_not_file": preview,
        "generated_at": generated_at.isoformat(),
        "jpk_period": f"{year}-{month:02d}",
        "jpk": {"path": str(xml_path), "sha256": sha256_file(xml_path), "xsd_validated": True},
        "html": {"path": str(Path(html_file).resolve()), "sha256": sha256_file(html_file)},
        "quality_report": {"path": str(quality_csv_path.resolve()), "sha256": sha256_file(quality_csv_path)},
        "source": source,
        "carryover_source": carryover_source,
        "included_invoices": included,
        "counts": {"invoices": len(included), "rows": row_count, "carryover_invoices": sum(item["carryover"] for item in included)},
        "excluded": {
            "date_filter": [{"file": name, "date": str(date), "type": kind} for name, date, kind in skipped_by_date],
            "parse_errors": [{"file": name, "error": error} for name, error in parse_errors],
            "map_errors": [{"invoice": name, "error": error} for name, error in map_errors],
            "duplicates": duplicate_files,
        },
    }
    payload = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    reports_dir = reports_dir / "jpk_manifests"
    reports_dir.mkdir(parents=True, exist_ok=True)
    history_path = reports_dir / f"{xml_path.stem}_{generated_at:%Y%m%dT%H%M%S%fZ}.json"
    history_path.write_text(payload, encoding="utf-8")
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=xml_path.parent, suffix=".tmp", delete=False) as temporary:
        temporary.write(payload)
        temporary_path = Path(temporary.name)
    os.replace(temporary_path, manifest_path)
    return manifest_path


def run_validate(args) -> int:
    config_path, config = build_runtime_config(args)
    now = datetime.now()
    year = args.year or config.get("jpk_rok") or now.year
    month = args.month or config.get("jpk_miesiac") or now.month
    report = validate_runtime_config(config, year, month, allow_incomplete=args.preview)
    print_validation_report(report)
    return 0 if report.ok else 2


def run_build(args) -> int:
    config_path, config = build_runtime_config(args)
    if args.preview != bool(args.preview_dir):
        print("[ERROR] Podgląd wymaga jednocześnie --preview i --preview-dir.")
        return 2
    preview_root = Path(args.preview_dir).resolve() if args.preview else None
    if preview_root:
        config["xml_dir"] = str(preview_root / "XML")
        config["html_dir"] = str(preview_root / "HTML")
    now = datetime.now()
    year = args.year or config.get("jpk_rok") or now.year
    month = args.month or config.get("jpk_miesiac") or now.month
    validation_report = validate_runtime_config(config, year, month, allow_incomplete=args.preview)
    if not validation_report.ok:
        print_validation_report(validation_report)
        return 2
    if args.preview:
        print("[PODGLĄD] Paczka może być niepełna. Ten JPK nie jest przeznaczony do wysłania.")
        for warning in validation_report.warnings:
            print(f"[WARN] {warning}")
        preview_root.mkdir(parents=True, exist_ok=True)
        (preview_root / "NIE_WYSYLAC.txt").write_text(
            "PRÓBNY JPK. Pobierz nową paczkę po zakończeniu miesiąca i wygeneruj JPK ponownie.\n",
            encoding="utf-8",
        )

    xsd_path = config["xsd_path"]
    xml_dir = config["xml_dir"]
    podmiot = config["podmiot"]
    html_dir = config.get("html_dir", os.path.join(os.path.dirname(xml_dir), "html"))

    os.makedirs(xml_dir, exist_ok=True)
    os.makedirs(html_dir, exist_ok=True)

    input_dir, batch_dir, batch_manifest = resolve_input_source(config)

    print("Katalog faktur wejściowych:", input_dir)

    if batch_dir:
        print("Batch:", batch_dir)

    if batch_manifest:
        batch_info = batch_manifest.get("batch", {})
        print("Batch ID:", batch_info.get("batch_id"))
        print("Faktur w manifeście:", batch_info.get("invoice_count"))

    now = datetime.now()

    jpk_rok = args.year or config.get("jpk_rok") or now.year
    jpk_miesiac = args.month or config.get("jpk_miesiac") or now.month

    if not 1 <= int(jpk_miesiac) <= 12:
        raise ValueError(f"Nieprawidłowy miesiąc: {jpk_miesiac}")

    enable_date_filter = config.get("enable_date_filter", True)

    if args.no_date_filter:
        enable_date_filter = False

    numer = policz_xml_w_katalogu(xml_dir) + 1

    output_pattern = config.get("output_file_pattern", "JPK_{podatnik}_{miesiac}_{rok}.xml")
    podatnik_safe = safe_filename(podmiot["nazwa"]).upper()
    output_filename = output_pattern.format(rok=jpk_rok, miesiac=f"{jpk_miesiac:02d}", podatnik=podatnik_safe)
    if args.preview:
        output_filename = "PROBNY_" + output_filename
    output_xml = os.path.join(xml_dir, output_filename)

    parser = KSeFParser(podmiot["nip"])
    classifier = JPKFlagsClassifier()
    overrides = ClassificationOverrides(resolve_overrides_path(config_path, config))
    mapper = JPKMapperPRO()

    all_paths = sorted(glob.glob(os.path.join(input_dir, "*.xml")))
    paths = [p for p in all_paths if is_candidate_input_xml(p)]
    skipped_non_input = [p for p in all_paths if not is_candidate_input_xml(p)]
    skipped_invoice_report = build_skipped_invoice_report(skipped_non_input)

    try:
        carryover_paths = prepare_carryover_paths(args, parser, jpk_rok, jpk_miesiac, paths)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"[ERROR] {exc}")
        return 2
    if carryover_paths is None:
        return 2
    carryover_path_set = set(carryover_paths)
    paths = sorted(paths + carryover_paths)

    if batch_manifest:
        manifest_count = batch_manifest.get("batch", {}).get("invoice_count")
        if manifest_count is not None and manifest_count != len(paths) - len(carryover_paths):
            print(
                f"[WARN] Różnica manifest/XML: " f"manifest={manifest_count}, XML={len(paths) - len(carryover_paths)}"
            )

    if not paths:
        print(f"[ERROR] Nie znaleziono plików XML w katalogu: {input_dir}")
        return 2

    quality_stats = init_quality_stats()
    quality_stats["input_xml_skipped"] = len(skipped_non_input)

    if skipped_invoice_report:
        report_path = Path(xml_dir) / f"skipped_invoices_{jpk_miesiac:02d}_{jpk_rok}.json"
        report_path.write_text(
            json.dumps(skipped_invoice_report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"[INFO] Raport pominiętych XML: {report_path}")

    period_start, period_end = get_period_bounds(jpk_rok, jpk_miesiac)

    # -----------------------------------------------------------------
    # 1. PARSOWANIE + KLASYFIKACJA + OPCJONALNY FILTR DATY
    # -----------------------------------------------------------------
    print_section("1. PARSOWANIE FAKTUR")

    faktury = []
    parsed_records = []
    parse_errors = []
    skipped_by_date = []
    detected_corrections = []
    duplicate_files = []
    seen_documents = set()
    for path in paths:
        filename = os.path.basename(path)

        try:
            faktura = parser.parse(path)
            faktura = classifier.apply_to_invoice(faktura)
            faktura = overrides.apply(faktura)

            update_quality_stats(quality_stats, faktura)

            # ---------------------------------------------------------
            # KOREKTY – sygnał diagnostyczny; dalej przechodzą przez pipeline.
            # ---------------------------------------------------------
            if faktura.meta.get("is_korekta"):
                detected_corrections.append(
                    {
                        "filename": filename,
                        "numer": faktura.meta.get("numer"),
                        "rodzaj_faktury": faktura.meta.get("rodzaj_faktury"),
                        "przyczyna_korekty": faktura.meta.get("przyczyna_korekty"),
                        "nr_fa_korygowanej": faktura.meta.get("nr_fa_korygowanej"),
                        "data_fa_korygowanej": faktura.meta.get("data_fa_korygowanej"),
                        "nr_ksef": faktura.nr_ksef,
                    }
                )

                print(
                    f"[KOREKTA] {filename} | "
                    f"numer={faktura.meta.get('numer')!r} | "
                    f"korygowana={faktura.meta.get('nr_fa_korygowanej')!r} | "
                    f"powód={faktura.meta.get('przyczyna_korekty')!r}"
                )

            if enable_date_filter:
                if path not in carryover_path_set and not invoice_in_period(faktura, period_start, period_end):
                    skip_date = get_filter_date_for_invoice(faktura)
                    skipped_by_date.append((filename, skip_date, faktura.meta.get("typ")))

                    print(
                        f"[POMINIĘTO] {filename} | " f"typ={faktura.meta.get('typ')!r} | " f"data_filtra={skip_date!r}"
                    )
                    continue
            # dedup_key = faktura.nr_ksef or faktura.meta.get("nr_ksef") or faktura.meta.get("numer")
            dedup_key = get_document_dedup_key(faktura)
            if dedup_key in seen_documents:
                print(f"[POMINIĘTO DUPLIKAT] {filename} | " f"klucz={dedup_key!r}")
                quality_stats["duplicates_skipped"] += 1
                duplicate_files.append(filename)
                continue

            seen_documents.add(dedup_key)
            faktury.append(faktura)

            parsed_records.append(
                {
                    "filename": filename,
                    "path": path,
                    "faktura": faktura,
                }
            )
            kontrola_sum = faktura.meta.get("kontrola_sum", {})
            print(
                f"[OK] {filename} | "
                f"typ={faktura.meta.get('typ')!r} | "
                f"nr_ksef={faktura.nr_ksef!r} | "
                f"nip_sprzedawcy={faktura.meta.get('nip_sprzedawcy')!r} | "
                f"nip_nabywcy={faktura.meta.get('nip_nabywcy')!r} | "
                f"data_wystawienia={faktura.meta.get('data_wystawienia')!r} | "
                f"data_filtra={get_filter_date_for_invoice(faktura)!r} | "
                f"pozycji={len(faktura.pozycje or [])} | "
                f"procedury={faktura.meta.get('procedury', [])!r} | "
                f"gtu={faktura.meta.get('gtu')!r} | "
                f"kontrola_sum={kontrola_sum.get('all_ok')!r}"
            )

        except Exception as e:
            parse_errors.append((filename, str(e)))
            print(f"[BŁĄD] {filename} | parser/classifier: {e}")
            traceback.print_exc()

    print(f"\nZaładowano poprawnie {len(faktury)} z {len(paths)} faktur wejściowych.")

    if enable_date_filter:
        print(f"Filtr okresu JPK: WŁĄCZONY " f"({period_start.date()} -> {period_end.date()})")
        print(f"Pominięto po dacie: {len(skipped_by_date)}")
    else:
        print("Filtr okresu JPK: WYŁĄCZONY")

    print(f"Wykryte korekty: {len(detected_corrections)}")

    if parse_errors:
        print_section("BŁĘDY PARSOWANIA")
        for filename, err in parse_errors:
            print(f"- {filename}: {err}")

    if detected_corrections:
        print_section("WYKRYTE KOREKTY")
        for item in detected_corrections:
            print(
                f"- {item['filename']} | "
                f"numer={item['numer']!r} | "
                f"rodzaj={item['rodzaj_faktury']!r} | "
                f"korygowana={item['nr_fa_korygowanej']!r} | "
                f"data_korygowanej={item['data_fa_korygowanej']!r} | "
                f"powód={item['przyczyna_korekty']!r}"
            )

    if not faktury:
        print("\n[ERROR] Brak poprawnie sparsowanych faktur po filtracji. Kończę.")
        return 2
    # policz faktury wg typu
    faktury_sprzedaz = [f for f in faktury if f.meta.get("typ") == "sprzedaz"]
    faktury_zakup = [f for f in faktury if f.meta.get("typ") == "zakup"]
    faktury_inne = [f for f in faktury if f.meta.get("typ") not in ("sprzedaz", "zakup")]

    # -----------------------------------------------------------------
    # 2. MAPOWANIE
    # -----------------------------------------------------------------
    print_section("2. MAPOWANIE DO WIERSZY EWIDENCJI")

    wiersze = []
    map_errors = []
    mapped_records = []

    for i, faktura in enumerate(faktury, start=1):
        try:
            mapped_rows = mapper.map(faktura)
            wiersze.extend(mapped_rows)
            if mapped_rows:
                mapped_records.append(parsed_records[i - 1])

            for j, w in enumerate(mapped_rows, start=1):
                print(
                    f"[OK] #{i}.{j} | "
                    f"typ={w.typ!r} | "
                    f"korekta={w.is_korekta!r} | "
                    f"nip={w.kontrahent_nip!r} | "
                    f"nazwa={w.kontrahent_nazwa!r} | "
                    f"netto={w.netto} | "
                    f"vat={w.vat} | "
                    f"stawka={w.stawka!r} | "
                    f"nr_ksef={w.nr_ksef!r} | "
                    f"dokument={w.dokument!r} | "
                    f"gtu={w.gtu!r} | "
                    f"procedury={w.procedury!r}"
                )

        except Exception as e:
            doc = faktura.meta.get("numer") or faktura.nr_ksef or "BRAK"
            map_errors.append((doc, str(e)))
            print(f"[BŁĄD] dokument={doc!r} | mapper: {e}")
            traceback.print_exc()

    if map_errors:
        print_section("BŁĘDY MAPOWANIA")
        for doc, err in map_errors:
            print(f"- {doc}: {err}")

    quality_reports_dir = (preview_root / "reports") if preview_root else Path(
        os.getenv("KSEF_JPK_REPORTS_DIR", str(TAX_RUNTIME_DIR / "ksef-jpk" / "reports"))
    )
    quality_csv_path = quality_reports_dir / f"quality_report_{jpk_miesiac:02d}_{jpk_rok}.csv"

    write_quality_csv(
        quality_csv_path,
        parsed_records,
        wiersze,
    )

    if not wiersze:
        print("\n[ERROR] Brak poprawnie zmapowanych wierszy. Kończę.")
        return 2
    # -----------------------------------------------------------------
    # 3. PODZIAŁ NA SPRZEDAŻ / ZAKUP
    # -----------------------------------------------------------------
    print_section("3. PODZIAŁ NA SPRZEDAŻ / ZAKUP")

    sprzedaz_we = [w for w in wiersze if w.typ == "sprzedaz"]
    zakupy_we = [w for w in wiersze if w.typ == "zakup"]
    inne_we = [w for w in wiersze if w.typ not in ("sprzedaz", "zakup")]

    print(f"Sprzedaż: {len(sprzedaz_we)}")
    print(f"Zakup:    {len(zakupy_we)}")
    print(f"Inne:     {len(inne_we)}")

    if inne_we:
        print("\n[WARN] Wykryto wiersze z nieobsługiwanym typem:")
        for w in inne_we:
            print(f"- dokument={w.dokument!r}, typ={w.typ!r}, " f"nip={w.kontrahent_nip!r}, nr_ksef={w.nr_ksef!r}")

    # -----------------------------------------------------------------
    # 4. BUDOWA JPK
    # -----------------------------------------------------------------
    print_section("4. BUDOWA JPK")

    builder = JPKBuilderPROPlus(rok=jpk_rok, miesiac=jpk_miesiac, podmiot=podmiot)

    try:
        jpk_dict = builder.build(sprzedaz_we, zakupy_we)
        print("[OK] Zbudowano strukturę JPK.")
    except Exception as e:
        print(f"[ERROR] Błąd podczas budowy JPK: {e}")
        traceback.print_exc()
        return 2

    # -----------------------------------------------------------------
    # 5. ADAPTACJA I GENEROWANIE XML
    # -----------------------------------------------------------------
    print_section("5. ADAPTACJA I GENEROWANIE XML")

    try:
        Path(output_xml).with_suffix(".manifest.json").unlink(missing_ok=True)
        jpk_model = dict_to_jpk_model(jpk_dict)
        generator = JPKGeneratorPRO()
        generator.generate(jpk_model, output_xml)
        print(f"[OK] Wygenerowano: {output_xml}")
    except Exception as e:
        print(f"[ERROR] Błąd podczas generowania XML: {e}")
        traceback.print_exc()
        return 2

    # -----------------------------------------------------------------
    # 6. WALIDACJA XSD
    # -----------------------------------------------------------------
    print_section("6. WALIDACJA XSD")

    try:
        validate_jpk(output_xml, xsd_path)
    except Exception as e:
        print(f"[ERROR] Błąd podczas walidacji JPK: {e}")
        traceback.print_exc()
        return 2

    # -----------------------------------------------------------------
    # 7. KONWERSJA DO HTML
    # -----------------------------------------------------------------
    converter = JPK2HTML(output_xml, html_dir)
    html_file = converter.convert()

    try:
        jpk_manifest_path = write_jpk_manifest(
            output_xml=output_xml, html_file=html_file, quality_csv_path=quality_csv_path,
            year=jpk_rok, month=jpk_miesiac, input_dir=input_dir, batch_dir=batch_dir,
            batch_manifest=batch_manifest, carryover_batch_dir=args.carryover_batch_dir,
            parsed_records=mapped_records, carryover_paths=carryover_paths,
            skipped_by_date=skipped_by_date, parse_errors=parse_errors, map_errors=map_errors,
            duplicate_files=duplicate_files, row_count=len(wiersze), reports_dir=quality_reports_dir,
            preview=args.preview,
        )
        print(f"[OK] Manifest JPK: {jpk_manifest_path}")
    except (OSError, RuntimeError, ValueError) as error:
        print(f"[ERROR] Nie zapisano manifestu JPK: {error}")
        return 2

    # -----------------------------------------------------------------
    # 8. PODSUMOWANIE I RAPORT JAKOŚCI
    # -----------------------------------------------------------------
    print_section("8. PODSUMOWANIE")

    print(f"Plik XML w katalogu:            {numer}")
    print(f"Miesiąc:                        {jpk_miesiac}")
    print(f"Rok:                            {jpk_rok}")

    if batch_dir:
        print(f"Batch źródłowy:                 {batch_dir}")

    if batch_manifest:
        batch_info = batch_manifest.get("batch", {})
        print(f"Batch ID:                       {batch_info.get('batch_id')}")
        print(f"Faktur wg manifestu:            {batch_info.get('invoice_count')}")

    print(f"Liczba plików wejściowych:      {len(paths)}")
    print(f"Poprawnie sparsowane faktury:   {len(faktury)}")
    print(f"Poprawnie zmapowane wiersze:    {len(wiersze)}")
    print(f"Faktury sprzedażowe:            {len(faktury_sprzedaz)}")
    print(f"Faktury zakupowe:               {len(faktury_zakup)}")
    print(f"Faktury inne:                   {len(faktury_inne)}")

    print(f"Wiersze sprzedaży:              {len(sprzedaz_we)}")
    print(f"Wiersze zakupu:                 {len(zakupy_we)}")

    if enable_date_filter:
        print(f"Pominięte po dacie:             {len(skipped_by_date)}")

    print(f"Wykryte korekty:                {len(detected_corrections)}")
    print(f"XML-e pominięte jako nie-wejściowe: {quality_stats['input_xml_skipped']}")

    print("")
    print("---- RAPORT JAKOŚCI DANYCH ----")

    print(f"NrKSeF z XML:                   {quality_stats['nr_ksef_xml']}")
    print(f"NrKSeF z nazwy pliku:           {quality_stats['nr_ksef_filename']}")
    print(f"Bez NrKSeF:                     {quality_stats['nr_ksef_missing']}")

    print(f"Faktury z GTU:                  {quality_stats['with_gtu']}")
    print(f"Faktury z procedurami:          {quality_stats['with_procedury']}")
    print(f"Ostrzeżenia kontroli sum:       {quality_stats['sum_warning']}")
    print(f"Wykryte korekty:                {quality_stats['korekty']}")
    print(f"Pominięte duplikaty:            {quality_stats['duplicates_skipped']}")

    print("")
    print(f"Plik wynikowy:                  {output_xml}")
    print(f"Podgląd HTML zapisany jako:     {html_file}")
    return 0


def main(argv=None) -> int:
    configure_console_encoding()
    args = parse_args(argv)

    if args.command == "validate":
        return run_validate(args)

    return run_build(args)


if __name__ == "__main__":
    sys.exit(main())
