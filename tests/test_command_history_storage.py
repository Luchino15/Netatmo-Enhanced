"""Exercise bounded command diagnostics with and without Home Assistant Store."""

import asyncio
from datetime import UTC, datetime, timedelta
import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from types import MappingProxyType, SimpleNamespace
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

    async def test_staged_boost_records_transport_application_and_partial_result_separately(self):
        history = self.make_history()
        frost = {**STATE, "room_mode": "hg", "mode": "hg"}
        auto = {**STATE, "mode": "home"}
        trace = self.start_trace(history, action="cycle_boost", value=None, state=frost)
        trace.resolve_cycle("boost", 30)
        trace.http("homesdata", None, None, 200, "success", False)
        trace.http("setstate", None, {"home": {"rooms": [{"therm_setpoint_mode": "home"}]}},
                   200, "success", False, stage="release_local_frost_guard")
        trace.application("accepted")
        trace.row["confirmation"] = "push"
        trace.intermediate(auto, "push")
        trace.http("setstate", None, {"home": {"rooms": [{
            "therm_setpoint_mode": "max", "therm_setpoint_end_time": 2_000_000_000,
        }]}}, 200, "success", False, 30, stage="activate_boost")
        trace.application("rejected", {
            "access_token": "fixture-oauth-token",
            "error": {"code": 17, "message": "fixture-private-error"},
            "body": {"errors": [
                {"code": "fixture-code-string"},
                {"code": True},
                {"code": 50_000_000},
                {"code": 31, "room_id": "fixture-room-id"},
            ], "code": 44},
        })
        result, reason = trace.failed("api_rejected")
        history.append(trace, result, auto, reason)
        row, = history.snapshot()["current_session"]
        self.assertEqual(row["action"], "cycle_boost")
        self.assertEqual(row["requested"], {"mode": "max", "duration_minutes": 30})
        self.assertEqual(row["result"], "partial")
        self.assertEqual(row["reason"], "api_rejected")
        self.assertEqual(row["intermediate_confirmation"], "push")
        self.assertNotIn("confirmation", row)
        self.assertEqual(row["before"]["room_mode"], "hg")
        self.assertEqual(row["after"], row["intermediate"])
        self.assertEqual(row["http_request_count"], 3)
        release, boost = row["writes"]
        self.assertEqual((release["stage"], boost["stage"]), ("release_local_frost_guard", "activate_boost"))
        self.assertEqual((release["http_status"], boost["http_status"]), (200, 200))
        self.assertEqual((release["application_outcome"], boost["application_outcome"]), ("accepted", "rejected"))
        self.assertEqual(boost["application_error_codes"], [17, 31])
        self.assertNotIn("fixture-", json.dumps(row))
        loaded = self.make_history()
        await loaded.async_set_store(self.store([row]))
        self.assertEqual(loaded.snapshot()["previous_sessions"], [row])

    async def test_rc2_write_history_without_application_fields_round_trips_unchanged(self):
        history = self.make_history()
        row = archived(1, writes=[{
            "endpoint": "setstate", "parameters": {"mode": "home"}, "http_status": 200,
            "http_outcome": "success",
        }], action="preset", requested={"mode": "schedule"}, confirmation="push")
        await history.async_set_store(self.store([row]))
        self.assertEqual(history.snapshot()["previous_sessions"], [row])

    async def test_reachability_reports_sources_without_turning_unknown_into_a_guard(self):
        history = self.make_history()
        trace = self.start_trace(history, action="boost", value=30)
        trace.observe_reachability("initial", {**STATE, "reachable": True})
        trace.observe_reachability("raw_api", {**STATE, "reachable": None, "reachable_source": "missing"})
        trace.observe_reachability("published", {**STATE, "reachable": None, "reachable_source": "null"})
        trace.preflight_coherence(True)
        trace.intermediate({**STATE, "reachable": True}, "push")
        trace.observe_reachability("before_activation", STATE)
        history.append(trace, "confirmed", {**STATE, "reachable": None, "reachable_source": "invalid"})
        row, = history.snapshot()["current_session"]
        self.assertTrue(row["preflight_coherent"])
        self.assertNotIn("guard_reason", row)
        self.assertEqual(row["reachability"], {
            "initial": {"status": "reachable"},
            "raw_api": {"status": "unknown", "source": "missing"},
            "published": {"status": "unknown", "source": "null"},
            "intermediate": {"status": "reachable"},
            "before_activation": {"status": "unknown"},
            "final": {"status": "unknown", "source": "invalid"},
        })

    @skipUnless(HA_AVAILABLE, "requires Home Assistant Core Store")
    async def test_guard_fields_persist_in_core_store(self):
        from homeassistant.core import HomeAssistant

        with TemporaryDirectory() as config:
            history = self.make_history()
            hass = HomeAssistant(config)
            entry_id = "fixture-entry-history-rc4"
            store = history_module.create_store(hass, entry_id)
            await history.async_set_store(store)
            trace = self.start_trace(history, action="boost", value=90)
            trace.observe_reachability("initial", {**STATE, "reachable": False})
            trace.observe_reachability("raw_api", {**STATE, "reachable": None, "reachable_source": "null"})
            trace.observe_reachability("published", {**STATE, "reachable": False})
            trace.preflight_coherence(False)
            trace.guard("device_unreachable", "preflight")
            trace.guard("api_state_mismatch", "activate_boost")
            history.append(trace, "not_sent", {**STATE, "reachable": False}, "state_changed")
            valid, = history.snapshot()["current_session"]
            self.assertEqual(valid["guard_reason"], "device_unreachable")
            self.assertEqual(valid["guard_stage"], "preflight")
            self.assertEqual(valid["reachability"]["final"], {"status": "unreachable"})
            self.assertFalse(valid["preflight_coherent"])
            await history.async_close()

            reopened = self.make_history()
            reloaded_hass = HomeAssistant(config)
            await reopened.async_set_store(history_module.create_store(reloaded_hass, entry_id))
            self.assertEqual(reopened.snapshot()["previous_sessions"], [valid])
            self.assertNotIn(entry_id, Path(store.path).read_text())

    async def test_invalid_guard_and_reachability_fields_are_dropped_from_the_archive(self):
        record = archived(2, reachability={
            "initial": {"status": "unknown", "source": "private-fixture-source", "raw": "private-fixture-value"},
            "before_activation": {"status": "private-fixture-status"},
            "private-fixture-phase": {"status": "unknown", "source": "missing"},
        }, guard_reason="private-fixture-reason", guard_stage="preflight", preflight_coherent=1)
        loaded = self.make_history()
        await loaded.async_set_store(self.store([record]))
        sanitized, = loaded.snapshot()["previous_sessions"]
        self.assertEqual(sanitized["reachability"], {"initial": {"status": "unknown"}})
        self.assertNotIn("guard_reason", sanitized)
        self.assertNotIn("guard_stage", sanitized)
        self.assertNotIn("preflight_coherent", sanitized)
        self.assertNotIn("private-fixture", json.dumps(sanitized))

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


@skipUnless(HA_AVAILABLE, "requires Home Assistant Core config entries and Store")
class ArchiveLifecycleTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from homeassistant import bootstrap, config_entries, loader
        from homeassistant.core import HomeAssistant
        from homeassistant.helpers import config_entry_oauth2_flow as oauth

        from custom_components.netatmo_enhanced import command_history, coordinator
        from custom_components.netatmo_enhanced.const import DOMAIN, SCOPES

        config = Path(self.enterContext(TemporaryDirectory()))
        (config / "custom_components").symlink_to(
            Path(__file__).resolve().parents[1] / "custom_components", target_is_directory=True,
        )
        self.module = command_history
        self.hass = HomeAssistant(str(config))
        self.addCleanup(self.hass.import_executor.shutdown)
        self.hass.config_entries = config_entries.ConfigEntries(self.hass, {})
        self.hass.config.components.add(DOMAIN)
        loader.async_setup(self.hass)
        self.assertTrue(await bootstrap.async_load_base_functionality(self.hass))
        self.config_entries = self.hass.config_entries
        self.make_entry = config_entries.ConfigEntry
        self.loaded = config_entries.ConfigEntryState.LOADED
        self.enterContext(patch.object(self.config_entries, "async_forward_entry_setups", AsyncMock()))
        self.enterContext(patch.object(self.config_entries, "async_unload_platforms", AsyncMock(return_value=True)))
        self.enterContext(patch.object(coordinator, "async_get_clientsession", Mock()))
        self.enterContext(patch.object(coordinator.EnhancedCoordinator, "_request",
                                       AsyncMock(side_effect=AssertionError("Unexpected Netatmo transport"))))
        self.enterContext(patch.object(coordinator.EnhancedCoordinator, "_read_snapshots",
                                       AsyncMock(return_value={"synthetic-module": STATE})))
        implementation = oauth.LocalOAuth2Implementation(
            self.hass, "offline-app", "offline-client", "offline-secret",
            "https://example.test/authorize", "https://example.test/token",
        )
        oauth.async_register_implementation(self.hass, DOMAIN, implementation)
        self.scope = sorted(SCOPES)
        self.domain = DOMAIN

    async def add_entry(self, entry_id):
        entry = self.make_entry(
            domain=self.domain, entry_id=entry_id, title="Offline thermostat", source="user",
            data={"auth_implementation": "offline-app", "token": {
                "scope": self.scope, "access_token": "offline-token", "expires_at": time() + 3600,
            }},
            options={self.module.PERSIST_COMMAND_HISTORY: True}, version=1, minor_version=1,
            unique_id=entry_id, discovery_keys=MappingProxyType({}), subentries_data=None,
        )
        await self.config_entries.async_add(entry)
        self.assertIs(entry.state, self.loaded)
        self.addAsyncCleanup(self.unload_entry, entry_id)
        return entry

    async def unload_entry(self, entry_id):
        if self.config_entries.async_get_entry(entry_id) is not None:
            await self.config_entries.async_unload(entry_id)

    @staticmethod
    def record(history):
        trace = history.start("preset", "schedule", STATE)
        history.append(trace, "confirmed", STATE)
        return trace.row["operation_id"]

    async def test_native_reload_preserves_archive_and_removal_clears_only_the_selected_entry(self):
        removed = await self.add_entry("synthetic-removed-entry")
        retained = await self.add_entry("synthetic-retained-entry")
        removed_store = self.module.create_store(self.hass, removed.entry_id)
        retained_store = self.module.create_store(self.hass, retained.entry_id)
        removed_path, retained_path = Path(removed_store.path), Path(retained_store.path)
        removed_record = self.record(removed.runtime_data.command_history)
        retained_record = self.record(retained.runtime_data.command_history)

        for entry in (removed, retained):
            self.assertTrue(await self.config_entries.async_reload(entry.entry_id))
            self.assertIs(entry.state, self.loaded)
            self.assertEqual(entry.runtime_data.command_history.snapshot()["current_session"], [])
        self.assertEqual(removed.runtime_data.command_history.snapshot()["previous_sessions"][0]["operation_id"],
                         removed_record)
        self.assertEqual(retained.runtime_data.command_history.snapshot()["previous_sessions"][0]["operation_id"],
                         retained_record)
        self.assertTrue(removed_path.is_file())
        retained_archive = retained_path.read_bytes()

        self.assertEqual(await self.config_entries.async_remove(removed.entry_id), {"require_restart": False})
        self.assertIsNone(self.config_entries.async_get_entry(removed.entry_id))
        self.assertFalse(removed_path.exists())
        self.assertIs(self.config_entries.async_get_entry(retained.entry_id), retained)
        self.assertIs(retained.state, self.loaded)
        self.assertEqual(retained_path.read_bytes(), retained_archive)

    async def test_native_removal_waits_for_an_inflight_delayed_save(self):
        entry = await self.add_entry("synthetic-entry-with-save")
        history = entry.runtime_data.command_history
        store = self.module.create_store(self.hass, entry.entry_id)
        archive = Path(store.path)
        saving = asyncio.Event()
        release_save = asyncio.Event()
        removing = asyncio.Event()
        actual_write = store._io.async_write
        actual_remove = store.async_remove

        async def hold_write(mode, payload):
            saving.set()
            await release_save.wait()
            await actual_write(mode, payload)

        async def mark_removal():
            removing.set()
            await actual_remove()

        with (patch.object(self.module, "SAVE_DELAY", 0),
              patch.object(store._io, "async_write", hold_write),
              patch.object(store, "async_remove", mark_removal)):
            self.record(history)
            await asyncio.wait_for(saving.wait(), 5)
            delete = asyncio.create_task(self.config_entries.async_remove(entry.entry_id))
            try:
                await asyncio.wait_for(removing.wait(), 5)
                self.assertFalse(delete.done())
            finally:
                release_save.set()
                self.assertEqual(await asyncio.wait_for(delete, 5), {"require_restart": False})

        self.record(history)
        await self.hass.async_block_till_done()
        self.assertFalse(archive.exists())
