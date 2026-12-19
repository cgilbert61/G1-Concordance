"""Append-only Activity Log for consequential actions in G1 Concordance."""

from __future__ import annotations

import uuid
from typing import Any

from g1_concordance.models import ActivityLogEntry, utc_now_iso
from g1_concordance.storage.base import GraphStore


class ActivityLogger:
    """Records consequential actions attributed to a named human actor."""

    def __init__(self, store: GraphStore, project_id: str) -> None:
        self.store = store
        self.project_id = project_id

    def record(
        self,
        action: str,
        actor: str,
        details: dict[str, Any] | None = None,
    ) -> ActivityLogEntry:
        clean_actor = actor.strip()
        if not clean_actor:
            raise ValueError(
                "Consequential actions require a named human actor; anonymous actions are forbidden."
            )
        entry = ActivityLogEntry(
            event_id=f"act_{uuid.uuid4().hex[:12]}",
            project_id=self.project_id,
            action=action,
            actor=clean_actor,
            details=details or {},
            timestamp=utc_now_iso(),
        )
        self.store.append_activity(entry)
        return entry

    def list_entries(self) -> list[ActivityLogEntry]:
        return self.store.list_activity(self.project_id)
