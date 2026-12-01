"""Exercise bounded command diagnostics with and without Home Assistant Store."""

import asyncio
from datetime import UTC, datetime, timedelta
import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, Mock, patch

from push_harness import HA_AVAILABLE
from test_webhook import package

history_module = importlib.import_module(f"{package.__name__}.command_history")

STAMP = datetime(2026, 1, 1, tzinfo=UTC)
STATE = {"season": "heating", "home_mode": "schedule", "room_mode": "home"}


def archived(index, stamp=STAMP, **fields):
    return {"operation_id": f"{index:024x}", "at_utc": stamp.isoformat(),
            "result": "confirmed", **fields}


class CommandHistoryTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.clock = Mock(return_value=STAMP)

    def make_history(self):
        history = history_module.CommandHistory(clock=self.clock)
        self.addAsyncCleanup(history.async_close)
        return history

    def start_trace(self, history, action="preset", value="schedule", state=STATE):
        with patch.object(history_module, "utc_now", self.clock):
            return history.start(action, value, state)

    def append(self, history, **kwargs):
        trace = self.start_trace(history, **kwargs)
        history.append(trace, "confirmed", STATE)
        return trace.row["operation_id"]

    def store(self, records):
        return SimpleNamespace(
            hass=SimpleNamespace(loop=Mock()),
            async_load=AsyncMock(return_value={"records": records}),
            async_save=AsyncMock(), async_delay_save=Mock(), async_remove=AsyncMock(),
        )

    async def test_memory_only_by_default_is_bounded_and_clear_rejects_pending_trace(self):
        history = self.make_history()
        await history.async_set_store(None)
        operation_ids = [self.append(history) for _ in range(history_module.LIMIT + 3)]
        snapshot = history.snapshot()
        self.assertFalse(snapshot["persistence_enabled"])
        self.assertEqual(snapshot["previous_sessions"], [])
        self.assertEqual(snapshot["limit"], 100)
        self.assertEqual(snapshot["retention_hours"], 48)
        self.assertEqual([row["operation_id"] for row in snapshot["current_session"]], operation_ids[3:])

        pending = self.start_trace(history)
        self.assertTrue(await history.async_clear())
        history.append(pending, "confirmed", STATE)
        self.assertEqual(history.snapshot()["current_session"], [])
        self.append(history)
        self.assertEqual(len(history.snapshot()["current_session"]), 1)

    async def test_expiry_timer_prunes_records_and_schedules_an_archive_update(self):
        history = self.make_history()
        age_seconds = history_module.RETENTION_SECONDS
        older = archived(1, STAMP - timedelta(seconds=age_seconds - 1))
        store = self.store([older])
        await history.async_set_store(store)
        self.append(history)

        save, delay = store.async_delay_save.call_args.args
        self.assertEqual(delay, history_module.SAVE_DELAY)
        self.assertEqual(len(save()["records"]), 2)
        remaining, expire = store.hass.loop.call_later.call_args.args
        self.assertEqual(remaining, 1)
        self.clock.return_value += timedelta(seconds=1)
        expire()
        self.assertEqual(history.snapshot()["previous_sessions"], [])
        self.assertEqual(len(history.snapshot()["current_session"]), 1)
        self.assertEqual(store.async_delay_save.call_count, 2)

        self.clock.return_value = STAMP + timedelta(seconds=age_seconds)
        save, delay = store.async_delay_save.call_args.args
        self.assertEqual(save()["records"], [])
        self.assertEqual(history.snapshot()["current_session"], [])

    async def test_load_drops_corrupt_expired_and_future_rows_and_trims_combined_history(self):
        history = self.make_history()
        records = [archived(index) for index in range(120)]
        records += [
            None,
            archived(120, STAMP - timedelta(hours=48)),
            archived(121, STAMP + timedelta(seconds=1)),
            {**archived(122), "at_utc": "invalid-time"},
            {**archived(123), "operation_id": "invalid-id"},
            {**archived(124), "result": "secret-result"},
        ]
        store = self.store(records)
        await history.async_set_store(store)
        self.assertEqual(history.snapshot()["previous_sessions"], records[26:120])
        added = [self.append(history) for _ in range(10)]
        snapshot = history.snapshot()
        self.assertEqual(snapshot["previous_sessions"], records[30:120])
        self.assertEqual([row["operation_id"] for row in snapshot["current_session"]], added)

    async def test_load_failure_preserves_current_history_without_exposing_error_details(self):
        history = self.make_history()
        store = self.store([])
        store.async_load.side_effect = ValueError("synthetic-secret-error")
        operation_id = self.append(history)
        with self.assertLogs(history_module.__name__, level="WARNING") as logs:
            await history.async_set_store(store)
        self.assertNotIn("synthetic-secret-error", " ".join(logs.output))
        snapshot = history.snapshot()
        self.assertEqual(snapshot["previous_sessions"], [])
        self.assertEqual(snapshot["current_session"][0]["operation_id"], operation_id)

    async def test_pending_command_cannot_write_after_unload_starts(self):
        history = self.make_history()
        store = self.store([])
        await history.async_set_store(store)
        finished = self.append(history)
        pending = self.start_trace(history)
        saving = asyncio.Event()
        release = asyncio.Event()

        async def save(_):
            saving.set()
            await release.wait()

        store.async_save.side_effect = save
        close = asyncio.create_task(history.async_close())
        try:
            await asyncio.wait_for(saving.wait(), 1)
            history.append(pending, "confirmed", STATE)
            self.assertEqual([row["operation_id"] for row in history.snapshot()["current_session"]], [finished])
            self.assertEqual(store.async_delay_save.call_count, 1)
        finally:
            release.set()
            await close

    @skipUnless(HA_AVAILABLE, "requires Home Assistant Core Store")
    async def test_disk_round_trip_is_private_and_disabling_removes_the_archive(self):
        from homeassistant.core import HomeAssistant

        with TemporaryDirectory() as config:
            hass = HomeAssistant(config)
            entry_id = "synthetic-entry-identifier"
            store = history_module.create_store(hass, entry_id)
            archive = Path(store.path)
            self.assertNotIn(entry_id, archive.name)
            first = self.make_history()
            await first.async_set_store(store)
            self.record_write(first)
            self.assertFalse(archive.exists(), "Recording alone should batch disk writes")
            await first.async_close()

            exported = archive.read_text()
            self.assertEqual(archive.stat().st_mode & 0o077, 0)
            for value in ("synthetic-token", "synthetic-room", "synthetic-home",
                          "synthetic-schedule-name", "invalid-endpoint", "internal_payload"):
                self.assertNotIn(value, exported)
            persisted = json.loads(exported)["data"]["records"]
            self.assertEqual(persisted, first.snapshot()["current_session"])
            self.assertEqual(persisted[0]["writes"], [{
                "endpoint": "setstate",
                "parameters": {"mode": "manual", "temperature_c": 21.5, "deadline_unix": 2_000_000_000},
                "http_status": 200,
                "http_outcome": "success",
            }])
            self.assertEqual(persisted[0]["selected_endpoints"], ["setstate"])

            second = self.make_history()
            reloaded_hass = HomeAssistant(config)
            await second.async_set_store(history_module.create_store(reloaded_hass, entry_id))
            self.assertEqual(second.snapshot()["previous_sessions"], persisted)
            self.assertEqual(second.snapshot()["current_session"], [])
            key = self.append(second)
            await second.async_set_store(None)
            self.assertFalse(archive.exists())
            self.assertFalse(second.snapshot()["persistence_enabled"])
            self.assertEqual(second.snapshot()["previous_sessions"], [])
            self.assertEqual(second.snapshot()["current_session"][0]["operation_id"], key)
            await second.async_close()
            self.assertFalse(archive.exists(), "Closing in memory mode must not recreate it")

    def record_write(self, history):
        trace = self.start_trace(history, action="temperature_duration", value=(21.5, 90), state={
            **STATE, "access_token": "synthetic-token", "room_id": "synthetic-room",
            "schedule_name": "synthetic-schedule-name",
        })
        trace.select("setstate")
        trace.select("invalid-endpoint")
        trace.http("setstate", None, {"home": {"id": "synthetic-home", "rooms": [{
            "id": "synthetic-room", "therm_setpoint_mode": "manual", "therm_setpoint_temperature": 21.5,
            "therm_setpoint_end_time": 2_000_000_000, "internal_payload": "synthetic-token",
        }]}}, 200, "success", False)
        history.append(trace, "confirmed", {**STATE, "room_mode": "manual"})

    @skipUnless(HA_AVAILABLE, "requires Home Assistant Core Store")
    async def test_reopening_after_48_hours_prunes_persisted_records_and_clear_cancels_writes(self):
        from homeassistant.core import HomeAssistant

        with TemporaryDirectory() as config:
            hass = HomeAssistant(config)
            entry_id = "synthetic-entry-expiry"
            store = history_module.create_store(hass, entry_id)
            archive = Path(store.path)
            first = self.make_history()
            await first.async_set_store(store)
            self.append(first)
            await first.async_close()

            self.clock.return_value += timedelta(hours=48)
            second = self.make_history()
            await second.async_set_store(history_module.create_store(hass, entry_id))
            self.assertEqual(second.snapshot()["previous_sessions"], [])
            await second.async_close()
            if archive.exists():
                self.assertEqual(json.loads(archive.read_text())["data"]["records"], [])

            self.append(second)
            self.assertTrue(await second.async_clear())
            self.assertEqual(second.snapshot()["current_session"], [])
            self.assertEqual(second.snapshot()["previous_sessions"], [])
            await second.async_close()
            self.assertFalse(archive.exists())
