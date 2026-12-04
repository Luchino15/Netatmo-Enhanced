"""Verify that staged Boost cannot outlive its confirmed scope or original intent."""

import asyncio
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from push_harness import HA_AVAILABLE, PushHarness, load_runtime
from push_payloads import (
    HOME, MODULE, ROOM, WINTER_ALT, heating_mode_event, room_event, schedule_event, season_event,
)
from test_command_resilience import ManualClock


WRITE = "setstate"
READ = ["homesdata", "homestatus"]


class StagedBoostConcurrencyTests(IsolatedAsyncioTestCase):
    async def start(self, *, multi=False):
        self.clock = ManualClock()
        self.module, adapter = load_runtime(HA_AVAILABLE)
        for target, attribute, value in (
            (self.module, "monotonic", self.clock.monotonic),
            (self.module, "utc_now", self.clock.now),
            (self.module, "async_sleep", self.clock.sleep),
            (self.module, "COMMAND_PUSH_WAIT_SECONDS", 0.02),
            (adapter, "monotonic", self.clock.monotonic),
        ):
            replacement = patch.object(target, attribute, value)
            replacement.start()
            self.addCleanup(replacement.stop)
        self.harness = await PushHarness.create(multi=multi)
        self.addAsyncCleanup(self.harness.stop)
        self.coordinator = self.harness.coordinator
        self.harness.status["rooms"][0].update(
            therm_setpoint_mode="hg", therm_setpoint_temperature=8, therm_setpoint_end_time=None,
        )
        await self.coordinator.async_refresh_for("periodic")
        self.harness.api_calls.clear()
        self.harness.api_payloads.clear()

    @property
    def state(self):
        return self.harness.state[MODULE]

    @property
    def written_modes(self):
        return [
            kwargs["json"]["home"]["rooms"][0]["therm_setpoint_mode"]
            for endpoint, kwargs in zip(self.harness.api_calls, self.harness.api_payloads, strict=True)
            if endpoint == WRITE
        ]

    async def boost(self, minutes=30):
        await asyncio.wait_for(self.coordinator.async_command(MODULE, "boost", minutes), 1)

    async def deliver(self, payload):
        self.assertEqual(await self.harness.push(payload), 200)

    @staticmethod
    def release_fields():
        return {
            "therm_setpoint_mode": "home", "therm_setpoint_temperature": 19,
            "therm_setpoint_end_time": None,
        }

    async def complete_release(self, kwargs, *, push=True):
        self.assertEqual(kwargs["json"], {"home": {"id": HOME, "rooms": [{
            "id": ROOM, "therm_setpoint_mode": "home",
        }]}})
        fields = self.release_fields()
        self.harness.status["rooms"][0].update(fields)
        if push:
            await self.deliver(room_event(101, **fields))

    async def complete_boost(self, kwargs):
        fields = kwargs["json"]["home"]["rooms"][0]
        self.assertEqual(set(fields), {"id", "therm_setpoint_mode", "therm_setpoint_end_time"})
        self.assertEqual(fields["id"], ROOM)
        self.assertEqual(fields["therm_setpoint_mode"], "max")
        observed = {
            "therm_setpoint_mode": "max", "therm_setpoint_temperature": None,
            "therm_setpoint_end_time": fields["therm_setpoint_end_time"],
        }
        self.harness.status["rooms"][0].update(observed)
        await self.deliver(room_event(102, **observed))

    async def interrupt_after_release(self, interrupt):
        triggered = False

        async def hook(endpoint, kwargs):
            if endpoint == WRITE and self.written_modes == ["home"]:
                await self.complete_release(kwargs)

        async def ensure_token():
            nonlocal triggered
            if not triggered and self.written_modes == ["home"]:
                triggered = True
                await interrupt()

        self.harness.http_hook = hook
        self.harness.oauth.async_ensure_token_valid.side_effect = ensure_token
        with self.assertRaises(self.module.HomeAssistantError):
            await self.boost()
        self.assertTrue(triggered)
        self.assertEqual(self.written_modes, ["home"])
        self.assertNotIn("setthermmode", self.harness.api_calls)

    async def test_external_timed_manual_override_blocks_boost(self):
        await self.start()

        async def interrupt():
            await self.deliver(room_event(102, therm_setpoint_mode="manual",
                                          therm_setpoint_temperature=22, therm_setpoint_end_time=2_100_000_000))

        await self.interrupt_after_release(interrupt)
        self.assertEqual((self.state["room_mode"], self.state["target_temperature"]), ("manual", 22))
        self.assertEqual(self.state["setpoint_end_time"], 2_100_000_000)

    async def test_external_room_aba_blocks_boost_even_if_intermediate_state_is_restored(self):
        await self.start()

        async def interrupt():
            await self.deliver(room_event(102, therm_setpoint_mode="manual", therm_setpoint_temperature=22))
            await self.deliver(room_event(103, **self.release_fields()))
            self.assertEqual((self.state["room_mode"], self.state["target_temperature"]), ("home", 19))

        await self.interrupt_after_release(interrupt)
        self.assertEqual(self.state["room_mode"], "home")

    async def test_external_season_change_blocks_boost(self):
        await self.start()

        async def interrupt():
            await self.deliver(season_event("cooling"))

        await self.interrupt_after_release(interrupt)
        self.assertEqual(self.state["season"], "cooling")

    async def test_external_home_mode_change_blocks_boost(self):
        await self.start()

        async def interrupt():
            await self.deliver(heating_mode_event("away"))

        await self.interrupt_after_release(interrupt)
        self.assertEqual(self.state["home_mode"], "away")

    async def test_schedule_change_blocks_boost_even_if_home_mode_is_unchanged(self):
        await self.start()

        async def interrupt():
            await self.deliver(schedule_event(WINTER_ALT))

        await self.interrupt_after_release(interrupt)
        self.assertEqual(self.state["home_mode"], "schedule")
        self.assertEqual(self.state["active_schedule_id"], WINTER_ALT)

    async def test_ambient_update_during_second_oauth_wait_does_not_invalidate_boost(self):
        await self.start()
        delivered = False

        async def hook(endpoint, kwargs):
            if endpoint == WRITE and self.written_modes == ["home"]:
                await self.complete_release(kwargs)
            if endpoint == WRITE and self.written_modes == ["home", "max"]:
                await self.complete_boost(kwargs)

        async def ensure_token():
            nonlocal delivered
            if not delivered and self.written_modes == ["home"]:
                delivered = True
                await self.deliver(room_event(102, humidity=57, therm_measured_temperature=21))

        self.harness.http_hook = hook
        self.harness.oauth.async_ensure_token_valid.side_effect = ensure_token
        await self.boost()
        self.assertTrue(delivered)
        self.assertEqual(self.written_modes, ["home", "max"])
        self.assertEqual((self.state["room_mode"], self.state["humidity"]), ("max", 57))

    async def test_webhook_stream_loss_and_restoration_invalidates_staged_intent(self):
        await self.start()

        async def interrupt():
            await self.harness.adapter.async_set_mode("receive")
            await self.harness.adapter.async_set_mode("push")

        await self.interrupt_after_release(interrupt)
        self.assertTrue(self.coordinator.cloud_push)
        self.assertEqual(self.state["room_mode"], "home")

    async def test_signed_webhook_deletion_after_first_confirmation_blocks_boost(self):
        await self.start()

        async def interrupt():
            await self.deliver({"push_type": "webhook_deletion", "user_id": "demo-user", "home_id": HOME})

        await self.interrupt_after_release(interrupt)
        self.assertFalse(self.harness.adapter.push_available)
        self.assertEqual(self.state["room_mode"], "home")

    async def test_relocated_device_cannot_confirm_intermediate_status(self):
        await self.start()
        moved_room = "fixture-relocated-room"

        async def hook(endpoint, kwargs):
            if endpoint == WRITE and self.written_modes == ["home"]:
                await self.complete_release(kwargs, push=False)
                self.harness.home["modules"][0]["room_id"] = moved_room
                self.harness.home["rooms"][0]["id"] = moved_room
                self.harness.status["rooms"][0]["id"] = moved_room

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.boost()
        self.assertEqual(self.written_modes, ["home"])
        self.assertEqual(self.state["room_id"], moved_room)

    async def test_unreachable_room_cannot_confirm_intermediate_status(self):
        await self.start()

        async def hook(endpoint, kwargs):
            if endpoint == WRITE and self.written_modes == ["home"]:
                await self.complete_release(kwargs, push=False)
                self.harness.status["modules"][0]["reachable"] = False

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.boost()
        self.assertEqual(self.written_modes, ["home"])
        self.assertIs(self.state["reachable"], False)

    async def test_newer_command_in_another_room_supersedes_staged_boost(self):
        await self.start(multi=True)
        other_module, other_room = "demo-module-2", "demo-room-2"
        releasing_room = asyncio.Event()
        allow_release = asyncio.Event()

        async def hook(endpoint, kwargs):
            if endpoint != WRITE:
                return None
            if self.written_modes == ["home"]:
                await self.complete_release(kwargs)
                releasing_room.set()
                await allow_release.wait()
            elif self.written_modes == ["home", "manual"]:
                self.assertEqual(kwargs["json"]["home"]["rooms"][0]["id"], other_room)
                await self.deliver(room_event(
                    102, room_id=other_room, therm_setpoint_mode="manual", therm_setpoint_temperature=23,
                ))

        self.harness.http_hook = hook
        original = asyncio.create_task(self.boost())
        newer = None
        try:
            await asyncio.wait_for(releasing_room.wait(), 1)
            newer = asyncio.create_task(self.coordinator.async_command(other_module, "temperature", 23))
            await asyncio.sleep(0)
            self.assertFalse(newer.done())
            allow_release.set()
            with self.assertRaises(self.module.HomeAssistantError):
                await original
            await asyncio.wait_for(newer, 1)
        finally:
            allow_release.set()
            tasks = [task for task in (original, newer) if task is not None]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.assertEqual(self.written_modes, ["home", "manual"])
        self.assertEqual(self.state["room_mode"], "home")
        self.assertEqual(self.harness.state[other_module]["target_temperature"], 23)

    async def test_first_503_with_signed_release_does_not_repeat_first_stage(self):
        await self.start()

        async def hook(endpoint, kwargs):
            if endpoint == WRITE and self.written_modes == ["home"]:
                await self.complete_release(kwargs)
                return 503, None, {}
            if endpoint == WRITE and self.written_modes == ["home", "max"]:
                await self.complete_boost(kwargs)

        self.harness.http_hook = hook
        await self.boost()
        self.assertEqual(self.written_modes, ["home", "max"])
        self.assertEqual(self.state["room_mode"], "max")

    async def test_first_timeout_with_reliable_api_release_does_not_repeat_first_stage(self):
        await self.start()

        async def hook(endpoint, kwargs):
            if endpoint == WRITE and self.written_modes == ["home"]:
                await self.complete_release(kwargs, push=False)
                raise TimeoutError("synthetic transport timeout")
            if endpoint == WRITE and self.written_modes == ["home", "max"]:
                await self.complete_boost(kwargs)

        self.harness.http_hook = hook
        await self.boost()
        self.assertEqual(self.written_modes, ["home", "max"])
        first_write = self.harness.api_calls.index(WRITE)
        next_write = self.harness.api_calls.index(WRITE, first_write + 1)
        self.assertIn("homestatus", self.harness.api_calls[first_write + 1:next_write])
        self.assertEqual(self.state["room_mode"], "max")

    async def test_first_503_without_apply_can_retry_first_stage_once(self):
        await self.start()

        async def hook(endpoint, kwargs):
            if endpoint != WRITE:
                return None
            if self.written_modes == ["home"]:
                return 503, None, {}
            if self.written_modes == ["home", "home"]:
                await self.complete_release(kwargs)
            if self.written_modes == ["home", "home", "max"]:
                await self.complete_boost(kwargs)

        self.harness.http_hook = hook
        await self.boost()
        self.assertEqual(self.written_modes, ["home", "home", "max"])
        self.assertEqual(self.state["room_mode"], "max")

    async def test_old_local_home_duplicate_and_partial_push_do_not_unlock_boost(self):
        await self.start()
        repeated = room_event(101, therm_setpoint_mode="hg", therm_setpoint_temperature=8)
        await self.deliver(repeated)

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE and self.written_modes == ["home"]:
                await self.deliver(room_event(100, **self.release_fields()))
                await self.deliver(repeated)
                await self.deliver(room_event(102, humidity=57))

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.boost()
        self.assertEqual(self.written_modes, ["home"])
        self.assertEqual(self.state["room_mode"], "hg")
        self.assertEqual(self.state["humidity"], 57)

    async def test_delayed_intermediate_api_confirmation_does_not_trigger_early_boost(self):
        await self.start()
        reading_intermediate = asyncio.Event()
        release_read = asyncio.Event()

        async def hook(endpoint, kwargs):
            if endpoint == WRITE and self.written_modes == ["home"]:
                await self.complete_release(kwargs, push=False)
            elif endpoint == "homestatus" and self.written_modes == ["home"]:
                reading_intermediate.set()
                await release_read.wait()
            elif endpoint == WRITE and self.written_modes == ["home", "max"]:
                await self.complete_boost(kwargs)

        self.harness.http_hook = hook
        pending = asyncio.create_task(self.boost())
        try:
            await asyncio.wait_for(reading_intermediate.wait(), 1)
            self.assertEqual(self.written_modes, ["home"])
            self.assertEqual(self.state["room_mode"], "hg")
            release_read.set()
            await pending
        finally:
            release_read.set()
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        self.assertEqual(self.written_modes, ["home", "max"])
        self.assertEqual(self.state["room_mode"], "max")

    async def test_late_api_reconciliation_does_not_restart_failed_intent(self):
        await self.start()

        async def hook(endpoint, kwargs):
            if endpoint == WRITE and self.written_modes == ["home"]:
                await self.complete_release(kwargs, push=False)
                return 503, None, {"Retry-After": "30"}

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.boost()
        self.assertEqual(self.written_modes, ["home"])
        self.clock.advance(30)
        self.harness.http_hook = None
        await self.coordinator.async_refresh_for("periodic")
        self.assertEqual(self.state["room_mode"], "home")
        self.assertEqual(self.written_modes, ["home"])

    async def test_late_api_reconciliation_does_not_restart_cancelled_intent(self):
        await self.start()
        reading_intermediate = asyncio.Event()
        waiting = asyncio.Event()

        async def hook(endpoint, kwargs):
            if endpoint == WRITE and self.written_modes == ["home"]:
                await self.complete_release(kwargs, push=False)
            elif endpoint == "homestatus" and self.written_modes == ["home"]:
                reading_intermediate.set()
                await waiting.wait()

        self.harness.http_hook = hook
        pending = asyncio.create_task(self.boost())
        try:
            await asyncio.wait_for(reading_intermediate.wait(), 1)
            pending.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await pending
        finally:
            waiting.set()
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        self.harness.http_hook = None
        await self.coordinator.async_refresh_for("periodic")
        self.assertEqual(self.state["room_mode"], "home")
        self.assertEqual(self.written_modes, ["home"])

    async def test_boost_deadline_starts_at_second_send_and_stays_fixed_on_retry(self):
        await self.start()
        start = int(self.clock.now().timestamp())
        deadlines = []
        oauth_wait = False

        async def ensure_token():
            nonlocal oauth_wait
            if self.written_modes == ["home"] and not oauth_wait:
                self.clock.advance(13)
                oauth_wait = True

        async def hook(endpoint, kwargs):
            if endpoint != WRITE:
                return None
            if self.written_modes == ["home"]:
                self.clock.advance(97)
                await self.complete_release(kwargs)
                return None
            fields = kwargs["json"]["home"]["rooms"][0]
            deadlines.append(fields["therm_setpoint_end_time"])
            if self.written_modes == ["home", "max"]:
                self.assertEqual(deadlines[0], int(self.clock.now().timestamp()) + 1800)
                return 504, None, {}
            if self.written_modes == ["home", "max", "max"]:
                self.assertEqual(deadlines[0], deadlines[1])
                self.assertGreater(self.clock.now().timestamp(), start + 110)
                await self.complete_boost(kwargs)

        self.harness.oauth.async_ensure_token_valid.side_effect = ensure_token
        self.harness.http_hook = hook
        await self.boost()
        self.assertEqual(self.written_modes, ["home", "max", "max"])
        self.assertEqual(deadlines, [start + 110 + 1800] * 2)
        self.assertEqual(self.state["setpoint_end_time"], deadlines[0])

    async def test_expired_second_write_deadline_cannot_trigger_retry(self):
        await self.start()

        async def hook(endpoint, kwargs):
            if endpoint == WRITE and self.written_modes == ["home"]:
                await self.complete_release(kwargs)
            elif endpoint == WRITE and self.written_modes == ["home", "max"]:
                self.clock.advance(1801)
                raise TimeoutError("synthetic timeout spanning expiry")

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.boost()
        self.assertEqual(self.written_modes, ["home", "max"])
        self.assertEqual(self.state["room_mode"], "home")
        self.assertIsNone(self.state["setpoint_end_time"])
