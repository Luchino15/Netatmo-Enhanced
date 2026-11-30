"""Offline HTTP failures, read recovery, and guarded command confirmation."""

import asyncio
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from aiohttp import ClientConnectionError

from push_harness import HA_AVAILABLE, PushHarness, load_runtime
from push_payloads import MODULE, heating_mode_event, room_event, schedule_event, season_event


WRITE = "setstate"
READ = ["homesdata", "homestatus"]


class ManualClock:
    """Advance wall time and coordinator monotonic time during simulated waits."""

    def __init__(self):
        self.seconds = 30_000.0
        self.wall = datetime(2034, 3, 21, tzinfo=UTC)
        self.sleeps = []

    def monotonic(self):
        return self.seconds

    def now(self):
        return self.wall

    def advance(self, seconds):
        self.seconds += seconds
        self.wall += timedelta(seconds=seconds)

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.advance(seconds)
        await asyncio.sleep(0)


class CommandResilienceTests(IsolatedAsyncioTestCase):
    async def start(self, *, mode="push", command_cache=False, multi=False):
        self.clock = ManualClock()
        self.module, adapter = load_runtime(HA_AVAILABLE)
        for target, attr, value in (
            (self.module, "monotonic", self.clock.monotonic),
            (self.module, "utc_now", self.clock.now),
            (self.module, "async_sleep", self.clock.sleep),
            (self.module, "COMMAND_PUSH_WAIT_SECONDS", 0.02),
            (adapter, "monotonic", self.clock.monotonic),
        ):
            replace = patch.object(target, attr, value)
            replace.start()
            self.addCleanup(replace.stop)
        self.harness = await PushHarness.create(mode=mode, command_cache=command_cache, multi=multi)
        self.addAsyncCleanup(self.harness.stop)
        self.harness.api_calls.clear()
        self.harness.api_payloads.clear()
        self.coordinator = self.harness.coordinator

    @property
    def state(self):
        return self.harness.state[MODULE]

    async def command(self, kind="temperature", value=24):
        await asyncio.wait_for(self.coordinator.async_command(MODULE, kind, value), 1)

    async def room_push(self, sequence, **fields):
        self.assertEqual(await self.harness.push(room_event(sequence, **fields)), 200)

    async def manual_push(self, sequence, target=24):
        await self.room_push(sequence, therm_setpoint_mode="manual", therm_setpoint_temperature=target)

    @staticmethod
    def written_room(kwargs):
        return kwargs["json"]["home"]["rooms"][0]

    async def test_reads_recover_independently_without_repeating_successful_reads(self):
        await self.start()
        attempts = {"homesdata": 0, "homestatus": 0}
        self.harness.status["rooms"][0]["therm_measured_temperature"] = 21.5

        async def hook(endpoint, _kwargs):
            attempts[endpoint] += 1
            if attempts[endpoint] == 1:
                return (502 if endpoint == "homesdata" else 504), None, {}

        self.harness.http_hook = hook
        timing = {}
        await self.coordinator.async_refresh_for("periodic", timing)
        self.assertEqual(self.harness.api_calls, ["homesdata", "homesdata", "homestatus", "homestatus"])
        self.assertEqual(timing["outcome"], "success")
        self.assertTrue(self.coordinator.last_update_success)
        self.assertEqual(self.state["current_temperature"], 21.5)
        self.assertEqual(self.clock.sleeps, [2, 2])

    async def test_read_network_error_can_recover(self):
        await self.start()

        async def hook(endpoint, _kwargs):
            if endpoint == "homestatus" and self.harness.api_calls.count(endpoint) == 1:
                raise ClientConnectionError("synthetic connection failure")

        self.harness.http_hook = hook
        timing = {}
        await self.coordinator.async_refresh_for("periodic", timing)
        self.assertEqual(self.harness.api_calls, ["homesdata", "homestatus", "homestatus"])
        self.assertEqual(timing["outcome"], "success")

    async def test_read_honors_retry_after_http_date_within_inline_window(self):
        await self.start()
        retry_at = format_datetime(self.clock.now() + timedelta(seconds=4), usegmt=True)

        async def hook(endpoint, _kwargs):
            if self.harness.api_calls.count(endpoint) == 1 and endpoint == "homesdata":
                return 503, None, {"Retry-After": retry_at}

        self.harness.http_hook = hook
        timing = {}
        await self.coordinator.async_refresh_for("periodic", timing)
        self.assertEqual(self.clock.sleeps, [4])
        self.assertEqual(self.harness.api_calls, ["homesdata", "homesdata", "homestatus"])
        self.assertEqual(timing["outcome"], "success")

    async def test_long_read_retry_after_defers_api_but_leaves_push_active(self):
        await self.start()

        async def hook(endpoint, _kwargs):
            if endpoint == "homesdata":
                return 503, None, {"Retry-After": "25"}

        self.harness.http_hook = hook
        timing = {}
        await self.coordinator.async_refresh_for("periodic", timing)
        self.assertEqual(timing["outcome"], "failed")
        self.assertEqual(self.clock.sleeps, [])
        self.assertEqual(self.harness.api_calls, ["homesdata"])
        await self.room_push(101, humidity=57)
        self.assertEqual(self.state["humidity"], 57)

        self.clock.advance(24)
        await self.coordinator.async_refresh_for("periodic")
        self.assertEqual(self.harness.api_calls, ["homesdata"])
        self.clock.advance(1)
        self.harness.status["rooms"][0]["humidity"] = 57
        self.harness.http_hook = None
        await self.coordinator.async_refresh_for("periodic")
        self.assertEqual(self.harness.api_calls, ["homesdata"] + READ)
        self.assertTrue(self.coordinator.last_update_success)

    async def test_read_retries_are_bounded(self):
        await self.start()

        async def hook(_endpoint, _kwargs):
            return 504, None, {}

        self.harness.http_hook = hook
        timing = {}
        await self.coordinator.async_refresh_for("periodic", timing)
        self.assertEqual(self.clock.sleeps, [2])
        self.assertEqual(self.harness.api_calls, ["homesdata", "homesdata"])
        self.assertEqual(timing["outcome"], "failed")
        self.assertTrue(self.coordinator.last_update_success)

    async def test_permanent_read_error_does_not_retry(self):
        await self.start()

        async def hook(_endpoint, _kwargs):
            return 400, None, {}

        self.harness.http_hook = hook
        timing = {}
        await self.coordinator.async_refresh_for("periodic", timing)
        self.assertEqual(self.harness.api_calls, ["homesdata"])
        self.assertEqual(timing["outcome"], "failed")
        self.assertFalse(self.coordinator.last_update_success)

    async def test_explicit_write_rejection_does_not_retry_even_with_matching_push(self):
        await self.start()

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE:
                await self.manual_push(101)
                return 400, None, {}

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.command()
        self.assertEqual(self.harness.api_calls.count(WRITE), 1)
        self.assertEqual(self.harness.api_calls[-1], WRITE)
        self.assertEqual(self.state["target_temperature"], 24)

    async def test_early_matching_push_resolves_ambiguous_write_without_retry(self):
        await self.start()

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE:
                await self.manual_push(101)
                return 504, None, {}

        self.harness.http_hook = hook
        await self.command()
        self.assertEqual(self.harness.api_calls, READ + [WRITE])
        self.assertEqual(self.state["target_temperature"], 24)

    async def test_early_matching_push_confirms_write_during_retry_after(self):
        await self.start()

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE:
                await self.manual_push(101)
                return 503, None, {"Retry-After": "25"}

        self.harness.http_hook = hook
        await self.command()
        self.assertEqual(self.harness.api_calls, READ + [WRITE])
        self.assertEqual(self.state["target_temperature"], 24)
        self.assertEqual(self.clock.sleeps, [])
        await self.coordinator.async_refresh_for("periodic")
        self.assertEqual(self.harness.api_calls, READ + [WRITE])
        self.assertEqual(self.coordinator.cloud_diagnostics()["api_recovery"]["writes_verified_after_error"], 1)

    async def test_setthermmode_503_confirms_preset_without_repeating_write(self):
        await self.start()

        async def hook(endpoint, kwargs):
            if endpoint == "setthermmode":
                self.assertEqual(kwargs["data"]["mode"], "away")
                self.assertEqual(await self.harness.push(heating_mode_event("away")), 200)
                return 503, None, {}

        self.harness.http_hook = hook
        await self.command("preset", "away")
        self.assertEqual(self.harness.api_calls, READ + ["setthermmode"])
        self.assertEqual(self.state["home_mode"], "away")
        self.assertEqual(self.coordinator.cloud_diagnostics()["api_recovery"]["write_retries_avoided"], 1)

    async def test_setthermmode_503_preserves_verified_two_stage_return(self):
        await self.start()
        self.harness.home["therm_mode"] = "away"
        self.harness.status["rooms"][0].update(therm_setpoint_mode="manual", therm_setpoint_temperature=22)

        async def hook(endpoint, kwargs):
            if endpoint == "setthermmode":
                self.assertEqual(kwargs["data"]["mode"], "schedule")
                self.harness.home["therm_mode"] = "schedule"
                return 503, None, {}
            if endpoint == WRITE:
                self.assertEqual(self.written_room(kwargs)["therm_setpoint_mode"], "home")
                await self.room_push(101, therm_setpoint_mode="home", therm_setpoint_temperature=19)

        self.harness.http_hook = hook
        await self.command("preset", "schedule")
        self.assertEqual(self.harness.api_calls, READ + ["setthermmode"] + READ + [WRITE])
        self.assertEqual((self.state["home_mode"], self.state["room_mode"]), ("schedule", "home"))

    async def test_applied_ambiguous_write_reconciles_without_duplicate(self):
        await self.start()

        async def hook(endpoint, kwargs):
            if endpoint == WRITE:
                self.harness.status["rooms"][0].update(self.written_room(kwargs))
                raise TimeoutError("synthetic timeout after device apply")

        self.harness.http_hook = hook
        await self.command()
        self.assertEqual(self.harness.api_calls, READ + [WRITE] + READ)
        self.assertEqual(self.state["target_temperature"], 24)

    async def test_bodyless_success_is_verified_without_repeating_the_write(self):
        await self.start()

        async def hook(endpoint, kwargs):
            if endpoint == WRITE:
                self.harness.status["rooms"][0].update(self.written_room(kwargs))
                return 204, None, {}

        self.harness.http_hook = hook
        await self.command("temperature_duration", (24, 30))
        self.assertEqual(self.harness.api_calls, READ + [WRITE] + READ)
        self.assertEqual(self.coordinator.cloud_diagnostics()["api_recovery"]["write_retries_avoided"], 1)

    async def test_incomplete_success_does_not_authorize_a_resend(self):
        await self.start()

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE:
                return 200, {}, {}

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.command("temperature_duration", (24, 30))
        self.assertEqual(self.harness.api_calls, READ + [WRITE] + READ)
        self.assertEqual(self.coordinator.cloud_diagnostics()["api_recovery"]["writes_unresolved_after_error"], 1)

    async def test_partial_signed_event_cannot_replace_authoritative_confirmation(self):
        await self.start()

        async def hook(endpoint, kwargs):
            if endpoint == WRITE:
                await self.room_push(101, therm_setpoint_mode="manual")
                self.harness.status["rooms"][0].update(self.written_room(kwargs))

        self.harness.http_hook = hook
        await self.command()
        self.assertEqual(self.harness.api_calls, READ + [WRITE] + READ)
        self.assertEqual(self.state["target_temperature"], 24)

    async def test_implicit_temperature_unknown_outcome_never_repeats_write(self):
        await self.start()

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE:
                return 502, None, {}

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.command()
        self.assertEqual(self.harness.api_calls.count(WRITE), 1)
        self.assertEqual(self.harness.api_calls[-2:], READ)
        self.assertEqual(self.state["target_temperature"], 20)

    async def test_invalid_signature_does_not_resolve_ambiguous_write(self):
        await self.start()

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE:
                payload = room_event(101, therm_setpoint_mode="manual", therm_setpoint_temperature=24)
                self.assertEqual(await self.harness.push(payload, signature="0" * 64), 403)
                raise ClientConnectionError("synthetic connection interrupted")

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.command()
        self.assertEqual(self.harness.api_calls.count(WRITE), 1)
        self.assertEqual(self.state["target_temperature"], 20)

    async def test_one_safe_retry_preserves_original_timed_write_payload(self):
        await self.start()
        requested_at = int(self.clock.now().timestamp())
        writes = []

        async def hook(endpoint, kwargs):
            if endpoint != WRITE:
                return None
            fields = self.written_room(kwargs)
            writes.append(fields)
            if len(writes) == 1:
                return 504, None, {}
            await self.room_push(101, **{key: value for key, value in fields.items() if key != "id"})

        self.harness.http_hook = hook
        await self.command("temperature_duration", (24, 30))
        self.assertEqual(len(writes), 2)
        self.assertEqual(writes[0], writes[1])
        self.assertEqual(writes[1]["therm_setpoint_end_time"], requested_at + 1800)
        self.assertEqual(self.harness.api_calls, READ + [WRITE] + READ * 2 + [WRITE])
        self.assertGreater(self.clock.now().timestamp(), requested_at)
        self.assertEqual(self.state["setpoint_end_time"], requested_at + 1800)

    async def test_second_ambiguous_write_is_verified_without_a_third_send(self):
        await self.start()

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE:
                return 502, None, {}

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.command("temperature_duration", (24, 30))
        self.assertEqual(self.harness.api_calls.count(WRITE), 2)
        self.assertEqual(self.harness.api_calls[-2:], READ)
        self.assertEqual(self.state["room_mode"], "home")

    async def test_external_push_cancels_retry_even_if_raw_api_is_unchanged(self):
        await self.start()

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE:
                await self.manual_push(101, target=22)
                return 504, None, {}

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.command("temperature_duration", (24, 30))
        self.assertEqual(self.harness.api_calls.count(WRITE), 1)
        self.assertEqual(self.state["target_temperature"], 22)

    async def test_reopening_cloud_push_does_not_restore_retry_permission(self):
        await self.start()

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE:
                await self.harness.adapter.async_set_mode("receive")
                await self.manual_push(101, target=22)
                await self.harness.adapter.async_set_mode("push")
                return 503, None, {}

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.command("temperature_duration", (24, 30))
        self.assertEqual(self.harness.api_calls, READ + [WRITE] + READ)

    async def test_schedule_inventory_change_prevents_resending_obsolete_id(self):
        await self.start()
        write = "switchhomeschedule"

        async def hook(endpoint, kwargs):
            if endpoint == write:
                self.assertEqual(kwargs["data"]["schedule_id"], self.harness.home["schedules"][1]["id"])
                return 503, None, {}
            if endpoint == "homesdata" and write in self.harness.api_calls:
                schedule = self.harness.home["schedules"][1]
                schedule["name"] = "Renamed"
                self.harness.home["schedules"].append({
                    "name": "Winter alternate", "id": "new-inventory-id", "type": "therm",
                })

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.command("schedule", "Winter alternate")
        self.assertEqual(self.harness.api_calls, READ + [write] + READ)

    async def test_api_change_between_verification_reads_cancels_retry(self):
        await self.start()
        reads_after_write = 0

        async def hook(endpoint, _kwargs):
            nonlocal reads_after_write
            if endpoint == WRITE:
                return 504, None, {}
            if endpoint == "homestatus" and WRITE in self.harness.api_calls:
                reads_after_write += 1
                if reads_after_write == 2:
                    self.harness.status["rooms"][0].update(
                        therm_setpoint_mode="manual", therm_setpoint_temperature=22,
                    )

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.command("temperature_duration", (24, 30))
        self.assertEqual(self.harness.api_calls.count(WRITE), 1)
        self.assertEqual(reads_after_write, 2)
        self.assertEqual(self.state["target_temperature"], 22)

    async def test_retry_does_not_send_an_expired_timed_deadline(self):
        await self.start()

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE:
                self.clock.advance(61)
                raise TimeoutError("synthetic timeout spanning expiry")

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.command("temperature_duration", (24, 1))
        self.assertEqual(self.harness.api_calls.count(WRITE), 1)
        self.assertEqual(self.state["room_mode"], "home")

    async def test_newer_queued_command_in_another_room_of_same_home_cancels_retry(self):
        await self.start(multi=True)
        first_started = asyncio.Event()
        release_first = asyncio.Event()
        other_module = "demo-module-2"
        other_room = "demo-room-2"
        writes = []

        async def hook(endpoint, kwargs):
            if endpoint != WRITE:
                return None
            fields = self.written_room(kwargs)
            writes.append(fields["id"])
            if len(writes) == 1:
                first_started.set()
                await release_first.wait()
                return 504, None, {}
            other_room_event = room_event(
                101, room_id=other_room, therm_setpoint_mode="manual", therm_setpoint_temperature=23,
            )
            self.assertEqual(await self.harness.push(other_room_event), 200)

        self.harness.http_hook = hook
        first = asyncio.create_task(self.coordinator.async_command(MODULE, "temperature_duration", (24, 30)))
        second = None
        try:
            await asyncio.wait_for(first_started.wait(), 1)
            second = asyncio.create_task(self.coordinator.async_command(other_module, "temperature", 23))
            await asyncio.sleep(0)
            self.assertFalse(second.done())
            self.assertEqual(writes, [self.state["room_id"]])
            release_first.set()
            with self.assertRaises(self.module.HomeAssistantError):
                await asyncio.wait_for(first, 1)
            await asyncio.wait_for(second, 1)
        finally:
            release_first.set()
            tasks = [task for task in (first, second) if task is not None]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.assertEqual(writes, [self.state["room_id"], other_room])
        self.assertEqual(self.harness.state[other_module]["target_temperature"], 23)

    async def test_fresh_confirmed_cloud_cache_skips_preflight_and_reads_no_api(self):
        await self.start(command_cache=True)

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE:
                await self.manual_push(101)

        self.harness.http_hook = hook
        await self.command()
        self.assertEqual(self.harness.api_calls, [WRITE])
        self.assertEqual(self.state["target_temperature"], 24)

    async def test_cache_without_push_confirmation_still_reads_after_write(self):
        await self.start(command_cache=True)

        async def hook(endpoint, kwargs):
            if endpoint == WRITE:
                self.harness.status["rooms"][0].update(self.written_room(kwargs))

        self.harness.http_hook = hook
        await self.command()
        self.assertEqual(self.harness.api_calls, [WRITE] + READ)
        self.assertEqual(self.state["target_temperature"], 24)

    async def test_stale_cloud_cache_requires_preflight(self):
        await self.start(command_cache=True)
        self.clock.advance(61)

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE:
                await self.manual_push(101)

        self.harness.http_hook = hook
        await self.command()
        self.assertEqual(self.harness.api_calls, READ + [WRITE])

    async def test_cache_expires_during_oauth_and_fresh_preflight_runs_before_write(self):
        await self.start(command_cache=True)
        clock_advanced = False

        async def ensure_token():
            nonlocal clock_advanced
            if not self.harness.api_calls and not clock_advanced:
                self.clock.advance(61)
                clock_advanced = True

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE:
                await self.manual_push(101)

        self.harness.oauth.async_ensure_token_valid.side_effect = ensure_token
        self.harness.http_hook = hook
        await self.command()
        self.assertTrue(clock_advanced)
        self.assertEqual(self.harness.api_calls, READ + [WRITE])
        self.assertEqual(self.state["target_temperature"], 24)
        recovery = self.coordinator.cloud_diagnostics()["api_recovery"]
        self.assertEqual(recovery.get("command_preflights_skipped", 0), 0)
        self.assertEqual(recovery.get("command_preflight_requests_avoided", 0), 0)

    async def test_unverified_registration_requires_preflight(self):
        await self.start(command_cache=True)
        self.harness.adapter.registration = "post_unconfirmed"

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE:
                await self.manual_push(101)

        self.harness.http_hook = hook
        await self.command()
        self.assertEqual(self.harness.api_calls, READ + [WRITE])

    async def test_pending_reconciliation_requires_preflight(self):
        await self.start(command_cache=True)
        self.assertEqual(await self.harness.push(schedule_event("unknown-synthetic-id")), 200)

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE:
                await self.manual_push(101)

        self.harness.http_hook = hook
        await self.command()
        self.assertEqual(self.harness.api_calls, READ + [WRITE])

    async def test_unhealthy_api_requires_preflight_even_with_recent_cloud_cache(self):
        await self.start(command_cache=True)

        async def unavailable(_endpoint, _kwargs):
            return 502, None, {}

        self.harness.http_hook = unavailable
        timing = {}
        await self.coordinator.async_refresh_for("periodic", timing)
        self.assertEqual(timing["outcome"], "failed")
        self.assertTrue(self.coordinator.last_update_success)
        self.harness.api_calls.clear()

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE:
                await self.manual_push(101)

        self.harness.http_hook = hook
        await self.command()
        self.assertEqual(self.harness.api_calls, READ + [WRITE])

    async def test_receive_only_uses_fresh_preflight_and_verifies_via_api(self):
        await self.start(mode="receive", command_cache=True)

        async def hook(endpoint, kwargs):
            if endpoint == WRITE:
                self.harness.status["rooms"][0].update(self.written_room(kwargs))
                await self.manual_push(101)
                self.assertEqual(self.state["room_mode"], "home")

        self.harness.http_hook = hook
        await self.command()
        self.assertEqual(self.harness.api_calls, READ + [WRITE] + READ)
        self.assertEqual(self.state["target_temperature"], 24)

    async def test_cached_command_revalidates_season_after_oauth(self):
        await self.start(command_cache=True)

        async def ensure_token():
            if not self.harness.api_calls:
                self.assertEqual(await self.harness.push(season_event("cooling")), 200)

        self.harness.oauth.async_ensure_token_valid.side_effect = ensure_token
        with self.assertRaises(self.module.HomeAssistantError):
            await self.command()
        self.assertEqual(self.harness.api_calls, [])
        self.assertEqual(self.state["season"], "cooling")

    async def test_write_rate_limit_blocks_other_requests_until_retry_after(self):
        await self.start()

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE:
                return 429, None, {"Retry-After": "1000"}

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.command()
        self.assertEqual(self.harness.api_calls.count(WRITE), 1)
        self.assertEqual(self.harness.api_calls[-1], WRITE)
        before_cooldown = self.harness.api_calls.copy()
        self.clock.advance(999)
        await self.coordinator.async_refresh_for("periodic")
        self.assertEqual(self.harness.api_calls, before_cooldown)

        self.clock.advance(1)
        self.harness.http_hook = None
        await self.coordinator.async_refresh_for("periodic")
        self.assertTrue(self.coordinator.last_update_success)
        self.assertEqual(self.harness.api_calls[len(before_cooldown):], ["homesdata", "homestatus"])
