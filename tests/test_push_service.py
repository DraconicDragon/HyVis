"""Tests for resilient push queue draining."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock

from hyvis.db import Database
from hyvis.push_service import drain_push_queue


def test_drain_push_queue_isolates_unexpected_item_error() -> None:
    """One malformed or unexpectedly failing queue item must not block remaining items."""
    h_bad = "a" * 64
    h_good = "b" * 64

    with Database(":memory:") as db:
        db.enqueue_push(h_bad, "svc_1", ["bad_tag"], action="add_tags")
        db.enqueue_push(h_good, "svc_1", ["good_tag"], action="add_tags")

        pushed: list[str] = []

        def _fake_apply(file_hash: str, _payload: dict[str, Any]) -> None:
            if file_hash == h_bad:
                raise ValueError("Simulated malformed payload bug")
            pushed.append(file_hash)

        hydrus = MagicMock()
        hydrus.apply_tag_updates.side_effect = _fake_apply

        ok, err = asyncio.run(drain_push_queue(db, hydrus, wait_for_hydrus=False))

        assert ok == 1
        assert err == 3
        assert pushed == [h_good]

        # h_good removed; h_bad stays sidelined in queue with attempts=3 and recorded error
        assert db.get_pending_push_count() == 0
        assert db.get_failed_push_count() == 1
        remaining = db.conn.execute("SELECT file_hash, attempts, last_error FROM push_queue").fetchall()
        assert len(remaining) == 1
        assert remaining[0][0] == h_bad
        assert remaining[0][1] == 3
        assert "ValueError: Simulated malformed payload bug" in remaining[0][2]
