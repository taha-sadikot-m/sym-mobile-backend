"""Who sits where: the membership of each UN body and group, as checked on 22 November 2026.

Every list records the official page it should be checked against and the date it was last checked. Lists
marked `needs_check` could not be read from the official page that day (the site refused automated reading),
so they were taken from the secondary source named in `notes`, cross-checked against what we knew, and the
founder should confirm them against the official page in admin.

`changes_yearly` lists (UNSC, ECOSOC, UNHRC) change every 1 January, so admin flags them from January until
someone confirms the new year's members. Codes are ISO 3166-1 alpha-2.
"""

from datetime import date
from typing import Any

from app.content.seed.countries import AFRICAN, MEMBERS, un_member_codes

CHECKED = date(2026, 11, 22)

UN_BODY = "un_body"
GROUP = "group"
ALL = "all"

LISTS: list[dict[str, Any]] = [
    {
        "slug": "un-members",
        "abbr": "UN",
        "name": "UN member states (General Assembly, its main committees and open agencies)",
        "kind": ALL,
        "members": sorted(un_member_codes()),
        "source_url": "https://www.un.org/en/about-us/member-states",
        "needs_check": True,
        "changes_yearly": False,
        "notes": "193 member states (unchanged since South Sudan joined in 2011). un.org refused automated "
        "reading on 22 Nov 2026; confirm the count on the page.",
    },
    {
        "slug": "unsc",
        "abbr": "UNSC",
        "name": "UN Security Council (2026)",
        "kind": UN_BODY,
        "members": [
            # Permanent members.
            "CN", "FR", "RU", "GB", "US",
            # Elected for 2025-2026.
            "DK", "GR", "PK", "PA", "SO",
            # Elected for 2026-2027.
            "BH", "CO", "CD", "LV", "LR",
        ],
        "source_url": "https://main.un.org/securitycouncil/en/content/current-members",
        "needs_check": True,
        "changes_yearly": True,
        "notes": "5 permanent + 10 elected. un.org refused automated reading on 22 Nov 2026; checked against "
        "https://en.wikipedia.org/wiki/List_of_members_of_the_United_Nations_Security_Council (terms "
        "ending 2026: Denmark, Greece, Pakistan, Panama, Somalia; ending 2027: Bahrain, Colombia, "
        "DR Congo, Latvia, Liberia). Five seats change on 1 Jan 2027.",
    },
    {
        "slug": "ecosoc",
        "abbr": "ECOSOC",
        "name": "Economic and Social Council (2026)",
        "kind": UN_BODY,
        "members": [
            # Terms ending 2026.
            "KE", "MR", "NG", "SN", "ZM", "JP", "NP", "PK", "PL", "HT", "PY", "SR", "UY",
            "AT", "FR", "DE", "ES", "GB",
            # Terms ending 2027.
            "DZ", "DJ", "CI", "ZA", "TZ", "BD", "SA", "LK", "UZ", "AM", "AZ", "AG", "DO", "MX",
            "CA", "NL", "CH", "US",
            # Terms ending 2028.
            "BI", "TD", "MZ", "SL", "CN", "IN", "LB", "TM", "HR", "RU", "UA", "EC", "PE", "KN",
            "AU", "FI", "NO", "TR",
        ],
        "source_url": "https://ecosoc.un.org/en/about-us/members",
        "needs_check": True,
        "changes_yearly": True,
        "notes": "54 members. un.org refused automated reading on 22 Nov 2026; taken from "
        "https://en.wikipedia.org/wiki/United_Nations_Economic_and_Social_Council (Germany holds "
        "Liechtenstein's seat for 2026, the United States Italy's for 2026–2027). Regional seats "
        "add up (Africa 14, Asia-Pacific 11, Eastern Europe 6, Latin America 10, WEOG 13).",
    },
    {
        "slug": "unhrc",
        "abbr": "UNHRC",
        "name": "UN Human Rights Council (2026)",
        "kind": UN_BODY,
        "members": [
            # Terms ending 2026.
            "BI", "CI", "GH", "MW", "CN", "ID", "JP", "KW", "AL", "BG", "BR", "CU", "DO", "FR", "NL",
            # Terms ending 2027.
            "BJ", "CD", "ET", "GM", "KE", "CY", "MH", "QA", "KR", "TH", "CZ", "MK", "BO", "CO", "MX",
            "IS", "ES", "CH",
            # Terms ending 2028 (elected October 2025).
            "AO", "EG", "MU", "ZA", "IN", "IQ", "PK", "VN", "EE", "SI", "CL", "EC", "IT", "GB",
        ],
        "source_url": "https://www.ohchr.org/en/hr-bodies/hrc/current-members",
        "needs_check": True,
        "changes_yearly": True,
        "notes": "47 members. ohchr.org refused automated reading on 22 Nov 2026; taken from "
        "https://en.wikipedia.org/wiki/United_Nations_Human_Rights_Council. Regional seats add up "
        "(Africa 13, Asia-Pacific 13, Eastern Europe 6, Latin America 8, WEOG 7).",
    },
    {
        "slug": "p5",
        "abbr": "P5",
        "name": "Permanent members of the Security Council",
        "kind": GROUP,
        "members": ["CN", "FR", "RU", "GB", "US"],
        "source_url": "https://www.un.org/en/about-us/un-charter/chapter-5",
        "needs_check": False,
        "changes_yearly": False,
        "notes": "Fixed by Article 23 of the UN Charter.",
    },
    {
        "slug": "g20",
        "abbr": "G20",
        "name": "Group of Twenty",
        "kind": GROUP,
        "members": [
            "AR", "AU", "BR", "CA", "CN", "FR", "DE", "IN", "ID", "IT", "JP", "MX", "RU", "SA", "ZA",
            "KR", "TR", "GB", "US",
        ],
        "source_url": "https://g20.org/",
        "needs_check": True,
        "changes_yearly": False,
        "notes": "19 countries plus the European Union and the African Union (not countries, so not "
        "listed). g20.org refused automated reading on 22 Nov 2026; checked against "
        "https://en.wikipedia.org/wiki/G20.",
    },
    {
        "slug": "g7",
        "abbr": "G7",
        "name": "Group of Seven",
        "kind": GROUP,
        "members": ["CA", "FR", "DE", "IT", "JP", "GB", "US"],
        "source_url": "https://www.g7italy.it/en/",
        "needs_check": False,
        "changes_yearly": False,
        "notes": "Read on the G7 presidency site. The European Union takes part but is not a member.",
    },
    {
        "slug": "brics",
        "abbr": "BRICS",
        "name": "BRICS",
        "kind": GROUP,
        "members": ["BR", "RU", "IN", "CN", "ZA", "EG", "ET", "ID", "IR", "AE"],
        "source_url": "https://brics2026.gov.in/",
        "needs_check": True,
        "changes_yearly": False,
        "notes": "10 full members (Indonesia joined January 2025). Saudi Arabia was invited in 2023 but has "
        "not confirmed, so it is not listed; partner countries are not members. The 2026 chair's site "
        "refused automated reading on 22 Nov 2026; checked against https://en.wikipedia.org/wiki/BRICS.",
    },
    {
        "slug": "asean",
        "abbr": "ASEAN",
        "name": "Association of Southeast Asian Nations",
        "kind": GROUP,
        "members": ["BN", "KH", "ID", "LA", "MY", "MM", "PH", "SG", "TH", "VN", "TL"],
        "source_url": "https://asean.org/member-states/",
        "needs_check": True,
        "changes_yearly": False,
        "notes": "11 members; Timor-Leste joined on 26 October 2025. asean.org could not be read "
        "automatically on 22 Nov 2026; checked against https://en.wikipedia.org/wiki/ASEAN.",
    },
    {
        "slug": "sco",
        "abbr": "SCO",
        "name": "Shanghai Cooperation Organisation",
        "kind": GROUP,
        "members": ["BY", "IN", "IR", "KZ", "CN", "KG", "PK", "RU", "TJ", "UZ"],
        "source_url": "https://eng.sectsco.org/20170110/192193.html",
        "needs_check": False,
        "changes_yearly": False,
        "notes": "10 member states (Belarus joined in 2024). Observers and dialogue partners are not "
        "members.",
    },
    {
        "slug": "saarc",
        "abbr": "SAARC",
        "name": "South Asian Association for Regional Cooperation",
        "kind": GROUP,
        "members": ["AF", "BD", "BT", "IN", "MV", "NP", "PK", "LK"],
        "source_url": "https://www.saarc-sec.org/",
        "needs_check": True,
        "changes_yearly": False,
        "notes": "8 members. The SAARC site could not be read automatically on 22 Nov 2026; checked against "
        "https://en.wikipedia.org/wiki/South_Asian_Association_for_Regional_Cooperation.",
    },
    {
        "slug": "au",
        "abbr": "AU",
        "name": "African Union",
        "kind": GROUP,
        "members": [entry[0] for entry in MEMBERS[AFRICAN]],
        "source_url": "https://au.int/en/member_states/countryprofiles2",
        "needs_check": False,
        "changes_yearly": False,
        "notes": "55 members: the 54 African UN member states plus the Sahrawi Arab Democratic Republic, "
        "which is not a UN member or observer and so cannot be seated in a UN committee.",
    },
    {
        "slug": "eu",
        "abbr": "EU",
        "name": "European Union",
        "kind": GROUP,
        "members": [
            "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE", "IT",
            "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE",
        ],
        "source_url": "https://european-union.europa.eu/principles-countries-history/eu-countries_en",
        "needs_check": False,
        "changes_yearly": False,
        "notes": "27 member states.",
    },
    {
        "slug": "nato",
        "abbr": "NATO",
        "name": "North Atlantic Treaty Organization",
        "kind": GROUP,
        "members": [
            "AL", "BE", "BG", "CA", "HR", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IS", "IT",
            "LV", "LT", "LU", "ME", "MK", "NL", "NO", "PL", "PT", "RO", "SK", "SI", "ES", "SE", "TR",
            "GB", "US",
        ],
        "source_url": "https://www.nato.int/cps/en/natohq/topics_52044.htm",
        "needs_check": False,
        "changes_yearly": False,
        "notes": "32 member countries.",
    },
    {
        "slug": "commonwealth",
        "abbr": "Commonwealth",
        "name": "The Commonwealth",
        "kind": GROUP,
        "members": [
            # Africa.
            "BW", "CM", "GA", "GM", "GH", "KE", "SZ", "LS", "MW", "MU", "MZ", "NA", "NG", "RW", "SC",
            "SL", "ZA", "TG", "UG", "TZ", "ZM",
            # Asia.
            "BD", "BN", "IN", "MY", "MV", "PK", "SG", "LK",
            # Caribbean and Americas.
            "AG", "BS", "BB", "BZ", "CA", "DM", "GD", "GY", "JM", "LC", "KN", "VC", "TT",
            # Europe.
            "CY", "MT", "GB",
            # Pacific.
            "AU", "FJ", "KI", "NR", "NZ", "PG", "WS", "SB", "TO", "TV", "VU",
        ],
        "source_url": "https://thecommonwealth.org/our-member-countries",
        "needs_check": False,
        "changes_yearly": False,
        "notes": "56 member countries.",
    },
    {
        "slug": "arab-league",
        "abbr": "Arab League",
        "name": "League of Arab States",
        "kind": GROUP,
        "members": [
            "DZ", "BH", "KM", "DJ", "EG", "IQ", "JO", "KW", "LB", "LY", "MR", "MA", "OM", "PS", "QA",
            "SA", "SO", "SD", "SY", "TN", "AE", "YE",
        ],
        "source_url": "http://www.lasportal.org/",
        "needs_check": True,
        "changes_yearly": False,
        "notes": "22 members, including the State of Palestine; Syria was readmitted in 2023. The League's "
        "site could not be reached on 22 Nov 2026; checked against https://en.wikipedia.org/wiki/Arab_League.",
    },
]

# Committees whose seats follow a membership list (committee slug -> list slug). Every other country committee
# is open to all UN members.
COMMITTEE_LISTS: dict[str, str] = {
    "unsc": "unsc",
    "ecosoc": "ecosoc",
    "unhrc": "unhrc",
    "nato": "nato",
    "arab-league": "arab-league",
    "african-union": "au",
    "g20": "g20",
    "g7": "g7",
    "brics": "brics",
    "asean": "asean",
    "sco": "sco",
    "saarc": "saarc",
    "eu": "eu",
    "commonwealth": "commonwealth",
}
