"""Data card processing: keep the original, detect the real format, track each stage.

Every import through ``data_catalog.import_file`` runs as one *job*:

    uploaded -> validating -> processing -> extracting -> standardizing -> saving -> completed
                                                                                  \\-> failed

* **uploaded**: the file's bytes are stored unchanged in the GridFS bucket
  ``app_dataset_files`` (one copy per distinct content, found by SHA-256).
  Originals are never modified; a replaced dataset keeps the originals of its
  earlier versions. They are removed only with the dataset itself.
* **validating**: the format is read from the bytes (``sniff``), not trusted
  from the file name. A ``.csv`` that is really a workbook, a renamed PDF or a
  picture is refused with a clear message.
* **processing / extracting / standardizing**: read the file, cut out the
  table, infer types, derive numeric twins and the quality report
  (``data_catalog._read_file`` / ``_extract_table`` / ``_standardize``).
* **saving**: name, quota and duplicate checks, then the staged swap into the
  live collection.

Each stage's duration is stored; a failure records the stage, an error code
and the message shown to the person. A failed job can be retried from the
stored original (``POST /api/catalog/jobs/{id}/retry``).

Supported data cards are **tables**: CSV, TSV, TXT (delimited text), Excel
``.xlsx``/``.xlsm`` and JSON / JSON Lines. PDF, Word, images and the old binary
``.xls`` are detected and refused: there is no text recognition (OCR) or
document parsing here, and nothing pretends otherwise.
"""

import hashlib
import io
import time
import uuid
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone

from fastapi import HTTPException
from gridfs import GridFSBucket, NoFile

from backend.db import db

FILES_BUCKET = "app_dataset_files"
files = GridFSBucket(db, bucket_name=FILES_BUCKET)
file_docs = db[f"{FILES_BUCKET}.files"]
import_jobs = db["app_import_jobs"]

STAGES = ("validating", "processing", "extracting", "standardizing", "saving")
STATUSES = ("uploaded", *STAGES, "completed", "failed")
STAGE_LABELS = {
    "uploaded": "Uploaded",
    "validating": "Validating",
    "processing": "Reading the file",
    "extracting": "Extracting the table",
    "standardizing": "Standardizing",
    "saving": "Saving",
    "completed": "Completed",
    "failed": "Failed",
}

MIME = {
    "csv": "text/csv",
    "tsv": "text/tab-separated-values",
    "txt": "text/plain",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "json": "application/json",
    "ndjson": "application/x-ndjson",
}

# What the name says -> which detected kinds are acceptable for it.
_EXPECTED = {
    ".csv": {"text"}, ".tsv": {"text"}, ".txt": {"text"},
    ".xlsx": {"xlsx"}, ".xlsm": {"xlsx"},
    ".json": {"json"}, ".jsonl": {"json", "text"}, ".ndjson": {"json", "text"},
}
_FORMAT_OF_SUFFIX = {
    ".csv": "csv", ".tsv": "tsv", ".txt": "txt", ".xlsx": "xlsx", ".xlsm": "xlsx",
    ".json": "json", ".jsonl": "ndjson", ".ndjson": "ndjson",
}
_KIND_NAMES = {
    "xlsx": "an Excel workbook (.xlsx)",
    "zip": "a ZIP archive",
    "ole": "an old binary Office file (.xls or .doc)",
    "pdf": "a PDF document",
    "image": "an image",
    "binary": "binary data",
    "json": "JSON",
    "text": "plain text",
}
UNSUPPORTED_KINDS = {"pdf", "image", "ole", "zip", "binary"}


def ensure_indexes():
    import_jobs.create_index([("owner", 1), ("created_at", -1)])
    import_jobs.create_index([("dataset", 1), ("created_at", -1)])
    import_jobs.create_index([("status", 1), ("created_at", -1)])
    file_docs.create_index("metadata.sha256")


def _bad(code, message, status=400):
    return HTTPException(status_code=status, detail={"code": code, "message": message})


# --------------------------------------------------
# Format detection (from the bytes)
# --------------------------------------------------

def sniff(content):
    """What the bytes are, whatever the file is called."""

    head = content[:8]
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                names = set(archive.namelist())
        except zipfile.BadZipFile:
            return "binary"
        return "xlsx" if "xl/workbook.xml" in names else "zip"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "ole"
    if head.startswith(b"%PDF"):
        return "pdf"
    if (head.startswith(b"\x89PNG") or head.startswith(b"\xff\xd8\xff") or head.startswith(b"GIF8")
            or (head.startswith(b"RIFF") and content[8:12] == b"WEBP") or head.startswith(b"BM")
            or head[:4] in (b"II*\x00", b"MM\x00*")):
        return "image"
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):  # UTF-16 text (Excel "Unicode text" export)
        text = text_of(content[:4096])
    else:
        sample = content[:4096]
        if b"\x00" in sample:
            return "binary"
        text = sample.decode("utf-8", errors="ignore")
    stripped = text.lstrip("﻿ \t\r\n")
    return "json" if stripped[:1] in ("{", "[") else "text"


def text_of(content):
    """Bytes of a text file as str (UTF-8, UTF-16 with BOM, Windows-1252)."""

    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        return content.decode("utf-16", errors="replace")
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("latin-1", errors="replace")


def detect_format(filename, content):
    """Check that the bytes match the file name. Returns {format, detected, mime}."""

    suffix = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in (filename or "") else ""
    kind = sniff(content)
    if kind in UNSUPPORTED_KINDS:
        if kind in ("pdf", "image"):
            raise _bad("unsupported", f"This file is {_KIND_NAMES[kind]}. Data cards must be tables: "
                                      "CSV, TSV, TXT, Excel (.xlsx) or JSON. Text recognition (OCR) of "
                                      "documents and pictures is not available.")
        if kind == "ole":
            raise _bad("unsupported", "Old binary Office files (.xls) are not supported. "
                                      "Save the file as .xlsx or .csv.")
        raise _bad("unsupported", f"This file is {_KIND_NAMES[kind]}, not a table. "
                                  "Upload a CSV, TSV, TXT, Excel (.xlsx) or JSON file.")
    expected = _EXPECTED.get(suffix)
    if expected is None:
        raise _bad("unsupported", "Upload a CSV, TSV, TXT, Excel (.xlsx) or JSON file.")
    if kind not in expected:
        if kind == "xlsx":
            hint = "Rename it to .xlsx and upload it again."
        elif kind == "json":
            hint = "Rename it to .json and upload it again."
        else:
            hint = "Check that you picked the right file."
        raise _bad("format_mismatch", f"The file is named {suffix} but contains {_KIND_NAMES[kind]}. {hint}")
    fmt = _FORMAT_OF_SUFFIX[suffix]
    return {"format": fmt, "detected": kind, "mime": MIME[fmt]}


# --------------------------------------------------
# Originals
# --------------------------------------------------

def sha256(content):
    return hashlib.sha256(content).hexdigest()


def store_original(filename, content, owner):
    """Store the bytes once (deduplicated by SHA-256). Returns (file_id, sha256)."""

    digest = sha256(content)
    found = file_docs.find_one({"metadata.sha256": digest}, {"_id": 1})
    if found:
        return found["_id"], digest
    file_id = files.upload_from_stream(
        (filename or "upload")[:200],
        io.BytesIO(content),
        metadata={"sha256": digest, "size": len(content), "uploaded_by": owner,
                  "uploaded_at": datetime.now(timezone.utc)},
    )
    return file_id, digest


def read_original(file_id):
    """The stored bytes, or None when the file is gone."""

    try:
        stream = files.open_download_stream(file_id)
    except NoFile:
        return None
    try:
        return stream.read()
    finally:
        stream.close()


def original_info(file_id):
    doc = file_docs.find_one({"_id": file_id}, {"filename": 1, "length": 1, "metadata": 1})
    if not doc:
        return None
    return {"filename": doc.get("filename"), "size": doc.get("length"),
            "sha256": (doc.get("metadata") or {}).get("sha256")}


def release_originals(file_ids, still_used):
    """Delete stored files that ``still_used(file_id)`` says nothing else refers to."""

    removed = 0
    for file_id in {f for f in file_ids if f is not None}:
        if still_used(file_id):
            continue
        try:
            files.delete(file_id)
            removed += 1
        except NoFile:
            pass
    return removed


# --------------------------------------------------
# Jobs
# --------------------------------------------------

def _now():
    return datetime.now(timezone.utc)


class Job:
    """One import run. Stage changes are written as they happen."""

    def __init__(self, doc):
        self.doc = doc
        self.id = doc["_id"]
        self.stage_name = "uploaded"
        self.started = time.perf_counter()

    @classmethod
    def start(cls, *, owner, filename, file_id, sha, size, params, retry_of=None):
        now = _now()
        doc = {
            "_id": uuid.uuid4().hex,
            "owner": owner,
            "filename": (filename or "")[:200],
            "file_id": file_id,
            "sha256": sha,
            "size": size,
            "format": None,
            "dataset": params.get("name"),
            "params": params,
            "status": "uploaded",
            "stages": [],
            "error": None,
            "result": None,
            "attempt": 1,
            "retry_of": retry_of,
            "created_at": now,
            "updated_at": now,
            "finished_at": None,
            "duration_ms": None,
        }
        if retry_of:
            previous = import_jobs.find_one({"_id": retry_of}, {"attempt": 1})
            doc["attempt"] = ((previous or {}).get("attempt") or 1) + 1
        import_jobs.insert_one(doc)
        return cls(doc)

    def set(self, **fields):
        fields["updated_at"] = _now()
        self.doc.update(fields)
        import_jobs.update_one({"_id": self.id}, {"$set": fields})

    @contextmanager
    def stage(self, name):
        if name not in STAGES:
            raise ValueError(f"unknown stage {name}")
        self.stage_name = name
        self.set(status=name)
        began = time.perf_counter()
        yield
        record = {"name": name, "ms": round((time.perf_counter() - began) * 1000, 1)}
        import_jobs.update_one({"_id": self.id}, {"$push": {"stages": record}})
        self.doc["stages"].append(record)

    def _elapsed(self):
        return round((time.perf_counter() - self.started) * 1000, 1)

    def complete(self, dataset, result):
        self.set(status="completed", dataset=dataset, result=result, finished_at=_now(),
                 duration_ms=self._elapsed())

    def fail(self, error):
        """Record why it stopped. ``error`` is an HTTPException or any exception."""

        if isinstance(error, HTTPException):
            detail = error.detail if isinstance(error.detail, dict) else {"message": str(error.detail)}
            code, message, status = detail.get("code") or "error", detail.get("message") or "", error.status_code
        else:
            code, message, status = "internal_error", "The import stopped unexpectedly. Try again.", 500
        self.set(status="failed", finished_at=_now(), duration_ms=self._elapsed(),
                 error={"stage": self.stage_name, "code": code, "message": str(message)[:500], "http_status": status})


def public_job(doc):
    def iso(value):
        if isinstance(value, datetime):
            return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()
        return value

    error = doc.get("error")
    return {
        "id": doc["_id"],
        "owner": doc.get("owner"),
        "dataset": doc.get("dataset"),
        "filename": doc.get("filename"),
        "format": doc.get("format"),
        "size": doc.get("size"),
        "mode": (doc.get("params") or {}).get("mode", "create"),
        "status": doc.get("status"),
        "status_label": STAGE_LABELS.get(doc.get("status"), doc.get("status")),
        "stages": [{"name": s["name"], "label": STAGE_LABELS.get(s["name"], s["name"]), "ms": s.get("ms")}
                   for s in doc.get("stages") or []],
        "error": ({"stage": error.get("stage"), "stage_label": STAGE_LABELS.get(error.get("stage"), error.get("stage")),
                   "code": error.get("code"), "message": error.get("message")} if error else None),
        "rows": (doc.get("result") or {}).get("rows_imported"),
        "attempt": doc.get("attempt") or 1,
        "retry_of": doc.get("retry_of"),
        "has_original": doc.get("file_id") is not None,
        "created_at": iso(doc.get("created_at")),
        "finished_at": iso(doc.get("finished_at")),
        "duration_ms": doc.get("duration_ms"),
        # A failed job can be run again from the stored original, unless it was retried already.
        "retryable": doc.get("status") == "failed" and doc.get("file_id") is not None and not doc.get("retried_by"),
    }
