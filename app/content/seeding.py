"""First-time content: countries, membership lists, the SYM catalogue, debate topics, committee seats and
roles.

Safe to run again: it only adds what is missing and never overwrites an admin's edits. The one exception
is filling gaps an older seed left (a country's alpha-3 code and other names, roles for committees that had
none).
"""

import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.content.importer import ImportResult, import_catalog, parse_catalog_json
from app.content.seed.countries import all_countries
from app.content.seed.memberships import CHECKED, COMMITTEE_LISTS, LISTS
from app.content.seed.roles import DEFAULT_ROLES
from app.models import (
    Committee,
    CommitteeSeat,
    ContentStatus,
    Country,
    DebateTopic,
    MembershipList,
    SeatRule,
    SeatType,
)

SEED_DIR = Path(__file__).parent / "seed"
CATALOG_FILES = ("sym_mun_catalog.json", "sym_committees.json")


@dataclass
class SeedResult:
    countries_added: int
    catalog: ImportResult
    topics_added: int
    committees_seated: int
    lists_added: int = 0
    committees_given_roles: list[str] = field(default_factory=list)


async def seed_countries(session: AsyncSession) -> int:
    existing = {country.code: country for country in await session.scalars(select(Country))}
    managed = {str(item["abbr"]) for item in LISTS}
    added = 0
    for row in all_countries():
        code = str(row["code"]).lower()
        country = existing.get(code)
        if country is None:
            session.add(Country(**{**row, "code": code, "groupings": []}))
            added += 1
            continue
        # Fill what older seeds didn't have; names and summaries stay as the admin left them.
        if not country.iso3:
            country.iso3 = str(row["iso3"])
        if not country.aliases:
            country.aliases = [str(alias) for alias in row["aliases"]]  # type: ignore[attr-defined]
        # Blocs with a membership list now come from the list, so a country that leaves one drops out.
        if any(tag in managed for tag in country.groupings):
            country.groupings = [tag for tag in country.groupings if tag not in managed]
    await session.flush()
    return added


async def seed_lists(session: AsyncSession) -> int:
    existing = set(await session.scalars(select(MembershipList.slug)))
    added = 0
    for order, item in enumerate(LISTS):
        if item["slug"] in existing:
            continue
        session.add(
            MembershipList(
                **{**item, "members": sorted(code.lower() for code in item["members"])},
                last_checked=CHECKED,
                sort_order=order,
            )
        )
        added += 1
    await session.flush()
    return added


async def seed_topics(session: AsyncSession) -> int:
    topics = json.loads((SEED_DIR / "debate_topics.json").read_text(encoding="utf-8"))
    existing = set(await session.scalars(select(DebateTopic.slug)))
    added = 0
    for order, topic in enumerate(topics):
        if topic["slug"] in existing:
            continue
        session.add(DebateTopic(**topic, sort_order=order, status=ContentStatus.PUBLISHED))
        added += 1
    await session.flush()
    return added


async def seed_list_seats(session: AsyncSession, new_committee_ids: list[uuid.UUID]) -> int:
    """Point limited committees at their membership list.

    New committees always; existing ones only while their hand-picked seats are exactly the list's members
    (what the older seed gave them), so an admin's own seat choices are never replaced.
    """
    lists = {item.slug: set(item.members) for item in await session.scalars(select(MembershipList))}
    seated = 0
    for committee in await session.scalars(select(Committee).where(Committee.slug.in_(COMMITTEE_LISTS))):
        slug = COMMITTEE_LISTS[committee.slug]
        if committee.seat_rule == SeatRule.LIST or slug not in lists:
            continue
        seats = set(
            await session.scalars(
                select(CommitteeSeat.country_code).where(CommitteeSeat.committee_id == committee.id)
            )
        )
        if committee.id not in new_committee_ids and seats != lists[slug]:
            continue
        await session.execute(delete(CommitteeSeat).where(CommitteeSeat.committee_id == committee.id))
        committee.seat_rule = SeatRule.LIST
        committee.membership_list = slug
        seated += 1
    await session.flush()
    return seated


async def seed_roles(session: AsyncSession) -> list[str]:
    """Roles for portfolio, press and court committees that have none yet.

    Those committees were drafts only because the app couldn't seat a role; with roles they are published.
    """
    given: list[str] = []
    for committee in await session.scalars(select(Committee).where(Committee.slug.in_(DEFAULT_ROLES))):
        if committee.roles or committee.seat_type == SeatType.COUNTRY:
            continue
        committee.roles = list(DEFAULT_ROLES[committee.slug])
        if committee.status == ContentStatus.DRAFT:
            committee.status = ContentStatus.PUBLISHED
        given.append(committee.slug)
    await session.flush()
    return given


async def seed_all(session: AsyncSession) -> SeedResult:
    countries_added = await seed_countries(session)
    lists_added = await seed_lists(session)
    catalog = ImportResult()
    for name in CATALOG_FILES:
        part = await import_catalog(session, parse_catalog_json((SEED_DIR / name).read_bytes()))
        for counts, more in ((catalog.committees, part.committees), (catalog.agendas, part.agendas)):
            counts.created += more.created
            counts.updated += more.updated
            counts.unchanged += more.unchanged
        catalog.problems += part.problems
        catalog.new_committee_ids += part.new_committee_ids
    topics_added = await seed_topics(session)
    seated = await seed_list_seats(session, catalog.new_committee_ids)
    given_roles = await seed_roles(session)
    return SeedResult(countries_added, catalog, topics_added, seated, lists_added, given_roles)
