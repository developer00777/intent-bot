"""File viewer: uploaded files keep their structure (delimiters, title rows, sheets, formulas, merges)."""

import io

import pytest

from backend import data_catalog, file_view
from tests.test_data_pipeline import clients, upload  # noqa: F401 - fixture and helper


@pytest.fixture(autouse=True)
def _fresh_view_cache():
    file_view.forget()
    yield
    file_view.forget()


def texts(row):
    return [c if isinstance(c, str) else c["v"] for c in row["cells"]]


def view(client, name, **params):
    return client.get(f"/api/catalog/{name}/view", params=params)


# ---------------------------------------------------------------- delimiters (the "one long line" bug)

@pytest.mark.parametrize("text,suffix,expected", [
    ("Name;City;Notes;Extra\nAcme;Paris;x\nBeta;Lyon;y\n", ".csv", ";"),          # uneven rows
    ("Sales report 2024\n\nName;City;Qty\nAcme;Paris;1\nBeta;Lyon;2\n", ".csv", ";"),  # title line first
    ("Name\tCity\tNotes\nAcme\tParis\n", ".txt", "\t"),                            # uneven tab file
    ("Name;Price\nA;1,5\nB;2,5\nC;3\n", ".csv", ";"),                              # decimal commas
    ('name,notes\n"Acme, Inc","a; b; c"\nBeta,"x"\n', ".csv", ","),                # quoted separators
    ("a|b|c\n1|2|3\n", ".txt", "|"),
    ("a,b\tc\n1,2\t3\n", ".tsv", "\t"),                                            # .tsv means tab
    ("just one column\nvalue\n", ".csv", ","),
])
def test_delimiter_is_detected(text, suffix, expected):
    assert data_catalog.detect_delimiter(text, suffix) == expected


def test_uneven_semicolon_file_is_not_one_column():
    parsed = data_catalog.parse_upload("report.csv", b"Name;City;Notes;Extra\nAcme;Paris;x\nBeta;Lyon;y;z\n")
    assert [c["name"] for c in parsed["columns"]] == ["name", "city", "notes", "extra"]
    assert parsed["documents"][0] == {"name": "Acme", "city": "Paris", "notes": "x"}


def test_title_line_above_header_is_skipped_and_reported():
    content = b"Sales report 2024\n\nName;City;Qty\nAcme;Paris;1\nBeta;Lyon;2\n"
    parsed = data_catalog.parse_upload("report.csv", content)
    assert [c["name"] for c in parsed["columns"]] == ["name", "city", "qty"]
    assert parsed["documents"] == [{"name": "Acme", "city": "Paris", "qty": 1},
                                   {"name": "Beta", "city": "Lyon", "qty": 2}]
    codes = {op["code"] for op in parsed["report"]["operations"]}
    assert {"delimiter", "title_rows", "blank_rows", "column_names", "types"} <= codes


def test_two_column_file_keeps_its_first_row_as_header():
    parsed = data_catalog.parse_upload("pairs.csv", b"key,\nalpha,1\nbeta,2\n")
    assert parsed["columns"][0]["name"] == "key"
    assert len(parsed["documents"]) == 2


def test_quoted_commas_long_text_and_missing_values_keep_their_columns():
    long_text = "word " * 400
    content = f'Company,Notes,City\n"Acme, Inc","{long_text}",Paris\nBeta,,\n"Gamma ""G"" Ltd","a, b",Rome\n'.encode()
    parsed = data_catalog.parse_upload("notes.csv", content)
    assert [c["name"] for c in parsed["columns"]] == ["company", "notes", "city"]
    assert parsed["documents"][0]["company"] == "Acme, Inc"
    assert parsed["documents"][0]["notes"] == long_text.strip()
    assert parsed["documents"][1] == {"company": "Beta"}
    assert parsed["documents"][2]["company"] == 'Gamma "G" Ltd'
    assert parsed["report"]["missing_values"] == 2


def test_report_counts_are_calculated():
    parsed = data_catalog.parse_upload("dupes.csv", b"Name,Qty\nA,1\nA,1\nB,\n")
    report = parsed["report"]
    assert (report["rows"], report["columns"]) == (3, 2)
    assert report["duplicate_rows"] == 1
    assert report["missing_values"] == 1
    assert report["types"] == {"int": 1, "str": 1}


# ---------------------------------------------------------------- viewer: text files

def test_view_csv_keeps_rows_columns_and_header(clients):
    content = b'Company,Country,Seats\n"Acme, Inc",USA,10\nBeta,India,\nGamma,Canada,7\n'
    assert upload(clients["owner"], "seats.csv", content, name="view_seats").status_code == 201
    body = view(clients["owner"], "view_seats").json()
    assert [s["name"] for s in body["sheets"]] == ["Data"]
    assert [c["letter"] for c in body["columns"]] == ["A", "B", "C"]
    assert body["header_row"] == 1
    assert texts(body["top"][0]) == ["Company", "Country", "Seats"]
    assert [texts(r) for r in body["rows"]] == [["Acme, Inc", "USA", "10"], ["Beta", "India", ""],
                                                ["Gamma", "Canada", "7"]]
    assert [r["n"] for r in body["rows"]] == [2, 3, 4]
    assert body["delimiter"] == "comma"
    assert body["report"]["rows"] == 3


def test_view_pages_sorts_and_filters_a_large_file(clients):
    lines = ["Id,Label"] + [f"{i},item {i % 7}" for i in range(1, 2501)]
    assert upload(clients["owner"], "big.csv", "\n".join(lines).encode(), name="view_big").status_code == 201
    first = view(clients["owner"], "view_big", size=100).json()
    assert (first["total_rows"], first["pages"], len(first["rows"])) == (2500, 25, 100)
    last = view(clients["owner"], "view_big", size=100, page=25).json()
    assert texts(last["rows"][-1]) == ["2500", "item 1"]
    assert texts(last["top"][0]) == ["Id", "Label"]            # header stays on every page
    ordered = view(clients["owner"], "view_big", sort=0, desc=True, size=3).json()
    assert [texts(r)[0] for r in ordered["rows"]] == ["2500", "2499", "2498"]   # numeric, not text, order
    found = view(clients["owner"], "view_big", q="item 3", size=500).json()
    assert found["total_rows"] == len([i for i in range(1, 2501) if i % 7 == 3])
    assert view(clients["owner"], "view_big", size=100000).json()["size"] == file_view.MAX_PAGE


def test_view_tsv_and_json(clients):
    assert upload(clients["owner"], "t.tsv", b"a\tb\n1\tx y\n", name="view_tsv").status_code == 201
    body = view(clients["owner"], "view_tsv").json()
    assert body["delimiter"] == "tab" and texts(body["rows"][0]) == ["1", "x y"]
    assert upload(clients["owner"], "j.json", b'[{"a": 1, "b": {"c": "x"}}]', name="view_json").status_code == 201
    body = view(clients["owner"], "view_json").json()
    assert texts(body["top"][0]) == ["a", "b_c"] and texts(body["rows"][0]) == ["1", "x"]


# ---------------------------------------------------------------- viewer: workbooks

def workbook():
    from datetime import date

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    book = Workbook()
    sales = book.active
    sales.title = "Sales"
    sales.append(["Quarterly sales", None, None, None, None])
    sales.merge_cells("A1:E1")
    sales.append(["Region", "Date", "Amount", "Share", "Total"])
    sales.append(["North", date(2024, 1, 31), 1234.5, 0.25, "=C3*2"])
    sales.append(["South", date(2024, 2, 29), 2000, 0.75, "=C4*2"])
    for cell in sales[2]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E79")
        cell.alignment = Alignment(horizontal="center")
    for row in (3, 4):
        sales.cell(row, 3).number_format = '"$"#,##0.00'
        sales.cell(row, 4).number_format = "0%"
    sales.column_dimensions["A"].width = 30
    sales.row_dimensions[1].height = 30
    people = book.create_sheet("People")
    people.append(["Name", "Email"])
    people.append(["Asha", "asha@example.com"])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def test_view_workbook_keeps_sheets_formats_formulas_merges_and_styles(clients):
    content = workbook()
    assert upload(clients["owner"], "book.xlsx", content, name="view_book", sheet="Sales").status_code == 201
    body = view(clients["owner"], "view_book").json()
    assert [s["name"] for s in body["sheets"]] == ["Sales", "People"]
    assert body["sheet"] == "Sales" and body["mode"] == "full"
    assert body["header_row"] == 2                                  # the merged title row is not the header
    assert {"r": 1, "c": 0, "rs": 1, "cs": 5} in body["merges"]
    assert body["columns"][0]["width"] == 215
    assert body["top"][0]["h"] == 40
    header = body["top"][1]["cells"][0]
    style = body["styles"][header["s"]]
    assert style["b"] == 1 and style["bg"] == "#1F4E79" and style["fg"] == "#FFFFFF" and style["al"] == "center"
    north = body["rows"][0]["cells"]
    assert north[0] == "North"
    assert north[1] == {"v": "2024-01-31", "t": "d"}
    assert (north[2]["v"], north[3]["v"]) == ("$1,234.50", "25%")
    assert north[4]["f"] == "=C3*2"                                 # formula kept (no cached result in this file)
    other = view(clients["owner"], "view_book", sheet="People").json()
    assert other["sheet"] == "People" and texts(other["top"][0]) == ["Name", "Email"]
    assert view(clients["owner"], "view_book", sheet="Nope").status_code == 404


def test_view_masks_personal_data(clients):
    assert upload(clients["owner"], "book.xlsx", workbook(), name="view_people", sheet="People").status_code == 201
    row = view(clients["owner"], "view_people", sheet="People").json()["rows"][0]
    assert "asha@example.com" not in str(row)
    assert texts(row)[0] == "Asha"


def test_original_bytes_are_unchanged_by_viewing(clients):
    content = workbook()
    assert upload(clients["owner"], "book.xlsx", content, name="view_same", sheet="Sales").status_code == 201
    assert view(clients["owner"], "view_same").status_code == 200
    assert clients["owner"].get("/api/catalog/view_same/original").content == content


# ---------------------------------------------------------------- access

def test_private_file_cannot_be_viewed_by_others(clients):
    assert upload(clients["owner"], "book.xlsx", workbook(), name="view_private", sheet="Sales").status_code == 201
    assert view(clients["other"], "view_private").status_code == 404
    assert view(clients["viewer"], "view_private").status_code == 404


def test_shared_dataset_shows_readers_only_its_own_sheet(clients):
    made = upload(clients["owner"], "book.xlsx", workbook(), name="view_shared", sheet="Sales", visibility="everyone")
    assert made.status_code == 201
    body = view(clients["viewer"], "view_shared").json()
    assert [s["name"] for s in body["sheets"]] == ["Sales"] and body["can_download"] is False
    assert view(clients["viewer"], "view_shared", sheet="People").status_code == 404
    # A user who may download originals (exports:create) sees the whole workbook.
    assert [s["name"] for s in view(clients["other"], "view_shared").json()["sheets"]] == ["Sales", "People"]


def test_view_needs_a_session(clients):
    import backend.main as main
    from fastapi.testclient import TestClient

    with TestClient(main.app) as anonymous:
        assert anonymous.get("/api/catalog/anything/view").status_code == 401


# ---------------------------------------------------------------- refused files

@pytest.mark.parametrize("filename,content", [
    ("broken.xlsx", b"PK\x03\x04 not really a workbook"),
    ("scan.pdf", b"%PDF-1.7 something"),
    ("photo.png", b"\x89PNG\r\n\x1a\n" + b"0" * 32),
    ("old.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 32),
    ("notes.docx", b"anything"),
    ("empty.csv", b""),
])
def test_bad_and_unsupported_files_are_refused_with_a_message(clients, filename, content):
    response = upload(clients["owner"], filename, content, name="view_refused")
    assert response.status_code in (400, 413, 415)
    assert response.json()["detail"]["message"]
    assert data_catalog.datasets.find_one({"name": "view_refused"}) is None


def test_file_over_the_size_limit_is_refused(clients):
    content = b"a,b\n" + b"1,2\n" * (data_catalog.MAX_FILE_BYTES // 4 + 10)
    response = upload(clients["owner"], "huge.csv", content, name="view_huge")
    assert response.status_code == 413


def test_file_just_under_the_size_limit_is_viewable(clients, monkeypatch):
    monkeypatch.setattr(data_catalog, "MAX_FILE_BYTES", 200_000)
    line = b"1," + b"x" * 60 + b"\n"
    content = b"id,text\n" + line * ((200_000 - 100) // len(line))
    assert len(content) <= 200_000
    assert upload(clients["owner"], "near.csv", content, name="view_near").status_code == 201
    body = view(clients["owner"], "view_near", size=50).json()
    assert body["total_rows"] == (200_000 - 100) // len(line)


# ---------------------------------------------------------------- server-side analytics

def test_processing_events_carry_no_names_or_contents(clients, monkeypatch):
    from backend import product_analytics

    sent = []
    monkeypatch.setattr(product_analytics, "KEY", "phc_test")
    monkeypatch.setattr(product_analytics, "_queue", type("Q", (), {"put_nowait": lambda self, item: sent.append(item)})())
    monkeypatch.setattr(product_analytics, "_worker", object())
    assert upload(clients["owner"], "Secret Plans.csv", b"Email,Amount\nceo@corp.com,5\n", name="view_events").status_code == 201
    assert upload(clients["owner"], "broken.xlsx", b"PK\x03\x04 nope", name="view_events_bad").status_code == 400
    names = [e["event"] for e in sent]
    assert names == ["file_processing_started", "file_processing_completed",
                     "file_processing_started", "file_processing_failed"]
    text = str(sent)
    for private in ("Secret", "ceo@corp.com", "view_events", "carduploader", "Email"):
        assert private not in text
    assert sent[1]["properties"]["rows"] == 1 and sent[1]["properties"]["format"] == "csv"
    assert sent[3]["properties"]["stage"] and sent[3]["properties"]["error_code"]
    assert sent[0]["distinct_id"] == product_analytics.person_id("carduploader")


def test_processing_events_are_off_without_a_key(monkeypatch):
    from backend import product_analytics

    monkeypatch.setattr(product_analytics, "KEY", "")
    assert product_analytics.capture("file_processing_started", "someone", {"format": "csv"}) is None
