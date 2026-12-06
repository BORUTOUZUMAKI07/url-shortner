from datetime import datetime, timezone

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.orm import selectinload

from src.links.models.tag import Tag
from src.links.models.url import URL, URLStatus
from src.shared.core.base62 import hashid_encode
from src.shared.core.base_repository import BaseRepository
from src.shared.core.config import settings

# Predicate applied wherever "active" URLs are listed or counted so that expired
# URLs are excluded *without* a worker flipping a status flag.  Must be applied in
# every query that returns user-visible URLs; keeping it as a single constant
# avoids the drift bugs that scattered predicates cause.
_IS_NOT_EXPIRED = or_(
    URL.expires_at.is_(None),
    URL.expires_at > datetime.now(timezone.utc),
)


class URLRepository(BaseRepository[URL]):
    def __init__(self, db):
        super().__init__(URL, db)

    async def get_by_short_code(self, short_code: str) -> URL | None:
        result = await self.db.execute(select(URL).options(selectinload(URL.tags)).where(URL.short_code == short_code))
        return result.scalar_one_or_none()

    async def get_by_custom_alias(self, alias: str) -> URL | None:
        return await self.get_by(custom_alias=alias)

    async def get(self, id: int) -> URL | None:
        result = await self.db.execute(select(URL).options(selectinload(URL.tags)).where(URL.id == id))
        return result.scalar_one_or_none()

    async def list_all(self, skip: int = 0, limit: int = 100) -> list[URL]:
        # URLResponse serializes url.tags; the inherited list_all() did a bare
        # select and lazy-loaded the relationship outside a greenlet -> the
        # admin GET /urls endpoint 500'd with MissingGreenlet.
        stmt = (
            select(URL)
            .options(selectinload(URL.tags))
            .order_by(URL.created_at.desc())
            .offset(skip)
            .limit(limit)
        )
        result = await self.db.execute(stmt)
        return list(result.scalars().all())

    async def alias_exists(self, alias: str) -> bool:
        # EXISTS() instead of loading a full URL row just for a boolean.
        stmt = select(URL.id).where(
            or_(URL.custom_alias == alias, URL.short_code == alias)
        ).exists()
        result = await self.db.execute(select(stmt))
        return bool(result.scalar())

    async def get_workspace_urls(
        self,
        workspace_id: int | None,
        folder_id: int | None = None,
        tag: str | None = None,
        search: str | None = None,
        status_filter: URLStatus | None = None,
        skip: int = 0,
        limit: int = 100,
        user_id: int | None = None,
        url_ids: list[int] | None = None,
    ) -> dict[str, object]:
        query = select(URL).where(URL.status != URLStatus.deleted, _IS_NOT_EXPIRED)
        if workspace_id is not None:
            query = query.where(URL.workspace_id == workspace_id)
        elif user_id is not None:
            from src.workspaces.models.workspace import Workspace
            from src.workspaces.models.workspace_member import WorkspaceMember
            query = query.where(URL.workspace_id.in_(
                select(Workspace.id).where(
                    or_(
                        Workspace.owner_id == user_id,
                        Workspace.id.in_(select(WorkspaceMember.workspace_id).where(WorkspaceMember.user_id == user_id))
                    )
                )
            ))
        if url_ids is not None:
            query = query.where(URL.id.in_(url_ids))
        if folder_id is not None:
            query = query.where(URL.folder_id == folder_id)
        if status_filter:
            query = query.where(URL.status == status_filter)
        if tag:
            query = query.join(URL.tags).where(Tag.name == tag.strip().lower())
        if search:
            term = f"%{search.strip().lower()}%"
            query = query.where(
                or_(
                    URL.original_url.ilike(term),
                    URL.short_code.ilike(term),
                    URL.custom_alias.ilike(term),
                )
            )
        query = query.order_by(URL.created_at.desc())

        # Get total count first
        count_query = select(func.count()).select_from(query.subquery())
        total_result = await self.db.execute(count_query)
        total = total_result.scalar() or 0

        # Then get paginated items
        query = query.options(selectinload(URL.tags)).offset(skip).limit(limit)
        result = await self.db.execute(query)
        return {"items": list(result.scalars().all()), "total": total}

    async def soft_delete(self, id: int) -> None:
        await self.db.execute(update(URL).where(URL.id == id).values(status=URLStatus.deleted))
        await self.db.commit()

    async def consume_one_time(self, id: int) -> int:
        """Atomically consume a one-time link.

        Only transitions the URL when it is still ``active``; returns the number
        of rows changed (0 means another request already consumed it, closing
        the check-then-delete race on concurrent clicks).
        """
        result = await self.db.execute(
            update(URL)
            .where(and_(URL.id == id, URL.status == URLStatus.active))
            .values(status=URLStatus.deleted)
        )
        await self.db.commit()
        return result.rowcount  # type: ignore[attr-defined, no-any-return]

    async def bulk_update(self, url_ids: list[int], workspace_id: int, **values) -> None:
        await self.db.execute(
            update(URL)
            .where(and_(URL.id.in_(url_ids), URL.workspace_id == workspace_id))
            .values(**values)
        )
        await self.db.commit()

    async def get_short_codes_by_ids(self, url_ids: list[int], workspace_id: int) -> list[tuple[int, str]]:
        result = await self.db.execute(
            select(URL.id, URL.short_code).where(
                and_(URL.id.in_(url_ids), URL.workspace_id == workspace_id)
            )
        )
        return list(result.all())  # type: ignore[arg-type]

    async def get_urls_by_ids(self, url_ids: list[int], workspace_id: int) -> list[URL]:
        """Fetch a workspace's URLs by id, scoped to the workspace, in SQL.

        The QR generator used to load *every* URL in the workspace and filter in
        Python — an N-row SELECT to keep 3 rows, where the size of N is set by
        how many URLs the workspace happens to have.
        """
        if not url_ids:
            return []
        result = await self.db.execute(
            select(URL)
            .where(
                and_(
                    URL.id.in_(url_ids),
                    URL.workspace_id == workspace_id,
                    URL.status != URLStatus.deleted,
                    _IS_NOT_EXPIRED,
                )
            )
            .order_by(URL.created_at.desc())
            .options(selectinload(URL.tags))
        )
        return list(result.scalars().all())  # type: ignore[return-value]

    async def get_url_id_by_short_code(self, short_code: str) -> int | None:
        result = await self.db.execute(select(URL.id).where(URL.short_code == short_code))
        return result.scalar_one_or_none()

    async def get_url_ids_by_short_codes(self, short_codes: list[str]) -> dict[str, int]:
        """Resolve many short codes in one query.

        The rollup worker used to call get_url_id_by_short_code() in a loop —
        one SELECT per distinct short code in the window, immediately after a
        Mongo aggregation that had already grouped them for us.
        """
        if not short_codes:
            return {}
        result = await self.db.execute(
            select(URL.short_code, URL.id).where(URL.short_code.in_(short_codes))
        )
        return {code: url_id for code, url_id in result.all()}

    async def next_short_code(self) -> str:
        result = await self.db.execute(text("SELECT nextval('url_short_code_seq')"))
        seq_value = result.scalar()
        if seq_value is None:
            raise RuntimeError("Failed to generate short code sequence value")
        return hashid_encode(seq_value, settings.SECRET_KEY)

    async def create_url(self, url: URL) -> URL:
        self.db.add(url)
        await self.db.commit()
        created = await self.get(url.id)
        return created if created is not None else url

    async def add_nested(self, url: URL) -> None:
        async with self.db.begin_nested():
            self.db.add(url)

    async def reactivate(self, url_ids: list[int], workspace_id: int) -> int:
        result = await self.db.execute(
            update(URL)
            .where(and_(URL.id.in_(url_ids), URL.workspace_id == workspace_id, URL.status == URLStatus.disabled))
            .values(status=URLStatus.active)
        )
        await self.db.commit()
        return result.rowcount  # type: ignore[attr-defined, no-any-return]

    async def get_all_workspace_urls(self, workspace_id: int) -> list[URL]:
        """Fetch every non-deleted URL in a workspace (no pagination cap).

        Used by bulk export / QR generation, which must not silently truncate
        at the default page size of 100.
        """
        query = (
            select(URL)
            .where(URL.workspace_id == workspace_id, URL.status != URLStatus.deleted, _IS_NOT_EXPIRED)
            .order_by(URL.created_at.desc())
            .options(selectinload(URL.tags))
        )
        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def update_qr_code(self, id: int, qr_b64: str) -> None:
        await self.db.execute(update(URL).where(URL.id == id).values(qr_code=qr_b64))
        await self.db.commit()  # type: ignore[return-value]
