"""Match a country written any common way ("Viet Nam", "Vietnam", "VNM", "vn") to its ISO alpha-2 code.

Names are compared after folding accents, case, punctuation (straight or curly apostrophes) and a leading
"the", so "Côte d'Ivoire", "Cote d'Ivoire" and "COTE D IVOIRE" are the same key. Formal prefixes
("Republic of", "Kingdom of") are tried last, so "Republic of Kenya" still finds Kenya.
"""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Country

_PREFIXES = (
    "federal democratic republic of ",
    "democratic republic of ",
    "federal republic of ",
    "islamic republic of ",
    "people s republic of ",
    "republic of the ",
    "republic of ",
    "kingdom of the ",
    "kingdom of ",
    "state of ",
    "commonwealth of ",
)


def normalise(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    ascii_text = re.sub(r"['’`]", "", ascii_text).replace("&", " and ")
    key = re.sub(r"[^a-z0-9]+", " ", ascii_text).strip()
    key = re.sub(r"^st ", "saint ", key)
    return re.sub(r"^the ", "", key)


@dataclass(frozen=True)
class CountryKey:
    code: str
    iso3: str | None
    name: str
    aliases: tuple[str, ...] = ()


class CountryIndex:
    """Lookup from any known spelling or ISO code to the lower-case alpha-2 code."""

    def __init__(self, countries: Iterable[CountryKey]) -> None:
        self._keys: dict[str, str] = {}
        self.names: dict[str, str] = {}
        for country in countries:
            code = country.code.lower()
            self.names[code] = country.name
            self._keys[code] = code
            if country.iso3:
                self._keys[country.iso3.lower()] = code
            for spelling in (country.name, *country.aliases):
                self._keys.setdefault(normalise(spelling), code)

    def resolve(self, text: str) -> str | None:
        raw = text.strip()
        if not raw:
            return None
        if len(raw) in (2, 3) and raw.isalpha() and raw.lower() in self._keys:
            return self._keys[raw.lower()]
        key = normalise(raw)
        if key in self._keys:
            return self._keys[key]
        for prefix in _PREFIXES:
            if key.startswith(prefix) and key[len(prefix) :] in self._keys:
                return self._keys[key[len(prefix) :]]
        return None

    def __contains__(self, code: str) -> bool:
        return code.lower() in self.names


def seed_index() -> CountryIndex:
    """The index from the bundled master list (no database needed)."""
    from app.content.seed.countries import all_countries

    return CountryIndex(
        CountryKey(
            code=str(row["code"]),
            iso3=str(row["iso3"]),
            name=str(row["name"]),
            aliases=tuple(row["aliases"]),  # type: ignore[arg-type]
        )
        for row in all_countries()
    )


async def country_index(session: AsyncSession) -> CountryIndex:
    """The index from the countries table, so an admin's renames and new aliases count too."""
    countries = await session.scalars(select(Country))
    return CountryIndex(
        CountryKey(code=country.code, iso3=country.iso3, name=country.name, aliases=tuple(country.aliases))
        for country in countries
    )
