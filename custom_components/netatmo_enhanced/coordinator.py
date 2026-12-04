"""Independent API client with serialized, verified commands."""
from asyncio import sleep as async_sleep
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta, timezone
from email.utils import parsedate_to_datetime
from time import monotonic
import asyncio
import logging
from aiohttp import ClientError, ClientTimeout
from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from .command_history import CommandHistory
from .const import BASE_URL, DOMAIN, SCOPES, token_scopes
from .commands import (
    BOOST_DURATIONS, DEADLINE_TOLERANCE_SECONDS, HEATING_ROOM_OVERRIDES,
    HEATING_HOME_OVERRIDES, SCHEDULE_MODES, SEASON_PREFIX, command, confirmed, heating_schedule_layers,
    requested_duration,
)
from .cloud_push import PushState, home_identity
from .model import COOLING_TARGET_NEEDS_REPORT, discover, project, snapshot
from .telemetry import ApiMetrics, ControlHistory, elapsed_ms, utc_now
from .webhook_core import API_URL, MIN_REFRESH_SECONDS

_LOGGER = logging.getLogger(__name__)
POLL_SECONDS = 600
PUSH_API_GRACE_SECONDS = 30
API_FAILURE_GRACE_SECONDS = 2 * POLL_SECONDS
COMMAND_PUSH_WAIT_SECONDS = 3
READ_RETRY_DELAY_SECONDS = 2
READ_RETRY_MAX_WAIT_SECONDS = 8
COMMAND_RETRY_DELAY_SECONDS = 2
COMMAND_CACHE_SECONDS = 60
TRANSIENT_STATUSES = {502, 503, 504}
READ_ENDPOINTS = {"homesdata", "homestatus"}
CONTROL_FIELDS = ("room_id", "season", "home_mode", "room_mode", "target_temperature",
                  "setpoint_end_time", "active_schedule_id", "reachable")
NEW_COMMANDS = {"boost", "stop_boost", "cycle_boost", "power_off", "temperature_duration"}
PUSH_PARTNERS = {
    f"{prefix}_{first}": f"{prefix}_{second}"
    for prefix in SEASON_PREFIX.values()
    for first, second in (("setpoint_end_time", "end_time_is_boost"), ("end_time_is_boost", "setpoint_end_time"))
}
PUSH_PARTNERS.update({COOLING_TARGET_NEEDS_REPORT: "cooling_setpoint_temperature",
                      "cooling_setpoint_temperature": COOLING_TARGET_NEEDS_REPORT})
_UNVERIFIED = object()
COMMAND_FAILURE_REASONS = {
    "command_preflight_failed": "preflight_unavailable",
    "command_scope_unconfirmed": "unknown_control_state",
    "command_superseded": "newer_request",
    "command_state_changed": "state_changed",
    "command_boost_release_unconfirmed": "local_frost_guard_release_unconfirmed",
    "command_boost_activation_incomplete": "boost_activation_not_confirmed",
}


class TemporaryApiError(UpdateFailed):
    """A failed request that can be retried without reauthenticating."""

    def __init__(self, message, *, retryable=False, uncertain=False, retry_at=0):
        super().__init__(message)
        self.retryable = retryable
        self.uncertain = uncertain
        self.retry_at = retry_at


class CommandRetryAborted(Exception):
    """The observed state changed while the resend was waiting to start."""


class CommandCacheExpired(Exception):
    """A cached preflight lost its validity before the write was sent."""


@dataclass
class PushObservation:
    revision: int
    changed_revision: int
    changed_at: float
    conflicting_api_value: object = _UNVERIFIED


@dataclass
class LocalFrostBoost:
    """Guard both writes of one boost intent against intervening changes."""

    before: dict
    stream_epoch: int
    push_receiver: object
    saw_program: bool = False
    invalidated: str | None = None

    def scope_failure(self, state):
        if state.get("reachable") is False:
            return "device_unreachable"
        if not state or any(state.get(key) is None for key in ("season", "home_mode", "room_mode")):
            return "unknown_initial_state"
        if not _same_device(self.before, state) or not state.get("home_id") or not state.get("room_id"):
            return "device_or_room_changed"
        if state["season"] != "heating":
            return "season_changed"
        if state["home_mode"] not in SCHEDULE_MODES:
            return "incompatible_home_mode"
        if state["room_mode"] not in SCHEDULE_MODES + HEATING_ROOM_OVERRIDES:
            return "incompatible_room_mode"
        if heating_schedule_layers(state) is None:
            return "inconsistent_effective_mode"
        if state.get("active_schedule_id") != self.before.get("active_schedule_id"):
            return "schedule_changed"
        if state.get("reachable_source") == "invalid":
            return "reachability_undeclared"
        return None

    def matches_scope(self, state):
        return self.scope_failure(state) is None


@dataclass
class CommandObservation:
    mid: str
    before: dict
    kind: str
    value: object
    request: tuple
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    observed: set = field(default_factory=set)
    required: set = field(default_factory=set)
    armed: bool = False
    preserve_manual_override: bool = False
    minutes: int | None = None
    deadline: int | None = None
    label: str | None = None
    intent: object = None
    initial_control: dict = field(default_factory=dict)
    control_changed: bool = False
    intermediate_conflict: bool = False
    retrying: bool = False
    resend_sent: bool = False
    uncertain: bool = False
    cached_preflight: bool = False
    verify_heating_schedule_scope: bool = False
    stream_epoch: int = 0
    frost_boost: LocalFrostBoost | None = None
    verification_failure: str | None = None

    @property
    def stage(self):
        if self.frost_boost is not None:
            return "release_local_frost_guard" if self.kind == "preset" else "activate_boost"

    def matches_state(self, state):
        return (_same_device(self.before, state) and state.get("reachable") is not False
                and (self.frost_boost is None or self.frost_boost.matches_scope(state))
                and confirmed(self.before, state, self.kind, self.value, deadline=self.deadline))

    def matches(self, state):
        return self.required <= self.observed and self.matches_state(state)


def _same_device(first, second):
    return all(first.get(key) == second.get(key) for key in ("home_id", "room_id"))


def retry_after_seconds(header):
    try:
        value = float(header)
        if value >= 0 and value < float("inf"):
            return value
    except (ValueError, TypeError):
        pass
    try:
        value = parsedate_to_datetime(header)
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return max(0, (value - utc_now()).total_seconds())
    except (ValueError, TypeError, OverflowError, AttributeError):
        return None


def retry_delay(header):
    return max(900, retry_after_seconds(header) or 0)


def _home_controls(data, home):
    return {mid: tuple(state.get(field) for field in CONTROL_FIELDS)
            for mid, state in data.items() if state.get("home_id") == home}


def _boost_may_need_local_release(state):
    return (state.get("season") == "heating" and state.get("room_mode") == "hg"
            and state.get("home_mode") not in HEATING_HOME_OVERRIDES)


class EnhancedCoordinator(DataUpdateCoordinator):
    def __init__(self, hass, entry, oauth):
        super().__init__(hass, _LOGGER, name=DOMAIN, config_entry=entry,
                         update_interval=timedelta(seconds=POLL_SECONDS))
        self.oauth = oauth
        self.http = async_get_clientsession(hass)
        self.guard = hass.data.setdefault(DOMAIN, {}).setdefault(entry.entry_id, {})
        self.lock = asyncio.Lock()
        self.command_lock = asyncio.Lock()
        self.metrics = ApiMetrics()
        self.command_history = CommandHistory()
        self._command_traces = {}
        self._refresh_requests = {}
        self._active_refreshes = {}
        self.cloud_push = False
        self._push_epoch = 0
        self._push = PushState()
        self._push_revision = 0
        self._push_fields = {}
        self._push_counts = Counter()
        self._last_push = None
        self._last_api = None
        self._last_raw_api = {}
        self._last_api_clock = None
        self._last_api_outcome = None
        self._last_api_failure = None
        self._poll_handle = None
        self._poll_task = None
        self._command_observation = None
        self._command_intents = {}
        self._cache_requires_sync = False
        self._recovery = Counter()
        self._started_at = utc_now().isoformat()
        self._started_clock = monotonic()
        self._controls = ControlHistory()
        self._known_boosts = {}

    @callback
    def async_set_cloud_push(self, enabled):
        if self.cloud_push == enabled:
            return
        self.cloud_push = enabled
        self._push_epoch += 1
        if enabled:
            self._async_unsub_refresh()
            self._push = PushState()
        else:
            self._cancel_cloud_poll()
        if self._listeners:
            self._schedule_refresh()

    @callback
    def _schedule_refresh(self):
        if not self.cloud_push:
            super()._schedule_refresh()
            return
        if self.config_entry.pref_disable_polling or self._poll_handle is not None:
            return
        self._poll_handle = self.hass.loop.call_later(POLL_SECONDS, self._cloud_poll_tick)

    @callback
    def _cloud_poll_tick(self):
        self._poll_handle = None
        if (not self.cloud_push or not self._listeners or self.hass.is_stopping
                or self.config_entry.pref_disable_polling):
            return
        self._schedule_refresh()
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = self.config_entry.async_create_background_task(
                self.hass, self.async_refresh_for("periodic"), "Netatmo Enhanced safety poll"
            )

    @callback
    def _cancel_cloud_poll(self):
        if self._poll_handle is not None:
            self._poll_handle.cancel()
            self._poll_handle = None

    @callback
    def _unschedule_refresh(self):
        self._cancel_cloud_poll()
        super()._unschedule_refresh()

    async def async_shutdown(self):
        self._cancel_cloud_poll()
        await super().async_shutdown()

    @callback
    def async_apply_push(self, payload):
        """Commit the accepted fields and notify HA in the same event-loop turn."""
        previous = self.data or {}
        result = self._push.apply(previous, payload)
        now = monotonic()
        if result.accepted:
            self._push_revision += 1
            for mid, fields in result.accepted.items():
                values = result.data[mid]
                for key in fields:
                    identity = (values["home_id"], values["room_id"], mid, key)
                    observation = self._push_fields.get(identity)
                    if observation is None or values.get(key) != previous[mid].get(key):
                        self._push_fields[identity] = PushObservation(
                            self._push_revision, self._push_revision, now
                        )
                    else:
                        observation.revision = self._push_revision
        if self._command_observation is not None:
            self._observe_command(payload, result)
        if result.changed:
            stamp = utc_now()
            self._last_push = stamp.isoformat()
            self._controls.observe(previous, result.data, "push", stamp)
            self._learn_boosts(previous, result.data, result.accepted, stamp.timestamp())
            self.data = result.data
            self.async_update_listeners()
        return result

    def _observe_command(self, payload, result):
        pending = self._command_observation
        if pending is None:
            return
        state = result.data.get(pending.mid, {})
        if pending.frost_boost is not None:
            if result.changed:
                self._observe_frost_boost(pending, state)
            if (result.reasons & {"unknown_schedule", "sequence_conflict", "sequence_reset_uncertain", "unsequenced_reversal"}
                    and home_identity(payload) == (pending.before["home_id"], None)):
                pending.frost_boost.invalidated = pending.frost_boost.invalidated or "external_state_changed"
        if pending.verify_heating_schedule_scope and result.changed:
            if not pending.armed:
                pending.control_changed |= any(state.get(key) != pending.before.get(key) for key in CONTROL_FIELDS)
            elif pending.request[0] == "setthermmode" and pending.before.get("room_mode") in HEATING_ROOM_OVERRIDES:
                layers = heating_schedule_layers(state)
                previous = heating_schedule_layers(pending.before)
                if (not _same_device(pending.before, state) or state.get("reachable") is False
                        or previous is None or layers is None or layers[0] not in {previous[0], "schedule"}
                        or not self._same_override(pending.before, state)
                        or state.get("active_schedule_id") != pending.before.get("active_schedule_id")):
                    pending.intermediate_conflict = True
        if not pending.armed:
            return
        fields = result.accepted.get(pending.mid, set())
        home = pending.before["home_id"]
        if ((result.reasons and home_identity(payload) == (home, None))
                or (result.changed and _home_controls(result.data, home) != pending.initial_control)):
            pending.control_changed = True
        pending.observed.update(fields)
        if not pending.matches(state):
            pending.ready.clear()
        elif pending.required & fields:
            pending.ready.set()

    def _observe_frost_boost(self, pending, state):
        sequence = pending.frost_boost
        failure = sequence.scope_failure(state)
        if pending.kind == "preset" and pending.armed:
            if pending.matches_state(state):
                sequence.saw_program = True
                return
            if sequence.saw_program:
                sequence.invalidated = sequence.invalidated or failure or "external_state_changed"
        elif pending.armed:
            # The final write can complete normally. A resend has its own guards.
            return
        if failure or not self._same_override(pending.before, state):
            sequence.invalidated = sequence.invalidated or failure or "external_state_changed"

    @callback
    def cloud_diagnostics(self):
        return {
            **self._push_counts,
            "last_push_at_utc": self._last_push,
            "last_api_at_utc": self._last_api,
            "last_api_outcome": self._last_api_outcome,
            "last_api_failure_reason": self._last_api_failure,
            "poll_interval_seconds": POLL_SECONDS,
            "poll_scheduled": self._poll_handle is not None if self.cloud_push else bool(self._unsub_refresh),
            "poll_disabled_in_home_assistant": self.config_entry.pref_disable_polling,
            "api_push_grace_seconds": PUSH_API_GRACE_SECONDS,
            "controls": self._controls.snapshot(),
            "started_at_utc": self._started_at,
            "uptime_seconds": round(max(0, monotonic() - self._started_clock), 3),
            "api_recovery": {**self._recovery,
                             "transient_wait_seconds": round(max(0, self.guard.get("transient_until", 0) - monotonic()), 3)},
        }

    async def async_refresh_for(self, source, timing=None):
        """Attribute a refresh to the calling task, including after lock waits."""
        task = asyncio.current_task()
        self._refresh_requests[task] = (source, timing if timing is not None else {})
        try:
            await self.async_refresh()
        finally:
            del self._refresh_requests[task]

    async def _async_refresh(self, log_failures=True, raise_on_auth_failed=False,
                             scheduled=False, raise_on_entry_error=False):
        """Measure an actual update through the coordinator's listener publication."""
        task = asyncio.current_task()
        default = "periodic" if scheduled else "startup" if raise_on_entry_error else "manual"
        source, timing = self._refresh_requests.get(task, (default, {}))
        if source == "webhook":
            ready_at = max(self.guard.get("until", 0),
                           self.guard.get("transient_until", 0),
                           self.guard.get("refresh_started", -float("inf")) + MIN_REFRESH_SECONDS)
            remaining = ready_at - monotonic()
            if remaining > 0:
                timing.update(outcome="deferred", retry_after_seconds=remaining,
                              retry_at_monotonic_s=ready_at)
                return
        self._active_refreshes[task] = (source, timing)
        outcome = "failed"
        try:
            await super()._async_refresh(
                log_failures=log_failures, raise_on_auth_failed=raise_on_auth_failed,
                scheduled=scheduled, raise_on_entry_error=raise_on_entry_error,
            )
            if self.last_update_success and not timing.get("retained_push_data"):
                outcome = "success"
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            del self._active_refreshes[task]
            if "started_monotonic_s" in timing:
                completed = monotonic()
                timing.update(
                    outcome=outcome,
                    completed_at_utc=utc_now().isoformat(),
                    completed_monotonic_s=completed,
                    duration_ms=elapsed_ms(timing["started_monotonic_s"], completed),
                )
                if "first_http_started_monotonic_s" in timing:
                    timing["http_span_ms"] = elapsed_ms(
                        timing["first_http_started_monotonic_s"], timing["last_http_completed_monotonic_s"]
                    )
                if outcome != "success":
                    timing["failure_reason"] = (
                        "cancelled" if outcome == "cancelled" else
                        "api_cooldown" if self.guard.get("until", 0) > completed else
                        "retry_after" if self.guard.get("transient_until", 0) > completed else
                        timing.get("last_http_failure", "coordinator_update_failed")
                    )
                self._last_api_outcome = outcome
                self._last_api_failure = timing.get("failure_reason") if outcome != "success" else None
                self.metrics.update(source, outcome)

    async def _read(self, endpoint, params=None):
        retried = False
        try:
            payload = await self._request(endpoint, params=params)
        except TemporaryApiError as error:
            if not error.retryable:
                raise
            delay = max(READ_RETRY_DELAY_SECONDS, error.retry_at - monotonic())
            if delay > READ_RETRY_MAX_WAIT_SECONDS:
                self._recovery["read_retries_deferred"] += 1
                raise
            await async_sleep(delay)
            self._recovery["read_retries"] += 1
            payload = await self._request(endpoint, params=params)
            retried = True
        if not isinstance(payload.get("body"), dict):
            raise UpdateFailed(f"Netatmo {endpoint}: unexpected response")
        if retried:
            self._recovery["read_retries_succeeded"] += 1
        return payload["body"]

    def _record_rate_limit(self, header):
        delay = max(retry_delay(header), self.guard.get("delay", 450) * 2)
        self.guard.update(until=monotonic() + delay, delay=min(delay, 3600))
        return delay

    async def async_webhook_request(self, method, body=None):
        """Use the existing OAuth session and API cooldown for registration."""
        if method not in {"GET", "POST"}:
            raise ValueError("Unsupported webhook method")
        async with self.lock:
            if self.guard.get("until", 0) > monotonic():
                return 429, None
            if self.guard.get("transient_until", 0) > monotonic():
                return 503, None
            await self.oauth.async_ensure_token_valid()
            kwargs = {"json": body} if method == "POST" else {}
            status, payload, rate_limit = await self._http_json(
                method, API_URL, "/webhooks/v1", "registration", 10, **kwargs,
            )
            if status == 429:
                self._record_rate_limit(rate_limit)
            elif status in TRANSIENT_STATUSES:
                self._record_retry_after(rate_limit)
            return status, payload

    def _record_retry_after(self, header):
        delay = retry_after_seconds(header)
        if delay is not None:
            self.guard["transient_until"] = max(self.guard.get("transient_until", 0), monotonic() + delay)
        return self.guard.get("transient_until", 0)

    def _api_wait_remaining(self):
        return max(0, max(self.guard.get("until", 0), self.guard.get("transient_until", 0)) - monotonic())

    async def _http_json(self, method, url, endpoint, source, timeout, **kwargs):
        """Count calls that reach the HTTP client, even without a response."""
        headers = {"Authorization": f"Bearer {self.oauth.token['access_token']}"}
        _, timing = self._active_refreshes.get(asyncio.current_task(), (None, None))
        started = monotonic()
        if timing is not None:
            if "first_http_started_monotonic_s" not in timing:
                timing["first_http_started_monotonic_s"] = started
                timing["first_http_started_at_utc"] = utc_now().isoformat()
            timing["http_requests"] = timing.get("http_requests", 0) + 1
        status = None
        outcome = "transport_error"
        try:
            async with self.http.request(
                method, url, headers=headers, timeout=ClientTimeout(total=timeout),
                allow_redirects=False, raise_for_status=False, **kwargs,
            ) as response:
                status = response.status
                payload = None
                if 200 <= status < 300:
                    outcome = "success"
                    if status != 204:
                        try:
                            payload = await response.json()
                        except TimeoutError:
                            raise
                        except (ClientError, ValueError):
                            outcome = "invalid_response"
                else:
                    outcome = "http_error"
                return status, payload, response.headers.get("Retry-After")
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except TimeoutError:
            outcome = "timeout"
            raise
        finally:
            completed = monotonic()
            duration = elapsed_ms(started, completed)
            self.metrics.request(source, method, endpoint, duration, status, outcome)
            if source == "command" and (trace := self._command_trace()) is not None:
                pending = self._command_observation
                trace.http(endpoint.removeprefix("/api/"), kwargs.get("data"), kwargs.get("json"),
                           status, outcome, pending is not None and pending.retrying,
                           pending.minutes if pending is not None else None,
                           stage=pending.stage if pending is not None else None)
            if timing is not None:
                timing["last_http_completed_monotonic_s"] = completed
                if outcome != "success":
                    timing["last_http_failure"] = f"http_{status}" if outcome == "http_error" else outcome
                timing["http_duration_ms_total"] = round(
                    timing.get("http_duration_ms_total", 0.0) + duration, 3
                )

    async def _request(self, endpoint, params=None, form=None, json_body=None):
        if endpoint not in READ_ENDPOINTS | {"setstate", "setthermmode", "switchhomeschedule"}:
            raise ValueError("Unsupported endpoint")
        writing = endpoint not in READ_ENDPOINTS
        async with self.lock:
            remaining = self.guard.get("until", 0)-monotonic()
            if remaining > 0:
                raise TemporaryApiError(f"Netatmo API cooldown: {int(remaining)+1} seconds")
            retry_at = self.guard.get("transient_until", 0)
            if retry_at > monotonic():
                raise TemporaryApiError("Netatmo API temporarily unavailable (Retry-After)", retry_at=retry_at)
            await self.oauth.async_ensure_token_valid()
            source, _ = self._active_refreshes.get(asyncio.current_task(), ("command", None))
            # A notification received while waiting for the lock or OAuth is
            # unrelated to this write. Arm only at the HTTP send boundary.
            pending = self._command_observation
            if pending is not None and writing:
                endpoint, form, json_body = self._arm_command(pending)
            try:
                path = f"/api/{endpoint}"
                status, payload, rate_limit = await self._http_json(
                    "POST", f"{BASE_URL}{path}", path, source, 20,
                    params=params, data=form, json=json_body,
                )
            except (ClientError, TimeoutError, ValueError):
                raise TemporaryApiError(f"Netatmo {endpoint}: network or invalid JSON",
                                        retryable=True, uncertain=writing) from None
            if status == 429:
                delay = self._record_rate_limit(rate_limit)
                raise TemporaryApiError(f"Netatmo API rate limit: cooldown {int(delay)} seconds")
            if status == 401:
                raise ConfigEntryAuthFailed("Netatmo authorization expired")
            if status >= 500:
                retryable = status in TRANSIENT_STATUSES
                retry_at = self._record_retry_after(rate_limit) if retryable else 0
                raise TemporaryApiError(f"Netatmo {endpoint}: HTTP {status}", retryable=retryable,
                                        uncertain=writing, retry_at=retry_at)
            if writing and 200 <= status < 300 and (
                status != 200 or not isinstance(payload, dict)
                or (payload.get("status") is None and not payload.get("error"))
            ):
                raise TemporaryApiError(f"Netatmo {endpoint}: incomplete write response", uncertain=True)
            if status != 200:
                raise UpdateFailed(f"Netatmo {endpoint}: HTTP {status}")
            if not isinstance(payload, dict) or payload.get("error") or payload.get("status") not in (None, "ok"):
                if writing and (trace := self._command_trace()) is not None:
                    trace.application("rejected", payload)
                raise UpdateFailed(f"Netatmo {endpoint}: unexpected response")
            return payload

    async def _async_update_data(self):
        start = monotonic()
        self.guard["refresh_started"] = start
        source, timing = self._active_refreshes[asyncio.current_task()]
        timing.update(started_monotonic_s=start, started_at_utc=utc_now().isoformat())
        revision = self._push_revision
        try:
            fresh = await self._read_snapshots()
        except TemporaryApiError:
            if (self.last_update_success and self.data and self._last_api_clock is not None
                    and start - self._last_api_clock < API_FAILURE_GRACE_SECONDS):
                timing["retained_push_data"] = True
                self._push_counts["api_failures_retaining_data"] += 1
                return self.data
            raise
        self._last_api_clock = monotonic()
        self._last_api = utc_now().isoformat()
        self._cache_requires_sync = False
        self._last_raw_api = fresh
        pending = self._command_observation
        if (pending is not None and pending.armed
                and _home_controls(fresh, pending.before["home_id"]) != pending.initial_control):
            pending.control_changed = True
        if self.cloud_push or self._push_revision != revision:
            fresh = self._merge_api_push(fresh, revision, start, source)
        else:
            self._push_fields.clear()
        if pending is not None and pending.frost_boost is not None:
            if self._last_raw_api.get(pending.mid, {}).get("reachable") is False:
                pending.frost_boost.invalidated = "device_unreachable"
            self._observe_frost_boost(pending, fresh.get(pending.mid, {}))
        self._controls.observe(self.data or {}, fresh, "api", utc_now())
        for mid, (context, _) in list(self._known_boosts.items()):
            state = fresh.get(mid, {})
            if state.get("room_mode") != "max" or self._boost_context(state) != context:
                del self._known_boosts[mid]
        return fresh

    def _merge_api_push(self, fresh, revision, started, source):
        """Merge before the parent assigns data, with no intervening await."""
        if self.cloud_push:
            self._push.reconciled(fresh, started=started)
        previous = self.data or {}
        fresh = fresh.copy()
        overlays = {}
        protected = set()
        for identity, observation in list(self._push_fields.items()):
            home, room, mid, key = identity
            old = previous.get(mid)
            new = fresh.get(mid)
            if old is None or (old["home_id"], old["room_id"]) != (home, room):
                del self._push_fields[identity]
                continue
            in_flight = observation.revision > revision
            if new is None or not _same_device(old, new):
                # A fresh topology can remove a room or move a device. Keep a
                # concurrently updated snapshot only until a later read.
                if observation.changed_revision > revision:
                    overlays[mid] = old.copy()
                    protected.add(identity)
                else:
                    del self._push_fields[identity]
                continue
            recent_change = (observation.changed_revision > revision
                             or started - observation.changed_at < PUSH_API_GRACE_SECONDS)
            old_value, new_value = old.get(key), new.get(key)
            if not recent_change and not in_flight:
                del self._push_fields[identity]
            elif old_value == new_value:
                observation.conflicting_api_value = _UNVERIFIED
            elif (recent_change or observation.conflicting_api_value != new_value):
                # No-op pushes protect a read in flight, but two later reads
                # agreeing with each other can correct a long-unchanged field.
                if not recent_change:
                    observation.conflicting_api_value = new_value
                overlay = overlays.setdefault(mid, new.copy())
                overlay[key] = old_value
                if key in {"boiler_status", "cooler_status"}:
                    overlay.update(boiler_status=old.get("boiler_status"),
                                   cooler_status=old.get("cooler_status"))
                if key in PUSH_PARTNERS:
                    partner = PUSH_PARTNERS[key]
                    overlay[partner] = old.get(partner)
                protected.add(identity)
            else:
                del self._push_fields[identity]
        if protected:
            self._push_counts["api_responses_with_protected_fields"] += 1
            for mid, values in overlays.items():
                old = previous[mid]
                for season in ("heating", "cooling"):
                    sid = values.get(f"{season}_schedule_id")
                    names = f"{season}_schedule_names"
                    options = f"{season}_schedule_options"
                    if sid in old.get(names, {}) and sid not in values.get(names, {}):
                        values[names] = old[names]
                        values[options] = old[options]
                fresh[mid] = project(values)
            if (self.cloud_push and source != "webhook"
                    and (adapter := getattr(self, "webhook_v1", None)) is not None):
                adapter.async_queue_reconciliation("api_push_divergence")
        return fresh

    async def _read_snapshots(self):
        # Home mode, season and selected schedules are mutable.
        # Never reuse an hour-old topology for a manual or periodic refresh.
        body = await self._read("homesdata")
        if not isinstance(body.get("homes"), list):
            raise UpdateFailed("Netatmo: missing home inventory")
        devices = discover(body["homes"])
        if not devices:
            raise UpdateFailed("No BTicino Smarther BNS found with granted read scopes")
        statuses = {}
        result = {}
        for (hid, mid), (home, room, module) in devices.items():
            if hid not in statuses:
                body = await self._read("homestatus", {"home_id": hid})
                status = body.get("home")
                if not isinstance(status, dict) or status.get("id") not in (None, hid):
                    raise UpdateFailed("Netatmo: invalid home status")
                statuses[hid] = status
            result[mid] = snapshot(home, statuses[hid], room, module)
        self.guard.pop("delay", None)
        _LOGGER.debug("Update (homesdata + homestatus): %s Smarther device(s)", len(result))
        return result

    @callback
    def _command_can_use_cache(self, state):
        adapter = getattr(self, "webhook_v1", None)
        return (self.cloud_push and adapter is not None and adapter.command_cache_ready
                and COMMAND_CACHE_SECONDS > 0 and not self._cache_requires_sync
                and self.last_update_success and self._last_api_outcome == "success"
                and self._last_api_clock is not None
                and 0 <= monotonic() - self.guard.get("refresh_started", self._last_api_clock) <= COMMAND_CACHE_SECONDS
                and not self._api_wait_remaining()
                and state.get("reachable") is True and state.get("season") in SEASON_PREFIX
                and state.get("home_mode") is not None and state.get("room_mode") is not None)

    def _command_trace(self):
        return self._command_traces.get(asyncio.current_task())

    async def async_command(self, mid, kind, value):
        task = asyncio.current_task()
        state = (self.data or {}).get(mid, {})
        trace = self.command_history.start(kind, value, state)
        self._command_traces[task] = trace
        result, reason = "not_sent", None
        try:
            await self._async_command(mid, kind, value)
            result = "confirmed"
        except asyncio.CancelledError:
            result, reason = trace.failed("command_cancelled")
            raise
        except HomeAssistantError as error:
            reason = trace.row.get("reason") or COMMAND_FAILURE_REASONS.get(error.translation_key)
            result, reason = trace.failed(reason)
            raise
        finally:
            self._command_traces.pop(task, None)
            self.command_history.append(trace, result, (self.data or {}).get(mid, {}), reason)

    async def _async_command(self, mid, kind, value):
        state = (self.data or {}).get(mid, {})
        if not state:
            if kind in {"boost", "cycle_boost"} and (trace := self._command_trace()) is not None:
                trace.observe_reachability("initial", state)
                trace.guard("unknown_initial_state", "preflight")
            raise HomeAssistantError("Dati non disponibili: aggiorna prima il termostato")
        home = state["home_id"]
        intent = object()
        self._command_intents[home] = intent
        try:
            async with self.command_lock:
                try:
                    await self._execute_command(mid, home, kind, value, intent)
                except CommandCacheExpired:
                    await self._execute_command(mid, home, kind, value, intent, allow_cache=False)
        finally:
            if self._command_intents.get(home) is intent:
                del self._command_intents[home]

    async def _execute_command(self, mid, home, kind, value, intent, *, allow_cache=True):
        old = (self.data or {}).get(mid, {})
        boost_request = kind in {"boost", "cycle_boost"}
        local_frost = boost_request and _boost_may_need_local_release(old)
        trace = self._command_trace()
        if local_frost and trace is not None:
            trace.observe_reachability("initial", old)
        if not self.last_update_success or old.get("home_id") != home:
            if local_frost and trace is not None:
                trace.guard("device_or_room_changed" if old.get("home_id") != home else "api_refresh_failed",
                            "preflight")
            raise HomeAssistantError("Dati non disponibili: aggiorna prima il termostato")
        before = old
        heating_schedule_return = kind == "preset" and value == "schedule" and old.get("season") == "heating"
        verify_scope = heating_schedule_return and self._heating_schedule_requires_api(mid, old)
        cached = allow_cache and not verify_scope and not local_frost and self._command_can_use_cache(old)
        if not cached:
            timing = {}
            await self.async_refresh_for("command", timing)
            before = (self.data or {}).get(mid, {})
            if timing.get("outcome") != "success":
                if local_frost and trace is not None:
                    trace.observe_reachability("published", before)
                    trace.guard("api_refresh_failed", "preflight")
                raise HomeAssistantError(
                    "Netatmo non raggiungibile: verifica iniziale non riuscita",
                    translation_domain=DOMAIN, translation_key="command_preflight_failed",
                )
            if not _same_device(old, before) or before.get("season") != old.get("season"):
                if local_frost and trace is not None:
                    raw = self._last_raw_api.get(mid, {})
                    trace.observe_reachability("published", before)
                    trace.observe_reachability("raw_api", raw)
                    trace.preflight_coherence(self._frost_preflight_coherent(before, raw))
                    trace.guard("device_or_room_changed" if not _same_device(old, before) else "season_changed",
                                "preflight")
                raise HomeAssistantError("Stato o stagione cambiati: controlla i valori e riprova")

        if heating_schedule_return:
            verify_scope |= self._heating_schedule_requires_api(mid, before)
            if verify_scope:
                self._check_heating_schedule_scope(mid, before)
        if trace is not None:
            trace.before(before)
        label = kind if kind in NEW_COMMANDS else None
        if kind == "preset" and value == "schedule" and before.get("season") == "cooling":
            label = "cooling_auto"
        if kind == "cycle_boost":
            kind, value = self._next_boost(mid, before)
            if trace is not None:
                trace.resolve_cycle(kind, value)
        if kind == "boost" and _boost_may_need_local_release(before):
            try:
                requested_duration(kind, value)
            except ValueError as exc:
                raise HomeAssistantError(str(exc)) from exc
            sequence = self._verified_frost_boost(mid, old, before)
            await self._boost_after_local_frost(mid, sequence, value, intent=intent, label=label)
            return
        after, raw, endpoint = await self._write_and_verify(
            mid, before, kind, value, intent=intent, label=label, cached_preflight=cached,
            preserve_manual_override=verify_scope or label in {"cycle_boost", "stop_boost"},
            verify_heating_schedule_scope=verify_scope,
        )
        if (kind == "preset" and value == "schedule" and endpoint == "setthermmode"
                and self._needs_room_return(before, after, raw)):
            if self._command_intents.get(home) is intent:
                after, _, _ = await self._write_and_verify(
                    mid, after, kind, value, intent=intent, preserve_manual_override=True,
                    verify_heating_schedule_scope=verify_scope,
                )
            elif verify_scope:
                raise self._command_superseded_error()
        if not after or (kind == "preset" and not confirmed(before, after, kind, value)):
            self._push_counts["commands_unconfirmed"] += 1
            self._cache_requires_sync = True
            raise HomeAssistantError(
                "Esito del comando non confermato. Controlla lo Smarther o l'app prima di ripeterlo.",
                translation_domain=DOMAIN, translation_key="command_unconfirmed",
            )

    def _verified_frost_boost(self, mid, initial, before):
        sequence = LocalFrostBoost(before, self._push_epoch, self._verified_push_receiver())
        raw = self._last_raw_api.get(mid, {})
        coherent = self._frost_preflight_coherent(before, raw)
        trace = self._command_trace()
        if trace is not None:
            trace.observe_reachability("initial", initial)
            trace.observe_reachability("raw_api", raw)
            trace.observe_reachability("published", before)
            trace.preflight_coherence(coherent)
        previously_unreachable = initial.get("reachable") is False and not (
            raw.get("reachable") is True and before.get("reachable") is True
        )
        if raw.get("reachable") is False or previously_unreachable:
            failure = "device_unreachable"
        else:
            failure = sequence.scope_failure(before)
            if failure is None and (not coherent or sequence.scope_failure(raw)):
                failure = "api_state_mismatch"
        if failure is not None:
            self._record_boost_guard(failure, "preflight")
            if failure == "reachability_undeclared":
                raise self._state_changed_error()
            raise self._scope_unconfirmed_error()
        return sequence

    def _frost_preflight_coherent(self, state, raw):
        layers = heating_schedule_layers(state)
        return (layers == ("schedule", "hg") and layers == heating_schedule_layers(raw)
                and _same_device(state, raw) and self._same_override(state, raw)
                and state.get("active_schedule_id") == raw.get("active_schedule_id")
                and (state.get("reachable") is False) == (raw.get("reachable") is False))

    async def _boost_after_local_frost(self, mid, sequence, minutes, *, intent, label):
        after, _, _ = await self._write_and_verify(
            mid, sequence.before, "preset", "schedule", intent=intent,
            verify_heating_schedule_scope=True, frost_boost=sequence,
        )
        if not after:
            self._push_counts["commands_unconfirmed"] += 1
            self._cache_requires_sync = True
            raise HomeAssistantError(
                "Ritorno a Programma non confermato. Il Boost non è stato inviato.",
                translation_domain=DOMAIN, translation_key="command_boost_release_unconfirmed",
            )
        trace = self._command_trace()
        try:
            boosted, _, _ = await self._write_and_verify(
                mid, after, "boost", minutes, intent=intent, label=label, frost_boost=sequence,
            )
        except HomeAssistantError as error:
            if trace is not None and (reason := COMMAND_FAILURE_REASONS.get(error.translation_key)):
                trace.row.setdefault("reason", reason)
            raise self._boost_incomplete_error() from error
        if not boosted:
            self._push_counts["commands_unconfirmed"] += 1
            self._cache_requires_sync = True
            raise self._boost_incomplete_error()

    def _verified_push_receiver(self):
        adapter = getattr(self, "webhook_v1", None)
        if self.cloud_push and adapter is not None and adapter.push_available:
            return adapter.receiver
        return None

    def _frost_boost_failure(self, pending, state):
        sequence = pending.frost_boost
        raw = self._last_raw_api.get(pending.mid, {})
        if raw.get("reachable") is False or state.get("reachable") is False:
            return "device_unreachable"
        if sequence.invalidated:
            return sequence.invalidated
        if (sequence.stream_epoch != self._push_epoch
                or (sequence.push_receiver is not None and sequence.push_receiver is not self._verified_push_receiver())):
            return "webhook_interrupted"
        if self._shutdown_requested or not self.last_update_success:
            return "intent_invalidated"
        if failure := sequence.scope_failure(state) or sequence.scope_failure(raw):
            return failure
        if pending.kind == "preset" and not self._frost_preflight_coherent(state, raw):
            return "api_state_mismatch"
        # A local home push can be newer than the last raw API sample, which may still report hg.
        if pending.kind == "boost" and raw.get("room_mode") not in ("hg", *SCHEDULE_MODES):
            return "api_state_mismatch"
        if not self._same_override(pending.before, state):
            return "external_state_changed"
        return None

    def _record_boost_guard(self, reason, stage):
        if (trace := self._command_trace()) is not None:
            trace.guard(reason, stage)

    def _heating_schedule_requires_api(self, mid, current):
        raw = self._last_raw_api.get(mid, {})
        current_layers, raw_layers = heating_schedule_layers(current), heating_schedule_layers(raw)
        return (current_layers is None or raw_layers is None or not _same_device(current, raw)
                or "hg" in current_layers or "hg" in raw_layers or current_layers[0] != raw_layers[0])

    def _check_heating_schedule_scope(self, mid, current, expected_override=None):
        """Check both layers against the raw API snapshot before changing either."""
        raw = self._last_raw_api.get(mid, {})
        layers = heating_schedule_layers(current)
        if (layers is None or layers != heating_schedule_layers(raw)
                or not _same_device(current, raw) or current.get("reachable") is False or raw.get("reachable") is False
                or (expected_override is not None and not self._same_override(expected_override, raw))):
            raise self._scope_unconfirmed_error()

    @staticmethod
    def _scope_unconfirmed_error():
        return HomeAssistantError(
            "Impossibile verificare la modalità di abitazione e stanza. Aggiorna i dati e riprova.",
            translation_domain=DOMAIN, translation_key="command_scope_unconfirmed",
        )

    @staticmethod
    def _command_superseded_error():
        return HomeAssistantError(
            "Un comando più recente per l’abitazione ha sostituito questa richiesta.",
            translation_domain=DOMAIN, translation_key="command_superseded",
        )

    @staticmethod
    def _state_changed_error():
        return HomeAssistantError(
            "Stato o stagione cambiati: controlla i valori e riprova",
            translation_domain=DOMAIN, translation_key="command_state_changed",
        )

    @staticmethod
    def _boost_incomplete_error():
        return HomeAssistantError(
            "Il ritorno a Programma è stato confermato, ma il Boost no. Controlla lo stato dello Smarther.",
            translation_domain=DOMAIN, translation_key="command_boost_activation_incomplete",
        )

    @staticmethod
    def _boost_context(state):
        return tuple(state.get(key) for key in ("home_id", "room_id", "season", "setpoint_end_time"))

    def _learn_boosts(self, previous, current, accepted, received):
        for mid, state in current.items():
            old = previous.get(mid, {})
            expiry = state.get("setpoint_end_time")
            if state.get("room_mode") != "max" or type(expiry) not in (int, float):
                self._known_boosts.pop(mid, None)
            elif old.get("room_mode") != "max" or self._boost_context(old) != self._boost_context(state):
                self._known_boosts.pop(mid, None)
                prefix = SEASON_PREFIX[state["season"]]
                if f"{prefix}_setpoint_end_time" not in accepted.get(mid, ()):
                    continue
                for minutes in BOOST_DURATIONS:
                    if abs(expiry - received - minutes * 60) <= DEADLINE_TOLERANCE_SECONDS:
                        self._known_boosts[mid] = (self._boost_context(state), minutes)
                        break

    def _next_boost(self, mid, current):
        if current.get("room_mode") != "max":
            return "boost", BOOST_DURATIONS[0]
        known = self._known_boosts.get(mid)
        if (known is None or known[0] != self._boost_context(current)
                or current["setpoint_end_time"] <= utc_now().timestamp()):
            raise HomeAssistantError("Durata Boost sconosciuta: scegli 30, 60 o 90 minuti oppure interrompilo")
        step = BOOST_DURATIONS.index(known[1]) + 1
        return ("boost", BOOST_DURATIONS[step]) if step < len(BOOST_DURATIONS) else ("stop_boost", None)

    def _arm_command(self, pending):
        current = (self.data or {}).get(pending.mid, {})
        if not SCOPES.issubset(token_scopes(self.oauth.token)):
            raise HomeAssistantError("Permessi di scrittura mancanti: riautenticare l'integrazione")
        if pending.retrying:
            if not self._can_resend(pending):
                raise CommandRetryAborted
            pending.resend_sent = True
            self._recovery["write_retries"] += 1
            return pending.request
        if pending.frost_boost is not None:
            if pending.kind == "boost" and (trace := self._command_trace()) is not None:
                trace.observe_reachability("before_activation", current)
                trace.observe_reachability("before_activation_api", self._last_raw_api.get(pending.mid, {}))
            if self._command_intents.get(pending.before["home_id"]) is not pending.intent:
                self._record_boost_guard("newer_request", pending.stage)
                raise self._command_superseded_error()
            if failure := self._frost_boost_failure(pending, current):
                self._record_boost_guard(failure, pending.stage)
                raise self._state_changed_error()
        elif pending.kind == "boost" and _boost_may_need_local_release(current):
            # A newer local Antigelo may have appeared during OAuth or lock acquisition.
            self._record_boost_guard("external_state_changed", "activate_boost")
            raise self._state_changed_error()
        verify_scope = pending.verify_heating_schedule_scope or (
            pending.kind == "preset" and pending.value == "schedule"
            and pending.before.get("season") == "heating"
            and self._heating_schedule_requires_api(pending.mid, current)
        )
        if verify_scope:
            if self._command_intents.get(pending.before["home_id"]) is not pending.intent:
                raise self._command_superseded_error()
            self._check_heating_schedule_scope(pending.mid, current, pending.before)
        if (not _same_device(pending.before, current)
                or current.get("season") != pending.before.get("season")
                or ((pending.preserve_manual_override or verify_scope)
                    and (pending.control_changed or not self._same_override(pending.before, current)
                         or self._command_intents.get(current["home_id"]) is not pending.intent))
                or command(current, pending.kind, pending.value, deadline=pending.deadline) != pending.request):
            if pending.frost_boost is not None:
                self._record_boost_guard("external_state_changed", pending.stage)
            raise self._state_changed_error()
        if pending.cached_preflight:
            if pending.stream_epoch != self._push_epoch or not self._command_can_use_cache(current):
                raise CommandCacheExpired
            self._recovery["command_preflights_skipped"] += 1
            self._recovery["command_preflight_requests_avoided"] += 1 + len({
                state["home_id"] for state in self.data.values()
            })
            if (trace := self._command_trace()) is not None:
                trace.row["used_preflight_cache"] = True
        if pending.minutes is not None:
            pending.deadline = int(utc_now().timestamp()) + pending.minutes * 60
            pending.request = command(current, pending.kind, pending.value, deadline=pending.deadline)
        pending.initial_control = _home_controls(self.data, current["home_id"])
        pending.stream_epoch = self._push_epoch
        pending.armed = True
        return pending.request

    async def _write_and_verify(self, mid, before, kind, value, *, intent, preserve_manual_override=False,
                                label=None, cached_preflight=False, verify_heating_schedule_scope=False,
                                frost_boost=None):
        try:
            minutes = requested_duration(kind, value)
            deadline = int(utc_now().timestamp()) + minutes * 60 if minutes is not None else None
            request = command(before, kind, value, deadline=deadline)
        except ValueError as exc:
            raise HomeAssistantError(str(exc)) from exc
        endpoint = request[0]
        trace = self._command_trace()
        if trace is not None:
            trace.select(endpoint)
        pending = CommandObservation(mid, before, kind, value, request,
                                     preserve_manual_override=preserve_manual_override,
                                     minutes=minutes, deadline=deadline, label=label, intent=intent,
                                     cached_preflight=cached_preflight,
                                     verify_heating_schedule_scope=verify_heating_schedule_scope,
                                     stream_epoch=self._push_epoch, frost_boost=frost_boost)
        prefix = SEASON_PREFIX[before["season"]]
        if kind in {"temperature", "temperature_duration"}:
            pending.required = {f"{prefix}_setpoint_mode", f"{prefix}_setpoint_temperature"}
            if kind == "temperature_duration":
                pending.required.add(f"{prefix}_setpoint_end_time")
        elif kind in {"boost", "stop_boost"}:
            pending.required = {f"{prefix}_setpoint_mode", f"{prefix}_setpoint_end_time"}
        elif kind == "schedule":
            pending.required = {"heating_schedule_id" if prefix == "therm" else "cooling_schedule_id"}
        else:
            pending.required = {f"{prefix}_setpoint_mode" if endpoint == "setstate" else "therm_mode"}
        self._command_observation = pending
        proof = None
        try:
            error = await self._send_command(pending)
            after, raw, proof = await self._verify_write(pending, COMMAND_PUSH_WAIT_SECONDS)
            if error is not None and not proof:
                after, raw, proof = await self._recover_write(pending, error, raw)
            if proof:
                if frost_boost is not None and kind == "preset":
                    frost_boost.saw_program = True
                    if trace is not None:
                        trace.intermediate(after, proof)
                elif proof != "intermediate":
                    self._verified_command(pending, after, proof)
                elif trace is not None:
                    trace.phase("intermediate", after)
                if pending.uncertain:
                    self._recovery["writes_verified_after_error"] += 1
                    if not pending.resend_sent:
                        self._recovery["write_retries_avoided"] += 1
                if pending.resend_sent:
                    self._recovery["write_retries_confirmed"] += 1
                return after, raw, endpoint
            if pending.uncertain:
                self._recovery["writes_unresolved_after_error"] += 1
            if frost_boost is not None:
                if kind == "preset":
                    self._record_boost_guard(pending.verification_failure or "intermediate_not_confirmed", "intermediate")
                else:
                    self._record_boost_guard(pending.verification_failure or "final_not_confirmed", "final_confirmation")
            if (trace is not None and endpoint == "setthermmode" and verify_heating_schedule_scope
                    and before.get("room_mode") in HEATING_ROOM_OVERRIDES):
                trace.row.setdefault("reason", "intermediate_not_confirmed")
            self._controls.command(pending.label, "unconfirmed", minutes=pending.minutes)
            return {}, {}, endpoint
        except HomeAssistantError:
            self._controls.command(pending.label, "failed", minutes=pending.minutes)
            raise
        finally:
            if pending.uncertain and not proof:
                self._cache_requires_sync = True
            self._command_observation = None

    async def _send_command(self, pending):
        endpoint, form, body = pending.request
        trace = self._command_trace()
        if trace is not None:
            trace.last_accepted = trace.verified_no_change = False
            previous_writes = len(trace.row["writes"])
        try:
            result = await self._request(endpoint, form=form, json_body=body)
        except TemporaryApiError as error:
            if trace is not None and len(trace.row["writes"]) > previous_writes:
                trace.application("unknown")
            if not error.uncertain:
                if trace is not None:
                    trace.row["reason"] = (
                        "api_rejected" if len(trace.row["writes"]) > previous_writes else "api_wait"
                    )
                raise HomeAssistantError(str(error)) from error
            pending.uncertain = True
            if trace is not None:
                trace.uncertain = True
            self._cache_requires_sync = True
            self._recovery["ambiguous_write_responses"] += 1
            return error
        except (UpdateFailed, ValueError, ConfigEntryAuthFailed, ClientError, TimeoutError) as error:
            if trace is not None and len(trace.row["writes"]) > previous_writes:
                trace.row["reason"] = "api_rejected"
            raise HomeAssistantError("Netatmo ha rifiutato il comando o l'accesso non è disponibile") from error
        response_body = result.get("body")
        if result.get("status") != "ok" or (isinstance(response_body, dict) and response_body.get("errors")):
            if trace is not None:
                if len(trace.row["writes"]) > previous_writes:
                    trace.application("rejected", result)
                trace.row["reason"] = "api_rejected"
            raise HomeAssistantError("Netatmo non ha confermato il comando")
        if trace is not None:
            if len(trace.row["writes"]) > previous_writes:
                trace.application("accepted")
            trace.last_accepted = True
        return None

    def _confirmed_push(self, pending):
        after = (self.data or {}).get(pending.mid, {})
        if pending.frost_boost is not None and (
            pending.frost_boost.invalidated == "device_unreachable"
            or self._last_raw_api.get(pending.mid, {}).get("reachable") is False
        ):
            return None
        return after if pending.ready.is_set() and pending.matches(after) else None

    async def _verify_write(self, pending, wait):
        if self.cloud_push:
            try:
                async with asyncio.timeout(wait):
                    await pending.ready.wait()
            except TimeoutError:
                pass
        elif wait:
            await async_sleep(wait)
        if after := self._confirmed_push(pending):
            return after, {}, "push"
        delay = self._api_wait_remaining()
        if pending.uncertain and 0 < delay <= READ_RETRY_MAX_WAIT_SECONDS:
            await async_sleep(delay)
            if after := self._confirmed_push(pending):
                return after, {}, "push"
        if self._api_wait_remaining():
            pending.verification_failure = "api_refresh_failed"
            return {}, {}, None

        self._push_counts["command_api_verifications"] += 1
        timing = {}
        await self.async_refresh_for("command", timing)
        if after := self._confirmed_push(pending):
            return after, {}, "push"
        after = (self.data or {}).get(pending.mid, {})
        raw = self._last_raw_api.get(pending.mid, {})
        before = pending.before
        if (sequence := pending.frost_boost) is not None:
            if pending.kind == "preset" and (trace := self._command_trace()) is not None:
                trace.observe_reachability("intermediate", raw if raw.get("reachable") is False else after)
            failure = "api_refresh_failed" if timing.get("outcome") != "success" else (
                sequence.scope_failure(raw) or sequence.scope_failure(after)
            )
            if sequence.invalidated == "device_unreachable":
                failure = sequence.invalidated
            if failure is not None:
                pending.verification_failure = failure
                return {}, {}, None
            pending.verification_failure = None
        if (timing.get("outcome") != "success" or not _same_device(before, after)
                or not _same_device(before, raw) or after.get("reachable") is False
                or raw.get("reachable") is False):
            return {}, {}, None
        if all(pending.matches_state(state) for state in (raw, after)):
            return after, raw, "api"
        if (pending.kind == "preset" and pending.value == "schedule" and pending.request[0] == "setthermmode"
                and self._needs_room_return(before, after, raw)):
            if pending.intermediate_conflict:
                if (trace := self._command_trace()) is not None:
                    trace.row["reason"] = "state_changed"
                return {}, {}, None
            return after, raw, "intermediate"
        if (trace := self._command_trace()) is not None:
            trace.verified_no_change = all(
                state.get(key) == before.get(key) for state in (after, raw) for key in CONTROL_FIELDS
            )
        return after, raw, None

    def _can_resend(self, pending):
        home = pending.before["home_id"]
        adapter = getattr(self, "webhook_v1", None)
        if pending.frost_boost is not None:
            current = (self.data or {}).get(pending.mid, {})
            failure = ("newer_request" if self._command_intents.get(home) is not pending.intent
                       else self._frost_boost_failure(pending, current))
            if failure is None and pending.deadline is not None and pending.deadline <= utc_now().timestamp():
                failure = "retry_deadline_expired"
            if failure is not None:
                self._record_boost_guard(failure, "retry_release" if pending.kind == "preset" else "retry_boost")
                return False
        if (not self.cloud_push or pending.stream_epoch != self._push_epoch
                or adapter is None or not adapter.command_cache_ready
                or pending.kind == "temperature" or pending.control_changed
                or self._confirmed_push(pending) or self._api_wait_remaining()
                or self._command_intents.get(home) is not pending.intent
                or (pending.deadline is not None and pending.deadline <= utc_now().timestamp())):
            return False
        for data in (self.data or {}, self._last_raw_api):
            if _home_controls(data, home) != pending.initial_control:
                return False
            try:
                if command(data.get(pending.mid, {}), pending.kind, pending.value,
                           deadline=pending.deadline) != pending.request:
                    return False
            except ValueError:
                return False
        return True

    async def _recover_write(self, pending, error, raw):
        if not error.retryable or not raw or not self._can_resend(pending):
            self._recovery["write_retries_suppressed"] += 1
            return {}, {}, None
        await async_sleep(COMMAND_RETRY_DELAY_SECONDS)
        if after := self._confirmed_push(pending):
            return after, {}, "push"
        if not self._can_resend(pending):
            self._recovery["write_retries_suppressed"] += 1
            return {}, {}, None
        after, raw, proof = await self._verify_write(pending, 0)
        if proof:
            return after, raw, proof
        if not raw or not self._can_resend(pending):
            self._recovery["write_retries_suppressed"] += 1
            return {}, {}, None
        pending.retrying = True
        try:
            await self._send_command(pending)
        except CommandRetryAborted:
            self._recovery["write_retries_suppressed"] += 1
            return (after, {}, "push") if (after := self._confirmed_push(pending)) else ({}, {}, None)
        except HomeAssistantError:
            if pending.resend_sent:
                self._recovery["write_retries_failed"] += 1
            else:
                self._recovery["write_retries_suppressed"] += 1
        return await self._verify_write(pending, COMMAND_PUSH_WAIT_SECONDS)

    def _verified_command(self, pending, after, source):
        self._push_counts[f"commands_confirmed_by_{source}"] += 1
        if (trace := self._command_trace()) is not None:
            trace.row["confirmation"] = source
        self._controls.command(pending.label, source, minutes=pending.minutes)
        if pending.kind == "boost":
            self._known_boosts[pending.mid] = (self._boost_context(after), pending.minutes)

    def _needs_room_return(self, before, after, raw):
        """Only an API-confirmed intermediate state can lead to a second write."""
        layers = heating_schedule_layers(before)
        return (
            layers is not None and layers[0] != "schedule" and layers[1] in HEATING_ROOM_OVERRIDES
            and all(_same_device(before, state) and state.get("reachable") is not False
                    and heating_schedule_layers(state) == ("schedule", layers[1])
                    and self._same_override(before, state)
                    for state in (after, raw))
        )

    @staticmethod
    def _same_override(before, after):
        return all(before.get(key) == after.get(key)
                   for key in ("room_mode", "target_temperature", "setpoint_end_time"))
