"""First-class Decision Records, bulk decisions, and per-owner Decision Packets with collision detection."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from g1_concordance.activity import ActivityLogger
from g1_concordance.models import (
    ConceptTier,
    ConflictRecord,
    DecisionRecord,
    DecisionVerdict,
    canonical_pair,
    utc_now_iso,
)
from g1_concordance.storage.base import GraphStore


@dataclass
class PacketImportResult:
    decisions_imported: int = 0
    collisions_detected: list[ConflictRecord] = field(default_factory=list)


class DecisionManager:
    """Manages attributed Decision Records, bulk decisions, and per-owner Decision Packets."""

    def __init__(self, store: GraphStore, activity: ActivityLogger) -> None:
        self.store = store
        self.activity = activity

    def _require_decider(self, decider_name: str) -> str:
        clean = decider_name.strip()
        if not clean:
            raise ValueError(
                "A decision the system cannot attribute to a named person is not a decision; "
                "decider_name is required."
            )
        return clean

    def record_conflict_decision(
        self,
        conflict: ConflictRecord,
        *,
        verdict: DecisionVerdict,
        decider_name: str,
        rationale: str = "",
    ) -> list[DecisionRecord]:
        """Record attributed pair-anchored DecisionRecord(s) for a conflict."""
        decider = self._require_decider(decider_name)
        created: list[DecisionRecord] = []
        for urn_a, urn_b in conflict.member_pairs:
            u_a, u_b = canonical_pair(urn_a, urn_b)
            did = f"dec_{hashlib.sha256(f'{u_a}|{u_b}|{conflict.evidence_hash}'.encode()).hexdigest()[:12]}"
            rec = DecisionRecord(
                decision_id=did,
                urn_a=u_a,
                urn_b=u_b,
                verdict=verdict,
                evidence_hash=conflict.evidence_hash,
                decider_name=decider,
                rationale=rationale.strip(),
                decided_at=utc_now_iso(),
                reopened=False,
            )
            self.store.save_decision(rec)
            created.append(rec)

        self.activity.record(
            "decision_recorded",
            decider,
            {
                "conflict_id": conflict.conflict_id,
                "concept_urn": conflict.concept_urn,
                "verdict": verdict.value,
                "pair_count": len(created),
                "evidence_hash": conflict.evidence_hash,
            },
        )
        return created

    def record_bulk_decisions(
        self,
        conflicts: list[ConflictRecord],
        *,
        verdict: DecisionVerdict,
        decider_name: str,
        rationale: str = "",
    ) -> list[DecisionRecord]:
        """Select many conflicts, decide once -> one attributed DecisionRecord per conflict pair."""
        decider = self._require_decider(decider_name)
        all_records: list[DecisionRecord] = []
        for cfl in conflicts:
            all_records.extend(
                self.record_conflict_decision(
                    cfl, verdict=verdict, decider_name=decider, rationale=rationale
                )
            )
        return all_records

    def export_owner_packets(
        self, run_id: str, output_dir: Path
    ) -> dict[str, Path]:
        """Export per-owner Decision Packets (JSON) for owners who do not use the console."""
        conflicts = self.store.get_conflicts(run_id)
        by_owner: dict[str, list[ConflictRecord]] = defaultdict(list)
        for cfl in conflicts:
            owner_key = (cfl.owner or "Unassigned").strip() or "Unassigned"
            by_owner[owner_key].append(cfl)

        output_dir.mkdir(parents=True, exist_ok=True)
        written: dict[str, Path] = {}
        for owner, items in sorted(by_owner.items()):
            slug = "".join(ch.lower() if ch.isalnum() else "_" for ch in owner).strip("_") or "unassigned"
            packet = {
                "schema_version": "1.0.0",
                "packet_id": f"pkt_{uuid.uuid4().hex[:10]}",
                "run_id": run_id,
                "owner": owner,
                "instructions": (
                    "Fill in 'verdict' ('SAME_CONCEPT' or 'DIFFERENT_CONCEPT'), 'decider_name', "
                    "and 'rationale' for each item, then return this packet for import."
                ),
                "items": [
                    {
                        "conflict_id": c.conflict_id,
                        "concept_urn": c.concept_urn,
                        "concept_name": c.concept_name,
                        "conflict_type": c.conflict_type,
                        "blast_radius": c.blast_radius,
                        "evidence_hash": c.evidence_hash,
                        "member_pairs": [[a, b] for a, b in c.member_pairs],
                        "question": c.question,
                        "definitions": c.definitions,
                        "verdict": None,
                        "decider_name": owner if owner != "Unassigned" else "",
                        "rationale": "",
                    }
                    for c in items
                ],
            }
            path = output_dir / f"packet_{slug}.json"
            path.write_text(json.dumps(packet, indent=2) + "\n", encoding="utf-8")
            written[owner] = path
        return written

    def import_completed_packets(
        self,
        run_id: str,
        packets: list[dict[str, Any]],
        *,
        importer_actor: str,
    ) -> PacketImportResult:
        """Import completed owner packets; surface opposite verdicts as DECISION_COLLISION."""
        actor = self._require_decider(importer_actor)
        result = PacketImportResult()

        # Index existing decisions by (urn_a, urn_b, evidence_hash)
        existing_by_key: dict[tuple[str, str, str], DecisionRecord] = {}
        for dec in self.store.list_decisions():
            if not dec.reopened:
                u_a, u_b = canonical_pair(dec.urn_a, dec.urn_b)
                existing_by_key[(u_a, u_b, dec.evidence_hash)] = dec

        # Collect incoming verdicts per (urn_a, urn_b, evidence_hash) to detect cross-packet collisions
        incoming_by_key: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
        for pkt in packets:
            for item in pkt.get("items", []):
                verdict_raw = item.get("verdict")
                if not verdict_raw:
                    continue
                decider = self._require_decider(str(item.get("decider_name") or ""))
                verdict = DecisionVerdict(str(verdict_raw))
                ev_hash = str(item["evidence_hash"])
                for pair in item.get("member_pairs", []):
                    u_a, u_b = canonical_pair(str(pair[0]), str(pair[1]))
                    incoming_by_key[(u_a, u_b, ev_hash)].append(
                        {
                            "conflict_id": str(item.get("conflict_id", "")),
                            "concept_urn": str(item.get("concept_urn", "")),
                            "concept_name": str(item.get("concept_name", "unknown")),
                            "blast_radius": int(item.get("blast_radius", 0)),
                            "verdict": verdict,
                            "decider_name": decider,
                            "rationale": str(item.get("rationale") or ""),
                            "packet_id": str(pkt.get("packet_id", "")),
                        }
                    )

        collisions: list[ConflictRecord] = []
        for (u_a, u_b, ev_hash), entries in sorted(incoming_by_key.items()):
            verdicts_seen = {e["verdict"] for e in entries}
            existing = existing_by_key.get((u_a, u_b, ev_hash))
            if existing is not None:
                verdicts_seen.add(existing.verdict)

            if len(verdicts_seen) > 1:
                # Packet collision: NEVER overwrite, NEVER pick a winner — surface conflict about a conflict
                sample = entries[0]
                cid = f"col_{hashlib.sha256(f'{u_a}|{u_b}|{ev_hash}'.encode()).hexdigest()[:12]}"
                collision_defs = [
                    {
                        "source": "existing_decision",
                        "decider_name": existing.decider_name,
                        "verdict": existing.verdict.value,
                        "rationale": existing.rationale,
                    }
                    for _ in ([1] if existing else [])
                ] + [
                    {
                        "source": f"packet:{e['packet_id']}",
                        "decider_name": e["decider_name"],
                        "verdict": e["verdict"].value,
                        "rationale": e["rationale"],
                    }
                    for e in entries
                ]
                col_cfl = ConflictRecord(
                    conflict_id=cid,
                    concept_urn=sample["concept_urn"] or u_a,
                    concept_name=sample["concept_name"],
                    tier=ConceptTier.ATTRIBUTE,
                    conflict_type="DECISION_COLLISION",
                    blast_radius=sample["blast_radius"] + 1,
                    owner="Data Governance Lead",
                    evidence_hash=ev_hash,
                    member_pairs=[(u_a, u_b)],
                    definitions=collision_defs,
                    question=(
                        f"Decision packet collision on '{sample['concept_name']}': multiple owners "
                        f"returned opposite verdicts ({', '.join(sorted(v.value for v in verdicts_seen))}). "
                        f"Which verdict governs?"
                    ),
                )
                collisions.append(col_cfl)
                continue

            # Unanimous verdict -> save attributed DecisionRecord
            entry = entries[0]
            did = f"dec_{hashlib.sha256(f'{u_a}|{u_b}|{ev_hash}'.encode()).hexdigest()[:12]}"
            rec = DecisionRecord(
                decision_id=did,
                urn_a=u_a,
                urn_b=u_b,
                verdict=entry["verdict"],
                evidence_hash=ev_hash,
                decider_name=entry["decider_name"],
                rationale=entry["rationale"],
            )
            self.store.save_decision(rec)
            result.decisions_imported += 1

        if collisions:
            self.store.insert_conflicts(run_id, collisions)
            result.collisions_detected = collisions

        self.activity.record(
            "decision_packets_imported",
            actor,
            {
                "run_id": run_id,
                "packet_count": len(packets),
                "decisions_imported": result.decisions_imported,
                "collisions_detected": len(collisions),
            },
        )
        return result
