"""Verify optional reachability and explicit offline guards through staged Boost."""

import asyncio
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from push_harness import HA_AVAILABLE, PushHarness, load_runtime
from push_payloads import HOME, MODULE, ROOM, room_event
from test_command_resilience import ManualClock


READ = ["homesdata", "homestatus"]
WRITE = "setstate"
MISSING = object()


class StagedBoostReachabilityTests(IsolatedAsyncioTestCase):
    async def start(self, reachable, *, room_mode="hg"):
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
        self.harness = await PushHarness.create(command_cache=True)
        self.addAsyncCleanup(self.harness.stop)
        self.coordinator = self.harness.coordinator
        self.harness.status["rooms"][0].update(
            therm_setpoint_mode=room_mode, therm_setpoint_temperature=7 if room_mode == "hg" else 19,
            therm_setpoint_end_time=None,
        )
        self.api_reachability(reachable)
        await self.coordinator.async_refresh_for("periodic")
        self.harness.api_calls.clear()
        self.harness.api_payloads.clear()

    def api_reachability(self, reachable):
        module = self.harness.status["modules"][0]
        if reachable is MISSING:
            module.pop("reachable", None)
        else:
            module["reachable"] = reachable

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

    @property
    def last_command(self):
        return self.coordinator.command_history.snapshot()["current_session"][-1]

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

    async def complete_release(self, kwargs, *, push=False):
        self.assertEqual(kwargs["json"], {"home": {"id": HOME, "rooms": [{
            "id": ROOM, "therm_setpoint_mode": "home",
        }]}})
        fields = self.release_fields()
        self.harness.status["rooms"][0].update(fields)
        if push:
            await self.deliver(room_event(101, **fields))

    async def complete_boost(self, kwargs, *, push=True):
        written = kwargs["json"]["home"]["rooms"][0]
        self.assertEqual(written["id"], ROOM)
        self.assertEqual(written["therm_setpoint_mode"], "max")
        fields = {
            "therm_setpoint_mode": "max", "therm_setpoint_temperature": None,
            "therm_setpoint_end_time": written["therm_setpoint_end_time"],
        }
        self.harness.status["rooms"][0].update(fields)
        if push:
            await self.deliver(room_event(102, **fields))

    def assert_unreachable_guard(self, phase):
        self.assertEqual(self.last_command["guard_reason"], "device_unreachable")
        self.assertEqual(self.last_command["guard_stage"], phase)

    async def assert_transition_can_complete(self, previous, following):
        await self.start(previous)

        async def hook(endpoint, kwargs):
            if endpoint == WRITE and self.written_modes == ["home"]:
                await self.complete_release(kwargs)
                self.api_reachability(following)
            elif endpoint == WRITE and self.written_modes == ["home", "max"]:
                await self.complete_boost(kwargs)

        self.harness.http_hook = hook
        await self.boost()
        self.assertEqual(self.harness.api_calls, READ + [WRITE] + READ + [WRITE])
        self.assertEqual(self.state["room_mode"], "max")
        self.assertIs(self.state["reachable"], following)
        self.assertEqual(self.last_command["result"], "confirmed")
        self.assertEqual(self.last_command["intermediate_confirmation"], "api")
        self.assertEqual(self.last_command["confirmation"], "push")
        self.assertEqual(self.last_command["retry_count"], 0)
        self.assertTrue(self.last_command["preflight_coherent"])
        reachability = self.last_command["reachability"]
        for phase, value in (("initial", previous), ("intermediate", following)):
            self.assertEqual(reachability[phase]["status"], "unknown" if value is None else "reachable")
            if value is None:
                self.assertEqual(reachability[phase]["source"], "null")

    async def test_true_to_null_continues_when_intermediate_api_is_coherent(self):
        await self.assert_transition_can_complete(True, None)

    async def test_null_to_true_continues_when_intermediate_api_is_coherent(self):
        await self.assert_transition_can_complete(None, True)

    async def test_explicit_false_at_preflight_prevents_both_writes(self):
        await self.start(False)
        with self.assertRaises(self.module.HomeAssistantError):
            await self.boost()
        self.assertEqual(self.harness.api_calls, READ)
        self.assertEqual(self.state["room_mode"], "hg")
        self.assertIs(self.state["reachable"], False)
        self.assertEqual(self.last_command["result"], "not_sent")
        self.assertFalse(self.last_command["writes"])
        self.assert_unreachable_guard("preflight")

    async def test_explicit_false_at_intermediate_read_blocks_second_write_and_later_resume(self):
        await self.start(True)

        async def hook(endpoint, kwargs):
            if endpoint == WRITE and self.written_modes == ["home"]:
                await self.complete_release(kwargs)
                self.api_reachability(False)

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.boost()
        self.assertEqual(self.written_modes, ["home"])
        self.assertIs(self.state["reachable"], False)
        self.assertEqual(self.state["room_mode"], "home")
        self.assert_unreachable_guard("intermediate")
        self.api_reachability(True)
        self.harness.http_hook = None
        await self.coordinator.async_refresh_for("periodic")
        self.assertIs(self.state["reachable"], True)
        self.assertEqual(self.written_modes, ["home"])

    async def assert_divergent_reachability_blocks_preflight(self, raw, projected):
        await self.start(raw)
        merge = self.coordinator._merge_api_push

        def stale_projection(*args, **kwargs):
            states = merge(*args, **kwargs)
            return {**states, MODULE: {**states[MODULE], "reachable": projected}}

        with (patch.object(self.coordinator, "_merge_api_push", side_effect=stale_projection),
              self.assertRaises(self.module.HomeAssistantError)):
            await self.boost()
        self.assertEqual(self.harness.api_calls, READ)
        self.assertIs(self.coordinator._last_raw_api[MODULE]["reachable"], raw)
        self.assertIs(self.state["reachable"], projected)
        self.assert_unreachable_guard("preflight")

    async def test_raw_false_is_not_overridden_by_stale_published_reachability(self):
        for projected in (True, None):
            with self.subTest(published_reachability=projected):
                await self.assert_divergent_reachability_blocks_preflight(False, projected)

    async def test_published_false_is_not_overridden_by_raw_reachability(self):
        for raw in (True, None):
            with self.subTest(raw_reachability=raw):
                await self.assert_divergent_reachability_blocks_preflight(raw, False)

    async def assert_divergent_reachability_blocks_second_write(self, *, change_raw):
        await self.start(True)
        triggered = False

        async def hook(endpoint, kwargs):
            if endpoint == WRITE and self.written_modes == ["home"]:
                await self.complete_release(kwargs, push=True)

        async def ensure_token():
            nonlocal triggered
            if not triggered and self.written_modes == ["home"]:
                triggered = True
                # Inject the split at the physical send boundary so the second
                # write guard sees independently divergent views of availability.
                if change_raw:
                    prior = self.coordinator._last_raw_api
                    self.coordinator._last_raw_api = {
                        **prior, MODULE: {**prior[MODULE], "reachable": False},
                    }
                else:
                    prior = self.coordinator.data
                    self.coordinator.data = {**prior, MODULE: {**prior[MODULE], "reachable": False}}

        self.harness.http_hook = hook
        self.harness.oauth.async_ensure_token_valid.side_effect = ensure_token
        with self.assertRaises(self.module.HomeAssistantError):
            await self.boost()
        self.assertTrue(triggered)
        self.assertEqual(self.written_modes, ["home"])
        self.assertEqual(self.state["room_mode"], "home")
        self.assertEqual(self.last_command["result"], "partial")
        self.assert_unreachable_guard("activate_boost")

    async def test_raw_false_after_signed_intermediate_prevents_second_write(self):
        await self.assert_divergent_reachability_blocks_second_write(change_raw=True)

    async def test_published_false_after_signed_intermediate_prevents_second_write(self):
        await self.assert_divergent_reachability_blocks_second_write(change_raw=False)

    async def test_missing_reachability_with_failed_api_never_uses_old_snapshot(self):
        await self.start(MISSING)

        async def hook(endpoint, _kwargs):
            if endpoint == "homestatus":
                return 503, None, {}

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.boost()
        self.assertEqual(self.harness.api_calls, ["homesdata", "homestatus", "homestatus"])
        self.assertIsNone(self.state["reachable"])
        self.assertEqual(self.state["room_mode"], "hg")
        self.assertEqual(self.last_command["result"], "not_sent")
        self.assertFalse(self.last_command["writes"])

    async def test_missing_reachability_does_not_authorize_reassigned_room(self):
        await self.start(MISSING)
        moved = "fixture-moved-room"
        self.harness.home["modules"][0]["room_id"] = moved
        self.harness.home["rooms"][0]["id"] = moved
        self.harness.status["rooms"][0]["id"] = moved

        with self.assertRaises(self.module.HomeAssistantError):
            await self.boost()
        self.assertEqual(self.harness.api_calls, READ)
        self.assertEqual(self.state["room_id"], moved)
        self.assertIsNone(self.state["reachable"])
        self.assertEqual(self.last_command["result"], "not_sent")

    async def test_missing_reachability_does_not_authorize_unknown_home_mode(self):
        await self.start(MISSING)
        self.harness.home.pop("therm_mode")

        with self.assertRaises(self.module.HomeAssistantError):
            await self.boost()
        self.assertEqual(self.harness.api_calls, READ)
        self.assertIsNone(self.state["home_mode"])
        self.assertEqual(self.state["room_mode"], "hg")
        self.assertEqual(self.last_command["result"], "not_sent")

    async def test_missing_reachability_does_not_authorize_divergent_home_mode(self):
        await self.start(MISSING)
        self.harness.home["therm_mode"] = "away"
        merge = self.coordinator._merge_api_push

        def stale_projection(*args, **kwargs):
            states = merge(*args, **kwargs)
            return {**states, MODULE: {**states[MODULE], "home_mode": "schedule", "therm_mode": "schedule"}}

        with (patch.object(self.coordinator, "_merge_api_push", side_effect=stale_projection),
              self.assertRaises(self.module.HomeAssistantError)):
            await self.boost()
        self.assertEqual(self.harness.api_calls, READ)
        self.assertEqual(self.coordinator._last_raw_api[MODULE]["home_mode"], "away")
        self.assertEqual(self.state["home_mode"], "schedule")
        self.assertEqual(self.last_command["result"], "not_sent")

    async def test_missing_reachability_does_not_legitimize_stale_release_event(self):
        await self.start(MISSING)
        await self.deliver(room_event(101, therm_setpoint_mode="hg", therm_setpoint_temperature=7))

        async def hook(endpoint, _kwargs):
            if endpoint == WRITE and self.written_modes == ["home"]:
                await self.deliver(room_event(100, **self.release_fields()))

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.boost()
        self.assertEqual(self.written_modes, ["home"])
        self.assertEqual(self.state["room_mode"], "hg")
        self.assertNotIn("intermediate_confirmation", self.last_command)

    async def test_ordinary_command_cache_still_requires_explicit_true(self):
        for reachable, expected in ((True, [WRITE]), (None, READ + [WRITE]), (MISSING, READ + [WRITE])):
            with self.subTest(reachability="absent" if reachable is MISSING else reachable):
                await self.start(reachable, room_mode="home")

                async def hook(endpoint, kwargs):
                    if endpoint == WRITE:
                        await self.complete_boost(kwargs)

                self.harness.http_hook = hook
                await self.boost()
                self.assertEqual(self.harness.api_calls, expected)
                self.assertEqual(self.written_modes, ["max"])
                self.assertIs(self.state["reachable"], True if reachable is True else None)

    async def test_unknown_reachability_preserves_second_stage_deadline_on_safe_retry(self):
        await self.start(MISSING)
        start = int(self.clock.now().timestamp())
        deadlines = []

        async def hook(endpoint, kwargs):
            if endpoint != WRITE:
                return None
            if self.written_modes == ["home"]:
                self.clock.advance(57)
                await self.complete_release(kwargs, push=True)
            else:
                deadlines.append(kwargs["json"]["home"]["rooms"][0]["therm_setpoint_end_time"])
                if self.written_modes == ["home", "max"]:
                    return 504, None, {}
                if self.written_modes == ["home", "max", "max"]:
                    self.assertGreater(self.clock.now().timestamp(), start + 57)
                    await self.complete_boost(kwargs)

        self.harness.http_hook = hook
        await self.boost()
        self.assertEqual(self.written_modes, ["home", "max", "max"])
        self.assertEqual(deadlines, [start + 57 + 1800] * 2)
        self.assertIsNone(self.state["reachable"])
        self.assertEqual(self.last_command["result"], "confirmed")
        self.assertEqual(self.last_command["retry_count"], 1)

    async def test_false_from_verification_after_ambiguous_second_write_prevents_retry(self):
        await self.start(MISSING)

        async def hook(endpoint, kwargs):
            if endpoint == WRITE and self.written_modes == ["home"]:
                await self.complete_release(kwargs, push=True)
            elif endpoint == WRITE and self.written_modes == ["home", "max"]:
                self.api_reachability(False)
                return 504, None, {}

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.boost()
        self.assertEqual(self.written_modes, ["home", "max"])
        self.assertIs(self.state["reachable"], False)
        self.assertEqual(self.state["room_mode"], "home")
        self.assertEqual(self.last_command["result"], "partial")
        self.assertEqual(self.last_command["retry_count"], 0)

    async def test_final_api_max_with_explicit_false_is_not_reported_as_confirmed(self):
        await self.start(MISSING)

        async def hook(endpoint, kwargs):
            if endpoint == WRITE and self.written_modes == ["home"]:
                await self.complete_release(kwargs, push=True)
            elif endpoint == WRITE and self.written_modes == ["home", "max"]:
                await self.complete_boost(kwargs, push=False)
                self.api_reachability(False)

        self.harness.http_hook = hook
        with self.assertRaises(self.module.HomeAssistantError):
            await self.boost()
        self.assertEqual(self.written_modes, ["home", "max"])
        self.assertIs(self.state["reachable"], False)
        self.assertEqual(self.last_command["result"], "partial")
        self.assertNotIn("confirmation", self.last_command)
