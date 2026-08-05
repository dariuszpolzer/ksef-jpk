import csv

from ksef2jpk.builder.jpk_builder import JPKBuilderPROPlus
from ksef2jpk.classifier.jpk_flags import JPKFlagsClassifier
from ksef2jpk.classifier.overrides import ClassificationOverrides
from ksef2jpk.generator.jpk_generator import JPKGeneratorPRO
from ksef2jpk.main import write_quality_csv
from ksef2jpk.mapper.jpk_mapper import JPKMapperPRO
from ksef2jpk.parser.ksef_parser import KSeFParser

SAMPLE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Faktura xmlns="http://ksef.mf.gov.pl/schema">
  <Fa>
    <P_1>2026-04-01</P_1>
    <P_2>FV/1/04/2026</P_2>
    <P_6>2026-04-01</P_6>
  </Fa>

  <Podmiot1>
    <DaneIdentyfikacyjne>
      <NIP>6791444505</NIP>
      <Nazwa>Test Seller</Nazwa>
    </DaneIdentyfikacyjne>
  </Podmiot1>

  <Podmiot2>
    <DaneIdentyfikacyjne>
      <NIP>1234567890</NIP>
      <Nazwa>Test Buyer</Nazwa>
    </DaneIdentyfikacyjne>
  </Podmiot2>

  <FaWiersz>
    <P_7>Produkt A</P_7>
    <P_11>100</P_11>
    <P_12>23</P_12>
  </FaWiersz>
</Faktura>
"""


def test_full_pipeline(tmp_path):

    xml_file = tmp_path / "invoice.xml"
    xml_file.write_text(SAMPLE_XML, encoding="utf-8")

    parser = KSeFParser("6791444505")
    faktura = parser.parse(str(xml_file))

    mapper = JPKMapperPRO()
    rows = mapper.map(faktura)

    builder = JPKBuilderPROPlus(
        rok=2026,
        miesiac=4,
        podmiot={
            "nip": "6791444505",
            "nazwa": "Dariusz Polzer",
            "kod_urzedu": "1214",
        },
    )

    jpk_dict = builder.build(rows, [])

    class DummyModel:
        pass

    model = DummyModel()
    model.data_wytworzenia = "2026-04-30T10:00:00"
    model.kod_urzedu = "1214"
    model.data_od = "2026-04-01"
    model.nip = "6791444505"
    model.nazwa = "Dariusz Polzer"
    model.data_urodzenia = "1980-01-01"
    model.email = "test@example.com"
    model.telefon = "123456789"

    model.deklaracja = type("Dek", (), jpk_dict["Deklaracja"]["PozycjeSzczegolowe"])
    model.sprzedaz_wiersz = []
    model.zakup_wiersz = []

    generator = JPKGeneratorPRO()

    out = tmp_path / "jpk.xml"
    generator.generate(model, str(out))

    assert out.exists()


def test_full_pipeline_korekta_to_zero(tmp_path):
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <Faktura xmlns="http://crd.gov.pl/wzor/2025/06/25/13775/">
      <Podmiot1>
        <DaneIdentyfikacyjne>
          <NIP>6791444505</NIP>
          <Nazwa>Test Seller</Nazwa>
        </DaneIdentyfikacyjne>
      </Podmiot1>

      <Podmiot2>
        <DaneIdentyfikacyjne>
          <NIP>1234567890</NIP>
          <Nazwa>Test Buyer</Nazwa>
        </DaneIdentyfikacyjne>
      </Podmiot2>

      <Fa>
        <P_1>2026-03-24</P_1>
        <P_2>PE003K/2026</P_2>
        <P_6>2026-03-24</P_6>
        <P_15>0</P_15>
        <RodzajFaktury>KOR</RodzajFaktury>

        <FaWiersz>
          <P_7>Projekt1</P_7>
          <P_11>11000</P_11>
          <P_12>23</P_12>
          <StanPrzed>1</StanPrzed>
        </FaWiersz>

        <FaWiersz>
          <P_7>Projekt1</P_7>
          <P_11>11000</P_11>
          <P_12>23</P_12>
        </FaWiersz>

        <FaWiersz>
          <P_7>Projekt2</P_7>
          <P_11>4500</P_11>
          <P_12>23</P_12>
          <StanPrzed>1</StanPrzed>
        </FaWiersz>

        <FaWiersz>
          <P_7>Projekt2</P_7>
          <P_11>4500</P_11>
          <P_12>23</P_12>
        </FaWiersz>
      </Fa>
    </Faktura>
    """

    xml_file = tmp_path / "korekta.xml"
    xml_file.write_text(xml, encoding="utf-8")

    parser = KSeFParser("6791444505")
    faktura = parser.parse(str(xml_file))

    mapper = JPKMapperPRO()
    rows = mapper.map(faktura)

    assert len(rows) == 1
    assert rows[0].typ == "sprzedaz"
    assert rows[0].netto == -15500.0
    assert rows[0].vat == -3565.0
    assert rows[0].stawka == 23.0
    assert rows[0].is_korekta is True

    builder = JPKBuilderPROPlus(
        rok=2026,
        miesiac=3,
        podmiot={
            "nip": "6791444505",
            "nazwa": "Dariusz Polzer",
            "kod_urzedu": "1214",
        },
    )

    jpk = builder.build(rows, [])

    deklaracja = jpk["Deklaracja"]["PozycjeSzczegolowe"]
    ewidencja = jpk["Ewidencja"]

    assert deklaracja["P_19"] == -15500
    assert deklaracja["P_20"] == -3565
    assert deklaracja["P_37"] == -15500
    assert deklaracja["P_38"] == -3565

    sprzedaz_wiersz = ewidencja["SprzedazWiersz"][0]

    assert sprzedaz_wiersz["K_19"] == -15500.0
    assert sprzedaz_wiersz["K_20"] == -3565.0
    assert ewidencja["SprzedazCtrl"]["LiczbaWierszySprzedazy"] == 1
    assert ewidencja["SprzedazCtrl"]["PodatekNalezny"] == -3565.0


def test_full_pipeline_settlement_invoice_uses_header_totals(tmp_path):
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <Faktura xmlns="http://crd.gov.pl/wzor/2025/06/25/13775/">
      <Podmiot1>
        <DaneIdentyfikacyjne>
          <NIP>6791444505</NIP>
          <Nazwa>Test Seller</Nazwa>
        </DaneIdentyfikacyjne>
      </Podmiot1>

      <Podmiot2>
        <DaneIdentyfikacyjne>
          <NIP>1234567890</NIP>
          <Nazwa>Test Buyer</Nazwa>
        </DaneIdentyfikacyjne>
      </Podmiot2>

      <Fa>
        <P_1>2026-07-01</P_1>
        <P_2>FR/1/07/2026</P_2>
        <P_6>2026-07-01</P_6>
        <P_13_1>2700</P_13_1>
        <P_14_1>621</P_14_1>
        <P_15>3321</P_15>
        <RodzajFaktury>ROZ</RodzajFaktury>

        <FaWiersz>
          <P_7>Wykonanie usługi</P_7>
          <P_11>5400</P_11>
          <P_12>23</P_12>
        </FaWiersz>
      </Fa>
    </Faktura>
    """

    xml_file = tmp_path / "settlement.xml"
    xml_file.write_text(xml, encoding="utf-8")

    faktura = KSeFParser("6791444505").parse(str(xml_file))
    rows = JPKMapperPRO().map(faktura)

    assert len(rows) == 1
    assert rows[0].netto == 2700.0
    assert rows[0].vat == 621.0

    builder = JPKBuilderPROPlus(
        rok=2026,
        miesiac=7,
        podmiot={
            "nip": "6791444505",
            "nazwa": "Dariusz Polzer",
            "kod_urzedu": "1214",
        },
    )

    jpk = builder.build(rows, [])
    deklaracja = jpk["Deklaracja"]["PozycjeSzczegolowe"]
    sprzedaz_wiersz = jpk["Ewidencja"]["SprzedazWiersz"][0]

    assert sprzedaz_wiersz["K_19"] == 2700.0
    assert sprzedaz_wiersz["K_20"] == 621.0
    assert jpk["Ewidencja"]["SprzedazCtrl"]["PodatekNalezny"] == 621.0
    assert deklaracja["P_19"] == 2700
    assert deklaracja["P_20"] == 621
    assert deklaracja["P_37"] == 2700
    assert deklaracja["P_38"] == 621


def test_quality_report_explains_settlement_invoice_amounts(tmp_path):
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <Faktura xmlns="http://crd.gov.pl/wzor/2025/06/25/13775/">
      <Podmiot1>
        <DaneIdentyfikacyjne>
          <NIP>6791444505</NIP>
          <Nazwa>Test Seller</Nazwa>
        </DaneIdentyfikacyjne>
      </Podmiot1>

      <Podmiot2>
        <DaneIdentyfikacyjne>
          <NIP>1234567890</NIP>
          <Nazwa>Test Buyer</Nazwa>
        </DaneIdentyfikacyjne>
      </Podmiot2>

      <Fa>
        <P_1>2026-07-01</P_1>
        <P_2>FR/1/07/2026</P_2>
        <P_6>2026-07-01</P_6>
        <P_13_1>2700</P_13_1>
        <P_14_1>621</P_14_1>
        <P_15>3321</P_15>
        <RodzajFaktury>ROZ</RodzajFaktury>

        <FaWiersz>
          <P_7>Wykonanie usługi</P_7>
          <P_11>5400</P_11>
          <P_12>23</P_12>
        </FaWiersz>
      </Fa>
    </Faktura>
    """

    xml_file = tmp_path / "settlement.xml"
    xml_file.write_text(xml, encoding="utf-8")

    faktura = KSeFParser("6791444505").parse(str(xml_file))
    rows = JPKMapperPRO().map(faktura)

    report_path = tmp_path / "quality.csv"
    write_quality_csv(
        report_path,
        [{"filename": "settlement.xml", "faktura": faktura}],
        rows,
    )

    with report_path.open(encoding="utf-8-sig", newline="") as f:
        report_row = next(csv.DictReader(f, delimiter=";"))

    assert report_row["rodzaj_faktury"] == "ROZ"
    assert report_row["netto"] == "2700.0"
    assert report_row["vat"] == "621.0"
    assert report_row["jpk_netto"] == "2700.0"
    assert report_row["jpk_vat"] == "621.0"
    assert report_row["pozycje_netto"] == "5400.0"
    assert report_row["pozycje_vat"] == "1242.0"
    assert report_row["naglowek_netto"] == "2700.0"
    assert report_row["naglowek_vat"] == "621.0"
    assert report_row["kontrola_sum_tryb"] == "roz_use_header_totals"
    assert report_row["kontrola_sum_ok"] == "True"


def test_quality_report_includes_classification_sources(tmp_path):
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <Faktura xmlns="http://crd.gov.pl/wzor/2025/06/25/13775/">
      <Podmiot1>
        <DaneIdentyfikacyjne>
          <NIP>6791444505</NIP>
          <Nazwa>Test Seller</Nazwa>
        </DaneIdentyfikacyjne>
      </Podmiot1>

      <Podmiot2>
        <DaneIdentyfikacyjne>
          <NIP>1234567890</NIP>
          <Nazwa>Test Buyer</Nazwa>
        </DaneIdentyfikacyjne>
      </Podmiot2>

      <Fa>
        <P_1>2026-03-24</P_1>
        <P_2>FV/MPP/1</P_2>
        <P_6>2026-03-24</P_6>
        <P_13_1>20000</P_13_1>
        <P_14_1>4600</P_14_1>
        <P_15>24600</P_15>

        <Adnotacje>
          <MPP>1</MPP>
        </Adnotacje>

        <FaWiersz>
          <P_7>Usługa doradztwo</P_7>
          <P_11>20000</P_11>
          <P_12>23</P_12>
        </FaWiersz>
      </Fa>
    </Faktura>
    """

    xml_file = tmp_path / "mpp.xml"
    xml_file.write_text(xml, encoding="utf-8")

    faktura = KSeFParser("6791444505").parse(str(xml_file))
    faktura = JPKFlagsClassifier().apply_to_invoice(faktura)
    rows = JPKMapperPRO().map(faktura)

    report_path = tmp_path / "quality.csv"
    write_quality_csv(
        report_path,
        [{"filename": "mpp.xml", "faktura": faktura}],
        rows,
    )

    with report_path.open(encoding="utf-8-sig", newline="") as f:
        report_row = next(csv.DictReader(f, delimiter=";"))

    assert report_row["gtu"] == "GTU_12"
    assert report_row["gtu_source"] == "opis"
    assert report_row["procedury"] == "MPP"
    assert report_row["procedury_source"] == "MPP:xml_adnotacja"
    assert report_row["mpp_source"] == "xml_adnotacja"


def test_mpp_is_detected_but_not_emitted_in_jpk_xml(tmp_path):
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <Faktura xmlns="http://crd.gov.pl/wzor/2025/06/25/13775/">
      <Podmiot1>
        <DaneIdentyfikacyjne>
          <NIP>6791444505</NIP>
          <Nazwa>Test Seller</Nazwa>
        </DaneIdentyfikacyjne>
      </Podmiot1>

      <Podmiot2>
        <DaneIdentyfikacyjne>
          <NIP>1234567890</NIP>
          <Nazwa>Test Buyer</Nazwa>
        </DaneIdentyfikacyjne>
      </Podmiot2>

      <Fa>
        <P_1>2026-03-24</P_1>
        <P_2>FV/MPP/1</P_2>
        <P_6>2026-03-24</P_6>

        <Adnotacje>
          <MPP>1</MPP>
        </Adnotacje>

        <FaWiersz>
          <P_7>Usługa MPP</P_7>
          <P_11>20000</P_11>
          <P_12>23</P_12>
        </FaWiersz>
      </Fa>
    </Faktura>
    """

    xml_file = tmp_path / "mpp.xml"
    xml_file.write_text(xml, encoding="utf-8")

    parser = KSeFParser("6791444505")
    faktura = parser.parse(str(xml_file))

    assert faktura.meta["mpp"] is True
    assert "MPP" in faktura.meta["procedury"]

    mapper = JPKMapperPRO()
    rows = mapper.map(faktura)

    assert len(rows) == 1
    assert "MPP" in rows[0].procedury

    builder = JPKBuilderPROPlus(
        rok=2026,
        miesiac=3,
        podmiot={
            "nip": "6791444505",
            "nazwa": "Dariusz Polzer",
            "kod_urzedu": "1214",
        },
    )

    jpk_dict = builder.build(rows, [])

    from ksef2jpk.adapter.jpk_adapter import dict_to_jpk_model

    jpk_model = dict_to_jpk_model(jpk_dict)

    output_xml = tmp_path / "jpk_mpp.xml"
    generator = JPKGeneratorPRO()
    generator.generate(jpk_model, str(output_xml))

    xml_out = output_xml.read_text(encoding="utf-8")

    assert "<MPP>" not in xml_out
    assert "</MPP>" not in xml_out


def test_high_value_invoice_without_mpp_annotation_is_not_marked_mpp(tmp_path):
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <Faktura xmlns="http://crd.gov.pl/wzor/2025/06/25/13775/">
      <Podmiot1>
        <DaneIdentyfikacyjne>
          <NIP>6791444505</NIP>
          <Nazwa>Test Seller</Nazwa>
        </DaneIdentyfikacyjne>
      </Podmiot1>

      <Podmiot2>
        <DaneIdentyfikacyjne>
          <NIP>1234567890</NIP>
          <Nazwa>Test Buyer</Nazwa>
        </DaneIdentyfikacyjne>
      </Podmiot2>

      <Fa>
        <P_1>2026-07-01</P_1>
        <P_2>FV/HIGH/1</P_2>
        <P_6>2026-07-01</P_6>
        <P_13_1>20000</P_13_1>
        <P_14_1>4600</P_14_1>
        <P_15>24600</P_15>
        <Adnotacje>
          <P_18A>2</P_18A>
        </Adnotacje>
        <FaWiersz>
          <P_7>Usługa doradcza</P_7>
          <P_11>20000</P_11>
          <P_12>23</P_12>
        </FaWiersz>
      </Fa>
    </Faktura>
    """

    xml_file = tmp_path / "high_value_without_mpp.xml"
    xml_file.write_text(xml, encoding="utf-8")

    faktura = KSeFParser("6791444505").parse(str(xml_file))
    faktura = JPKFlagsClassifier().apply_to_invoice(faktura)
    rows = JPKMapperPRO().map(faktura)

    assert faktura.meta["mpp"] is False
    assert "MPP" not in faktura.meta["procedury"]
    assert "MPP" not in rows[0].procedury

    report_path = tmp_path / "quality.csv"
    write_quality_csv(
        report_path,
        [{"filename": "high_value_without_mpp.xml", "faktura": faktura}],
        rows,
    )

    with report_path.open(encoding="utf-8-sig", newline="") as f:
        report_row = next(csv.DictReader(f, delimiter=";"))

    assert report_row["procedury"] == ""
    assert report_row["procedury_source"] == ""
    assert report_row["mpp_source"] == ""


def test_invoice_override_sets_gtu_and_clears_procedures_in_quality_report(tmp_path):
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <Faktura xmlns="http://crd.gov.pl/wzor/2025/06/25/13775/">
      <Podmiot1>
        <DaneIdentyfikacyjne>
          <NIP>6791444505</NIP>
          <Nazwa>Test Seller</Nazwa>
        </DaneIdentyfikacyjne>
      </Podmiot1>
      <Podmiot2>
        <DaneIdentyfikacyjne>
          <NIP>1234567890</NIP>
          <Nazwa>Test Buyer</Nazwa>
        </DaneIdentyfikacyjne>
      </Podmiot2>
      <Fa>
        <P_1>2026-07-01</P_1>
        <P_2>FV/OVERRIDE/1</P_2>
        <P_6>2026-07-01</P_6>
        <P_13_1>1000</P_13_1>
        <P_14_1>230</P_14_1>
        <P_15>1230</P_15>
        <Adnotacje>
          <MPP>1</MPP>
        </Adnotacje>
        <FaWiersz>
          <P_7>Usługa MPP</P_7>
          <P_11>1000</P_11>
          <P_12>23</P_12>
        </FaWiersz>
      </Fa>
    </Faktura>
    """
    xml_file = tmp_path / "invoice.xml"
    xml_file.write_text(xml, encoding="utf-8")
    overrides_path = tmp_path / "overrides.yaml"
    overrides_path.write_text(
        """
invoices:
  FV/OVERRIDE/1:
    gtu: GTU_12
    procedures: []
    note: Bez MPP po weryfikacji
""",
        encoding="utf-8",
    )

    faktura = KSeFParser("6791444505").parse(str(xml_file))
    faktura = JPKFlagsClassifier().apply_to_invoice(faktura)
    faktura = ClassificationOverrides(str(overrides_path)).apply(faktura)
    rows = JPKMapperPRO().map(faktura)

    report_path = tmp_path / "quality.csv"
    write_quality_csv(report_path, [{"filename": "invoice.xml", "faktura": faktura}], rows)

    with report_path.open(encoding="utf-8-sig", newline="") as f:
        report_row = next(csv.DictReader(f, delimiter=";"))

    assert report_row["gtu"] == "GTU_12"
    assert report_row["gtu_source"] == "override"
    assert report_row["procedury"] == ""
    assert report_row["procedury_source"] == ""
    assert report_row["mpp_source"] == ""
    assert "override: Bez MPP po weryfikacji" in report_row["classification_notes"]


def test_contractor_override_sets_procedure_source(tmp_path):
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <Faktura xmlns="http://crd.gov.pl/wzor/2025/06/25/13775/">
      <Podmiot1>
        <DaneIdentyfikacyjne>
          <NIP>6791444505</NIP>
          <Nazwa>Test Seller</Nazwa>
        </DaneIdentyfikacyjne>
      </Podmiot1>
      <Podmiot2>
        <DaneIdentyfikacyjne>
          <NIP>1234567890</NIP>
          <Nazwa>Test Buyer</Nazwa>
        </DaneIdentyfikacyjne>
      </Podmiot2>
      <Fa>
        <P_1>2026-07-01</P_1>
        <P_2>FV/CONTRACTOR/1</P_2>
        <P_6>2026-07-01</P_6>
        <P_13_1>1000</P_13_1>
        <P_14_1>230</P_14_1>
        <P_15>1230</P_15>
        <FaWiersz>
          <P_7>Usługa</P_7>
          <P_11>1000</P_11>
          <P_12>23</P_12>
        </FaWiersz>
      </Fa>
    </Faktura>
    """
    xml_file = tmp_path / "invoice.xml"
    xml_file.write_text(xml, encoding="utf-8")
    overrides_path = tmp_path / "overrides.yaml"
    overrides_path.write_text(
        """
contractors:
  "1234567890":
    procedures:
      - TP
    note: Kontrahent powiązany
""",
        encoding="utf-8",
    )

    faktura = KSeFParser("6791444505").parse(str(xml_file))
    faktura = JPKFlagsClassifier().apply_to_invoice(faktura)
    faktura = ClassificationOverrides(str(overrides_path)).apply(faktura)
    rows = JPKMapperPRO().map(faktura)

    report_path = tmp_path / "quality.csv"
    write_quality_csv(report_path, [{"filename": "invoice.xml", "faktura": faktura}], rows)

    with report_path.open(encoding="utf-8-sig", newline="") as f:
        report_row = next(csv.DictReader(f, delimiter=";"))

    assert report_row["procedury"] == "TP"
    assert report_row["procedury_source"] == "TP:override"
    assert "override: Kontrahent powiązany" in report_row["classification_notes"]
