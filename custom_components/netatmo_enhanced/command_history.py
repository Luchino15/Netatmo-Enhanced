"""Bounded, allowlisted command diagnostics, optionally retained by Home Assistant."""

from asyncio import Lock
from collections import deque
from collections.abc import Mapping
from datetime import UTC, datetime
import hashlib
from itertools import chain
import logging
from math import isfinite
import secrets
from time import monotonic

from .const import DOMAIN
from .telemetry import MODES, elapsed_ms, utc_now

_LOGGER = logging.getLogger(__name__)
PERSIST_COMMAND_HISTORY = "persist_command_history"
LIMIT = 100
RETENTION_SECONDS = 48 * 60 * 60
SAVE_DELAY = 120
MAX_WRITES = 8
MAX_APPLICATION_ERROR_CODES = 4
MAX_APPLICATION_ERROR_CODE = 9999

ACTIONS = frozenset({
    "preset", "schedule", "temperature", "temperature_duration",
    "boost", "stop_boost", "cycle_boost", "power_off",
})
ENDPOINTS = frozenset({"setstate", "setthermmode", "switchhomeschedule"})
SEASONS = frozenset({"heating", "cooling"})
PROOFS = frozenset({"push", "api"})
HTTP_OUTCOMES = frozenset({"success", "http_error", "invalid_response", "timeout", "transport_error", "cancelled"})
APPLICATION_OUTCOMES = frozenset({"accepted", "rejected", "unknown"})
WRITE_STAGES = frozenset({"release_local_frost_guard", "activate_boost"})
RESULTS = frozenset({
    "not_sent", "rejected", "accepted_no_effect_observed", "unconfirmed",
    "confirmed", "superseded", "partial",
})
REASONS = frozenset({
    "preflight_unavailable", "unknown_control_state", "state_changed", "newer_request",
    "network_or_api_uncertain", "api_rejected", "command_cancelled",
    "no_change_in_verification", "no_verification", "intermediate_not_confirmed", "command_not_sent",
    "api_wait", "local_frost_guard_release_unconfirmed", "boost_activation_not_confirmed",
})
CONTROL_KEYS = ("home_mode", "room_mode", "effective_mode")
GUARD_REASONS = frozenset({
    "device_unreachable", "reachability_undeclared", "unknown_initial_state",
    "incompatible_home_mode", "incompatible_room_mode", "inconsistent_effective_mode",
    "api_state_mismatch", "season_changed", "schedule_changed", "device_or_room_changed",
    "newer_request", "intent_invalidated", "webhook_interrupted", "api_refresh_failed",
    "intermediate_not_confirmed", "external_state_changed", "final_not_confirmed",
    "retry_deadline_expired",
})
GUARD_STAGES = frozenset({
    "preflight", "release_local_frost_guard", "intermediate", "activate_boost",
    "final_confirmation", "retry_release", "retry_boost",
})
REACHABILITY_PHASES = (
    "initial", "raw_api", "published", "intermediate", "before_activation", "before_activation_api", "final",
)
REACHABILITY_STATES = frozenset({"reachable", "unreachable", "unknown"})
REACHABILITY_SOURCES = frozenset({"missing", "null", "invalid"})


def _number(value, lower, upper):
    return type(value) in (int, float) and lower <= value <= upper and isfinite(value)


def _choice(value, choices):
    return isinstance(value, str) and value in choices


def _control(state):
    result = {key: state[key] for key in CONTROL_KEYS if _choice(state.get(key), MODES)}
    if _choice(state.get("season"), SEASONS):
        result["season"] = state["season"]
    return result


def _operating_state(state):
    return _control({**state, "effective_mode": state.get("mode")})


def _reachability(state):
    projected = {}
    for phase in REACHABILITY_PHASES:
        reading = state.get(phase)
        if not isinstance(reading, dict) or not _choice(reading.get("status"), REACHABILITY_STATES):
            continue
        item = {"status": reading["status"]}
        if item["status"] == "unknown" and _choice(reading.get("source"), REACHABILITY_SOURCES):
            item["source"] = reading["source"]
        projected[phase] = item
    return projected


def _parameters(data):
    result = {}
    if _choice(data.get("mode"), MODES):
        result["mode"] = data["mode"]
    for key, lower, upper in (("temperature_c", 7, 30), ("duration_minutes", 1, 720),
                               ("deadline_unix", 0, 4_102_444_800)):
        if _number(data.get(key), lower, upper):
            result[key] = data[key]
    return result


def _error_codes(values):
    """Keep distinct numeric application codes with a fixed storage bound."""
    codes = []
    for value in values:
        if type(value) is int and 0 <= value <= MAX_APPLICATION_ERROR_CODE and value not in codes:
            codes.append(value)
            if len(codes) == MAX_APPLICATION_ERROR_CODES:
                break
    return codes


def _application_error_codes(response):
    """Read only the code keys in recognized Netatmo error envelopes."""
    if not isinstance(response, dict):
        return []
    error = response.get("error")
    body = response.get("body")
    errors = body.get("errors") if isinstance(body, dict) else None
    details = [error]
    if isinstance(errors, list):
        details.extend(errors[:MAX_APPLICATION_ERROR_CODES])
    elif isinstance(errors, dict):
        details.append(errors)
    return _error_codes(item.get("code") for item in details if isinstance(item, dict))


def _write(data):
    endpoint = data.get("endpoint")
    if not _choice(endpoint, ENDPOINTS):
        return None
    result = {"endpoint": endpoint}
    parameters = data.get("parameters")
    if isinstance(parameters, dict):
        result["parameters"] = _parameters(parameters)
    if type(data.get("http_status")) is int and 100 <= data["http_status"] <= 599:
        result["http_status"] = data["http_status"]
    for key, choices in (("http_outcome", HTTP_OUTCOMES), ("application_outcome", APPLICATION_OUTCOMES),
                         ("stage", WRITE_STAGES)):
        if _choice(data.get(key), choices):
            result[key] = data[key]
    error_codes = data.get("application_error_codes")
    if result.get("application_outcome") == "rejected" and isinstance(error_codes, list):
        if codes := _error_codes(error_codes[:MAX_APPLICATION_ERROR_CODES]):
            result["application_error_codes"] = codes
    return result


def _sanitize(row, now):
    if not isinstance(row, dict):
        return None
    operation_id, stamp = row.get("operation_id"), row.get("at_utc")
    if (not isinstance(operation_id, str) or len(operation_id) != 24
            or any(char not in "0123456789abcdef" for char in operation_id)
            or not isinstance(stamp, str) or not 19 <= len(stamp) <= 35):
        return None
    try:
        recorded = datetime.fromisoformat(stamp)
        age = (now - recorded).total_seconds()
    except (ValueError, TypeError, OverflowError):
        return None
    if not 0 <= age < RETENTION_SECONDS or not _choice(row.get("result"), RESULTS):
        return None
    result = {"operation_id": operation_id, "at_utc": recorded.astimezone(UTC).isoformat(), "result": row["result"]}
    for key, values in (("action", ACTIONS), ("origin", {"home_assistant"}), ("confirmation", PROOFS),
                        ("intermediate_confirmation", PROOFS), ("reason", REASONS)):
        if _choice(row.get(key), values):
            result[key] = row[key]
    for key in ("before", "after", "intermediate"):
        if isinstance(row.get(key), dict):
            result[key] = _control(row[key])
    if isinstance(row.get("requested"), dict):
        result["requested"] = _parameters(row["requested"])
    if isinstance(row.get("writes"), list):
        result["writes"] = [write for item in row["writes"][:MAX_WRITES]
                            if isinstance(item, dict) and (write := _write(item))]
    if isinstance(row.get("selected_endpoints"), list):
        result["selected_endpoints"] = [endpoint for endpoint in row["selected_endpoints"][:MAX_WRITES]
                                        if _choice(endpoint, ENDPOINTS)]
    for key, maximum in (("duration_ms", 86_400_000), ("http_request_count", 10_000), ("retry_count", MAX_WRITES)):
        if _number(row.get(key), 0, maximum):
            result[key] = row[key]
    if type(row.get("used_preflight_cache")) is bool:
        result["used_preflight_cache"] = row["used_preflight_cache"]
    if type(row.get("preflight_coherent")) is bool:
        result["preflight_coherent"] = row["preflight_coherent"]
    if (row["result"] != "confirmed" and _choice(row.get("guard_reason"), GUARD_REASONS)
            and _choice(row.get("guard_stage"), GUARD_STAGES)):
        result["guard_reason"] = row["guard_reason"]
        result["guard_stage"] = row["guard_stage"]
    if isinstance(row.get("reachability"), dict) and (observed := _reachability(row["reachability"])):
        result["reachability"] = observed
    return result


class CommandTrace:
    """Collect only projected details for one command invocation."""

    def __init__(self, action, value, state, generation):
        self.started = monotonic()
        self.generation = generation
        self.row = {
            "operation_id": secrets.token_hex(12), "at_utc": utc_now().isoformat(),
            "origin": "home_assistant", "writes": [], "selected_endpoints": [],
            "http_request_count": 0, "retry_count": 0,
            "used_preflight_cache": False,
        }
        self.before(state)
        if _choice(action, ACTIONS):
            self.row["action"] = action
        requested = {}
        if action in {"preset", "power_off", "stop_boost"}:
            requested["mode"] = {"power_off": "off", "stop_boost": "home"}.get(action, value)
        elif action == "temperature":
            requested.update(mode="manual", temperature_c=value)
        elif action == "temperature_duration" and isinstance(value, tuple) and len(value) == 2:
            requested.update(mode="manual", temperature_c=value[0], duration_minutes=value[1])
        elif action == "boost":
            requested.update(mode="max", duration_minutes=value)
        self.row["requested"] = _parameters(requested)
        self.last_accepted = False
        self.uncertain = False
        self.verified_no_change = False

    def before(self, state):
        self.row["before"] = _operating_state(state)

    def phase(self, phase, state):
        self.row[phase] = _operating_state(state)

    def observe_reachability(self, phase, state):
        if not _choice(phase, REACHABILITY_PHASES):
            return
        state = state if isinstance(state, Mapping) else {}
        value = state.get("reachable")
        status = "reachable" if value is True else "unreachable" if value is False else "unknown"
        reading = {"status": status}
        source = state.get("reachable_source")
        if status == "unknown" and _choice(source, REACHABILITY_SOURCES):
            reading["source"] = source
        self.row.setdefault("reachability", {})[phase] = reading

    def preflight_coherence(self, coherent):
        if type(coherent) is bool:
            self.row["preflight_coherent"] = coherent

    def guard(self, reason, stage):
        """Record the first verified guard that prevented progress."""
        if (_choice(reason, GUARD_REASONS) and _choice(stage, GUARD_STAGES)
                and "guard_reason" not in self.row):
            self.row["guard_reason"] = reason
            self.row["guard_stage"] = stage

    def intermediate(self, state, proof):
        """Record a confirmed stage without counting it as final confirmation."""
        if _choice(proof, PROOFS):
            self.phase("intermediate", state)
            if "reachability" in self.row:
                self.observe_reachability("intermediate", state)
            self.row["intermediate_confirmation"] = proof
            self.row.pop("confirmation", None)
            self.row.pop("reason", None)
            self.uncertain = False

    def resolve_cycle(self, kind, value):
        if self.row.get("action") != "cycle_boost":
            return
        if kind == "boost":
            self.row["requested"] = _parameters({"mode": "max", "duration_minutes": value})
        elif kind == "stop_boost":
            self.row["requested"] = {"mode": "home"}

    def select(self, endpoint):
        routes = self.row["selected_endpoints"]
        if len(routes) < MAX_WRITES:
            routes.append(endpoint)

    def http(self, endpoint, form, body, status, outcome, retrying, duration_minutes=None, *, stage=None):
        self.row["http_request_count"] += 1
        if endpoint not in ENDPOINTS:
            return
        parameters = {"duration_minutes": duration_minutes}
        if endpoint == "setstate" and isinstance(body, Mapping):
            home = body.get("home")
            rooms = home.get("rooms") if isinstance(home, Mapping) else None
            room = rooms[0] if isinstance(rooms, list) and rooms and isinstance(rooms[0], Mapping) else {}
            for prefix in ("therm", "cooling"):
                if f"{prefix}_setpoint_mode" in room:
                    parameters.update(mode=room[f"{prefix}_setpoint_mode"],
                                      temperature_c=room.get(f"{prefix}_setpoint_temperature"),
                                      deadline_unix=room.get(f"{prefix}_setpoint_end_time"))
        elif endpoint == "setthermmode" and isinstance(form, Mapping):
            parameters["mode"] = form.get("mode")
        if len(self.row["writes"]) < MAX_WRITES:
            self.row["writes"].append(_write({"endpoint": endpoint, "parameters": parameters,
                                            "http_status": status, "http_outcome": outcome,
                                            "stage": stage}))
        self.row["retry_count"] += int(bool(retrying))

    def application(self, outcome, response=None):
        """Annotate the last recorded write, independently of HTTP status."""
        if not self.row["writes"] or not _choice(outcome, APPLICATION_OUTCOMES):
            return
        write = self.row["writes"][-1]
        write["application_outcome"] = outcome
        write.pop("application_error_codes", None)
        if outcome == "rejected" and (codes := _application_error_codes(response)):
            write["application_error_codes"] = codes

    def finish(self, result, state, reason=None):
        self.phase("after", state)
        if "reachability" in self.row:
            self.observe_reachability("final", state)
        self.row.update(result=result, duration_ms=elapsed_ms(self.started, monotonic()))
        if reason is not None:
            self.row["reason"] = reason
        else:
            self.row.pop("reason", None)
        return self.row

    def failed(self, reason):
        if "intermediate_confirmation" in self.row:
            if reason is None and self.uncertain:
                reason = "network_or_api_uncertain"
            return "partial", reason or "boost_activation_not_confirmed"
        if reason == "newer_request":
            return "superseded", reason
        if not self.row["writes"]:
            return "not_sent", reason or "command_not_sent"
        if self.last_accepted and self.verified_no_change:
            return "accepted_no_effect_observed", "no_change_in_verification"
        if reason == "api_rejected" and not self.uncertain:
            return "rejected", reason
        if self.uncertain:
            return "unconfirmed", "network_or_api_uncertain"
        return "unconfirmed", reason or "no_verification"


class CommandHistory:
    """Keep current and previous sessions separate and bound their combined size."""

    def __init__(self, *, clock=utc_now):
        self._clock = clock
        self._session = deque(maxlen=LIMIT)
        self._previous = deque(maxlen=LIMIT)
        self._store = None
        self._io_lock = Lock()
        self._timer = None
        self._dirty = False
        self._generation = 0
        self._closed = False

    def start(self, action, value, state):
        return CommandTrace(action, value, state, self._generation)

    def append(self, trace, result, state, reason=None):
        if self._closed or trace.generation != self._generation:
            return
        if row := _sanitize(trace.finish(result, state, reason), self._clock()):
            self._session.append(row)
            self._prune()
            self._schedule_save()

    def _prune(self):
        now = self._clock()
        for records in (self._session, self._previous):
            while records and _sanitize(records[0], now) is None:
                records.popleft()
        while len(self._previous) + len(self._session) > LIMIT:
            self._previous.popleft()

    def snapshot(self):
        self._prune()
        now = self._clock()
        return {
            "persistence_enabled": self._store is not None, "limit": LIMIT, "retention_hours": 48,
            "current_session": [row for item in self._session if (row := _sanitize(item, now))],
            "previous_sessions": [row for item in self._previous if (row := _sanitize(item, now))],
        }

    def _archive(self):
        self._dirty = False
        snapshot = self.snapshot()
        return {"records": snapshot["previous_sessions"] + snapshot["current_session"]}

    def _schedule_save(self, *, changed=True):
        if self._store is None or self._closed:
            return
        if changed and not self._dirty:
            self._dirty = True
            try:
                self._store.async_delay_save(self._archive, SAVE_DELAY)
            except Exception:
                _LOGGER.warning("Unable to schedule the Netatmo Enhanced command archive save")
        if self._timer is None and (self._previous or self._session):
            first = min(datetime.fromisoformat(row["at_utc"]) for row in chain(self._previous, self._session))
            delay = RETENTION_SECONDS - (self._clock() - first).total_seconds()
            self._timer = self._store.hass.loop.call_later(max(0, delay), self._expire)

    def _expire(self):
        self._timer = None
        now = self._clock()
        self._previous = deque((row for row in self._previous if _sanitize(row, now)), maxlen=LIMIT)
        self._session = deque((row for row in self._session if _sanitize(row, now)), maxlen=LIMIT)
        self._schedule_save()

    def _cancel_timer(self):
        if self._timer:
            self._timer.cancel()
            self._timer = None

    async def async_set_store(self, store):
        async with self._io_lock:
            if self._closed:
                return
            if (self._store is None) == (store is None):
                return
            if store is None:
                old_store, self._store = self._store, None
                self._previous.clear()
                self._cancel_timer()
                self._dirty = False
                await self._remove(old_store)
                return
            self._store = store
            records = None
            try:
                payload = await store.async_load()
                records = payload.get("records") if isinstance(payload, dict) else None
                if isinstance(records, list):
                    now = self._clock()
                    for item in records[-LIMIT:]:
                        if row := _sanitize(item, now):
                            self._previous.append(row)
                    self._prune()
            except Exception:
                _LOGGER.warning("Unable to load the Netatmo Enhanced command archive")
            self._schedule_save(changed=bool(self._session) or isinstance(records, list) and list(self._previous) != records)

    @staticmethod
    async def _remove(store):
        try:
            await store.async_remove()
        except Exception:
            _LOGGER.warning("Unable to clear the Netatmo Enhanced command archive")
            return False
        return True

    async def async_clear(self, store=None):
        async with self._io_lock:
            self._generation += 1
            self._session.clear()
            self._previous.clear()
            self._cancel_timer()
            self._dirty = False
            store = self._store or store
            return store is None or await self._remove(store)

    async def async_close(self):
        async with self._io_lock:
            self._closed = True
            self._cancel_timer()
            if self._store is not None and self._dirty:
                try:
                    await self._store.async_save(self._archive())
                except Exception:
                    _LOGGER.warning("Unable to save the Netatmo Enhanced command archive")


def create_store(hass, entry_id):
    """Reuse a Store and its write lock across reloads of this entry."""
    from homeassistant.helpers.storage import Store

    stores = hass.data.setdefault(f"{DOMAIN}_command_stores", {})
    if entry_id not in stores:
        key = hashlib.sha256(entry_id.encode()).hexdigest()[:24]
        stores[entry_id] = Store(hass, 1, f"{DOMAIN}.commands.{key}", private=True, atomic_writes=True)
    return stores[entry_id]


async def async_remove_store(hass, entry_id):
    """Cancel delayed saves and remove the archive under the same Store lock."""
    await create_store(hass, entry_id).async_remove()
    hass.data[f"{DOMAIN}_command_stores"].pop(entry_id, None)
