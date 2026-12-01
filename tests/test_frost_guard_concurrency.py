"""Verify that returning from Frost Guard cannot overwrite a newer control state."""

import asyncio
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from push_harness import PushHarness
from push_payloads import HOME, MODULE, ROOM, heating_mode_event, room_event, season_event


READ = ["homesdata", "homestatus"]
HOME_WRITE = "setthermmode"
ROOM_WRITE = "setstate"


class FrostGuardConcurrencyTests(IsolatedAsyncioTestCase):
    async def start(self, *, home_mode="hg", multi=False):
        self.harness = await PushHarness.create(multi=multi)
        self.addAsyncCleanup(self.harness.stop)
        self.coordinator = self.harness.coordinator
        self.module = self.harness.coordinator_module
        timeout = patch.object(self.module, "COMMAND_PUSH_WAIT_SECONDS", 0.02)
        timeout.start()
        self.addCleanup(timeout.stop)
        self.harness.home["therm_mode"] = home_mode
        self.harness.status["rooms"][0].update(
            therm_setpoint_mode="hg", therm_setpoint_temperature=7, therm_setpoint_end_time=None,
        )
        await self.coordinator.async_refresh_for("periodic")
        self.harness.api_calls.clear()
        self.harness.api_payloads.clear()

    @property
    def state(self):
        return self.harness.state[MODULE]

    @property
    def writes(self):
        return [endpoint for endpoint in self.harness.api_calls if endpoint not in READ]

    async def auto(self):
        await asyncio.wait_for(self.coordinator.async_command(MODULE, "preset", "schedule"), 1)

    async def deliver(self, payload):
        self.assertEqual(await self.harness.push(payload), 200)

    def complete_global_write(self, kwargs):
        self.assertEqual(kwargs["data"], {"home_id": HOME, "mode": "schedule"})
        self.harness.home["therm_mode"] = "schedule"

    def assert_room_release(self, kwargs):
        self.assertEqual(kwargs["json"], {"home": {"id": HOME, "rooms": [{
            "id": ROOM, "therm_setpoint_mode": "home",
        }]}})

    async def interrupt_followup(self, payload):
        external_change = False

        async def hook(endpoint, kwargs):
            if endpoint == HOME_WRITE:
                self.complete_global_write(kwargs)

        async def ensure_token():
            nonlocal external_change
            if not external_change and self.writes == [HOME_WRITE] and self.harness.api_calls[-1] == "homestatus":
                external_change = True
                await self.deliver(payload)

        self.harness.http_hook = hook
        self.harness.oauth.async_ensure_token_valid.side_effect = ensure_token
        with self.assertRaises(self.module.HomeAssistantError):
            await self.auto()
        self.assertTrue(external_change)
        self.assertEqual(self.writes, [HOME_WRITE])

    async def test_unconfirmed_global_stage_cannot_send_local_stage(self):
        await self.start()

        async def hook(endpoint, _kwargs):
            if endpoint == HOME_WRITE:
                # The response is accepted but the API still reports global Frost Guard.
                await self.deliver(room_event(100, humidity=54))

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.auto()
        self.assertEqual(self.writes, [HOME_WRITE])
        self.assertEqual((self.state["home_mode"], self.state["room_mode"]), ("hg", "hg"))

    async def test_rejected_global_stage_never_sends_local_release(self):
        await self.start()

        async def hook(endpoint, _kwargs):
            if endpoint == HOME_WRITE:
                return 403, None, {}

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.auto()
        self.assertEqual(self.harness.api_calls, READ + [HOME_WRITE])
        self.assertEqual(self.state["mode"], "hg")

    async def test_slow_intermediate_read_blocks_followup_until_reliable(self):
        await self.start()
        reading_intermediate = asyncio.Event()
        allow_intermediate = asyncio.Event()

        async def hook(endpoint, kwargs):
            if endpoint == HOME_WRITE:
                self.complete_global_write(kwargs)
            elif endpoint == "homestatus" and self.writes == [HOME_WRITE]:
                reading_intermediate.set()
                await allow_intermediate.wait()
            elif endpoint == ROOM_WRITE:
                self.assert_room_release(kwargs)
                await self.deliver(room_event(101, therm_setpoint_mode="home",
                                              therm_setpoint_temperature=20, therm_setpoint_end_time=None))

        self.harness.http_hook = hook
        task = asyncio.create_task(self.auto())
        try:
            await asyncio.wait_for(reading_intermediate.wait(), 1)
            self.assertEqual(self.writes, [HOME_WRITE])
            self.assertEqual(self.state["home_mode"], "hg")
            allow_intermediate.set()
            await task
        finally:
            allow_intermediate.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.writes, [HOME_WRITE, ROOM_WRITE])
        self.assertEqual((self.state["home_mode"], self.state["room_mode"]), ("schedule", "home"))

    async def test_later_reconciliation_does_not_resume_a_cancelled_command(self):
        await self.start()
        reading_intermediate = asyncio.Event()
        wait_for_cancel = asyncio.Event()

        async def hook(endpoint, kwargs):
            if endpoint == HOME_WRITE:
                self.complete_global_write(kwargs)
            elif endpoint == "homestatus" and self.writes == [HOME_WRITE]:
                reading_intermediate.set()
                await wait_for_cancel.wait()

        self.harness.http_hook = hook
        task = asyncio.create_task(self.auto())
        try:
            await asyncio.wait_for(reading_intermediate.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        finally:
            wait_for_cancel.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.harness.http_hook = None
        await self.coordinator.async_refresh_for("periodic")
        self.assertEqual(self.writes, [HOME_WRITE])
        self.assertEqual((self.state["home_mode"], self.state["room_mode"]), ("schedule", "hg"))

    async def test_ambiguous_global_write_proven_by_api_is_not_resent(self):
        await self.start()

        async def hook(endpoint, kwargs):
            if endpoint == HOME_WRITE:
                self.complete_global_write(kwargs)
                return 504, None, {}
            if endpoint == ROOM_WRITE:
                self.assert_room_release(kwargs)
                await self.deliver(room_event(101, therm_setpoint_mode="home",
                                              therm_setpoint_temperature=20, therm_setpoint_end_time=None))

        self.harness.http_hook = hook
        await self.auto()
        self.assertEqual(self.writes, [HOME_WRITE, ROOM_WRITE])
        self.assertIsNone(self.state["setpoint_end_time"])

    async def test_ambiguous_local_release_cannot_retry_over_new_timed_override(self):
        await self.start()
        new_deadline = 2_000_000_000

        async def hook(endpoint, kwargs):
            if endpoint == HOME_WRITE:
                self.complete_global_write(kwargs)
            if endpoint == ROOM_WRITE:
                self.assert_room_release(kwargs)
                await self.deliver(room_event(101, therm_setpoint_mode="manual",
                                              therm_setpoint_temperature=23, therm_setpoint_end_time=new_deadline))
                return 504, None, {}

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.auto()
        self.assertEqual(self.writes, [HOME_WRITE, ROOM_WRITE])
        self.assertEqual((self.state["room_mode"], self.state["target_temperature"]), ("manual", 23))
        self.assertEqual(self.state["setpoint_end_time"], new_deadline)

    async def test_write_retry_after_cannot_bypass_intermediate_read(self):
        await self.start()

        async def hook(endpoint, kwargs):
            if endpoint == HOME_WRITE:
                self.complete_global_write(kwargs)
                await self.deliver(heating_mode_event("schedule"))
                return 503, None, {"Retry-After": "30"}

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.auto()
        self.assertEqual(self.harness.api_calls, READ + [HOME_WRITE])
        self.assertEqual((self.state["home_mode"], self.state["room_mode"]), ("schedule", "hg"))

    async def test_external_room_override_before_second_write_is_retained(self):
        await self.start()
        await self.interrupt_followup(room_event(
            101, therm_setpoint_mode="manual", therm_setpoint_temperature=22,
            therm_setpoint_end_time=2_000_000_000,
        ))
        self.assertEqual(self.state["room_mode"], "manual")
        self.assertEqual(self.state["target_temperature"], 22)
        self.assertEqual(self.state["setpoint_end_time"], 2_000_000_000)

    async def test_external_home_mode_before_second_write_is_retained(self):
        await self.start()
        await self.interrupt_followup(heating_mode_event("away"))
        self.assertEqual(self.state["home_mode"], "away")

    async def test_divergent_raw_and_published_home_mode_cannot_authorize_local_release(self):
        await self.start()

        async def hook(endpoint, kwargs):
            if endpoint == HOME_WRITE:
                self.complete_global_write(kwargs)
                await self.deliver(heating_mode_event("away"))

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.auto()
        self.assertEqual(self.writes, [HOME_WRITE])
        self.assertEqual((self.state["home_mode"], self.state["room_mode"]), ("away", "hg"))

    async def test_incompatible_room_transition_is_remembered_even_if_frost_returns(self):
        await self.start()

        async def hook(endpoint, kwargs):
            if endpoint == HOME_WRITE:
                self.complete_global_write(kwargs)
                await self.deliver(room_event(101, therm_setpoint_mode="manual", therm_setpoint_temperature=22))
                await self.deliver(room_event(102, therm_setpoint_mode="hg", therm_setpoint_temperature=7))

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.auto()
        self.assertEqual(self.writes, [HOME_WRITE])
        self.assertEqual((self.state["home_mode"], self.state["room_mode"]), ("schedule", "hg"))

    async def test_external_season_before_second_write_is_retained(self):
        await self.start()
        await self.interrupt_followup(season_event("cooling"))
        self.assertEqual(self.state["season"], "cooling")

    async def test_new_frost_guard_before_first_write_requires_current_scope(self):
        await self.start(home_mode="schedule")
        self.harness.status["rooms"][0].update(
            therm_setpoint_mode="manual", therm_setpoint_temperature=22,
        )
        await self.coordinator.async_refresh_for("periodic")
        self.harness.api_calls.clear()
        external_change = False

        async def ensure_token():
            nonlocal external_change
            if not external_change and self.harness.api_calls == READ:
                external_change = True
                await self.deliver(room_event(101, therm_setpoint_mode="hg", therm_setpoint_temperature=7))

        self.harness.oauth.async_ensure_token_valid.side_effect = ensure_token
        with self.assertRaises(self.module.HomeAssistantError):
            await self.auto()
        self.assertTrue(external_change)
        self.assertEqual(self.writes, [])
        self.assertEqual(self.state["room_mode"], "hg")

    async def test_inventory_identity_change_prevents_second_write(self):
        await self.start()
        moved_room = "synthetic-relocated-room"

        async def hook(endpoint, kwargs):
            if endpoint == HOME_WRITE:
                self.complete_global_write(kwargs)
                self.harness.home["modules"][0]["room_id"] = moved_room
                self.harness.home["rooms"][0]["id"] = moved_room
                self.harness.status["rooms"][0]["id"] = moved_room

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.auto()
        self.assertEqual(self.writes, [HOME_WRITE])
        self.assertEqual(self.state["room_id"], moved_room)

    async def test_newer_intent_for_another_room_prevents_old_local_release(self):
        await self.start(multi=True)
        other_module, other_room = "demo-module-2", "demo-room-2"
        writing_global = asyncio.Event()
        allow_global = asyncio.Event()

        async def hook(endpoint, kwargs):
            if endpoint == HOME_WRITE:
                self.complete_global_write(kwargs)
                writing_global.set()
                await allow_global.wait()
            elif endpoint == ROOM_WRITE:
                self.assertEqual(kwargs["json"], {"home": {"id": HOME, "rooms": [{
                    "id": other_room, "therm_setpoint_mode": "manual", "therm_setpoint_temperature": 23,
                }]}})
                await self.deliver(room_event(101, room_id=other_room, therm_setpoint_mode="manual",
                                              therm_setpoint_temperature=23))

        self.harness.http_hook = hook
        first = asyncio.create_task(self.auto())
        second = None
        try:
            await asyncio.wait_for(writing_global.wait(), 1)
            second = asyncio.create_task(self.coordinator.async_command(other_module, "temperature", 23))
            await asyncio.sleep(0)
            self.assertFalse(second.done())
            allow_global.set()
            with self.assertRaises(self.module.HomeAssistantError):
                await first
            await asyncio.wait_for(second, 1)
        finally:
            allow_global.set()
            tasks = [task for task in (first, second) if task is not None]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.assertEqual(self.writes, [HOME_WRITE, ROOM_WRITE])
        self.assertEqual(self.state["room_mode"], "hg")
        self.assertEqual(self.harness.state[other_module]["target_temperature"], 23)
        outcomes = self.coordinator.command_history.snapshot()["current_session"]
        self.assertEqual(outcomes[0]["result"], "superseded")
        self.assertEqual(outcomes[0]["reason"], "newer_request")
        self.assertEqual(outcomes[1]["result"], "confirmed")

    async def test_stale_duplicate_and_partial_pushes_cannot_confirm_local_release(self):
        await self.start(home_mode="schedule")
        repeated = room_event(101, therm_setpoint_mode="hg", therm_setpoint_temperature=7)
        await self.deliver(repeated)

        async def hook(endpoint, kwargs):
            if endpoint == ROOM_WRITE:
                self.assert_room_release(kwargs)
                await self.deliver(room_event(100, therm_setpoint_mode="home", therm_setpoint_temperature=20))
                await self.deliver(repeated)
                await self.deliver(room_event(102, humidity=58))

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.auto()
        self.assertEqual(self.writes, [ROOM_WRITE])
        self.assertEqual((self.state["home_mode"], self.state["room_mode"]), ("schedule", "hg"))
        self.assertEqual(self.state["humidity"], 58)

    async def test_rapid_home_then_external_manual_does_not_restore_auto(self):
        await self.start(home_mode="schedule")
        new_deadline = 2_000_000_000

        async def hook(endpoint, kwargs):
            if endpoint == ROOM_WRITE:
                self.assert_room_release(kwargs)
                await self.deliver(room_event(101, therm_setpoint_mode="home",
                                              therm_setpoint_temperature=19, therm_setpoint_end_time=None))
                await self.deliver(room_event(102, therm_setpoint_mode="manual",
                                              therm_setpoint_temperature=23, therm_setpoint_end_time=new_deadline))
                self.harness.status["rooms"][0].update(
                    therm_setpoint_mode="manual", therm_setpoint_temperature=23,
                    therm_setpoint_end_time=new_deadline,
                )

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.auto()
        self.assertEqual(self.writes, [ROOM_WRITE])
        self.assertEqual((self.state["room_mode"], self.state["target_temperature"]), ("manual", 23))
        self.assertEqual(self.state["setpoint_end_time"], new_deadline)
