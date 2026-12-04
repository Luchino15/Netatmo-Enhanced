"""Validate release compatibility and the existing entity layout with multiple BNS units."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
import unittest

from push_harness import HA_AVAILABLE, PushHarness
from push_payloads import HOME, MODULE, ROOM, WINTER_ALT, module_event, room_event, schedule_event
from test_push_integration import entity_platforms, setup_entities


SECOND_MODULE = "demo-module-2"
SECOND_ROOM = "demo-room-2"
COLOCATED_MODULE = "demo-module-3"
DOMAIN = "netatmo_enhanced"
REPOSITORY = Path(__file__).resolve().parents[1]


class MultiBnsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.harness = await PushHarness.create(multi=True, command_cache=True)
        self.addAsyncCleanup(self.harness.stop)
        self.entities = await setup_entities(self.harness.coordinator)
        self.harness.api_calls.clear()
        self.harness.api_payloads.clear()

    async def deliver(self, payload):
        self.assertEqual(await self.harness.push(payload), 200)

    def climate(self, module):
        return self.entities[f"{module}_climate"]

    async def test_room_and_module_updates_and_home_selector_keep_existing_scope(self):
        selectors = []
        _, _, select_platform = entity_platforms()
        entry = SimpleNamespace(runtime_data=self.harness.coordinator)
        await select_platform.async_setup_entry(None, entry, selectors.extend)
        self.assertEqual([selector._attr_unique_id for selector in selectors],
                         [f"{HOME}_schedule_select"])
        self.assertEqual(selectors[0].mid, MODULE)
        self.assertEqual(selectors[0]._attr_device_info.identifiers, {(DOMAIN, MODULE)})
        for module in (MODULE, SECOND_MODULE, COLOCATED_MODULE):
            self.assertEqual(self.climate(module)._attr_device_info.identifiers, {(DOMAIN, module)})

        await self.deliver(room_event(1100, room_id=SECOND_ROOM, therm_measured_temperature=22, humidity=61))
        self.assertEqual(self.climate(SECOND_MODULE).native_current_temperature, 22)
        self.assertEqual(self.entities[f"{SECOND_MODULE}_humidity"].native_value, 61)
        for module in (MODULE, COLOCATED_MODULE):
            self.assertEqual(self.climate(module).native_current_temperature, 19.4)
            self.assertEqual(self.entities[f"{module}_humidity"].native_value, 52)

        await self.deliver(room_event(1100, room_id=ROOM, therm_measured_temperature=20))
        self.assertEqual(self.climate(MODULE).native_current_temperature, 20)
        self.assertEqual(self.climate(COLOCATED_MODULE).native_current_temperature, 20)
        self.assertEqual(self.climate(SECOND_MODULE).native_current_temperature, 22)

        await self.deliver(module_event(1100, True, False, module_id=COLOCATED_MODULE))
        self.assertEqual(self.climate(COLOCATED_MODULE).hvac_action, "heating")
        self.assertEqual(self.climate(MODULE).hvac_action, "idle")
        self.assertEqual(self.climate(SECOND_MODULE).hvac_action, "idle")

        await self.deliver(schedule_event(WINTER_ALT))
        self.assertEqual(selectors[0].current_option, "Winter alternate")
        for module in (MODULE, SECOND_MODULE, COLOCATED_MODULE):
            self.assertEqual(self.harness.state[module]["active_schedule_id"], WINTER_ALT)
        self.assertEqual(self.harness.api_calls, [])

    async def test_climate_write_targets_its_room_and_schedule_write_targets_home(self):
        async def hook(endpoint, kwargs):
            if endpoint == "setstate":
                self.assertEqual(kwargs["json"], {"home": {"id": HOME, "rooms": [{
                    "id": SECOND_ROOM, "therm_setpoint_mode": "manual", "therm_setpoint_temperature": 24,
                }]}})
                await self.deliver(room_event(
                    1200, room_id=SECOND_ROOM, therm_setpoint_mode="manual", therm_setpoint_temperature=24,
                ))
            if endpoint == "switchhomeschedule":
                self.assertEqual(kwargs["data"], {"home_id": HOME, "schedule_id": WINTER_ALT})
                await self.deliver(schedule_event(WINTER_ALT))

        self.harness.http_hook = hook
        await asyncio.wait_for(self.climate(SECOND_MODULE).async_set_temperature(temperature=24), 1)
        self.assertEqual(self.climate(SECOND_MODULE).native_target_temperature, 24)
        self.assertEqual(self.climate(MODULE).native_target_temperature, 20)
        self.assertEqual(self.climate(COLOCATED_MODULE).native_target_temperature, 20)
        selector = self.entities[f"{HOME}_schedule_select"]
        await asyncio.wait_for(selector.async_select_option("Winter alternate"), 1)
        self.assertEqual(selector.current_option, "Winter alternate")
        self.assertEqual(self.harness.api_calls, ["setstate", "switchhomeschedule"])


@unittest.skipUnless(HA_AVAILABLE, "Requires the native Home Assistant Marketplace")
class ReleaseVersionTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_loader_and_marketplace_accept_release_candidate_version(self):
        from homeassistant.components.marketplace.repositories.integration import _check_loadable_manifest
        from homeassistant.components.marketplace.utils.url import ref_version
        from homeassistant.components.marketplace.utils.validate import is_valid_ref
        from homeassistant.components.marketplace.utils.version import is_newer_version
        from homeassistant.core import HomeAssistant
        from homeassistant.loader import Integration, async_setup

        components = REPOSITORY / "custom_components"
        root = ModuleType("custom_components")
        root.__path__ = [str(components)]
        with TemporaryDirectory() as tmp:
            hass = HomeAssistant(tmp)
            async_setup(hass)
            integration = await hass.async_add_executor_job(
                Integration.resolve_from_root, hass, root, DOMAIN,
            )
            self.assertIsNotNone(integration)
            self.assertEqual(integration.version, "1.0.0-rc.4")
            await hass.async_add_executor_job(_check_loadable_manifest, components / DOMAIN, DOMAIN)
        tag = f"v{integration.version}"
        self.assertTrue(is_valid_ref(tag))
        self.assertEqual(ref_version(f"tags/{tag}"), tag)
        self.assertTrue(is_newer_version(tag, "v0.6.0"))
        self.assertTrue(is_newer_version(tag, "v1.0.0-rc.2"))
        self.assertTrue(is_newer_version(tag, "v1.0.0-rc.3"))
        self.assertTrue(is_newer_version("v1.0.0", tag))
