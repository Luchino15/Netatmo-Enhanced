"""Winter Auto routing and signed external frost-guard playback."""

from datetime import UTC, datetime
import unittest
from unittest.mock import AsyncMock, patch

from push_harness import PushHarness
from push_payloads import HOME, MODULE, ROOM, module_event, room_event
from test_push_integration import entity_platforms


READ = ["homesdata", "homestatus"]
WRITES = {"setstate", "setthermmode", "switchhomeschedule"}


class LocalFrostGuardTests(unittest.IsolatedAsyncioTestCase):
    async def start(self, home_mode="schedule", room_mode="hg", *, multi=False, mode="refresh"):
        h = await PushHarness.create(mode=mode, multi=multi)
        self.addAsyncCleanup(h.stop)
        h.home["therm_mode"] = home_mode
        h.status["rooms"][0].update(
            therm_setpoint_mode=room_mode,
            therm_setpoint_temperature=8.5 if room_mode == "hg" else 19.5,
        )
        await h.coordinator.async_refresh_for("manual")
        h.api_calls.clear()
        h.api_payloads.clear()
        return h

    @staticmethod
    async def auto(h, *, climate_service=False):
        with (patch.object(h.coordinator_module, "async_sleep", AsyncMock()),
              patch.object(h.coordinator_module, "COMMAND_PUSH_WAIT_SECONDS", 0)):
            if climate_service:
                climate, _, _ = entity_platforms()
                entity = climate.EnhancedClimate(h.coordinator, MODULE)
                await entity.async_set_hvac_mode("auto")
            else:
                await h.coordinator.async_command(MODULE, "preset", "schedule")

    @staticmethod
    def apply_writes(h, *, home_write_clears_room=False):
        async def hook(endpoint, kwargs):
            if endpoint == "setthermmode":
                h.home["therm_mode"] = kwargs["data"]["mode"]
                if home_write_clears_room:
                    h.status["rooms"][0].update(therm_setpoint_mode="home", therm_setpoint_temperature=19.5)
            elif endpoint == "setstate":
                for values in kwargs["json"]["home"]["rooms"]:
                    room = next(room for room in h.status["rooms"] if room["id"] == values["id"])
                    # The device can reject this transition inside an HTTP 200 response.
                    if values["therm_setpoint_mode"] == "max" and room["therm_setpoint_mode"] == "hg":
                        return 200, {"status": "ok", "body": {"errors": [{}]}}, {}
                    room.update(values)
                    if values["therm_setpoint_mode"] == "home":
                        room.update(therm_setpoint_temperature=19.5, therm_setpoint_end_time=None)
                    elif values["therm_setpoint_mode"] == "max":
                        room["therm_setpoint_temperature"] = None

        h.http_hook = hook

    @staticmethod
    def writes(h):
        return [(endpoint, payload) for endpoint, payload in zip(h.api_calls, h.api_payloads, strict=True)
                if endpoint in WRITES]

    def assert_local_auto(self, write, *, room=ROOM):
        endpoint, payload = write
        self.assertEqual(endpoint, "setstate")
        self.assertEqual(payload["json"], {"home": {"id": HOME, "rooms": [
            {"id": room, "therm_setpoint_mode": "home"},
        ]}})
        self.assertIsNone(payload["data"])

    def assert_global_auto(self, write):
        endpoint, payload = write
        self.assertEqual(endpoint, "setthermmode")
        self.assertEqual(payload["data"], {"home_id": HOME, "mode": "schedule"})
        self.assertIsNone(payload["json"])

    def assert_mode(self, h, home, room, effective, *, module=MODULE):
        state = h.state[module]
        self.assertEqual((state["home_mode"], state["room_mode"], state["mode"]), (home, room, effective))

    @staticmethod
    def command_record(h):
        record, = h.coordinator.command_history.snapshot()["current_session"]
        return record

    async def test_case_a_auto_clears_only_local_frost_guard(self):
        for home_mode in ("schedule", "home"):
            with self.subTest(home=home_mode):
                h = await self.start(home_mode)
                self.apply_writes(h)
                self.assert_mode(h, home_mode, "hg", "hg")
                await self.auto(h, climate_service=True)
                local, = self.writes(h)
                self.assert_local_auto(local)
                self.assert_mode(h, home_mode, "home", "home")
                self.assertEqual(h.state[MODULE]["target_temperature"], 19.5)
                record = self.command_record(h)
                self.assertEqual(record["selected_endpoints"], ["setstate"])
                self.assertEqual(record["confirmation"], "api")

    async def test_case_a_confirms_local_auto_from_signed_room_webhook(self):
        h = await self.start(mode="push")

        async def hook(endpoint, _kwargs):
            if endpoint == "setstate":
                event = room_event(650, therm_setpoint_mode="home", therm_setpoint_temperature=19.5,
                                   therm_setpoint_end_time=None)
                self.assertEqual(await h.push(event), 200)

        h.http_hook = hook
        await self.auto(h)
        local, = self.writes(h)
        self.assert_local_auto(local)
        self.assert_mode(h, "schedule", "home", "home")
        self.assertEqual(h.api_calls, READ + ["setstate"])
        self.assertEqual(h.coordinator.cloud_diagnostics()["commands_confirmed_by_push"], 1)
        record = self.command_record(h)
        self.assertEqual(record["confirmation"], "push")
        self.assertEqual(record["http_request_count"], len(h.api_calls))

    async def test_case_b_auto_from_only_global_frost_guard_updates_home(self):
        h = await self.start("hg", "home")
        self.apply_writes(h)
        self.assert_mode(h, "hg", "home", "hg")
        await self.auto(h)
        home, = self.writes(h)
        self.assert_global_auto(home)
        self.assert_mode(h, "schedule", "home", "home")

    async def test_case_c_clears_same_local_frost_only_after_verified_global_auto(self):
        h = await self.start("hg", "hg")
        self.apply_writes(h)
        await self.auto(h)
        home, local = self.writes(h)
        self.assert_global_auto(home)
        self.assert_local_auto(local)
        first = h.api_calls.index("setthermmode")
        second = h.api_calls.index("setstate")
        self.assertEqual(h.api_calls[first + 1:second], READ)
        self.assert_mode(h, "schedule", "home", "home")
        record = self.command_record(h)
        self.assertEqual(record["selected_endpoints"], ["setthermmode", "setstate"])
        self.assertEqual(record["intermediate"], {
            "home_mode": "schedule", "room_mode": "hg", "effective_mode": "hg", "season": "heating",
        })
        self.assertEqual(record["confirmation"], "api")

    async def test_case_c_stops_after_global_auto_if_room_is_already_automatic(self):
        h = await self.start("hg", "hg")
        self.apply_writes(h, home_write_clears_room=True)
        await self.auto(h)
        home, = self.writes(h)
        self.assert_global_auto(home)
        self.assert_mode(h, "schedule", "home", "home")

    async def test_case_d_refreshes_but_never_guesses_an_unknown_or_inconsistent_mode(self):
        for home_mode, room_mode in ((None, "hg"), ("schedule", None), ("schedule", "unrecognized")):
            with self.subTest(home=home_mode, room=room_mode):
                h = await self.start(home_mode, room_mode)
                with self.assertRaises(h.coordinator_module.HomeAssistantError) as raised:
                    await self.auto(h)
                self.assertEqual(raised.exception.translation_key, "command_scope_unconfirmed")
                self.assertEqual(h.api_calls, READ)
                record = self.command_record(h)
                self.assertEqual(record["result"], "not_sent")
                self.assertEqual(record["reason"], "unknown_control_state")
                self.assertEqual(record["writes"], [])

    async def test_case_d_can_continue_when_an_api_read_resolves_the_mode(self):
        h = await self.start(None, "hg")
        h.home["therm_mode"] = "schedule"
        self.apply_writes(h)
        await self.auto(h)
        local, = self.writes(h)
        self.assert_local_auto(local)
        self.assertEqual(h.api_calls[:2], READ)
        self.assert_mode(h, "schedule", "home", "home")

    async def test_http_success_without_application_is_distinct_from_an_uncertain_response(self):
        for status, outcome, reason in (
            (200, "accepted_no_effect_observed", "no_change_in_verification"),
            (504, "unconfirmed", "network_or_api_uncertain"),
        ):
            with self.subTest(status=status):
                h = await self.start()

                async def reply(endpoint, _kwargs):
                    if endpoint == "setstate" and status != 200:
                        return status, None, {}

                h.http_hook = reply
                with self.assertRaises(h.coordinator_module.HomeAssistantError) as raised:
                    await self.auto(h)
                self.assertEqual(raised.exception.translation_key, "command_unconfirmed")
                attempted, = self.writes(h)
                self.assert_local_auto(attempted)
                self.assert_mode(h, "schedule", "hg", "hg")
                record = self.command_record(h)
                self.assertEqual((record["result"], record["reason"]), (outcome, reason))
                self.assertEqual(record["writes"][0]["http_status"], status)
                self.assertNotIn("confirmation", record)

    async def test_local_auto_does_not_affect_a_different_room(self):
        h = await self.start(multi=True)
        other = h.status["rooms"][1]
        other.update(therm_setpoint_mode="manual", therm_setpoint_temperature=23.5)
        self.apply_writes(h)
        await self.auto(h)
        local, = self.writes(h)
        self.assert_local_auto(local)
        self.assert_mode(h, "schedule", "home", "home")
        self.assert_mode(h, "schedule", "home", "home", module="demo-module-3")
        self.assert_mode(h, "schedule", "manual", "manual", module="demo-module-2")
        self.assertEqual(h.state["demo-module-2"]["target_temperature"], 23.5)

    async def test_standard_and_timed_manual_replacements_remain_local(self):
        clock = datetime(2031, 2, 1, tzinfo=UTC)
        deadline = int(clock.timestamp()) + 45 * 60
        for kind, value, fields in (
            ("temperature", 19.5, {"therm_setpoint_temperature": 19.5}),
            ("temperature_duration", (20.5, 45), {"therm_setpoint_temperature": 20.5,
                                                "therm_setpoint_end_time": deadline}),
        ):
            with self.subTest(kind=kind):
                h = await self.start()
                self.apply_writes(h)
                with (patch.object(h.coordinator_module, "async_sleep", AsyncMock()),
                      patch.object(h.coordinator_module, "utc_now", return_value=clock)):
                    await h.coordinator.async_command(MODULE, kind, value)
                (endpoint, payload), = self.writes(h)
                self.assertEqual(endpoint, "setstate")
                self.assertEqual(payload["json"]["home"]["rooms"], [
                    {"id": ROOM, "therm_setpoint_mode": "manual", **fields},
                ])
                self.assert_mode(h, "schedule", "manual", "manual")
                self.assertEqual(h.state[MODULE]["setpoint_end_time"], fields.get("therm_setpoint_end_time"))

    async def test_boost_cycle_replaces_local_frost_and_returns_to_schedule(self):
        h = await self.start()
        self.apply_writes(h)
        clock = datetime(2031, 2, 1, tzinfo=UTC)
        expiry_base = int(clock.timestamp())
        with (patch.object(h.coordinator_module, "async_sleep", AsyncMock()),
              patch.object(h.coordinator_module, "utc_now", return_value=clock)):
            for minutes in (30, 60, 90):
                await h.coordinator.async_command(MODULE, "cycle_boost", None)
                endpoint, payload = self.writes(h)[-1]
                self.assertEqual(endpoint, "setstate")
                self.assertEqual(payload["json"]["home"]["rooms"], [{
                    "id": ROOM, "therm_setpoint_mode": "max",
                    "therm_setpoint_end_time": expiry_base + 60 * minutes,
                }])
                self.assert_mode(h, "schedule", "max", "max")
            await h.coordinator.async_command(MODULE, "cycle_boost", None)

        writes = self.writes(h)
        self.assertEqual([endpoint for endpoint, _ in writes], ["setstate"] * 5)
        self.assert_local_auto(writes[0])
        self.assert_local_auto(writes[-1])
        self.assert_mode(h, "schedule", "home", "home")
        self.assertIsNone(h.state[MODULE]["setpoint_end_time"])

    async def test_external_alexa_trace_stays_local_and_renews_manual_deadline(self):
        h = await self.start(room_mode="home", mode="push")
        expires = 1_932_108_000
        fixtures = (
            ("hg", 8.5, None), ("home", 19.5, None),
            ("manual", 21.5, expires), ("manual", 22.0, expires + 300),
        )
        for sequence, (mode, temperature, expiry) in enumerate(fixtures, start=900):
            with self.subTest(sequence=sequence, mode=mode):
                if expiry == expires:
                    self.assertEqual(await h.push(module_event(sequence, True, False)), 200)
                    self.assert_mode(h, "schedule", "home", "home")
                frame = room_event(sequence, therm_setpoint_mode=mode, therm_setpoint_temperature=temperature,
                                   therm_setpoint_end_time=expiry)
                self.assertEqual(await h.push(frame), 200)
                self.assert_mode(h, "schedule", mode, mode)
                self.assertEqual(h.state[MODULE]["target_temperature"], temperature)
                self.assertEqual(h.state[MODULE]["setpoint_end_time"], expiry)
        self.assertEqual(self.writes(h), [])
        self.assertEqual(h.coordinator.command_history.snapshot()["current_session"], [])
