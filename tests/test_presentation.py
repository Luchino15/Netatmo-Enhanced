"""Verify presentation metadata without changing the thermostat's state contract."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from push_harness import HA_AVAILABLE, PushHarness
from push_payloads import MODULE, room_event, season_event
from test_push_integration import entity_platforms, setup_entities

DOMAIN = "netatmo_enhanced"
COMPONENTS = Path(__file__).resolve().parents[1] / "custom_components"
PACKAGE = COMPONENTS / DOMAIN
MODES = {
    "it": {
        "schedule": "Programmazione", "home": "Programmazione", "away": "Fuori casa",
        "frost_guard": "Antigelo", "hg": "Antigelo", "manual": "Manuale", "max": "Boost",
        "boost": "Boost", "off": "Spento",
    },
    "en": {
        "schedule": "Schedule", "home": "Schedule", "away": "Away",
        "frost_guard": "Frost protection", "hg": "Frost protection", "manual": "Manual", "max": "Boost",
        "boost": "Boost", "off": "Off",
    },
}
PRESETS = {"it": {**MODES["it"], "schedule": "Programma"}, "en": MODES["en"]}
SEASONS = {
    "it": {"heating": "Riscaldamento", "cooling": "Raffrescamento"},
    "en": {"heating": "Heating", "cooling": "Cooling"},
}


class PresentationFilesTests(unittest.TestCase):
    def test_json_catalogs_cover_raw_values_with_english_fallback(self):
        def read(path):
            return json.loads((PACKAGE / path).read_text(encoding="utf-8"))

        self.assertEqual(read("strings.json"), read("translations/en.json"))
        self.assertEqual(read("manifest.json")["version"], "1.0.0-rc.3")
        for language, expected in MODES.items():
            catalog = read(f"translations/{language}.json")
            self.assertEqual(set(catalog["services"]), {
                "set_boost", "stop_boost", "cycle_boost", "set_manual_temperature",
                "clear_command_history",
            })
            entities = catalog["entity"]
            climate = entities["climate"]["smarther"]["state_attributes"]
            self.assertEqual(climate["preset_mode"]["state"], PRESETS[language])
            self.assertEqual(climate["netatmo_setpoint_mode"]["state"], expected)
            self.assertEqual(climate["temperature_control_mode"]["state"], SEASONS[language])
            self.assertEqual(entities["sensor"]["mode"]["state"], expected)
            self.assertEqual(entities["sensor"]["season"]["state"], SEASONS[language])

        icons = read("icons.json")["entity"]
        preset = icons["climate"]["smarther"]["state_attributes"]["preset_mode"]["state"]
        self.assertEqual(preset["schedule"], "mdi:calendar-clock")
        self.assertEqual(preset["frost_guard"], "mdi:snowflake-thermometer")
        self.assertNotIn("away", preset)
        self.assertNotIn("boost", preset)
        for state in ("home", "schedule"):
            self.assertEqual(icons["sensor"]["mode"]["state"][state], "mdi:calendar-clock")
        self.assertEqual(icons["sensor"]["season"]["state"],
                         {"heating": "mdi:fire", "cooling": "mdi:snowflake"})


class ClimatePresentationTests(unittest.IsolatedAsyncioTestCase):
    async def test_presentation_preserves_wire_values_and_native_controls(self):
        harness = await PushHarness.create()
        self.addAsyncCleanup(harness.stop)
        entities = await setup_entities(harness.coordinator)
        self.assertEqual(len(entities), 11)
        climate = entities[f"{MODULE}_climate"]
        season = entities[f"{MODULE}_season"]
        mode = entities[f"{MODULE}_mode"]
        expiry = entities[f"{MODULE}_override_expires_at"]
        harness.api_calls.clear()

        self.assertEqual(climate.preset_modes, ["schedule", "away", "frost_guard", "boost"])
        self.assertEqual(climate.hvac_modes, ["auto"])
        self.assertEqual((climate.hvac_mode, climate.hvac_action, climate.preset_mode), ("auto", "idle", "schedule"))
        self.assertEqual(climate.extra_state_attributes["netatmo_setpoint_mode"], "home")
        self.assertEqual((season.native_value, mode.native_value), ("heating", "home"))
        self.assertIsNone(expiry.native_value)
        climate_error = entity_platforms()[0].HomeAssistantError
        with patch.object(harness.coordinator, "async_command", new_callable=AsyncMock) as command:
            await climate.async_set_preset_mode("schedule")
            with self.assertRaises(climate_error):
                await climate.async_set_preset_mode("Programma")
            command.assert_awaited_once_with(MODULE, "preset", "schedule")
        for unsupported in ("heat", "cool", "off"):
            with self.subTest(season="heating", mode=unsupported), self.assertRaises(climate_error):
                await climate.async_set_hvac_mode(unsupported)

        self.assertEqual(await harness.push(season_event("cooling")), 200)
        self.assertEqual(climate.hvac_modes, ["auto", "off"])
        self.assertEqual(climate.preset_modes, ["schedule", "boost"])
        self.assertEqual(climate.extra_state_attributes["temperature_control_mode"], "cooling")
        self.assertEqual((season.native_value, mode.native_value), ("cooling", "home"))
        self.assertEqual(await harness.push(room_event(
            2051, cooling_setpoint_mode="off", cooling_setpoint_temperature=None,
            cooling_setpoint_end_time=None,
        )), 200)
        self.assertEqual((climate.hvac_mode, climate.hvac_action, climate.preset_mode), ("off", "off", "off"))
        self.assertEqual(mode.native_value, "off")
        self.assertIsNone(expiry.native_value)
        self.assertEqual(harness.api_calls, [])


@unittest.skipUnless(HA_AVAILABLE, "requires Home Assistant Core")
class NativePresentationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from homeassistant import config_entries, loader
        from homeassistant.core import HomeAssistant

        location = Path(self.enterContext(TemporaryDirectory()))
        (location / "custom_components").symlink_to(COMPONENTS, target_is_directory=True)
        self.hass = HomeAssistant(str(location))
        self.hass.config_entries = config_entries.ConfigEntries(self.hass, {})
        self.hass.config.components.add(DOMAIN)
        self.addCleanup(self.hass.import_executor.shutdown)
        loader.async_setup(self.hass)

    async def test_core_translation_and_icon_loaders_resolve_in_both_languages(self):
        from homeassistant.helpers import icon, translation

        for language in MODES:
            self.hass.config.language = language
            await translation.async_get_translations(self.hass, language, "entity", [DOMAIN])
            for key, expected in MODES[language].items():
                self.assertEqual(translation.async_translate_state_attr(
                    self.hass, key, "climate", DOMAIN, "smarther", None, "preset_mode",
                ), PRESETS[language][key])
                self.assertEqual(translation.async_translate_state_attr(
                    self.hass, key, "climate", DOMAIN, "smarther", None, "netatmo_setpoint_mode",
                ), expected)
                self.assertEqual(translation.async_translate_state(
                    self.hass, key, "sensor", DOMAIN, "mode", None,
                ), expected)
            for key, expected in SEASONS[language].items():
                self.assertEqual(translation.async_translate_state(
                    self.hass, key, "sensor", DOMAIN, "season", None,
                ), expected)

        icons = await icon.async_get_icons(self.hass, "entity", [DOMAIN])
        package_icons = icons[DOMAIN]
        self.assertEqual(package_icons["climate"]["smarther"]["state_attributes"]["preset_mode"]["state"]["schedule"],
                         "mdi:calendar-clock")
        self.assertEqual(package_icons["sensor"]["season"]["state"]["cooling"], "mdi:snowflake")

    async def test_core_registry_keeps_existing_customized_entity_ids(self):
        from homeassistant import bootstrap
        from homeassistant.helpers import entity_registry as er

        self.assertTrue(await bootstrap.async_load_base_functionality(self.hass))
        registry = er.async_get(self.hass)
        for component, unique_id, key in (
            ("climate", "fixture_climate", "smarther"),
            ("sensor", "fixture_mode", "mode"),
            ("sensor", "fixture_season", "season"),
            ("select", "fixture_schedule_select", "schedule"),
        ):
            with self.subTest(unique_id=unique_id):
                previous = registry.async_get_or_create(
                    component, DOMAIN, unique_id, suggested_object_id=unique_id, translation_key=None,
                )
                customized = registry.async_update_entity(previous.entity_id, name="Persisted name")
                updated = registry.async_get_or_create(
                    component, DOMAIN, unique_id, suggested_object_id=f"new_{unique_id}", translation_key=key,
                )
                self.assertEqual(updated.entity_id, customized.entity_id)
                self.assertEqual(updated.unique_id, customized.unique_id)
                self.assertEqual(updated.name, "Persisted name")
                self.assertEqual(updated.translation_key, key)
