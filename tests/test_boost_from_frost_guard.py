"""Exercise the two-stage Boost against a synthetic Smarther transport."""

from datetime import UTC, datetime, timedelta
import json
import unittest
from unittest.mock import AsyncMock, patch

from push_harness import PushHarness
from push_payloads import HOME, MODULE, ROOM, module_event, room_event
from test_push_integration import entity_platforms


READ = ["homesdata", "homestatus"]
RELEASE = "release_local_frost_guard"
ACTIVATE = "activate_boost"


class SyntheticSmarther:
    """Apply local commands unless the simulated application rejects them."""

    def __init__(self, harness, *, push_modes=(), release_result="accepted", boost_result="accepted"):
        self.harness = harness
        self.push_modes = push_modes
        self.release_result = release_result
        self.boost_result = boost_result
        self.requested = []
        self.rejections = []
        self.wall = datetime(2032, 2, 3, 10, tzinfo=UTC)
        self.sequence = 300

    async def request(self, endpoint, kwargs):
        if endpoint in {"setthermmode", "switchhomeschedule"}:
            raise AssertionError(f"Unexpected global write {endpoint}")
        if endpoint != "setstate":
            return None
        body = kwargs["json"]["home"]
        if body["id"] != HOME or len(body["rooms"]) != 1 or body["rooms"][0]["id"] != ROOM:
            raise AssertionError("Expected the write to target only the configured room")
        fields = body["rooms"][0]
        self.requested.append(fields.copy())
        room = self.harness.status["rooms"][0]
        cooling = self.harness.home["temperature_control_mode"] == "cooling"
        prefix = "cooling" if cooling else "therm"
        room_mode = f"{prefix}_setpoint_mode"
        temperature = f"{prefix}_setpoint_temperature"
        deadline = f"{prefix}_setpoint_end_time"
        mode = fields[room_mode]
        if mode == "max":
            if room[room_mode] == "hg" or self.boost_result == "rejected":
                # RC2 recorded the application rejection. Its response payload was not retained.
                self.rejections.append("max")
                return 200, {"status": "ok", "body": {"errors": [{"code": 42, "detail": "synthetic-private"}]}}, {}
            if self.boost_result == "unchanged":
                return None
        if mode == "home" and room[room_mode] == "hg":
            if self.release_result == "rejected":
                self.rejections.append("home")
                return 200, {"status": "ok", "body": {"errors": [{}]}}, {}
            if self.release_result == "unchanged":
                return None
            # Time passes before confirmation, so the duration must start at the actual Boost write.
            self.wall += timedelta(seconds=29)

        room.update(fields)
        if mode == "home":
            room.update({temperature: 19.5 if prefix == "therm" else 25.5, deadline: None})
        elif mode == "max":
            room[temperature] = None
        if mode in self.push_modes:
            self.sequence += 1
            if mode == "max" and not cooling:
                if await self.harness.push(module_event(self.sequence, True, False)) != 200:
                    raise AssertionError("Signed synthetic module event was rejected")
            event = room_event(self.sequence, **{key: room[key] for key in (room_mode, temperature, deadline)})
            if await self.harness.push(event) != 200:
                raise AssertionError("Signed synthetic room event was rejected")
        return None


class BoostFromFrostGuardTests(unittest.IsolatedAsyncioTestCase):
    async def start(self, *, home_mode="schedule", room_mode="hg", mode="refresh", season="heating",
                    multi=False, **device_options):
        h = await PushHarness.create(mode=mode, multi=multi)
        self.addAsyncCleanup(h.stop)
        prefix = "therm" if season == "heating" else "cooling"
        h.home.update({"temperature_control_mode": season, f"{prefix}_mode": home_mode})
        h.status["rooms"][0].update({f"{prefix}_setpoint_mode": room_mode,
                                    f"{prefix}_setpoint_temperature": 8.5 if room_mode == "hg" else 19.5})
        if multi:
            h.status["rooms"][1].update(therm_setpoint_mode="manual", therm_setpoint_temperature=23.5)
        await h.coordinator.async_refresh_for("manual")
        h.api_calls.clear()
        device = SyntheticSmarther(h, **device_options)
        h.http_hook = device.request
        return h, device

    @staticmethod
    async def act(h, device, *, kind="boost", value=30, preset=False):
        with (patch.object(h.coordinator_module, "async_sleep", AsyncMock()),
              patch.object(h.coordinator_module, "COMMAND_PUSH_WAIT_SECONDS", 0),
              patch.object(h.coordinator_module, "utc_now", side_effect=lambda: device.wall)):
            if preset:
                climate, _, _ = entity_platforms()
                await climate.EnhancedClimate(h.coordinator, MODULE).async_set_preset_mode("boost")
            else:
                await h.coordinator.async_command(MODULE, kind, value)

    def assert_boost(self, h, device, minutes, *, proof, action="boost"):
        end = int(device.wall.timestamp()) + minutes * 60
        self.assertEqual(device.requested, [
            {"id": ROOM, "therm_setpoint_mode": "home"},
            {"id": ROOM, "therm_setpoint_mode": "max", "therm_setpoint_end_time": end},
        ])
        self.assertEqual(device.rejections, [])
        self.assertEqual(h.state[MODULE]["room_mode"], "max")
        self.assertIsNone(h.state[MODULE]["target_temperature"])
        self.assertEqual(h.state[MODULE]["setpoint_end_time"], end)
        record, = h.coordinator.command_history.snapshot()["current_session"]
        self.assertEqual((record["action"], record["result"]), (action, "confirmed"))
        self.assertEqual(record["requested"]["duration_minutes"], minutes)
        self.assertEqual(record["intermediate"]["room_mode"], "home")
        self.assertEqual(record["intermediate_confirmation"], proof)
        self.assertEqual(record["confirmation"], proof)
        self.assertEqual(record["after"]["room_mode"], "max")
        self.assertEqual(record["http_request_count"], len(h.api_calls))
        self.assertEqual(record["retry_count"], 0)
        self.assertEqual([write["stage"] for write in record["writes"]], [RELEASE, ACTIVATE])
        self.assertEqual([write["application_outcome"] for write in record["writes"]], ["accepted", "accepted"])

    async def test_duration_options_use_confirmation_before_second_write(self):
        for minutes in (30, 60, 90):
            with self.subTest(minutes=minutes):
                h, device = await self.start(home_mode="home" if minutes == 60 else "schedule")
                await self.act(h, device, value=minutes)
                self.assert_boost(h, device, minutes, proof="api")
                self.assertEqual(h.api_calls, READ + ["setstate"] + READ + ["setstate"] + READ)

    async def test_native_boost_preset_uses_ninety_minutes_and_push_proof(self):
        h, device = await self.start(mode="push", multi=True, push_modes=("home", "max"))
        other_before = h.state["demo-module-2"].copy()
        await self.act(h, device, preset=True)
        self.assert_boost(h, device, 90, proof="push")
        self.assertEqual(h.api_calls, READ + ["setstate", "setstate"])
        self.assertEqual(h.state[MODULE]["home_mode"], "schedule")
        self.assertEqual(h.state["demo-module-2"], other_before)
        self.assertEqual(h.state["demo-module-3"]["room_mode"], "max")

    async def test_cycle_starts_with_verified_release_then_thirty_minutes(self):
        h, device = await self.start()
        await self.act(h, device, kind="cycle_boost", value=None)
        self.assert_boost(h, device, 30, proof="api", action="cycle_boost")

    async def test_direct_boost_uses_one_write_in_previously_supported_modes(self):
        for season, home_mode, room_mode in (("heating", "schedule", "home"),
                                             ("heating", "schedule", "manual"),
                                             ("heating", "hg", "home"),
                                             ("cooling", "schedule", "home")):
            with self.subTest(season=season, home=home_mode, room=room_mode):
                h, device = await self.start(season=season, home_mode=home_mode, room_mode=room_mode)
                await self.act(h, device)
                self.assertEqual(h.api_calls, READ + ["setstate"] + READ)
                self.assertEqual(h.state[MODULE]["home_mode"], home_mode)
                self.assertEqual(h.state[MODULE]["room_mode"], "max")

    async def test_away_and_global_frost_do_not_trigger_local_release(self):
        for mode in ("away", "hg"):
            with self.subTest(home=mode):
                h, device = await self.start(home_mode=mode)
                with self.assertRaises(h.coordinator_module.HomeAssistantError):
                    await self.act(h, device)
                self.assertEqual([write["therm_setpoint_mode"] for write in device.requested], ["max"])
                self.assertEqual(device.rejections, ["max"])
                self.assertEqual(h.state[MODULE]["home_mode"], mode)
                self.assertEqual(h.state[MODULE]["room_mode"], "hg")

    async def test_unconfirmed_or_rejected_release_never_sends_boost(self):
        for response, outcome in (("unchanged", "accepted_no_effect_observed"), ("rejected", "rejected")):
            with self.subTest(response=response):
                h, device = await self.start(release_result=response)
                with self.assertRaises(h.coordinator_module.HomeAssistantError):
                    await self.act(h, device)
                self.assertEqual(device.requested, [{"id": ROOM, "therm_setpoint_mode": "home"}])
                self.assertEqual(h.state[MODULE]["room_mode"], "hg")
                record, = h.coordinator.command_history.snapshot()["current_session"]
                self.assertEqual(record["result"], outcome)
                self.assertEqual(record["writes"][0]["http_status"], 200)
                self.assertNotIn("intermediate_confirmation", record)
                self.assertNotIn("confirmation", record)

    async def test_unknown_home_mode_never_sends_either_stage(self):
        h, device = await self.start(home_mode=None)
        with self.assertRaises(h.coordinator_module.HomeAssistantError) as raised:
            await self.act(h, device)
        self.assertEqual(raised.exception.translation_key, "command_scope_unconfirmed")
        self.assertEqual(h.api_calls, READ)
        self.assertEqual(device.requested, [])

    async def test_rejected_boost_after_release_stays_in_schedule_and_reports_partial(self):
        h, device = await self.start(boost_result="rejected")
        with self.assertRaises(h.coordinator_module.HomeAssistantError) as raised:
            await self.act(h, device)
        self.assertEqual(raised.exception.translation_key, "command_boost_activation_incomplete")
        self.assertEqual(h.state[MODULE]["room_mode"], "home")
        self.assertEqual(h.state[MODULE]["home_mode"], "schedule")
        self.assertEqual(h.state[MODULE]["target_temperature"], 19.5)
        self.assertIsNone(h.state[MODULE]["setpoint_end_time"])
        self.assertEqual([write["therm_setpoint_mode"] for write in device.requested], ["home", "max"])
        record, = h.coordinator.command_history.snapshot()["current_session"]
        self.assertEqual((record["result"], record["intermediate_confirmation"]), ("partial", "api"))
        self.assertNotIn("confirmation", record)
        release, boost = record["writes"]
        self.assertEqual((release["stage"], release["application_outcome"]), (RELEASE, "accepted"))
        self.assertEqual((boost["stage"], boost["application_outcome"]), (ACTIVATE, "rejected"))
        self.assertEqual(boost["http_status"], 200)
        self.assertEqual(boost["application_error_codes"], [42])
        self.assertNotIn("synthetic-private", json.dumps(record))

    async def test_accepted_boost_without_final_proof_is_still_only_partial(self):
        h, device = await self.start(boost_result="unchanged")
        with self.assertRaises(h.coordinator_module.HomeAssistantError) as raised:
            await self.act(h, device)
        self.assertEqual(raised.exception.translation_key, "command_boost_activation_incomplete")
        self.assertEqual(h.state[MODULE]["room_mode"], "home")
        self.assertIsNone(h.state[MODULE]["setpoint_end_time"])
        self.assertEqual([write["therm_setpoint_mode"] for write in device.requested], ["home", "max"])
        record, = h.coordinator.command_history.snapshot()["current_session"]
        self.assertEqual((record["result"], record["intermediate_confirmation"]), ("partial", "api"))
        self.assertEqual(record["writes"][-1]["application_outcome"], "accepted")
        self.assertNotIn("confirmation", record)
