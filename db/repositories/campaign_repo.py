"""Campaign repository — CRUD for campaigns."""

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from db.mappers import campaign_from_db, campaign_to_db
from db.models import CampaignRow
from world.campaign import Campaign


class OptimisticLockError(RuntimeError):
    """The campaign row was modified since the caller loaded it."""


class CampaignRepository:
    """Persistence operations for Campaign entities."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def save(self, campaign: Campaign) -> None:
        """Insert a new campaign."""
        row = campaign_to_db(campaign)
        self._session.add(row)

    def get_by_id(self, campaign_id: str) -> Campaign | None:
        """Fetch a campaign by ID, or None if not found."""
        row = self._session.get(CampaignRow, campaign_id)
        if row is None:
            return None
        return campaign_from_db(row)

    def list_all(self) -> list[Campaign]:
        """List all campaigns."""
        rows = self._session.execute(select(CampaignRow)).scalars().all()
        return [campaign_from_db(r) for r in rows]

    def update(self, campaign: Campaign, expected_version: int | None = None) -> int:
        """Update an existing campaign, bumping ``combat_state_version``.

        When ``expected_version`` is given, the write is a compare-and-swap:
        it only lands if the row is still at that version, otherwise
        :class:`OptimisticLockError` is raised and nothing is written.
        Returns the new version (also reflected onto ``campaign``).
        """
        row = self._session.get(CampaignRow, campaign.id)
        if row is None:
            msg = f"Campaign '{campaign.id}' not found"
            raise ValueError(msg)
        current = int(getattr(row, "combat_state_version", 0) or 0)
        if expected_version is not None and int(expected_version) != current:
            raise OptimisticLockError(
                f"Campaign '{campaign.id}' changed since load "
                f"(expected version {expected_version}, found {current})"
            )
        new_version = current + 1
        stmt = (
            update(CampaignRow)
            .where(CampaignRow.id == campaign.id)
            .values(
                name=campaign.name,
                created_at=campaign.created_at,
                player_names=campaign.player_names,
                current_location=campaign.current_location,
                interaction_count=campaign.interaction_count,
                combat_state_json=campaign.combat_state_json,
                combat_state_version=new_version,
            )
        )
        if expected_version is not None:
            stmt = stmt.where(CampaignRow.combat_state_version == int(expected_version))
        result = self._session.execute(stmt)
        if result.rowcount == 0:
            raise OptimisticLockError(
                f"Campaign '{campaign.id}' changed since load "
                f"(expected version {expected_version})"
            )
        campaign.combat_state_version = new_version
        return new_version

    def delete(self, campaign_id: str) -> None:
        """Delete a campaign by ID."""
        row = self._session.get(CampaignRow, campaign_id)
        if row is not None:
            self._session.delete(row)
