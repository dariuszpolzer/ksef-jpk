from pathlib import Path

import yaml


class ClassificationOverrides:
    def __init__(self, config_path: str | None = None):
        self.config_path = Path(config_path) if config_path else None
        self.rules = self._load(self.config_path)

    def _load(self, path: Path | None) -> dict:
        if path is None or not path.exists():
            return {"invoices": {}, "contractors": {}}

        with path.open(encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}

        return {
            "invoices": data.get("invoices", {}) or {},
            "contractors": data.get("contractors", {}) or {},
        }

    def apply(self, faktura):
        rule = self._match_rule(faktura)
        if not rule:
            return faktura

        meta = faktura.meta
        flags_debug = meta.setdefault("flags_debug", {})
        procedure_sources = flags_debug.setdefault("procedure_sources", {})
        notes = flags_debug.setdefault("notes", [])

        if "gtu" in rule:
            gtu = rule.get("gtu")
            meta["gtu"] = gtu
            flags_debug["gtu"] = gtu
            flags_debug["gtu_source"] = "override" if gtu else ""
            for pozycja in faktura.pozycje or []:
                pozycja.gtu_manual = gtu

        if "procedures" in rule:
            procedures = [str(proc) for proc in (rule.get("procedures") or []) if proc]
            meta["procedury"] = procedures
            for proc in list(procedure_sources):
                if proc not in procedures:
                    procedure_sources.pop(proc, None)
            for proc in procedures:
                procedure_sources[proc] = "override"
            flags_debug["mpp"] = "MPP" in procedures
            flags_debug["mpp_source"] = procedure_sources.get("MPP", "")
            for pozycja in faktura.pozycje or []:
                pozycja.procedury = procedures or None
                pozycja.procedury_manual = procedures

        note = rule.get("note")
        if note:
            notes.append(f"override: {note}")

        return faktura

    def _match_rule(self, faktura) -> dict | None:
        meta = faktura.meta or {}
        invoice_key = str(meta.get("numer") or faktura.nr_ksef or "").strip()
        invoices = self.rules.get("invoices", {})
        if invoice_key in invoices:
            return invoices[invoice_key] or {}

        contractor_nip = self._counterparty_nip(meta)
        contractors = self.rules.get("contractors", {})
        if contractor_nip in contractors:
            return contractors[contractor_nip] or {}

        return None

    def _counterparty_nip(self, meta: dict) -> str:
        if meta.get("typ") == "sprzedaz":
            return str(meta.get("nip_nabywcy") or "").strip()
        if meta.get("typ") == "zakup":
            return str(meta.get("nip_sprzedawcy") or "").strip()
        return ""
