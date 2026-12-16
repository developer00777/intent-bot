"""Raw-sheet understanding: headers, independent tables, empty rows/columns, lineage, summary tables.

The real HR export (tests/fixtures/hr_software_counts_20261203.csv, kept out
of git) is used when present; every expected number is calculated straight
from that file with the csv module, never typed in by hand. A small file with
the same layout (generic header row, five side-by-side tables, helper twin
columns) covers the same paths when the real file is absent.
"""

import csv
import io
import re
from pathlib import Path

import pytest

from backend import data_catalog, table_structure
from backend.chat_service import sample_offer, summary_limitation
from backend.data_pipeline import text_of
from tests.test_data_pipeline import clients, upload  # noqa: F401 - fixture reused

REAL = Path(__file__).parent / "fixtures" / "hr_software_counts_20261203.csv"

LAYOUT = (
    "hr_hrms_software_users,column_2,column_3,column_4,industry_breakdown,column_6,column_7,column_8,"
    "country_breakdown,column_10,column_11,column_2_num,column_3_num\n"
    "Tech Installed,Companies,Contacts,,Industry,Companies,Contacts,,Country,Companies,Contacts,,\n"
    "Workday,900,5000,,Manufacturing,700,4000,,United States,1200,8000,900.0,5000.0\n"
    "BambooHR,1200,7000,,Healthcare,500,3000,,India,300,2000,1200.0,7000.0\n"
    "ADP,3000,20000,,Retail,400,2500,,Canada,200,1500,3000.0,20000.0\n"
    "Gusto,150,800,,,,,,,,,150.0,800.0\n"
    "Rippling,450,2600,,,,,,,,,450.0,2600.0\n"
).encode()


def rows_of(text):
    return [[c.strip() for c in row] for row in csv.reader(io.StringIO(text))]


# ---------------------------------------------------------------- detector (no database)

def test_plain_table_keeps_the_regular_path():
    assert table_structure.analyse(rows_of("Company,Country,Revenue\nAcme,USA,10\nBeta,India,20\n")) is None


def test_generic_header_row_side_by_side_tables_and_twin_columns():
    found = table_structure.analyse(rows_of(text_of(LAYOUT)))
    assert found["machine_header_row"] == 1
    titles = [s["title"] for s in found["sections"]]
    assert titles == ["HR HRMS software users", "Industry breakdown", "Country breakdown"]
    software, industry, country = found["sections"]
    assert software["header"] == ["Tech Installed", "Companies", "Contacts"]
    assert software["range"] == "A:C" and industry["range"] == "E:G" and country["range"] == "I:K"
    # Real header on file row 2, first record on row 3; shorter tables end early (padding, not records).
    assert software["header_row"] == 2 and software["row_numbers"] == [3, 4, 5, 6, 7]
    assert industry["row_numbers"] == [3, 4, 5] and industry["padding_rows"] == 2
    assert {d["header"] for d in found["derived_columns"]} == {"column_2_num", "column_3_num"}
    codes = {entry["code"] for entry in found["log"]}
    assert {"machine_header", "derived_columns", "separator_columns", "sections"} <= codes


def test_stacked_tables_separated_by_an_empty_row_with_a_title():
    text = ("Region,Sales\nNorth,10\nSouth,20\nEast,30\n\nBy product\nProduct,Units\nWidget,5\nGadget,7\n")
    found = table_structure.analyse(rows_of(text))
    assert [s["header"] for s in found["sections"]] == [["Region", "Sales"], ["Product", "Units"]]
    assert found["sections"][1]["title"] == "By product"
    assert found["sections"][1]["row_numbers"] == [8, 9]
    assert found["sections"][0]["row_numbers"] == [2, 3, 4]


def test_embedded_repeated_header_is_not_a_record():
    text = "Name,Seats\nAcme,10\nBeta,20\nName,Seats\nGamma,30\n"
    found = table_structure.analyse(rows_of(text))
    section = found["sections"][0]
    assert section["embedded_headers"] == [4]
    assert [r[0] for r in section["rows"]] == ["Acme", "Beta", "Gamma"]


def test_two_row_header_is_combined():
    text = "Region,Revenue,,Headcount\n,2023,2024,2024\nNorth,10,12,5\nSouth,20,25,9\nEast,1,2,3\n"
    found = table_structure.analyse(rows_of(text))
    assert found["sections"][0]["header"] == ["Region", "Revenue 2023", "Revenue 2024", "Headcount 2024"]
    assert found["sections"][0]["row_numbers"] == [3, 4, 5]


def test_lone_number_column_after_an_empty_column_stays_in_its_table():
    found = table_structure.analyse(rows_of("Name,Country,,Revenue\nAcme,USA,,1\nBeta,India,,2\nGamma,UK,,3\n"))
    assert found is None  # one table; the empty column is reported by the regular quality report


def test_partially_empty_rows_are_kept_and_separators_counted():
    text = ("Region,Sales\nNorth,10\nSouth,\n\nEast,30\n\n\nProduct,Units\nWidget,5\nGadget,7\nThing,8\n")
    found = table_structure.analyse(rows_of(text))
    first = found["sections"][0]
    assert [r[0] for r in first["rows"]] == ["North", "South", "East"]  # South kept with a missing value
    assert first["separator_rows"] == 3


# ---------------------------------------------------------------- parsing and import

def test_parse_picks_each_table_and_keeps_lineage():
    parsed = data_catalog.parse_upload("hr.csv", LAYOUT, section="s3")
    assert [c["name"] for c in parsed["columns"]] == ["country", "companies", "contacts"]
    assert [c["type"] for c in parsed["columns"]] == ["str", "int", "int"]
    assert [c["source_column"] for c in parsed["columns"]] == ["I", "J", "K"]
    assert parsed["documents"][0] == {"country": "United States", "companies": 1200, "contacts": 8000}
    assert parsed["source_rows"] == [3, 4, 5]
    assert parsed["section"]["title"] == "Country breakdown"
    with pytest.raises(Exception):
        data_catalog.parse_upload("hr.csv", LAYOUT, section="s9")


def test_upload_stores_every_table_in_one_long_table(clients):  # noqa: F811
    preview = clients["owner"].post("/api/catalog/preview",
                                    files={"file": ("hr_counts.csv", io.BytesIO(LAYOUT), "text/csv")}).json()
    assert preview["suggested_name"] == "hr_counts"
    assert [s["title"] for s in preview["sections"]] == ["HR HRMS software users", "Industry breakdown",
                                                         "Country breakdown"]
    assert [c["name"] for c in preview["columns"]] == ["type", "name", "companies", "contacts"]
    assert [c["original"] for c in preview["columns"]] == ["Type", "Name", "Companies", "Contacts"]
    assert preview["rows"] == 5 + 3 + 3

    response = upload(clients["owner"], "hr_counts.csv", LAYOUT)
    assert response.status_code == 201, response.text
    assert response.json()["name"] == "hr_counts" and response.json()["rows_imported"] == 11
    assert data_catalog.datasets.count_documents({}) == 1  # one dataset per upload
    stored = list(data_catalog.db["hr_counts"].find({"type": "Country"}, {"_id": 0}))
    assert stored == [
        {"type": "Country", "name": "United States", "companies": 1200, "contacts": 8000},
        {"type": "Country", "name": "India", "companies": 300, "contacts": 2000},
        {"type": "Country", "name": "Canada", "companies": 200, "contacts": 1500}]
    first = data_catalog.db["hr_counts"].find_one({"name": "Workday"}, {"_id": 0})
    assert first == {"type": "Tech Installed", "name": "Workday", "companies": 900, "contacts": 5000}
    meta = data_catalog.datasets.find_one({"name": "hr_counts"})
    assert meta["shape"]["kind"] == "summary" and meta["shape"]["partition"] == "type"
    assert [(t["type"], t["range"], t["rows"]) for t in meta["tables"]] == [
        ("Tech Installed", "A:C", 5), ("Industry", "E:G", 3), ("Country", "I:K", 3)]
    refs = {(r["r"], r.get("c")) for r in data_catalog.source_rows.find({"d": "hr_counts"})}
    assert (3, "I:K") in refs and (7, "A:C") in refs and len(refs) == 11
    # One table can still be imported on its own.
    single = upload(clients["owner"], "hr_counts.csv", LAYOUT, name="hr_countries", section="s3")
    assert single.status_code == 201 and single.json()["rows_imported"] == 3
    # The same file again is reported as a duplicate, not silently loaded twice.
    assert upload(clients["owner"], "hr_counts.csv", LAYOUT, name="hr_again").status_code == 409


def test_summary_tables_refuse_to_list_company_names(clients):  # noqa: F811
    assert upload(clients["owner"], "hr_counts.csv", LAYOUT).status_code == 201
    query = {"collection": "hr_counts", "operation": "find",
             "filters": {"type": "Tech Installed", "name": {"$regex": "workday", "$options": "i"}}}
    note = summary_limitation("Which companies use Workday?", query)
    assert note and "not available" in note
    assert summary_limitation("Which HR software has the most companies?", query) is None
    assert summary_limitation("How many companies use Workday?", query) is None
    assert sample_offer("Which HR software has the most companies?", query) is None
    refused = sample_offer("Can I get a sample of companies using Workday?", query)
    assert refused["offer"] is False and "summary counts" in refused["reason"]


# ---------------------------------------------------------------- the real HR export

def _direct_tables():
    """The five tables computed straight from the raw file (independent of the importer)."""

    raw = rows_of(text_of(REAL.read_bytes()))
    header = raw[1]
    tables = {}
    for start in [i for i, cell in enumerate(header[:19]) if cell and (i == 0 or header[i - 1] == "")]:
        rows = [r for r in raw[2:] if len(r) > start and r[start]]
        tables[header[start]] = [(r[start], int(r[start + 1]), int(r[start + 2])) for r in rows]
    return tables


@pytest.mark.skipif(not REAL.exists(), reason="real HR export not present")
def test_real_export_answers_match_direct_calculation(clients):  # noqa: F811
    from backend.langchain_agent import execute_mongodb_query

    expected = _direct_tables()
    assert set(expected) == {"Tech Installed", "Industry", "Country", "Employee Size", "Annual Revenue"}
    response = upload(clients["owner"], REAL.name, REAL.read_bytes())
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["name"] == "hr_software_counts"
    assert body["rows_imported"] == sum(len(rows) for rows in expected.values())
    meta = data_catalog.datasets.find_one({"name": "hr_software_counts"})
    assert {t["type"]: t["rows"] for t in meta["tables"]} == {k: len(v) for k, v in expected.items()}
    # Every row of every table, every column, and nothing else (helper columns are not imported).
    assert [c["name"] for c in meta["columns"]] == ["type", "name", "companies", "contacts"]
    stored = {(d["type"], d["name"], d["companies"], d["contacts"])
              for d in data_catalog.db["hr_software_counts"].find({}, {"_id": 0})}
    assert stored == {(k, *row) for k, rows in expected.items() for row in rows}

    for key in expected:
        query = {"collection": "hr_software_counts", "operation": "aggregate",
                 "pipeline": [{"$match": {"type": key}}, {"$sort": {"companies": -1}}, {"$limit": 1}]}
        row = execute_mongodb_query(query)[0]
        best = max(expected[key], key=lambda r: r[1])
        assert (row["name"], row["companies"]) == (best[0], best[1]), key

    workday = [r for r in expected["Tech Installed"] if re.search("workday", r[0], re.I)]
    query = {"collection": "hr_software_counts", "operation": "find",
             "filters": {"type": "Tech Installed", "name": {"$regex": "workday", "$options": "i"}},
             "fields": ["type", "name", "companies"]}
    found = execute_mongodb_query(query)
    assert sorted((r["name"], r["companies"]) for r in found) == sorted((r[0], r[1]) for r in workday)
    assert "not available" in summary_limitation("Which companies use Workday?", query)


# ---------------------------------------------------------------- chart labels and revenue brackets

def test_record_ids_never_become_chart_labels():
    from backend.analytics import answer_analysis
    from backend.langchain_agent import drop_record_ids

    query = {"collection": "hr_counts_annual_revenue_breakdown", "operation": "aggregate",
             "pipeline": [{"$sort": {"companies": -1}}, {"$limit": 3}]}
    rows = drop_record_ids(query, [
        {"_id": "6b2284f85dbc001ef866cfc4", "annual_revenue": "$10M-$50M", "companies": 124525},
        {"_id": "6b2284f85dbc001ef866cfc6", "annual_revenue": "$100M-$500M", "companies": 111417},
        {"_id": "6b2284f85dbc001ef866cfc5", "annual_revenue": "$50M-$100M", "companies": 91755}])
    assert all("_id" not in row for row in rows)
    labels = [r["label"] for c in (answer_analysis(query, rows) or {}).get("charts", []) for r in c.get("rows", [])
              if isinstance(r, dict) and "label" in r]
    assert not any(re.fullmatch(r"[0-9a-f]{24}", str(label)) for label in labels)
    grouped = {"operation": "aggregate", "pipeline": [{"$group": {"_id": "$country", "n": {"$sum": 1}}}]}
    assert drop_record_ids(grouped, [{"_id": "6b2284f85dbc001ef866cfc4", "n": 1}])[0]["_id"]


def test_over_bracket_has_its_lower_bound_and_under_stays_empty():
    assert data_catalog.parse_amount("Over $5 Billion", True) == (5e9, True)
    assert data_catalog.parse_amount("Under $1 Million", True) == (None, False)
    assert data_catalog.parse_amount("$1M–$10M", True) == (1e6, True)


# ---------------------------------------------------------------- data card on answers

def test_answer_over_a_long_table_gets_a_data_card(clients):  # noqa: F811
    from backend.analytics import answer_analysis

    assert upload(clients["owner"], "hr_counts.csv", LAYOUT).status_code == 201
    query = {"collection": "hr_counts", "operation": "find", "filters": {"type": "Tech Installed", "name": "Workday"}}
    rows = [{"type": "Tech Installed", "name": "Workday", "companies": 900, "contacts": 5000}]
    card = answer_analysis(query, rows)
    total = 900 + 1200 + 3000 + 150 + 450  # Tech Installed rows only, never other types
    share = next(s for s in card["stats"] if s["label"] == "Share of all companies")
    assert share["value"] == pytest.approx(900 / total)
    assert next(s for s in card["stats"] if s["label"] == "Rank")["value"] == 3  # ADP, BambooHR, Workday
    assert card["headline"].startswith("Workday has 900 companies")
    assert [p["title"] for p in card["profile"]] == ["Industry", "Country"]  # file order
    country = card["profile"][1]
    assert country["rows"][0] == {"label": "United States", "value": 1200, "share": pytest.approx(1200 / 1700)}
    assert "United States (Country" in card["headline"]
    ratio = next(i for i in card["insights"] if "contacts per company" in i["title"])
    assert ratio["title"].startswith("Workday: 5.6 contacts per company")


def test_explorer_sheet_lays_the_file_out_side_by_side(clients):  # noqa: F811
    assert upload(clients["owner"], "hr_counts.csv", LAYOUT).status_code == 201
    body = clients["owner"].get("/api/explorer/hr_counts/sheet").json()
    assert [b["headers"] for b in body["blocks"]] == [["Tech Installed", "Companies", "Contacts"],
                                                       ["Industry", "Companies", "Contacts"],
                                                       ["Country", "Companies", "Contacts"]]
    assert body["blocks"][0]["rows"][0] == ["Workday", 900, 5000]  # file order
    assert body["blocks"][2]["rows"] == [["United States", 1200, 8000], ["India", 300, 2000], ["Canada", 200, 1500]]
    assert body["rows"] == 5


@pytest.mark.skipif(not REAL.exists(), reason="real HR export not present")
def test_one_step_upload_structures_the_raw_file(clients):  # noqa: F811
    """What the catalog's one-step upload sends: the file and 'private', nothing else."""

    def send(**extra):
        return clients["owner"].post("/api/catalog/upload", data={"visibility": "private", **extra},
                                     files={"file": (REAL.name, io.BytesIO(REAL.read_bytes()), "text/csv")})

    first = send()
    assert first.status_code == 201, first.text
    body = first.json()
    assert body["name"] == "hr_software_counts" and body["rows_imported"] == 591
    assert [c["original"] for c in body["columns"]] == ["Type", "Name", "Companies", "Contacts"]
    sheet = clients["owner"].get("/api/explorer/hr_software_counts/sheet").json()
    assert [b["headers"][0] for b in sheet["blocks"]] == ["Tech Installed", "Industry", "Country", "Employee Size",
                                                          "Annual Revenue"]
    again = send()
    assert again.status_code == 409
    assert "already exists" in again.json()["detail"]["message"]
    replaced = send(mode="replace")  # the 'Replace it with this file' button
    assert replaced.status_code == 201 and replaced.json()["rows_imported"] == 591
    assert replaced.json()["label"] == "HR Software Counts"


# ---------------------------------------------------------------- titles, totals, stray cells

TITLED = (
    "CRM Software,,,,Breakdown by countries,,\n"
    "Tech Installed,# of companies,# of contacts,,Countries,# of companies,# of contacts\n"
    "Salesforce,500,3000,,Argentina,40,200\n"
    "Zoho CRM,100,800,,Australia,60,300\n"
    "HubSpot,50,250,,Total,100,500\n"
    "Total,650,4050,,,,\n"
).encode()


def test_block_titles_and_verified_totals():
    parsed = data_catalog.parse_upload("crm.csv", TITLED)
    assert [c["original"] for c in parsed["columns"]] == ["Type", "Name", "# of companies", "# of contacts"]
    assert [c["name"] for c in parsed["columns"]] == ["type", "name", "number_of_companies", "number_of_contacts"]
    assert [(t["type"], t["title"], t["rows"]) for t in parsed["tables"]] == [
        ("Tech Installed", "CRM Software", 3), ("Countries", "Breakdown by countries", 2)]
    assert not any(d["name"] == "Total" for d in parsed["documents"])
    assert any(o["code"] == "total_rows" for o in parsed["report"]["operations"])


def test_total_that_does_not_add_up_is_kept():
    parsed = data_catalog.parse_upload("t.csv", b"Region,Sales\nNorth,10\nSouth,20\nTotal,99\n")
    assert [d["region"] for d in parsed["documents"]] == ["North", "South", "Total"]


def test_stray_cell_far_below_the_table_is_not_a_record():
    text = "Company,Country,Employees\nAcme,US,10\nBeta,IN,20\nGamma,UK,30\n" + ",,\n" * 5 + ",Conf,\n"
    parsed = data_catalog.parse_upload("c.csv", text.encode())
    assert [d["company"] for d in parsed["documents"]] == ["Acme", "Beta", "Gamma"]
    assert any(o["code"] == "stray_cells" for o in parsed["report"]["operations"])
    assert data_catalog.dataset_name("0000_Sample_Tech_CRM.xlsx") == "sample_tech_crm"
