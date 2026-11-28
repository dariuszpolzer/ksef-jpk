# KSEF2JPK

![Python](https://img.shields.io/badge/python-3.13-blue)
![Quality](https://github.com/dariuszpolzer/ksef-jpk/actions/workflows/quality.yml/badge.svg)
![Tests](https://img.shields.io/badge/tests-pytest-green)
![License](https://img.shields.io/badge/license-MIT-lightgrey)
## KSeF → JPK_V7M program do walidacji i konwersji.

# Spis treści

- [Status projektu](#status-projektu)
- [Funkcje](#funkcje)
- [Pipeline](#pipeline)
- [Architektura projektu](#architektura-projektu)
- [Logika okresu JPK](#logika-okresu-jpk)
- [Obsługa NrKSeF](#obsługa-nrksef)
- [GTU](#gtu)
- [Procedury VAT](#procedury-vat)
- [Faktury korygujące](#faktury-korygujące)
- [Deduplikacja](#deduplikacja)
- [Walidacja](#walidacja)
- [Raporty jakości](#raporty-jakości)
- [Bezpieczeństwo](#bezpieczeństwo)
- [Uwagi dotyczące obliczeń finansowych](#uwagi-dotyczące-obliczeń-finansowych)
- [Znane ograniczenia](#znane-ograniczenia)
- [Development](#development)
- [Quick start](#quick-start)
- [Przykładowe uruchomienie](#przykładowe-uruchomienie)
- [Przykładowy workflow](#przykładowy-workflow)
- [Typowe zastosowania](#typowe-zastosowania)
- [Disclaimer](#disclaimer)
- [CI/CD](#cicd)
- [Licencja](#licencja)
- [Autor](#autor)

Narzędzie napisane w Pythonie do budowy plików **JPK_V7M** na podstawie faktur XML pobranych z systemu **KSeF**.

Projekt analizuje dane z faktur KSeF, mapuje je do ewidencji VAT, wykonuje walidację biznesową oraz generuje poprawny plik XML zgodny ze schemami Ministerstwa Finansów.

---
# Quick start

```bash
git clone ...
cd ...
uv sync --extra dev
uv run python -m ksef2jpk.main validate --year 2026 --month 5
uv run python -m ksef2jpk.main build --year 2026 --month 5
```

---
# Status projektu

Projekt przeznaczony jest głównie dla małych firm do:

- automatyzacji przygotowania JPK_V7M,
- walidacji danych VAT,
- kontroli jakości danych księgowych,
- zastosowań wewnętrznych i eksperckich,
- budowy pipeline przetwarzania dokumentów KSeF.

Projekt nie stanowi systemu księgowego ani doradztwa podatkowego.

Niektóre klasyfikacje (GTU, procedury VAT, korekty, przypadki cross-border) wykorzystują logikę heurystyczną i wymagają weryfikacji księgowej przed produkcyjną wysyłką JPK.

---

# Funkcje

Program:

- parsuje faktury XML z KSeF,
- rozpoznaje sprzedaż i zakup,
- mapuje dane do ewidencji VAT,
- buduje strukturę JPK_V7M,
- generuje XML zgodny ze schemą MF,
- wykonuje walidację XSD,
- wykonuje walidację biznesową VAT,
- kontroluje sumy kontrolne,
- wykrywa duplikaty dokumentów,
- rozpoznaje korekty KOR,
- klasyfikuje GTU,
- wykrywa procedury VAT,
- generuje raporty jakości,
- tworzy HTML preview JPK,
- generuje raporty CSV,
- tworzy dane diagnostyczne i audit/debug reports.

---

# Pipeline

```text
KSeF XML
   ↓
Parser
   ↓
FakturaModel
   ↓
GTU / procedures classifier
   ↓
Date filtering
   ↓
Deduplication
   ↓
Mapper
   ↓
Wiersze ewidencji
   ↓
Builder
   ↓
JPKModel
   ↓
Generator XML
   ↓
Validator XSD
   ↓
HTML / CSV / QA reports
```

---

# Architektura projektu

```text
ksef2jpk/
│
├── adapter/        # adaptery i transformacje modeli
├── builder/        # budowa struktur JPK
├── classifier/     # GTU i procedury VAT
├── generator/      # generowanie XML
├── mapper/         # mapowanie ewidencji VAT
├── model/          # modele domenowe
├── parser/         # parsery KSeF XML
├── utils/          # narzędzia pomocnicze
├── validator/      # walidacja XSD i QA
│
├── tests/          # testy
└── output/         # wygenerowane raporty/JPK
```

---
## Diagram działania

```mermaid
flowchart LR

Parser --> Mapper
Mapper --> Builder
Builder --> Generator
Generator --> Validator
```
---

# Logika okresu JPK

Filtrowanie dokumentów do okresu JPK odbywa się według:

- sprzedaż → data sprzedaży,
- zakup → data wpływu/otrzymania,
- data wystawienia używana jest wyłącznie jako mechanizm awaryjny.

Faktury spoza wybranego okresu mogą zostać automatycznie pominięte.

### Pominięty zakup z poprzedniego miesiąca

Przy budowaniu JPK_V7M można jawnie wskazać zakup z poprzedniego miesiąca do
odliczenia w bieżącym. Program wymaga numeru KSeF każdej faktury oraz batcha KSeF
za poprzedni miesiąc. Sprawdza, czy to faktura zakupowa z właściwego okresu,
a przed włączeniem jej do JPK zawsze wymaga wpisania `TAK` w konsoli. Brak
potwierdzenia przerywa budowanie. Daty i XML faktur pozostają bez zmian.

```powershell
uv run python -m ksef2jpk.main build --year 2026 --month 11 `
  --batch-dir C:\sciezka\do\pelnego-batcha-listopadowego `
  --carryover-batch-dir C:\sciezka\do\batcha-pazdziernikowego `
  --carryover-id NR_KSEF_PIERWSZEJ_FAKTURY `
  --carryover-id NR_KSEF_DRUGIEJ_FAKTURY
```

Wskazuj tylko faktury, z których VAT nie był wcześniej odliczony i dla których
przysługuje prawo do odliczenia. Bieżący batch powinien obejmować cały miesiąc.
Opcja przeniesienia nie zmienia zwykłego filtrowania pozostałych faktur.

---

# Obsługa NrKSeF

Program preferuje NrKSeF zapisany w XML.

Jeżeli numer nie istnieje w XML, system może:

- odczytać NrKSeF z nazwy pliku,
- oznaczyć dokument jako wymagający weryfikacji.

NrKSeF wykorzystywany jest również do:

- deduplikacji,
- identyfikowalności,
- raportowania jakości.

Parser FA(3) obsługuje również praktyczne warianty spotykane w pobranych
plikach KSeF:

- faktury zaliczkowe `ZAL` bez sekcji `FaWiersz`, z pozycjami zamówienia w
  `Zamowienie/ZamowienieWiersz`;
- pozycje z kwotami brutto w `P_11A` lub `P_9B`, gdy XML nie zawiera kwot
  netto w `P_11` lub `P_9A`;
- nazwy plików z dopiskiem Windows, np. `(...).xml`, przy awaryjnym odczycie
  NrKSeF z nazwy pliku.

---

# GTU

GTU emitowane są wyłącznie dla ewidencji sprzedaży.

Program nie przypisuje GTU do ewidencji zakupów.

Klasyfikacja GTU może wykorzystywać heurystyki i wymagać weryfikacji księgowej.

---

# Procedury VAT

Projekt wspiera wykrywanie procedur takich jak:

- MPP,
- WDT,
- EXP,
- OO,
- IMP,
- TP,
- SW,
- EE.

Wykrywanie procedur może być częściowo heurystyczne.

Przypadki eksportowe, importowe i cross-border wymagają kontroli księgowej przed wysyłką produkcyjną.

---

# Faktury korygujące

Projekt rozpoznaje dokumenty typu KOR.

Obsługiwane są m.in.:

- numer dokumentu pierwotnego,
- data dokumentu pierwotnego,
- powód korekty,
- raportowanie korekt.

Złożone przypadki korekt mogą wymagać dodatkowej walidacji księgowej.

---

# Deduplikacja

System wykrywa duplikaty dokumentów.

Priorytet identyfikacji:

1. NrKSeF
2. mechanizm awaryjny do danych faktury

Pominięte duplikaty raportowane są w quality reports.

---

# Walidacja

Projekt wykonuje:

- walidację XML względem schem XSD MF,
- kontrolę sum kontrolnych,
- walidację ewidencji VAT,
- kontrolę spójności danych,
- wykrywanie duplikatów,
- raportowanie ostrzeżeń,
- diagnostykę jakości danych.

---

# Raporty jakości

Program może generować:

- podgląd HTML
- raporty CSV,
- dashboardy jakości,
- raporty walidacji,
- diagnostykę GTU,
- raporty procedur VAT,
- raporty duplikatów,
- raporty korekt,
- audit/debug reports.

---

# 🛡️ Bezpieczeństwo

> [!WARNING]
> Projekt nie wysyła danych do zewnętrznych usług.
> Całość przetwarzania odbywa się lokalnie.

Projekt przetwarza dane podatkowe i księgowe:

- NIP,
- numery faktur,
- NrKSeF,
- dane kontrahentów,
- wartości VAT/netto/brutto.

Nie należy publikować:

- config.json,
- wygenerowanych JPK,
- raportów produkcyjnych,
- danych klientów,
- snapshotów zawierających dane biznesowe.

Przed udostępnieniem danych należy wykonać anonimizację.

---

# Uwagi dotyczące obliczeń finansowych

Historycznie część logiki projektu wykorzystuje typ `float`.

Nowe funkcjonalności finansowe powinny wykorzystywać `Decimal`.

Zmiany dotyczące:

- agregacji VAT,
- sum kontrolnych,
- korekt,
- deklaracji,
- zaokrągleń

powinny być objęte testami regresyjnymi.

---

# Znane ograniczenia

Aktualne ograniczenia projektu:

- część klasyfikacji GTU wykorzystuje heurystyki,
- procedury VAT wymagają weryfikacji księgowej,
- złożone przypadki cross-border mogą wymagać ręcznej kontroli,
- część starszego kodu nadal wykorzystuje float,
- nie wszystkie przypadki KOR są w pełni zautomatyzowane,
- klasyfikacja podatkowa nie zastępuje interpretacji księgowej.

---

# Development

## Wymagania

- Python 3.11+
- uv

---

## Instalacja

### Klonowanie repozytorium
```bash
git clone https://github.com/dpolz/ksef2jpk.git
cd ksef2jpk
```
## Środowisko Python

Projekt używa `uv`. Źródłem prawdy dla zależności jest `pyproject.toml`, a zablokowane wersje są w `uv.lock`.

```bash
uv sync --extra dev
```
---

# Przykładowe uruchomienie

Walidacja konfiguracji i źródła faktur:

```powershell
uv run python -m ksef2jpk.main validate --year 2026 --month 5
```

Generowanie JPK:

```powershell
uv run python -m ksef2jpk.main build --year 2026 --month 5
```

Stary wariant bez podkomendy nadal działa i jest równoważny `build`:

```powershell
uv run python -m ksef2jpk.main --year 2026 --month 5
```

Przetwarzanie konkretnego batcha z `ksef-sync`:

```powershell
uv run python -m ksef2jpk.main validate --year 2026 --month 5 --batch-dir C:\Users\USER\Documents\ksef-sync\data\batches\20260501T092813Z
uv run python -m ksef2jpk.main build --year 2026 --month 5 --batch-dir C:\Users\USER\Documents\ksef-sync\data\batches\20260501T092813Z
```

Jeśli w konfiguracji ustawione są oba źródła, `batch_dir` ma pierwszeństwo przed
`input_dir`. Dla pracy ręcznej najprościej ustawić `input_dir`; dla workflow z
`ksef-sync` używać `--batch-dir`.

Po udanej walidacji XSD generator zapisuje obok pliku JPK XML plik
`<nazwa-JPK>.manifest.json`. Zawiera on datę wygenerowania JPK, okres,
identyfikator i datę pobrania paczki KSeF (`source.downloaded_at`), zakres
paczki, ścieżkę oraz SHA-256 jej manifestu, SHA-256 JPK i listę ujętych faktur
z ich SHA-256. Osobno zapisuje paczkę i faktury przeniesione z poprzedniego
miesiąca. W katalogu raportów `jpk_manifests` pozostaje kopia z unikatową
datą uruchomienia. Przy użyciu samego `input_dir` manifest wyraźnie wskazuje,
że data pobrania i kompletność źródła nie są potwierdzone.

Roboczy JPK przed końcem miesiąca można wygenerować wyłącznie w osobnym
katalogu przez `build --preview --preview-dir <katalog>`. Generator dopuszcza
wtedy wczesną paczkę z ostrzeżeniem, ale nadal odrzuca paczkę z błędnym
okresem. Plik ma prefiks `PROBNY_`, manifest zawiera `mode: preview` i
`do_not_file: true`, a katalog plik `NIE_WYSYLAC.txt`. Zwykły `build`
nadal blokuje paczkę pobraną przed końcem miesiąca.

Przykładowy wynik:

```text
Katalog faktur wejściowych:
.../data/input/invoices

Batch ID: <batch-id>

================================================================================
1. PARSOWANIE FAKTUR
================================================================================

[OK] example-invoice.xml
typ='zakup'
nr_ksef='<nr-ksef>'
nip_sprzedawcy='0000000000'
nip_nabywcy='1111111111'
data_wystawienia='2026-05-05'
kontrola_sum=True

================================================================================
2. MAPOWANIE DO WIERSZY EWIDENCJI
================================================================================

[OK] typ='zakup'
netto=108.96
vat=25.06
stawka=23.0

================================================================================
3. BUDOWA JPK
================================================================================

[OK] Zbudowano strukturę JPK.

================================================================================
4. GENEROWANIE XML
================================================================================

[OK] Wygenerowano:
.../JPK/XML/JPK_EXAMPLE_05_2026.xml

================================================================================
5. WALIDACJA XSD
================================================================================

✔ JPK jest poprawny zgodnie z XSD MF
```

## Testy

```bash
uv run pytest
```

---

## Formatowanie kodu

```bash
uv run black .
uv run ruff check .
```

---

## Security scan

```bash
uv run bandit -r ksef2jpk
```

---

# Przykładowy przebieg przetwarzania

```text
1. Pobranie faktur KSeF
2. Parsowanie XML
3. Mapowanie VAT
4. Klasyfikacja GTU/procedur
5. Deduplikacja
6. Walidacja biznesowa
7. Budowa JPK_V7M
8. Generacja XML
9. Walidacja XSD
10. Raporty jakości
```

---

# Typowe zastosowania

Projekt może być wykorzystywany do:

- automatyzacji JPK,
- QA danych księgowych,
- prewalidacji danych VAT,
- budowy pipeline podatkowych,
- integracji z KSeF,
- analiz jakości danych,
- generowania raportów kontrolnych.

---

# ⚠️ Disclaimer

> [!WARNING]
>Autor projektu nie ponosi odpowiedzialności za skutki podatkowe wynikające z błędnej klasyfikacji dokumentów, GTU, procedur VAT lub korekt.

> Wygenerowane pliki JPK powinny zostać zweryfikowane
> przez księgowość lub doradcę podatkowego
> przed wysyłką do Ministerstwa Finansów.

---
## CI/CD

Kontrole jakości można uruchomić lokalnie:

```powershell
.\check.ps1
```

Przed pushem sprawdź:
- `.\check.ps1` kończy się statusem OK,
- `git status` nie pokazuje danych wygenerowanych lub lokalnych,
- w repo nie ma plików z danymi wrażliwymi ani eksportów roboczych.

Projekt wykorzystuje GitHub Actions do:
- uruchamiania testów,
- lintingu,
- kontroli jakości kodu.

## Licencja

Projekt jest udostępniany na licencji MIT.

Możesz używać, modyfikować i rozpowszechniać projekt również komercyjnie,
pod warunkiem zachowania informacji o autorze i treści licencji.

Szczegółowe warunki znajdują się w pliku `LICENSE`.

## Autor

Dariusz Polzer
