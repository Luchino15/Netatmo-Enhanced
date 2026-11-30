"""Exercise winter preset return using the actual API-mode command path."""
import unittest
from unittest.mock import AsyncMock, patch

from push_harness import PushHarness
from push_payloads import HOME, MODULE, ROOM


def state(room, home, season="heating"):
    mode = home if room == "home" and home in {"away", "hg"} else room
    return dict(home_id=HOME, room_id=ROOM, season=season, reachable=True,
                room_mode=room, home_mode=home, mode=mode)


class TestReturn(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, initial, updates, expected, success=True):
        harness = await PushHarness.create(mode="refresh")
        self.addAsyncCleanup(harness.stop)
        coordinator = harness.coordinator
        coordinator.data = {MODULE: initial}
        updates = iter(updates)
        calls = []

        async def refresh(source, timing):
            self.assertEqual(source, "command")
            coordinator.data = {MODULE: next(updates)}
            coordinator._last_raw_api = coordinator.data
            timing["outcome"] = "success"

        async def http_hook(endpoint, _kwargs):
            calls.append(endpoint)

        coordinator.async_refresh_for = refresh
        harness.http_hook = http_hook
        with patch.object(harness.coordinator_module, "async_sleep", AsyncMock()):
            if success:
                await coordinator.async_command(MODULE, "preset", "schedule")
            else:
                with self.assertRaises(harness.coordinator_module.HomeAssistantError):
                    await coordinator.async_command(MODULE, "preset", "schedule")
        self.assertEqual(calls, expected)

    async def test_manual_only(self):
        a=state('manual','schedule'); b=state('home','schedule')
        await self.exercise(a,[a,b],['setstate'])
    async def test_global_only(self):
        a=state('home','hg'); b=state('home','schedule')
        await self.exercise(a,[a,b],['setthermmode'])
    async def test_global_and_manual(self):
        a=state('manual','away'); b=state('manual','schedule'); d=state('home','schedule')
        await self.exercise(a,[a,b,d],['setthermmode','setstate'])
    async def test_no_repeat_when_unconfirmed(self):
        a=state('manual','schedule')
        await self.exercise(a,[a,a],['setstate'],False)
    async def test_no_second_command_when_season_changes(self):
        a=state('manual','away');b=state('manual','schedule','cooling')
        await self.exercise(a,[a,b],['setthermmode'],False)
