"""Staged Boost with optional reachability in the Smarther API response."""

import unittest

from push_harness import PushHarness
from push_payloads import MODULE, ROOM
import test_boost_from_frost_guard as staged


ABSENT = object()


class StagedBoostReachabilityTests(unittest.IsolatedAsyncioTestCase):
    act = staticmethod(staged.BoostFromFrostGuardTests.act)

    async def start(self, reachable, *, mode="push", push_modes=("home", "max"), multi=False):
        h = await PushHarness.create(mode=mode, multi=multi)
        self.addAsyncCleanup(h.stop)
        h.status["rooms"][0].update(
            therm_setpoint_mode="hg", therm_setpoint_temperature=7, therm_setpoint_end_time=None,
        )
        module = h.status["modules"][0]
        if reachable is ABSENT:
            del module["reachable"]
        else:
            module["reachable"] = reachable
        await h.coordinator.async_refresh_for("manual")
        h.api_calls.clear()
        device = staged.SyntheticSmarther(h, push_modes=push_modes)
        h.http_hook = device.request
        return h, device

    def assert_reachability(self, record, status, source=None):
        expected = {"status": status}
        if source is not None:
            expected["source"] = source
        for phase in ("initial", "raw_api", "published", "intermediate", "before_activation", "final"):
            with self.subTest(phase=phase):
                self.assertEqual(record["reachability"][phase], expected)
        self.assertIs(record["preflight_coherent"], True)
        self.assertNotIn("guard_reason", record)

    def assert_staged_boost(self, h, device, minutes, record, *, intermediate_proof, final_proof):
        end = int(device.wall.timestamp()) + minutes * 60
        self.assertEqual(device.requested, [
            {"id": ROOM, "therm_setpoint_mode": "home"},
            {"id": ROOM, "therm_setpoint_mode": "max", "therm_setpoint_end_time": end},
        ])
        self.assertEqual((h.state[MODULE]["home_mode"], h.state[MODULE]["room_mode"]), ("schedule", "max"))
        self.assertEqual(h.state[MODULE]["setpoint_end_time"], end)
        self.assertEqual(record["selected_endpoints"], ["setstate", "setstate"])
        self.assertEqual([write["application_outcome"] for write in record["writes"]], ["accepted", "accepted"])
        self.assertEqual(record["requested"]["duration_minutes"], minutes)
        self.assertEqual(record["http_request_count"], len(h.api_calls))
        self.assertEqual((record["intermediate_confirmation"], record["confirmation"]),
                         (intermediate_proof, final_proof))
        self.assertEqual(record["result"], "confirmed")

    async def test_cycle_boost_with_missing_or_null_reachability(self):
        for value in (ABSENT, None):
            with self.subTest(reachable="absent" if value is ABSENT else "null"):
                h, device = await self.start(value)
                self.assertIsNone(h.state[MODULE]["reachable"])
                error = None
                try:
                    await self.act(h, device, kind="cycle_boost", value=None)
                except h.coordinator_module.HomeAssistantError as exc:
                    error = exc.translation_key

                record, = h.coordinator.command_history.snapshot()["current_session"]
                reads = {row["endpoint"]: row["status_codes"]
                         for row in h.coordinator.metrics.snapshot()["http_requests"]
                         if row["source"] == "command" and row["endpoint"] in {"/api/homesdata", "/api/homestatus"}}
                self.assertEqual(reads, {"/api/homesdata": {"200": 1}, "/api/homestatus": {"200": 1}})
                self.assertIsNone(error, f"{h.api_calls}; result={record['result']}; reason={record.get('reason')}; "
                                         f"selected_endpoints={record['selected_endpoints']}; writes={record['writes']}")
                self.assertEqual(h.api_calls, staged.READ + ["setstate", "setstate"])
                self.assert_staged_boost(h, device, 30, record, intermediate_proof="push", final_proof="push")
                self.assertIsNone(h.state[MODULE]["reachable"])
                self.assertEqual(record["action"], "cycle_boost")
                self.assert_reachability(record, "unknown", "missing" if value is ABSENT else "null")

    async def test_supported_durations_with_absent_reachability_and_api_confirmation(self):
        for minutes in (30, 60, 90):
            with self.subTest(minutes=minutes):
                h, device = await self.start(ABSENT, mode="refresh", push_modes=())
                await self.act(h, device, value=minutes)
                record, = h.coordinator.command_history.snapshot()["current_session"]
                self.assert_staged_boost(h, device, minutes, record, intermediate_proof="api", final_proof="api")
                self.assertEqual(h.api_calls, staged.READ + ["setstate"] + staged.READ + ["setstate"] + staged.READ)
                self.assert_reachability(record, "unknown", "missing")

    async def test_native_boost_preset_preserves_other_rooms_and_optional_reachability(self):
        for value in (ABSENT, True):
            with self.subTest(reachable="absent" if value is ABSENT else "true"):
                h, device = await self.start(value, multi=True)
                other = h.state["demo-module-2"].copy()
                await self.act(h, device, preset=True)
                record, = h.coordinator.command_history.snapshot()["current_session"]
                self.assert_staged_boost(h, device, 90, record, intermediate_proof="push", final_proof="push")
                self.assertEqual(h.api_calls, staged.READ + ["setstate", "setstate"])
                self.assertEqual(h.state["demo-module-2"], other)
                if value is ABSENT:
                    self.assertIsNone(h.state[MODULE]["reachable"])
                    self.assert_reachability(record, "unknown", "missing")
                else:
                    self.assertIs(h.state[MODULE]["reachable"], True)
                    self.assert_reachability(record, "reachable")

    async def test_optional_reachability_does_not_change_the_remaining_boost_cycle(self):
        h, device = await self.start(ABSENT)
        for minutes in (30, 60, 90, None):
            with self.subTest(minutes=minutes):
                calls_before = len(h.api_calls)
                await self.act(h, device, kind="cycle_boost", value=None)
                self.assertIsNone(h.state[MODULE]["reachable"])
                self.assertEqual(h.state[MODULE]["home_mode"], "schedule")
                writes = ["setstate", "setstate"] if minutes == 30 else ["setstate"]
                self.assertEqual(h.api_calls[calls_before:], staged.READ + writes)
                if minutes is None:
                    self.assertEqual(h.state[MODULE]["room_mode"], "home")
                    self.assertIsNone(h.state[MODULE]["setpoint_end_time"])
                else:
                    self.assertEqual(h.state[MODULE]["room_mode"], "max")
                    self.assertEqual(h.state[MODULE]["setpoint_end_time"], int(device.wall.timestamp()) + 60 * minutes)
