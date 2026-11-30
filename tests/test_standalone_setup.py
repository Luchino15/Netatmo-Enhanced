"""Offline restart, personal OAuth credentials, and isolated webhook setup."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
import hmac
import importlib
import json
from tempfile import TemporaryDirectory
from time import time
from types import MappingProxyType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import urlsplit

from push_harness import CALLBACK, HA_AVAILABLE, SECRET
from push_payloads import HOME, MODULE, ROOM, room_event

if HA_AVAILABLE:
    from homeassistant import config_entries, data_entry_flow
    from homeassistant.components import application_credentials, webhook
    from homeassistant.core import HomeAssistant
    from homeassistant.exceptions import ConfigEntryAuthFailed
    from homeassistant.helpers import config_entry_oauth2_flow as oauth
    from homeassistant.util.aiohttp import MockRequest

    from custom_components import netatmo_enhanced as integration
    from custom_components.netatmo_enhanced import coordinator
    from custom_components.netatmo_enhanced.application_credentials import async_get_authorization_server
    from custom_components.netatmo_enhanced.config_flow import NetatmoEnhancedFlow
    from custom_components.netatmo_enhanced.const import DOMAIN, SCOPES
    from custom_components.netatmo_enhanced.diagnostics import async_get_config_entry_diagnostics
    from custom_components.netatmo_enhanced.webhook_core import MODE_KEY, MODE_PUSH

    class SignedRequest(MockRequest):
        @property
        def content(self):
            return SimpleNamespace(iter_chunked=self._chunks)

        async def _chunks(self, _size):
            yield self._content


AUTH_IMPLEMENTATION = "synthetic-implementation"
CLIENT_ID = "synthetic-client-id"
ACCESS_TOKEN = "synthetic-access-token-before-renewal"
RENEWED_TOKEN = "synthetic-access-token-after-renewal"
REFRESH_TOKEN = "synthetic-refresh-token"
FOREIGN_SECRET = "synthetic-official-app-secret"
WEBHOOK_ID = "synthetic"
FOREIGN_URL = "https://example.test/api/webhook/synthetic-other-app"


@unittest.skipUnless(HA_AVAILABLE, "requires Home Assistant Core")
class StandaloneSetupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.remote_urls = [FOREIGN_URL, CALLBACK]
        self.api_calls = []
        self.entities = []
        self.next_status_failure = None
        self.enterContext(patch.object(coordinator, "async_get_clientsession",
                                      return_value=SimpleNamespace(request=self.request)))
        self.refresh_token = self.enterContext(patch.object(oauth.oauth2, "async_token_request", AsyncMock(
            return_value={"access_token": RENEWED_TOKEN, "expires_in": 3600},
        )))
        await self.start_home_assistant()

    async def start_home_assistant(self):
        self.hass = HomeAssistant(self.directory)
        self.addCleanup(self.hass.import_executor.shutdown)
        self.hass.config.external_url = "https://example.test"
        self.hass.config_entries = config_entries.ConfigEntries(self.hass, {})
        authorization = await async_get_authorization_server(self.hass)
        self.assertEqual(authorization.authorize_url, "https://api.netatmo.com/oauth2/authorize")
        self.assertEqual(authorization.token_url, "https://api.netatmo.com/oauth2/token")
        self.implementation = oauth.LocalOAuth2Implementation(
            self.hass, AUTH_IMPLEMENTATION, CLIENT_ID, SECRET,
            authorization.authorize_url, authorization.token_url,
        )
        oauth.async_register_implementation(self.hass, DOMAIN, self.implementation)
        self.enterContext(patch.object(self.hass.config_entries, "async_forward_entry_setups", self.forward))
        self.enterContext(patch.object(self.hass.config_entries, "async_unload_platforms",
                                      AsyncMock(return_value=True)))

    def create_entry(self, *, data=None, options=None, entry_id=None):
        entry = config_entries.ConfigEntry(
            data=data if data is not None else {
                "auth_implementation": AUTH_IMPLEMENTATION,
                "enhanced_webhook_id": WEBHOOK_ID,
                "token": {"scope": " ".join(sorted(SCOPES)), "access_token": ACCESS_TOKEN,
                          "refresh_token": REFRESH_TOKEN, "expires_at": time() + 3600},
            },
            discovery_keys=MappingProxyType({}), domain=DOMAIN, entry_id=entry_id,
            minor_version=1, options=options if options is not None else {MODE_KEY: MODE_PUSH},
            source="user", state=config_entries.ConfigEntryState.SETUP_IN_PROGRESS,
            subentries_data=None, title="Offline Thermostat", unique_id=DOMAIN, version=1,
        )
        self.hass.config_entries._entries[entry.entry_id] = entry
        self.addAsyncCleanup(entry._async_process_on_unload, self.hass)
        return entry

    async def setup(self, entry):
        self.assertTrue(await integration.async_setup_entry(self.hass, entry))
        adapter = entry.runtime_data.webhook_v1
        if adapter._registration_task is not None:
            await adapter._registration_task
        return adapter

    async def forward(self, entry, platforms):
        self.entities.clear()
        for platform in platforms:
            module = importlib.import_module(f".{platform}", integration.__name__)
            await module.async_setup_entry(self.hass, entry, self.entities.extend)

    @asynccontextmanager
    async def request(self, method, url, *, headers, **kwargs):
        path = urlsplit(url).path
        self.api_calls.append((method, path, headers["Authorization"], kwargs.get("json")))
        status = 200
        if path == "/api/homesdata":
            body = {"homes": [{"id": HOME, "rooms": [{"id": ROOM}],
                              "modules": [{"id": MODULE, "room_id": ROOM, "type": "BNS"}],
                              "temperature_control_mode": "heating", "therm_mode": "schedule"}]}
        elif path == "/api/homestatus":
            body = {"home": {"id": HOME, "rooms": [{"id": ROOM, "humidity": 52,
                                                   "therm_setpoint_mode": "home",
                                                   "therm_setpoint_temperature": 20}],
                             "modules": [{"id": MODULE, "reachable": True}]}}
            if self.next_status_failure is not None:
                status, self.next_status_failure = self.next_status_failure, None
        elif path == "/api/setstate":
            self.assertEqual(kwargs["json"], {"home": {"id": HOME, "rooms": [{
                "id": ROOM, "therm_setpoint_mode": "manual", "therm_setpoint_temperature": 24,
            }]}})
            self.assertEqual(await self.deliver(5, therm_setpoint_mode="manual", therm_setpoint_temperature=24), 200)
            body = {}
        elif path == "/webhooks/v1" and method == "GET":
            body = [{"url": value} for value in self.remote_urls]
        elif path == "/webhooks/v1" and method == "POST":
            body, status = None, 409
        else:
            self.fail(f"Unexpected fake transport match {method} {path}")
        response = None if body is None else {"status": "ok", "body": body}
        yield SimpleNamespace(status=status, headers={}, json=AsyncMock(return_value=response))

    async def deliver(self, sequence, humidity=None, secret=SECRET, **fields):
        if humidity is not None:
            fields["humidity"] = humidity
        raw = json.dumps(room_event(sequence, **fields)).encode()
        signature = hmac.digest(secret.encode(), raw, "sha256").hex()
        request = SignedRequest(raw, "offline-test", method="POST",
                                headers={"X-Netatmo-secret": signature})
        response = await webhook.async_handle_webhook(self.hass, WEBHOOK_ID, request)
        return response.status

    def assert_only_registration_reads(self):
        self.assertEqual([call[:2] for call in self.api_calls], [
            ("POST", "/api/homesdata"), ("POST", "/api/homestatus"), ("GET", "/webhooks/v1"),
        ])

    async def test_standalone_restart_reuses_callback_credentials_and_entities(self):
        entry = self.create_entry()
        first = await self.setup(entry)
        self.assertEqual(first.registration, "already_registered")
        self.assertIs(entry.runtime_data.oauth.implementation, self.implementation)
        self.assert_only_registration_reads()
        self.assertEqual(await self.deliver(500, 62), 200)
        self.assertEqual(entry.runtime_data.data[MODULE]["humidity"], 62)
        identities = {entity.unique_id: entity.device_info["identifiers"] for entity in self.entities}
        self.assertEqual({item.domain for item in self.hass.config_entries.async_entries()}, {DOMAIN})

        self.assertTrue(await integration.async_unload_entry(self.hass, entry))
        await entry._async_process_on_unload(self.hass)
        self.assertIsNone(first._id)
        self.api_calls.clear()
        await self.start_home_assistant()
        restored = self.create_entry(data=dict(entry.data), options=dict(entry.options), entry_id=entry.entry_id)
        second = await self.setup(restored)
        self.assertEqual(second.registration, "already_registered")
        self.assertIs(restored.runtime_data.oauth.implementation, self.implementation)
        self.assertEqual(restored.data, entry.data)
        self.assertEqual(restored.options, entry.options)
        self.assertEqual({entity.unique_id: entity.device_info["identifiers"]
                          for entity in self.entities}, identities)
        self.assertEqual(restored.runtime_data.data[MODULE]["humidity"], 52)
        self.assertEqual(await self.deliver(2, 57), 200)
        self.assertEqual(restored.runtime_data.data[MODULE]["humidity"], 57)
        self.assert_only_registration_reads()

    async def test_standalone_setup_resolves_credentials_from_home_assistant_provider(self):
        self.hass.data[oauth.DATA_IMPLEMENTATIONS].pop(DOMAIN)
        platform = importlib.import_module(f"{integration.__name__}.application_credentials")
        with patch.object(application_credentials, "_get_platform",
                          AsyncMock(return_value=platform)) as get_platform:
            self.assertTrue(await application_credentials.async_setup(self.hass, {}))
            await application_credentials.async_import_client_credential(
                self.hass, DOMAIN, application_credentials.ClientCredential(CLIENT_ID, SECRET),
                auth_domain=AUTH_IMPLEMENTATION,
            )
            entry = self.create_entry()
            adapter = await self.setup(entry)

        self.assertTrue(all(call.args == (self.hass, DOMAIN) for call in get_platform.await_args_list))
        implementation = entry.runtime_data.oauth.implementation
        self.assertIsInstance(implementation, application_credentials.AuthImplementation)
        self.assertEqual(implementation.client_id, CLIENT_ID)
        self.assertEqual(implementation.client_secret, SECRET)
        self.assertEqual(adapter.registration, "already_registered")
        self.assert_only_registration_reads()

    async def test_existing_climate_action_works_without_other_integrations(self):
        entry = self.create_entry()
        await self.setup(entry)
        climate = next(entity for entity in self.entities if entity.unique_id == f"{MODULE}_climate")
        self.assertEqual({item.domain for item in self.hass.config_entries.async_entries()}, {DOMAIN})
        self.api_calls.clear()
        await climate.async_set_temperature(temperature=24)
        self.assertEqual(climate.native_target_temperature, 24)
        self.assertEqual([call[1] for call in self.api_calls], ["/api/setstate"])

    async def test_renewal_uses_personal_app_and_preserves_callback_and_scope(self):
        entry = self.create_entry()
        foreign = oauth.LocalOAuth2Implementation(self.hass, AUTH_IMPLEMENTATION, "other-client",
                                                FOREIGN_SECRET, "https://example.test/authorize",
                                                "https://example.test/token")
        oauth.async_register_implementation(self.hass, "netatmo", foreign)
        adapter = await self.setup(entry)
        self.assertIs(entry.runtime_data.oauth.implementation, self.implementation)
        self.assertEqual(adapter.registration, "already_registered")
        self.assert_only_registration_reads()
        self.refresh_token.assert_not_called()
        self.assertTrue(all(call[2] == f"Bearer {ACCESS_TOKEN}" for call in self.api_calls))
        self.api_calls.clear()

        token = {**entry.data["token"], "expires_at": 0}
        self.hass.config_entries.async_update_entry(entry, data={**entry.data, "token": token})
        await entry.runtime_data.async_refresh_for("periodic")
        self.refresh_token.assert_awaited_once()
        _hass, token_url, credentials = self.refresh_token.await_args.args
        self.assertEqual(token_url, self.implementation.token_url)
        self.assertEqual(credentials, {"grant_type": "refresh_token", "client_id": CLIENT_ID,
                                       "client_secret": SECRET, "refresh_token": REFRESH_TOKEN})
        self.assertEqual(entry.data["enhanced_webhook_id"], WEBHOOK_ID)
        self.assertEqual(entry.data["token"]["scope"], token["scope"])
        self.assertEqual([call[1] for call in self.api_calls], ["/api/homesdata", "/api/homestatus"])
        self.assertTrue(all(call[2] == f"Bearer {RENEWED_TOKEN}" for call in self.api_calls))
        self.assertEqual(adapter.registration, "already_registered")

        self.assertEqual(await self.deliver(7, 58, secret=FOREIGN_SECRET), 403)
        self.assertEqual(entry.runtime_data.data[MODULE]["humidity"], 52)
        self.assertEqual(await self.deliver(7, 58), 200)
        self.assertEqual(entry.runtime_data.data[MODULE]["humidity"], 58)
        report = json.dumps(await async_get_config_entry_diagnostics(self.hass, entry))
        for value in (ACCESS_TOKEN, RENEWED_TOKEN, REFRESH_TOKEN, SECRET, FOREIGN_SECRET,
                      CLIENT_ID, CALLBACK, FOREIGN_URL, HOME, ROOM, MODULE):
            with self.subTest(value=value):
                self.assertNotIn(value, report)

    async def test_missing_write_scope_fails_before_network_or_entity_setup(self):
        entry = self.create_entry()
        token = {**entry.data["token"], "scope": "read_smarther read_thermostat"}
        self.hass.config_entries.async_update_entry(entry, data={**entry.data, "token": token})
        with self.assertRaises(ConfigEntryAuthFailed):
            await self.setup(entry)
        self.assertEqual(self.api_calls, [])
        self.assertEqual(self.entities, [])
        requested = NetatmoEnhancedFlow().extra_authorize_data["scope"].split()
        self.assertEqual(set(requested), SCOPES)

    async def test_download_diagnostics_include_bounded_recovery_and_session_measurements(self):
        entry = self.create_entry()
        await self.setup(entry)
        self.next_status_failure = 503
        with patch.object(coordinator, "READ_RETRY_DELAY_SECONDS", 0):
            await entry.runtime_data.async_refresh_for("periodic")
        report = await async_get_config_entry_diagnostics(self.hass, entry)
        cloud = report["cloud_push"]
        self.assertEqual(datetime.fromisoformat(cloud["started_at_utc"]).tzinfo, UTC)
        self.assertGreaterEqual(cloud["uptime_seconds"], 0)
        self.assertEqual(cloud["api_recovery"]["read_retries"], 1)
        self.assertEqual(cloud["api_recovery"]["read_retries_succeeded"], 1)
        self.assertEqual(cloud["api_recovery"]["transient_wait_seconds"], 0)
        self.assertEqual(cloud["last_api_outcome"], "success")
        statuses = [(row["endpoint"], row["status_codes"]) for row in report["netatmo_api"]["http_requests"]
                    if row["source"] == "periodic"]
        self.assertIn(("/api/homestatus", {"200": 1, "503": 1}), statuses)
        encoded = json.dumps(report)
        for private in (ACCESS_TOKEN, REFRESH_TOKEN, SECRET, CLIENT_ID, CALLBACK, HOME, ROOM, MODULE):
            self.assertNotIn(private, encoded)

    async def test_local_webhook_id_collision_leaves_existing_route_and_config_intact(self):
        foreign_handler = AsyncMock()
        webhook.async_register(self.hass, "netatmo", "Foreign fixture", WEBHOOK_ID, foreign_handler)
        entry = self.create_entry()
        adapter = await self.setup(entry)
        self.assertEqual(adapter.registration, "local_registration_conflict")
        self.assertEqual(entry.data["enhanced_webhook_id"], WEBHOOK_ID)
        self.assertNotIn("/webhooks/v1", [call[1] for call in self.api_calls])
        await adapter.stop()

        request = SignedRequest(b"", "offline-test", method="POST")
        foreign_handler.return_value = None
        await webhook.async_handle_webhook(self.hass, WEBHOOK_ID, request)
        foreign_handler.assert_awaited_once_with(self.hass, WEBHOOK_ID, request)

    async def test_remote_conflict_only_attempts_to_append_own_callback(self):
        self.remote_urls = [FOREIGN_URL]
        entry = self.create_entry()
        with self.assertLogs(integration.__name__ + ".webhook_v1", level="WARNING"):
            adapter = await self.setup(entry)
        self.assertEqual(adapter.registration, "post_http_409")
        self.assertEqual([call[:2] for call in self.api_calls[2:]],
                         [("GET", "/webhooks/v1"), ("POST", "/webhooks/v1")])
        self.assertEqual(self.api_calls[-1][3], {"url": CALLBACK})
        self.assertEqual(self.remote_urls, [FOREIGN_URL])
        self.assertEqual(entry.data["enhanced_webhook_id"], WEBHOOK_ID)

    async def test_reauth_updates_only_oauth_data_and_keeps_existing_entry(self):
        entry = self.create_entry()
        flow = NetatmoEnhancedFlow()
        flow.hass = self.hass
        flow.handler = DOMAIN
        flow.flow_id = "synthetic-reauth-flow"
        flow.context = {"source": config_entries.SOURCE_REAUTH, "entry_id": entry.entry_id}
        reload_entry = self.enterContext(patch.object(self.hass.config_entries, "async_schedule_reload", Mock()))
        token = {**entry.data["token"], "access_token": RENEWED_TOKEN}
        result = await flow.async_oauth_create_entry({"auth_implementation": AUTH_IMPLEMENTATION, "token": token})
        self.assertEqual(result["type"], data_entry_flow.FlowResultType.ABORT)
        self.assertEqual(result["reason"], "reauth_successful")
        self.assertEqual(entry.data["token"], token)
        self.assertEqual(entry.data["enhanced_webhook_id"], WEBHOOK_ID)
        self.assertEqual(entry.options[MODE_KEY], MODE_PUSH)
        reload_entry.assert_called_once_with(entry.entry_id)
