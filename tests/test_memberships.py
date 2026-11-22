"""C11: the master country list, membership lists, the yearly check in admin and conference matrices."""

import io
import zipfile
from collections.abc import Awaitable, Callable
from datetime import date

import httpx
import pytest

from app.content.importer import ImportFileError
from app.content.matching import seed_index
from app.content.matrices import KnownCommittee, parse_matrix, read_csv, read_xlsx
from app.content.seed.countries import all_countries, un_member_codes
from app.content.seed.memberships import COMMITTEE_LISTS, LISTS
from app.main import app
from app.modules.admin_content import memberships
from app.modules.catalog.router import clear_cache
from tests.test_student_auth import auth, signed_up_and_verified

AdminClient = Callable[[str], Awaitable[httpx.AsyncClient]]
SEED_LISTS = {item["slug"]: item for item in LISTS}


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


# --- The master list and the seeded membership --------------------------------------------------------


def test_master_list_is_193_members_and_2_observers_with_iso_codes() -> None:
    rows = all_countries()
    assert len(rows) == 195 and len(un_member_codes()) == 193
    observers = {row["name"] for row in rows if not row["is_un_member"]}
    assert observers == {"Holy See", "State of Palestine"}
    assert len({row["code"] for row in rows}) == 195 and len({row["iso3"] for row in rows}) == 195
    assert all(len(str(row["code"])) == 2 and len(str(row["iso3"])) == 3 for row in rows)


def test_membership_counts_match_the_official_sizes() -> None:
    counts = {slug: len(item["members"]) for slug, item in SEED_LISTS.items()}
    assert counts == {
        "un-members": 193,
        "unsc": 15,
        "ecosoc": 54,
        "unhrc": 47,
        "p5": 5,
        "g20": 19,
        "g7": 7,
        "brics": 10,
        "asean": 11,
        "sco": 10,
        "saarc": 8,
        "au": 54,
        "eu": 27,
        "nato": 32,
        "commonwealth": 56,
        "arab-league": 22,
    }
    for item in LISTS:
        assert len(set(item["members"])) == len(item["members"]), f"{item['slug']} lists a country twice"


def test_unsc_2026_is_the_p5_plus_the_ten_elected_members() -> None:
    unsc = set(SEED_LISTS["unsc"]["members"])
    assert set(SEED_LISTS["p5"]["members"]) <= unsc
    assert unsc - {"CN", "FR", "RU", "GB", "US"} == {
        "DK",
        "GR",
        "PK",
        "PA",
        "SO",
        "BH",
        "CO",
        "CD",
        "LV",
        "LR",
    }
    assert set(SEED_LISTS["brics"]["members"]) == {"BR", "RU", "IN", "CN", "ZA", "EG", "ET", "ID", "IR", "AE"}


def test_every_member_resolves_to_a_country_in_the_master_list() -> None:
    known = {str(row["code"]) for row in all_countries()}
    for item in LISTS:
        missing = set(item["members"]) - known
        assert not missing, f"{item['slug']}: {missing}"
        assert item["source_url"].startswith("http"), item["slug"]
    assert set(COMMITTEE_LISTS.values()) <= set(SEED_LISTS)


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("Viet Nam", "vn"),
        ("Vietnam", "vn"),
        ("VNM", "vn"),
        ("vn", "vn"),
        ("Türkiye", "tr"),
        ("Turkey", "tr"),
        ("Turkiye", "tr"),
        ("Côte d’Ivoire", "ci"),
        ("Cote d'Ivoire", "ci"),
        ("Ivory Coast", "ci"),
        ("Czechia", "cz"),
        ("Czech Republic", "cz"),
        ("Eswatini", "sz"),
        ("Swaziland", "sz"),
        ("North Macedonia", "mk"),
        ("Macedonia", "mk"),
        ("Russian Federation", "ru"),
        ("Iran (Islamic Republic of)", "ir"),
        ("Republic of Korea", "kr"),
        ("The Gambia", "gm"),
        ("Gambia, The", "gm"),
        ("St Kitts and Nevis", "kn"),
        ("Republic of Kenya", "ke"),
        ("United States of America", "us"),
        ("UK", "gb"),
        ("Palestine", "ps"),
        ("Holy See", "va"),
        ("  india  ", "in"),
    ],
)
def test_countries_are_matched_by_code_whatever_the_spelling(text: str, code: str) -> None:
    assert seed_index().resolve(text) == code


@pytest.mark.parametrize("text", ["Korea", "Narnia", "", "ZZ", "Sahrawi Arab Democratic Republic"])
def test_unknown_names_do_not_match(text: str) -> None:
    assert seed_index().resolve(text) is None


# --- What the app reads ---------------------------------------------------------------------------------


@pytest.mark.usefixtures("seeded")
async def test_catalog_seats_committees_from_their_membership_lists() -> None:
    async with _client() as client:
        catalog = (await client.get("/v1/catalog")).json()
    committees = {item["slug"]: item for item in catalog["committees"]}
    unsc = committees["unsc"]
    assert unsc["seat_rule"] == "selected" and unsc["membership_list"] == "unsc"
    assert set(unsc["seats"]) == {code.lower() for code in SEED_LISTS["unsc"]["members"]}
    assert len(committees["brics"]["seats"]) == 10
    assert len(committees["ecosoc"]["seats"]) == 54 and len(committees["unhrc"]["seats"]) == 47
    assert committees["unga"]["seat_rule"] == "all_un_members"
    # Indian committees seat roles, not countries.
    lok_sabha = committees["lok-sabha"]
    assert lok_sabha["seat_type"] == "portfolio" and "Prime Minister" in lok_sabha["roles"]
    assert committees["rajya-sabha"]["roles"] and committees["icj"]["roles"]
    assert {"historical-unsc", "crisis", "press", "icj", "asean", "saarc", "sco"} <= set(committees)

    countries = {item["code"]: item for item in catalog["countries"]}
    assert countries["in"]["iso3"] == "IND"
    assert {"BRICS", "G20", "SCO", "SAARC", "Commonwealth"} <= set(countries["in"]["groupings"])
    assert "Vietnam" in countries["vn"]["aliases"]
    lists = {item["slug"]: item for item in catalog["membership_lists"]}
    assert lists["unsc"]["count"] == 15 and lists["unsc"]["last_checked"] == "2026-11-22"
    assert catalog["updated_at"]


# --- Admin: source, last check and the yearly flag ------------------------------------------------------


@pytest.mark.usefixtures("seeded")
async def test_admin_shows_source_and_flags_lists_that_need_checking(
    admin_client: AdminClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor = await admin_client("content_manager")
    monkeypatch.setattr(memberships, "today", lambda: date(2026, 12, 1))
    page = (await editor.get("/admin/api/memberships")).json()
    items = {item["slug"]: item for item in page["items"]}
    assert items["unsc"]["source_url"].startswith("https://")
    assert items["unsc"]["last_checked"] == "2026-11-22"
    assert items["unsc"]["committees"] == ["UNSC"] and items["unsc"]["member_count"] == 15
    # Seeded from a secondary source: flagged until someone confirms it on the official page.
    assert items["unsc"]["due"] and items["eu"]["due"] is False
    assert page["due_count"] == sum(1 for item in LISTS if item["needs_check"])

    confirmed = await editor.post("/admin/api/memberships/unsc/confirm", json={})
    assert confirmed.status_code == 200 and confirmed.json()["due"] is False
    assert confirmed.json()["last_checked"] == "2026-12-01"

    # From January, the bodies that change on 1 January need checking again; groups don't.
    monkeypatch.setattr(memberships, "today", lambda: date(2027, 1, 3))
    items = {item["slug"]: item for item in (await editor.get("/admin/api/memberships")).json()["items"]}
    assert items["unsc"]["due"] and "1 January" in items["unsc"]["due_reason"]
    assert items["eu"]["due"] is False and items["nato"]["due"] is False
    # A group is flagged once its last check is a year old.
    monkeypatch.setattr(memberships, "today", lambda: date(2027, 11, 22))
    items = {item["slug"]: item for item in (await editor.get("/admin/api/memberships")).json()["items"]}
    assert items["eu"]["due"] and items["eu"]["due_reason"] == "Not checked for a year."


@pytest.mark.usefixtures("seeded")
async def test_admin_edits_members_by_name_or_code_and_the_app_sees_it(admin_client: AdminClient) -> None:
    editor = await admin_client("content_manager")
    analyst = await admin_client("analyst")
    members = [*SEED_LISTS["brics"]["members"], "Kingdom of Saudi Arabia"]
    assert (await analyst.put("/admin/api/memberships/brics", json={"members": members})).status_code == 403

    unknown = await editor.put("/admin/api/memberships/brics", json={"members": [*members, "Narnia"]})
    assert unknown.status_code == 409 and "Narnia" in unknown.json()["detail"]

    saved = await editor.put(
        "/admin/api/memberships/brics",
        json={"members": [*members, "Viet Nam", "VNM"], "notes": "Saudi Arabia confirmed."},
    )
    assert saved.status_code == 200
    assert saved.json()["member_count"] == 12 and "sa" in saved.json()["members"]
    assert saved.json()["needs_check"] is False and saved.json()["notes"] == "Saudi Arabia confirmed."

    clear_cache()
    async with _client() as client:
        catalog = (await client.get("/v1/catalog")).json()
    brics = next(item for item in catalog["committees"] if item["slug"] == "brics")
    assert len(brics["seats"]) == 12
    saudi = next(item for item in catalog["countries"] if item["code"] == "sa")
    assert "BRICS" in saudi["groupings"]
    assert (await editor.post("/admin/api/memberships/nope/confirm", json={})).status_code == 404


# --- Conference matrices --------------------------------------------------------------------------------

COMMITTEES = [
    KnownCommittee("unsc", "UNSC", "UN Security Council", True),
    KnownCommittee("lok-sabha", "Lok Sabha", "Lok Sabha", False),
]

MATRIX_CSV = """Committee,Country or portfolio,Seats
UNSC,Viet Nam,1
,Türkiye,2
,Narnia,1
UNSC,Turkey,1
Lok Sabha,Prime Minister,1
Chennai Crisis Cabinet,Defence Minister,
UNHRC,Ivory Coast,two
"""


def test_matrix_rows_match_countries_by_code_and_report_the_rest() -> None:
    result = parse_matrix(read_csv(MATRIX_CSV.encode()), seed_index(), COMMITTEES)
    by_seat = {(row["committee"], row["seat"]): row for row in result.rows}
    viet = by_seat[("UNSC", "Viet Nam")]
    assert viet["country_code"] == "vn" and viet["committee_slug"] == "unsc" and viet["kind"] == "country"
    # The blank committee cell repeats the one above; "Turkey" and "Türkiye" are the same seat.
    assert by_seat[("UNSC", "Türkiye")]["seats"] == 3
    assert by_seat[("Lok Sabha", "Prime Minister")]["kind"] == "portfolio"
    assert by_seat[("Chennai Crisis Cabinet", "Defence Minister")]["seats"] == 1
    assert by_seat[("UNSC", "Narnia")]["kind"] == "portfolio"
    reasons = {item["seat"]: item["reason"] for item in result.unmatched}
    assert set(reasons) == {"Narnia", "Turkey", "Defence Minister", "Ivory Coast"}
    assert "Not a country we know" in reasons["Narnia"] and "twice" in reasons["Turkey"]
    assert "whole number" in reasons["Ivory Coast"]
    assert "Prime Minister" not in reasons  # a role in a role committee is expected, not a problem
    assert result.seat_total == 7


def _xlsx(rows: list[list[str]]) -> bytes:
    """A minimal workbook with inline strings, like the ones spreadsheet apps write."""

    def cell(ref: str, value: str) -> str:
        if value.isdigit():
            return f'<c r="{ref}"><v>{value}</v></c>'
        return f'<c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c>'

    body = "".join(
        f'<row r="{index}">'
        + "".join(cell(f"{'ABC'[column]}{index}", value) for column, value in enumerate(row))
        + "</row>"
        for index, row in enumerate(rows, start=1)
    )
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>'
            '<sheet name="Matrix" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
        )
        archive.writestr(
            "xl/worksheets/sheet1.xml", f'<worksheet xmlns="{main}"><sheetData>{body}</sheetData></worksheet>'
        )
    return buffer.getvalue()


def test_xlsx_matrices_are_read() -> None:
    raw = _xlsx(
        [["Committee", "Country", "Seats"], ["UNSC", "Czech Republic", "2"], ["UNSC", "Swaziland", "1"]]
    )
    assert read_xlsx(raw)[1] == ["UNSC", "Czech Republic", "2"]
    result = parse_matrix(read_xlsx(raw), seed_index(), COMMITTEES)
    assert [(row["country_code"], row["seats"]) for row in result.rows] == [("cz", 2), ("sz", 1)]
    with pytest.raises(ImportFileError, match="xlsx"):
        read_xlsx(b"not a zip")


@pytest.mark.usefixtures("seeded")
async def test_matrix_upload_is_stored_and_readable_by_events(admin_client: AdminClient) -> None:
    editor = await admin_client("content_manager")
    name = "Chennai Youth Conclave 2026"
    uploaded = await editor.post(
        "/admin/api/matrices",
        data={"name": name},
        files={"file": ("matrix.csv", MATRIX_CSV.encode(), "text/csv")},
    )
    assert uploaded.status_code == 201, uploaded.text
    body = uploaded.json()
    assert body["slug"] == "chennai-youth-conclave-2026" and body["unmatched_count"] == 4
    assert body["committee_count"] == 3 and body["seat_total"] == 7
    assert (await editor.get("/admin/api/matrices")).json()[0]["name"] == name

    # Uploading again under the same name replaces it.
    again = await editor.post(
        "/admin/api/matrices",
        data={"name": name},
        files={"file": ("matrix.xlsx", _xlsx([["Committee", "Country", "Seats"], ["DISEC", "India", "1"]]))},
    )
    assert again.status_code == 201 and again.json()["id"] == body["id"] and again.json()["row_count"] == 1
    bad = await editor.post(
        "/admin/api/matrices", data={"name": "Bad"}, files={"file": ("matrix.pdf", b"%PDF")}
    )
    assert bad.status_code == 422

    async with _client() as client:
        assert (await client.get(f"/v1/matrices/{body['slug']}")).status_code == 401
        headers = auth(await signed_up_and_verified(client))
        read = await client.get(f"/v1/matrices/{body['slug']}", headers=headers)
        assert read.status_code == 200
        assert read.json()["rows"] == [
            {
                "committee": "DISEC",
                "committee_slug": "disec",
                "seat": "India",
                "country_code": "in",
                "kind": "country",
                "seats": 1,
            }
        ]
        assert (await client.get("/v1/matrices/nope", headers=headers)).status_code == 404

    assert (await editor.delete(f"/admin/api/matrices/{body['id']}")).status_code == 204
    assert (await editor.get("/admin/api/matrices")).json() == []
