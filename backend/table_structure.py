"""Understand the layout of a raw sheet before it is turned into records.

``data_catalog._extract_table`` used to assume one table per sheet whose
header is the first non-title row. Real exports break that assumption:

* a **machine-made header row** (``column_2``, ``Unnamed: 3``, snake-case
  labels written by an earlier export) sits above the real header;
* several **independent tables side by side**, separated by empty columns
  (e.g. software / industry / country / employee size / revenue breakdowns);
* tables **stacked vertically**, separated by empty rows, each with its own
  header (and optionally a one-cell title line);
* **embedded header rows** (the header repeated inside the data, e.g. after a
  page break);
* **two-row headers** where the top row is a merged group label;
* **derived twin columns** (``<column>_num`` / ``<column>_flag``) written by
  an earlier import, which repeat or misread another column.

:func:`analyse` looks only at evidence in the cells (blank columns and rows,
text versus numbers, header words, repetition) and never at specific column
names, so it works for any domain. It returns ``None`` when the sheet is one
plain table, so ordinary files go through the unchanged single-table path.

Nothing is deleted silently: every skipped row or column is listed in the
returned ``log`` with its position in the file, and each section keeps the
file row number and column letter of every cell it uses.
"""

import re

GENERIC_HEADER = re.compile(r"^(column|col|field|unnamed)[\s_:.\-]*\d+$|^unnamed\b", re.I)
TWIN_SUFFIX = re.compile(r"^(?P<base>.+)_(num|flag)$")
# A cell that is a number as people write it in a table: 1,234 / -3.5 / $12 / 45%.
NUMBER_CELL = re.compile(r"^[+-]?[$€£₹]?\s*(\d{1,3}(,\d{3})+|\d+)(\.\d+)?\s*%?$|^[+-]?\.\d+$")
HEADER_SCAN = 15  # rows looked at to find the header
TYPE_SCAN = 30  # data rows looked at to decide a column's kind


def column_letter(index):
    """0 -> A, 25 -> Z, 26 -> AA (spreadsheet column names, for provenance)."""

    letters = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def is_number(cell):
    return bool(cell) and bool(NUMBER_CELL.match(cell.strip()))


def _filled(cells):
    return [c for c in cells if c != ""]


def _is_text_row(cells):
    """Every filled cell is text (a header candidate)."""

    filled = _filled(cells)
    return bool(filled) and not any(is_number(c) for c in filled)


YEAR = re.compile(r"^(19|20)\d{2}$")


def _is_sub_header(cells):
    """Second header row: text, or years under a group label ('', 2023, 2024)."""

    if _is_text_row(cells):
        return True
    filled = _filled(cells)
    return bool(filled) and cells[0] == "" and all(not is_number(c) or YEAR.match(c) for c in filled)


def _generic_share(cells):
    filled = _filled(cells)
    if not filled:
        return 0.0
    names = {c.strip().lower() for c in filled}
    generic = 0
    for cell in filled:
        text = cell.strip()
        twin = TWIN_SUFFIX.match(text.lower())
        if GENERIC_HEADER.match(text) or (twin and twin.group("base") in names):
            generic += 1
    return generic / len(filled)


ABBREVIATIONS = {"hr", "hrms", "it", "us", "uk", "eu", "id", "ats", "crm", "erp", "usa", "uae", "b2b", "saas", "kpi", "ai"}


def _humanize(label):
    """'hr_hrms_software_users' -> 'HR HRMS software users' (short all-letter words kept upper)."""

    words = [w for w in re.split(r"[_\s]+", label.strip()) if w]
    out = []
    for index, word in enumerate(words):
        if len(word) <= 4 and word.isalpha() and word.lower() in ABBREVIATIONS:
            out.append(word.upper())
        else:
            out.append(word.capitalize() if index == 0 else word.lower())
    return " ".join(out)


def slug(text, fallback="section"):
    value = re.sub(r"[^0-9a-zA-Z]+", "_", str(text or "")).strip("_").lower()
    if not value:
        value = fallback
    if value[0].isdigit():
        value = f"s_{value}"
    return value[:32].rstrip("_")


def _numeric_columns(rows, columns):
    """Columns (indexes) whose filled cells in ``rows`` are mostly numbers."""

    found = set()
    for c in columns:
        values = [row[c] for row in rows[:TYPE_SCAN] if row[c] != ""]
        if values and sum(1 for v in values if is_number(v)) >= max(1, 0.8 * len(values)):
            found.add(c)
    return found


def _derived_columns(header_cells):
    """Columns whose header is ``<other header>_num`` or ``<other header>_flag``."""

    names = {cell.strip().lower(): index for index, cell in enumerate(header_cells) if cell.strip()}
    derived = {}
    for index, cell in enumerate(header_cells):
        twin = TWIN_SUFFIX.match(cell.strip().lower())
        if twin and twin.group("base") in names and names[twin.group("base")] != index:
            derived[index] = header_cells[names[twin.group("base")]].strip()
    return derived


def analyse(rows, numbers=None):
    """Sections of a raw cell grid, or ``None`` for one plain table.

    ``rows``: lists of cell text (already trimmed). ``numbers``: the 1-based
    file position of each row (defaults to 1..n). Returns::

        {"sections": [{id, title, slug, header, letters, columns, header_row,
                       rows, row_numbers, separator_rows, padding_rows,
                       embedded_headers, range}],
         "machine_header_row": int | None,
         "derived_columns": [{"letter", "header", "twin_of"}],
         "log": [{"code", "message", ...}]}
    """

    if numbers is None:
        numbers = list(range(1, len(rows) + 1))
    width = 0
    for row in rows:
        last = max((i for i, cell in enumerate(row) if cell != ""), default=-1)
        width = max(width, last + 1)
    if width < 2:
        return None
    grid = [[row[i] if i < len(row) else "" for i in range(width)] for row in rows]
    nonblank = [i for i, row in enumerate(grid) if any(cell != "" for cell in row)]
    if len(nonblank) < 3:
        return None

    log = []
    position = 0
    machine = None
    first = grid[nonblank[0]]
    # 1. A machine-made header row (generic names, twins) above a real text header.
    if _generic_share(first) >= 0.4 and _is_text_row(grid[nonblank[1]]) and len(_filled(grid[nonblank[1]])) >= 2:
        machine = nonblank[0]
        position = 1
        log.append({"code": "machine_header", "row": numbers[machine], "message":
                    f"Row {numbers[machine]} holds generated column names (such as "
                    f"'{next((c for c in first if GENERIC_HEADER.match(c.strip())), first[0])}'), not the real "
                    "headers. "
                    "Its non-generic labels are used as section titles; the real header is the row below."})

    # 2. Derived twin columns from an earlier export: named after another column.
    derived = _derived_columns(first)
    derived_log = [{"letter": column_letter(i), "header": first[i].strip(), "twin_of": base}
                   for i, base in sorted(derived.items())]
    if derived_log:
        log.append({"code": "derived_columns", "columns": [d["letter"] for d in derived_log], "message":
                    f"{len(derived_log)} column(s) are helper copies made by an earlier import "
                    f"({', '.join(d['header'] for d in derived_log[:6])}{'…' if len(derived_log) > 6 else ''}). "
                    "They are not imported; numbers are recalculated from the original columns."})

    # 3. Title lines (one filled cell) above the header.
    titles = []
    while position < len(nonblank) - 1 and len(_filled(grid[nonblank[position]])) == 1 and width >= 3:
        titles.append(_filled(grid[nonblank[position]])[0])
        position += 1
    header_index = nonblank[position]
    usable = [c for c in range(width) if c not in derived]

    # 4. Column blocks: runs of columns separated by columns empty from the header down.
    below = grid[header_index:]
    occupied = [c for c in usable if any(row[c] != "" for row in below)]
    blocks, current = [], []
    for c in occupied:
        if current and c != current[-1] + 1 and any(
                all(row[k] == "" for row in below) for k in range(current[-1] + 1, c) if k not in derived):
            blocks.append(current)
            current = []
        current.append(c)
    if current:
        blocks.append(current)
    # A block is a table of its own only if it has a label column (text) and at least one
    # more column; a lone numeric column after an empty one belongs to the table on its left.
    merged = []
    for block in blocks:
        label = [row[block[0]] for row in grid[header_index + 1:header_index + 1 + TYPE_SCAN] if row[block[0]]]
        standalone = len(block) >= 2 and label and not all(is_number(v) for v in label)
        if merged and not standalone:
            merged[-1] = merged[-1] + block
        else:
            merged.append(block)
    blocks = merged
    empty_columns = [column_letter(c) for c in usable if c not in occupied
                     and c < (occupied[-1] if occupied else 0)]
    if not blocks:
        return None

    sections = []
    for block in blocks:
        sections.extend(_block_sections(grid, numbers, block, header_index, machine, titles, log))
    if not sections:
        return None

    embedded = sum(len(s["embedded_headers"]) for s in sections)
    multi_header = any(s.get("header_rows", 1) > 1 for s in sections)
    if len(sections) == 1 and machine is None and not derived and not embedded and not multi_header:
        return None  # one plain table: the regular path handles it

    if empty_columns:
        log.append({"code": "separator_columns", "columns": empty_columns, "message":
                    f"Empty column(s) {', '.join(empty_columns[:10])} separate the tables; they hold no data "
                    "and are not imported."})
    seen = {}
    for number, section in enumerate(sections, start=1):
        section["id"] = f"s{number}"
        base = slug(section["title"], f"section_{number}")
        seen[base] = seen.get(base, 0) + 1
        section["slug"] = base if seen[base] == 1 else f"{base}_{seen[base]}"
    if len(sections) > 1:
        log.append({"code": "sections", "count": len(sections), "message":
                    f"Found {len(sections)} independent tables: "
                    + "; ".join(f"{s['title']} ({s['range']}, {len(s['rows'])} rows)" for s in sections)
                    + ". Each is kept separate; no relationship between them is assumed."})
    return {"sections": sections, "machine_header_row": numbers[machine] if machine is not None else None,
            "derived_columns": derived_log, "title_rows": titles, "log": log}


def _section_title(grid, machine, block, header, titles, fallback_index):
    if machine is not None:
        label = next((grid[machine][c].strip() for c in block if grid[machine][c].strip()
                      and not GENERIC_HEADER.match(grid[machine][c].strip())), "")
        if label:
            return _humanize(label)
    if titles and fallback_index == 0:
        return titles[0][:80]
    first = next((h for h in header if h), "")
    return first[:80] or f"Table {fallback_index + 1}"


def _block_sections(grid, numbers, block, header_index, machine, titles, log):
    """One block of columns -> one or more vertically stacked sections."""

    out = []
    start = header_index
    title_override = None
    title_override_next = None
    while start is not None and start < len(grid):
        header_cells = [grid[start][c] for c in block]
        data_start = start + 1
        header_rows = 1
        # Two-row header: a sparse group row over a full text row, numbers below.
        nxt = next((r for r in range(start + 1, len(grid)) if any(grid[r][c] != "" for c in block)), None)
        sub_cells = [grid[nxt][c] for c in block] if nxt is not None else []
        if (nxt is not None and len(block) > 1 and header_cells[0] and not any(header_cells[1:])
                and _is_text_row(sub_cells) and len(_filled(sub_cells)) >= 2):
            # A one-cell title above the table ('CRM Software', 'Breakdown by countries'):
            # it names the table; the row below is the real header.
            title_override = title_override or header_cells[0].strip()
            log.append({"code": "table_title", "rows": [numbers[start]], "message":
                        f"Row {numbers[start]} gives the table in columns {column_letter(block[0])}–"
                        f"{column_letter(block[-1])} its title ('{header_cells[0].strip()}'); "
                        f"the header is row {numbers[nxt]}."})
            start = nxt
            header_cells = sub_cells
            data_start = start + 1
            nxt = next((r for r in range(start + 1, len(grid)) if any(grid[r][c] != "" for c in block)), None)
        if nxt is not None and _is_sub_header([grid[nxt][c] for c in block]):
            after = [grid[r] for r in range(nxt + 1, min(len(grid), nxt + 1 + TYPE_SCAN))]
            sub = [grid[nxt][c] for c in block]
            gaps = len(_filled(header_cells)) < len(_filled(sub)) or (sub[0] == "" and "" in header_cells)
            if (gaps and _numeric_columns(after, block)
                    and _is_text_row(header_cells)):
                group, combined = "", []
                for top, bottom in zip(header_cells, sub):
                    group = top or group
                    combined.append(f"{group} {bottom}".strip() if group and bottom and group != bottom
                                    else (bottom or group))
                header_cells = combined
                data_start = nxt + 1
                header_rows = 2
                log.append({"code": "multi_row_header", "rows": [numbers[start], numbers[nxt]], "message":
                            f"Rows {numbers[start]}–{numbers[nxt]} form one two-row header "
                            f"(group labels on top); names were combined, e.g. '{combined[-1]}'."})
        normalized_header = [h.strip().lower() for h in header_cells]
        records, record_numbers, embedded = [], [], []
        separators, pending_blank = 0, 0
        next_start = None
        numeric = None
        r = data_start
        while r < len(grid):
            cells = [grid[r][c] for c in block]
            if not any(cells):
                pending_blank += 1
                r += 1
                continue
            if [c.strip().lower() for c in cells] == normalized_header:
                embedded.append(numbers[r])
                r += 1
                continue
            if numeric is None and len(records) >= 3:
                numeric = _numeric_columns(records, range(len(block)))
            if pending_blank and records and numeric:
                # After an empty separator: a new header (optionally under a one-cell title)?
                title, candidate = None, r
                if len(_filled(cells)) == 1 and len(block) > 1:
                    following = next((k for k in range(r + 1, len(grid)) if any(grid[k][c] for c in block)), None)
                    if following is not None and _is_text_row([grid[following][c] for c in block]):
                        title, candidate = _filled(cells)[0], following
                cand_cells = [grid[candidate][c] for c in block]
                below = [[grid[k][c] for c in block] for k in range(candidate + 1, min(len(grid), candidate + 6))]
                if (_is_text_row(cand_cells) and len(_filled(cand_cells)) >= 2
                        and any(i in numeric and cand_cells[i] and any(is_number(row[i]) for row in below)
                                for i in range(len(block)))):
                    next_start = candidate
                    separators += pending_blank
                    title_override_next = title
                    break
            if pending_blank and records:
                separators += pending_blank
            pending_blank = 0
            records.append(cells)
            record_numbers.append(numbers[r])
            r += 1
        letters = [column_letter(c) for c in block]
        title = title_override or _section_title(grid, machine, block, header_cells, titles, len(out))
        if records:
            if embedded:
                log.append({"code": "embedded_headers", "rows": embedded, "message":
                            f"{len(embedded)} row(s) repeat the header of '{title}' inside the data (file row(s) "
                            f"{', '.join(map(str, embedded[:8]))}); they are not records and are left out."})
            out.append({
                "title": title,
                "header": header_cells,
                "letters": letters,
                "columns": list(block),
                "header_row": numbers[start] if header_rows == 1 else numbers[data_start - 1],
                "header_rows": header_rows,
                "rows": records,
                "row_numbers": record_numbers,
                "separator_rows": separators,
                "padding_rows": pending_blank if next_start is None else 0,
                "embedded_headers": embedded,
                "range": f"{letters[0]}:{letters[-1]}",
            })
        if next_start is None:
            break
        start = next_start
        title_override = title_override_next
    return out
