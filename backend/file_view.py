"""The original uploaded file as a grid, for the full-screen file viewer.

``data_catalog`` keeps every upload byte for byte. This module turns those
bytes into what a spreadsheet shows: one grid per worksheet, cells in their
original rows and columns, values formatted the way the workbook asks
(dates, percentages, currency, thousands separators), formulas next to their
results, merged cells, column widths, row heights and the basic look of a
cell (bold, italic, colours, alignment). Delimited text and JSON files are
one grid.

Nothing here writes anything. The grid of a sheet is kept in a small
in-process cache for a few minutes, so paging, sorting and filtering a large
sheet does not parse the file again for every request.

Limits that are reported to the viewer instead of being hidden:

* workbooks over ``FULL_MODE_BYTES`` are read in streaming mode: values,
  formats, formulas and cell styles are shown; merged cells, column widths
  and row heights are not;
* theme and indexed colours are not resolved (only explicit RGB colours);
* charts, images, comments, conditional formatting and frozen panes are not
  shown.
"""

import io
import re
import threading
import time as clock
from datetime import date, datetime, time, timedelta

from backend import data_catalog, data_pipeline
from backend.guardrails import _redact_value, settings as guard_settings

MAX_PAGE = 500
DEFAULT_PAGE = 100
MAX_VIEW_ROWS = data_catalog.MAX_ROWS + 50
MAX_VIEW_COLUMNS = data_catalog.MAX_COLUMNS
FULL_MODE_BYTES = 3 * 1024 * 1024
CACHE_SECONDS = 300
CACHE_ITEMS = 4
MAX_CELL_CHARS = 2000
MAX_MERGES = 2000

_cache = {}
_cache_lock = threading.Lock()


def _bad(code, message, status=400):
    return data_catalog._bad(code, message, status)


# --------------------------------------------------
# Cell values as a spreadsheet would show them
# --------------------------------------------------

_CURRENCY = re.compile(r"(\[\$([^\]-]*)[^\]]*\]|[$€£¥₹])")
_DECIMALS = re.compile(r"0\.(0+)")


def _decimals(number_format):
    match = _DECIMALS.search(number_format)
    return len(match.group(1)) if match else 0


def format_value(value, number_format="General"):
    """(text, kind) for one cell. kind: n number, d date, b boolean, s text, e empty."""

    if value is None or value == "":
        return "", "e"
    if isinstance(value, bool):
        return ("TRUE" if value else "FALSE"), "b"
    if isinstance(value, datetime):
        text = value.isoformat(sep=" ", timespec="seconds") if value.time() != time(0) else value.date().isoformat()
        return text, "d"
    if isinstance(value, date):
        return value.isoformat(), "d"
    if isinstance(value, time):
        return value.isoformat(timespec="seconds"), "d"
    if isinstance(value, timedelta):
        return str(value), "d"
    if isinstance(value, (int, float)):
        fmt = (number_format or "General").split(";")[0]
        try:
            if "%" in fmt:
                return f"{value * 100:,.{_decimals(fmt)}f}%", "n"
            symbol = _CURRENCY.search(fmt)
            if symbol:
                sign = (symbol.group(2) if symbol.group(2) is not None else symbol.group(1)).strip()
                places = _decimals(fmt)
                text = f"{abs(value):,.{places}f}"
                return f"{'-' if value < 0 else ''}{sign}{text}", "n"
            if "#,##" in fmt or "0.0" in fmt:
                places = _decimals(fmt)
                return (f"{value:,.{places}f}" if "," in fmt else f"{value:.{places}f}"), "n"
        except (ValueError, OverflowError):
            pass
        if isinstance(value, float):
            if value.is_integer() and abs(value) < 1e15:
                return str(int(value)), "n"
            return repr(round(value, 10)), "n"
        return str(value), "n"
    text = str(value)
    if len(text) > MAX_CELL_CHARS:
        text = text[:MAX_CELL_CHARS] + "…"
    return text, "s"


def _rgb(color):
    """'#RRGGBB' for an explicit RGB colour, else None (theme / indexed colours are not resolved)."""

    value = getattr(color, "rgb", None) if color is not None else None
    if not isinstance(value, str) or len(value) not in (6, 8):
        return None
    value = value[-6:]
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", value):
        return None
    return f"#{value.upper()}"


def _style_of(cell):
    """The look of a cell worth keeping: bold, italic, colours, alignment, wrap."""

    style = {}
    font = getattr(cell, "font", None)
    if font is not None:
        if font.b:
            style["b"] = 1
        if font.i:
            style["i"] = 1
        if font.u:
            style["u"] = 1
        colour = _rgb(font.color)
        if colour and colour != "#000000":
            style["fg"] = colour
    fill = getattr(cell, "fill", None)
    if fill is not None and getattr(fill, "fill_type", None) == "solid":
        colour = _rgb(fill.fgColor)
        if colour and colour != "#000000":
            style["bg"] = colour
    alignment = getattr(cell, "alignment", None)
    if alignment is not None:
        if alignment.horizontal in ("left", "center", "right"):
            style["al"] = alignment.horizontal
        if alignment.wrap_text:
            style["wr"] = 1
    border = getattr(cell, "border", None)
    if border is not None and any(getattr(getattr(border, side, None), "style", None)
                                  for side in ("left", "right", "top", "bottom")):
        style["bd"] = 1
    return style


# --------------------------------------------------
# Reading a file into grids
# --------------------------------------------------

def _trim(rows):
    """Drop rows and columns that are empty after the last value (structure inside is kept)."""

    def empty(cell):
        return cell == "" or (isinstance(cell, dict) and cell.get("v", "") == "" and not cell.get("f"))

    while rows and all(empty(cell) for cell in rows[-1]):
        rows.pop()
    width = 0
    for row in rows:
        for index in range(len(row) - 1, -1, -1):
            if not empty(row[index]):
                width = max(width, index + 1)
                break
    for row in rows:
        del row[width:]
    return width


def _text_of(cell):
    return cell if isinstance(cell, str) else cell.get("v", "")


def _header_index(rows):
    """Index of the header row: the first row with values, after any title lines."""

    filled = [(index, [_text_of(cell) for cell in row]) for index, row in enumerate(rows[:200])]
    filled = [(index, cells) for index, cells in filled if any(cell != "" for cell in cells)]
    if not filled:
        return 0
    skip = data_catalog._title_rows([cells for _, cells in filled])
    return filled[min(skip, len(filled) - 1)][0]


def _text_sheets(filename, content):
    raw = data_catalog._read_file(filename, content)
    rows = [[str(cell) if not isinstance(cell, str) else cell for cell in row] for row in raw["rows"][:MAX_VIEW_ROWS]]
    truncated = len(raw["rows"]) > MAX_VIEW_ROWS
    width = _trim(rows)
    return {
        "names": ["Data"],
        "sheets": {"Data": {"rows": rows, "width": width, "widths": None, "heights": {}, "merges": [],
                            "styles": [], "header": _header_index(rows), "truncated": truncated}},
        "mode": "text",
        "delimiter": raw.get("delimiter"),
    }


def _workbook_sheets(content, only=None):
    try:
        from openpyxl import load_workbook
        from openpyxl.utils import get_column_letter
    except ImportError as error:  # pragma: no cover - dependency missing
        raise _bad("unsupported", "Excel support is not installed on the server (openpyxl).", 500) from error
    data_catalog._check_unpacked_size(content)
    full = len(content) <= FULL_MODE_BYTES
    try:
        values_book = load_workbook(io.BytesIO(content), read_only=not full, data_only=True)
        formula_book = load_workbook(io.BytesIO(content), read_only=not full, data_only=False)
    except Exception as error:  # noqa: BLE001 - any corrupt workbook
        raise _bad("bad_file", "The Excel file could not be read.") from error
    try:
        names = list(values_book.sheetnames)
        sheets = {}
        for name in names:
            if only is not None and name not in only:
                continue
            values_sheet, formula_sheet = values_book[name], formula_book[name]
            if not hasattr(values_sheet, "iter_rows"):  # chart sheets
                sheets[name] = {"rows": [], "width": 0, "widths": None, "heights": {}, "merges": [],
                                "styles": [], "header": 0, "truncated": False}
                continue
            style_index, styles, rows = {}, [], []
            truncated = False
            # Never ask for more rows or columns than the sheet has: a normal
            # (not streamed) worksheet would create every empty cell asked for.
            last_row = min(MAX_VIEW_ROWS + 1, values_sheet.max_row or MAX_VIEW_ROWS + 1)
            last_column = min(MAX_VIEW_COLUMNS, values_sheet.max_column or MAX_VIEW_COLUMNS)
            pairs = zip(values_sheet.iter_rows(max_row=last_row, max_col=last_column),
                        formula_sheet.iter_rows(max_row=last_row, max_col=last_column))
            for value_row, formula_row in pairs:
                if len(rows) >= MAX_VIEW_ROWS:
                    truncated = True
                    break
                out = []
                for value_cell, formula_cell in zip(value_row, formula_row):
                    raw_formula = formula_cell.value
                    formula = raw_formula if isinstance(raw_formula, str) and raw_formula.startswith("=") else None
                    shown = value_cell.value
                    if formula is None and shown is None:
                        shown = raw_formula
                    text, kind = format_value(shown, getattr(value_cell, "number_format", None) or "General")
                    style = _style_of(formula_cell) if getattr(formula_cell, "has_style", True) else {}
                    if not formula and not style and kind in ("s", "e"):
                        out.append(text)
                        continue
                    cell = {"v": text, "t": kind}
                    if formula:
                        cell["f"] = formula[:500]
                    if style:
                        key = tuple(sorted(style.items()))
                        if key not in style_index:
                            style_index[key] = len(styles)
                            styles.append(style)
                        cell["s"] = style_index[key]
                    out.append(cell)
                rows.append(out)
            width = _trim(rows)
            widths, heights, merges = None, {}, []
            if full:
                widths = []
                for index in range(1, width + 1):
                    dimension = formula_sheet.column_dimensions.get(get_column_letter(index))
                    chars = getattr(dimension, "width", None) if dimension is not None else None
                    widths.append(max(40, min(600, round(chars * 7 + 5))) if chars else None)
                if not any(widths):
                    widths = None
                for number, dimension in formula_sheet.row_dimensions.items():
                    if dimension.height and number <= len(rows):
                        heights[number - 1] = max(16, min(400, round(dimension.height * 4 / 3)))
                for merged in list(formula_sheet.merged_cells.ranges)[:MAX_MERGES]:
                    if merged.min_row <= len(rows) and merged.min_col <= width:
                        merges.append((merged.min_row - 1, merged.min_col - 1,
                                       min(merged.max_row, len(rows)) - merged.min_row + 1,
                                       min(merged.max_col, width) - merged.min_col + 1))
            sheets[name] = {"rows": rows, "width": width, "widths": widths, "heights": heights,
                            "merges": merges, "styles": styles, "header": _header_index(rows),
                            "truncated": truncated}
        return {"names": names, "sheets": sheets, "mode": "full" if full else "streamed", "delimiter": None}
    finally:
        values_book.close()
        formula_book.close()


def load(file_id, filename, fmt, content_loader, only=None):
    """Grids of a stored original, cached briefly. ``content_loader`` returns the bytes (or None)."""

    key = (str(file_id), tuple(sorted(only)) if only else None)
    now = clock.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1]
    content = content_loader()
    if content is None:
        raise _bad("original_missing", "No original file is stored for this dataset (it was imported before "
                                       "originals were kept).", 404)
    if fmt == "xlsx" or (not fmt and data_pipeline.sniff(content) == "xlsx"):
        book = _workbook_sheets(content, only)
    else:
        book = _text_sheets(filename, content)
    book["bytes"] = len(content)
    with _cache_lock:
        _cache[key] = (now, book)
        while len(_cache) > CACHE_ITEMS:
            _cache.pop(min(_cache, key=lambda k: _cache[k][0]))
    return book


def forget(file_id=None):
    """Drop cached grids (after a dataset is replaced or deleted)."""

    with _cache_lock:
        if file_id is None:
            _cache.clear()
        else:
            for key in [k for k in _cache if k[0] == str(file_id)]:
                _cache.pop(key, None)


# --------------------------------------------------
# One page of one sheet
# --------------------------------------------------

_NUMBER = re.compile(r"^-?[\d,]*\.?\d+%?$")


def _sort_key(text):
    cleaned = text.replace(",", "").rstrip("%").lstrip("$€£¥₹")
    if text and _NUMBER.match(text.lstrip("$€£¥₹")):
        try:
            return (0, float(cleaned), "")
        except ValueError:
            pass
    return (1, 0.0, text.lower())


def _letter(index):
    letters = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(65 + rest) + letters
    return letters


def _mask_row(row, names):
    out = []
    for index, cell in enumerate(row):
        name = names[index] if index < len(names) else None
        if isinstance(cell, str):
            out.append(_redact_value(name, cell) if cell else cell)
        elif cell.get("v"):
            out.append({**cell, "v": _redact_value(name, cell["v"])})
        else:
            out.append(cell)
    return out


def page(book, sheet=None, page_number=1, size=DEFAULT_PAGE, sort=None, descending=False, query=None,
         allowed_sheets=None):
    """One page of a sheet, ready for the viewer. Header and title rows stay on top when sorting or filtering."""

    names = [n for n in book["names"] if allowed_sheets is None or n in allowed_sheets]
    if not names:
        raise _bad("bad_sheet", "No sheet is available.", 404)
    if sheet and sheet not in names:
        raise _bad("bad_sheet", f"Sheet '{sheet}' was not found.", 404)
    current = sheet or names[0]
    data = book["sheets"][current]
    rows, width, header = data["rows"], data["width"], data["header"]
    size = max(1, min(MAX_PAGE, int(size or DEFAULT_PAGE)))

    numbered = list(enumerate(rows))
    top, body = numbered[:header + 1], numbered[header + 1:]
    reordered = False
    needle = (query or "").strip().lower()[:100]
    if needle:
        body = [(n, row) for n, row in body if any(needle in _text_of(cell).lower() for cell in row)]
        reordered = True
    if sort is not None and 0 <= int(sort) < width:
        column = int(sort)
        body.sort(key=lambda item: _sort_key(_text_of(item[1][column]) if column < len(item[1]) else ""),
                  reverse=bool(descending))
        # Empty cells last, whatever the direction.
        body.sort(key=lambda item: (_text_of(item[1][column]) if column < len(item[1]) else "") == "")
        reordered = True

    total = len(body)
    pages = max(1, -(-total // size))
    page_number = max(1, min(pages, int(page_number or 1)))
    start = (page_number - 1) * size
    chunk = body[start:start + size]

    header_names = [data_catalog.snake(_text_of(cell), "") for cell in rows[header]] if rows else []
    mask = guard_settings.redact_pii

    def emit(number, row):
        padded = row + [""] * (width - len(row))
        cells = _mask_row(padded, header_names) if mask and number != header else padded
        out = {"n": number + 1, "cells": cells}
        if number in data["heights"]:
            out["h"] = data["heights"][number]
        return out

    merges = []
    if not reordered:
        first, last = (chunk[0][0], chunk[-1][0]) if chunk else (0, -1)
        for row, column, row_span, column_span in data["merges"]:
            if row <= header or first <= row <= last:
                merges.append({"r": row + 1, "c": column, "rs": row_span, "cs": column_span})

    limitations = []
    if book["mode"] == "streamed":
        limitations.append("This workbook is large, so merged cells, column widths and row heights are not shown.")
    if data["truncated"]:
        limitations.append(f"Only the first {MAX_VIEW_ROWS:,} rows are shown.")
    if reordered and data["merges"]:
        limitations.append("Merged cells are not drawn while the sheet is sorted or filtered.")

    return {
        "sheets": [{"name": n, "rows": len(book["sheets"][n]["rows"]), "columns": book["sheets"][n]["width"]}
                   for n in names if n in book["sheets"]],
        "sheet": current,
        "mode": book["mode"],
        "delimiter": data_catalog.DELIMITER_NAMES.get(book.get("delimiter") or ""),
        "bytes": book.get("bytes"),
        "columns": [{"letter": _letter(i), "width": (data["widths"] or [None] * width)[i]} for i in range(width)],
        "header_row": header + 1 if rows else None,
        "top": [emit(n, row) for n, row in top],
        "rows": [emit(n, row) for n, row in chunk],
        "styles": data["styles"],
        "merges": merges,
        "page": page_number,
        "pages": pages,
        "size": size,
        "total_rows": total,
        "sheet_rows": len(rows),
        "limitations": limitations,
    }
