"""Read a conference's country matrix (C11-4): a spreadsheet of committee, country or portfolio, and seats.

Accepts .csv and .xlsx. Columns are found by their headings ("Committee", "Country" / "Portfolio",
"Seats"); without headings the first three columns are used in that order. A blank committee cell repeats
the one above (matrices often merge those cells). Countries are matched by ISO code through every known
spelling; anything else is kept as a portfolio and reported, so the founder can fix a misspelt country.
"""

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field
from typing import Any
from xml.etree import ElementTree

from app.content.importer import ImportFileError
from app.content.matching import CountryIndex, normalise

MAX_ROWS = 5000

COMMITTEE_HEADINGS = {"committee", "committee name", "council", "body", "organ"}
SEAT_HEADINGS = {
    "country",
    "country or portfolio",
    "country portfolio",
    "portfolio",
    "delegation",
    "role",
    "allocation",
    "member",
}
COUNT_HEADINGS = {"seats", "seat count", "seat", "no of seats", "number of seats", "delegates", "count"}

_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


@dataclass
class KnownCommittee:
    slug: str
    abbr: str
    name: str
    seats_countries: bool


@dataclass
class MatrixResult:
    rows: list[dict[str, Any]] = field(default_factory=list)
    unmatched: list[dict[str, Any]] = field(default_factory=list)

    @property
    def seat_total(self) -> int:
        return sum(int(row["seats"]) for row in self.rows)


def _column(letters: str) -> int:
    index = 0
    for char in letters:
        index = index * 26 + (ord(char) - 64)
    return index - 1


def read_xlsx(raw: bytes) -> list[list[str]]:
    """The first worksheet as rows of text (no third-party reader needed for this simple shape)."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
        names = set(archive.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            # Admin-uploaded files only; expat refuses entity expansion attacks.
            root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))  # noqa: S314
            shared = ["".join(node.itertext()) for node in root.findall("m:si", _NS)]
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))  # noqa: S314
        first = workbook.find("m:sheets/m:sheet", _NS)
        rels = ElementTree.fromstring(archive.read("xl/_rels/workbook.xml.rels"))  # noqa: S314
        target = "worksheets/sheet1.xml"
        if first is not None:
            for rel in rels:
                if rel.get("Id") == first.get(_REL_NS):
                    target = str(rel.get("Target", target)).lstrip("/").removeprefix("xl/")
        sheet = ElementTree.fromstring(archive.read(f"xl/{target}"))  # noqa: S314
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as error:
        raise ImportFileError(
            "This isn’t a readable .xlsx file. Save it again from Excel or as .csv."
        ) from error
    rows: list[list[str]] = []
    for row in sheet.iterfind("m:sheetData/m:row", _NS):
        cells: dict[int, str] = {}
        for position, cell in enumerate(row.iterfind("m:c", _NS)):
            ref = re.match(r"[A-Z]+", cell.get("r", ""))
            column = _column(ref.group(0)) if ref else position
            kind = cell.get("t")
            if kind == "inlineStr":
                inline = cell.find("m:is", _NS)
                value = "".join(inline.itertext()) if inline is not None else ""
            else:
                node = cell.find("m:v", _NS)
                value = (node.text or "") if node is not None else ""
                if kind == "s" and value.isdigit() and int(value) < len(shared):
                    value = shared[int(value)]
            cells[column] = value.strip()
        if cells:
            rows.append([cells.get(index, "") for index in range(max(cells) + 1)])
        if len(rows) > MAX_ROWS:
            break
    return rows


def read_csv(raw: bytes) -> list[list[str]]:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    dialect: type[csv.Dialect] | csv.Dialect = csv.excel
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        pass
    return [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text), dialect)]


def read_table(filename: str, raw: bytes) -> list[list[str]]:
    name = filename.lower()
    if name.endswith(".xlsx"):
        return read_xlsx(raw)
    if name.endswith(".csv") or name.endswith(".txt"):
        return read_csv(raw)
    raise ImportFileError(
        "Upload the matrix as .xlsx or .csv (columns: committee, country or portfolio, seats)."
    )


def _columns(header: list[str]) -> tuple[int, int, int | None] | None:
    keys = [normalise(cell) for cell in header]

    def find(options: set[str]) -> int | None:
        return next((index for index, key in enumerate(keys) if key in options), None)

    committee, seat, count = find(COMMITTEE_HEADINGS), find(SEAT_HEADINGS), find(COUNT_HEADINGS)
    if committee is None or seat is None:
        return None
    return committee, seat, count


def _seat_count(text: str) -> int | None:
    if not text:
        return 1
    try:
        number = float(text)
    except ValueError:
        return None
    return int(number) if number.is_integer() and 1 <= number <= 50 else None


def parse_matrix(
    table: list[list[str]], countries: CountryIndex, committees: list[KnownCommittee]
) -> MatrixResult:
    rows = [row for row in table if any(cell.strip() for cell in row)]
    if not rows:
        raise ImportFileError("The file is empty.")
    columns = _columns(rows[0])
    if columns is None:
        if len(rows[0]) < 2:
            raise ImportFileError("The matrix needs columns: committee, country or portfolio, seats.")
        columns, start = (0, 1, 2 if len(rows[0]) > 2 else None), 0
    else:
        start = 1
    committee_col, seat_col, count_col = columns
    by_key: dict[str, KnownCommittee] = {}
    for committee in committees:
        for key in (committee.slug, committee.abbr, committee.name):
            by_key.setdefault(normalise(key), committee)

    result = MatrixResult()
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    current = ""
    for number, row in enumerate(rows[start : start + MAX_ROWS], start=start + 1):

        def cell(index: int | None, row: list[str] = row) -> str:
            return row[index].strip() if index is not None and index < len(row) else ""

        current = cell(committee_col) or current
        seat = cell(seat_col)
        if not seat:
            continue
        problem = {"row": number, "committee": current, "seat": seat}
        if not current:
            result.unmatched.append({**problem, "reason": "No committee given; row skipped."})
            continue
        seats = _seat_count(cell(count_col))
        if seats is None:
            result.unmatched.append(
                {
                    **problem,
                    "reason": f"Seat count “{cell(count_col)}” isn’t a whole number from 1 to 50; skipped.",
                }
            )
            continue
        known = by_key.get(normalise(current))
        code = countries.resolve(seat)
        if code is None and (known is None or known.seats_countries):
            result.unmatched.append(
                {
                    **problem,
                    "reason": "Not a country we know, so it was kept as a portfolio. If it is a country, "
                    "fix the spelling or use its ISO code and upload again.",
                }
            )
        seat_key = (normalise(current), code or normalise(seat))
        if seat_key in seen:
            seen[seat_key]["seats"] += seats
            result.unmatched.append(
                {**problem, "reason": "Listed twice in this committee; seats added together."}
            )
            continue
        entry = {
            "committee": current,
            "committee_slug": known.slug if known else None,
            "seat": countries.names[code] if code else seat,
            "country_code": code,
            "kind": "country" if code else "portfolio",
            "seats": seats,
        }
        seen[seat_key] = entry
        result.rows.append(entry)
    if not result.rows:
        raise ImportFileError("No seats found. Check the columns: committee, country or portfolio, seats.")
    return result
