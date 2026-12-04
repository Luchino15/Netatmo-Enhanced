# Changelog

## 1.0.0-rc.4 — Boost preflight reachability

- Allows the two-stage Boost from local frost protection when reachability is unspecified and fresh API data verifies the expected device and control state. Explicitly unreachable states still block writes.
- Preserves both state confirmations, the existing retry and concurrency checks, and the explicit reachability requirement for cached command preflight.
- Adds bounded diagnostic details for reachability and blocked stages, while preserving compatibility with RC2 and RC3 archives.
- Documents the RC3 reproduction and the first device retest using the existing dashboard action.

## 1.0.0-rc.3 — Boost after local frost protection

- Restores the room’s schedule and verifies that intermediate state before starting Boost in heating when the home is scheduled and the room is in local frost protection.
- Records the two confirmations and partial completion in one diagnostic operation. The Boost duration starts at the Boost write.
- Removes the associated command history archive when a config entry is permanently deleted.
- Adds a focused winter field test and updates Alexa compatibility with the RC2 device results.

## 1.0.0-rc.2 — Schedule recovery after frost protection

- Uses a room-level return to schedule for local frost protection and a separate home-level command for global frost protection.
- Labels the Italian climate `schedule` preset **Programma** while preserving the state value and schedule names.
- Records command paths and outcomes in bounded diagnostics, with optional local retention and an administrative clear action.
- Adds a controlled Alexa compatibility procedure and expands the field test and migration guides.

## 1.0.0-rc.1 — Release candidate

- Localizes climate presets, season and mode states in Italian and English and supplies native icons for thermostat states and schedules.
- Preserves existing entity identities, state values, OAuth settings and webhook behavior.
- Documents the reversible migration from the official Netatmo integration and the field checks for stable release, including the preflight window and OAuth renewal.

## 0.6.0 — Command recovery and cooling Off

- Recovers transient API reads with a bounded retry, respects `Retry-After` and preserves the HTTP 429 cooldown.
- Verifies uncertain write outcomes before considering a single resend of supported commands. Reuses a recent verified snapshot for Cloud Push command preflight when eligible.
- Applies authenticated cooling Off events with a cleared target and override expiry. Reconciles uncertain fields and genuine topology changes.
- Adds session and API recovery diagnostics and instructions for reversible standalone testing and Marketplace rollback.
- Packages the original Quadrante icon and wordmark for Home Assistant and Marketplace.

## 0.5.0 — Experimental Smarther controls

- Recognizes heating Boost reported by Smarther, including a null target temperature and the device’s override expiry.
- Adds a 90-minute Boost preset and actions to select 30, 60 or 90 minutes, cycle the duration and stop Boost in either season. Confirmation uses the authenticated webhook or an API read.
- Adds an explicit-duration manual temperature action and a timestamp sensor for the confirmed override expiry. The standard temperature control remains available in both seasons.
- Adds experimental cooling Off and Auto commands to the room climate entity.
- Records recent control transitions and confirmation paths in the bounded diagnostics history.
- Documents the field test and Marketplace rollback to 0.4.0.

## 0.4.0 — Experimental Cloud Push

- Adds an opt-in mode that applies authenticated room, module and home changes directly to Home Assistant. The four webhook modes can be changed on the existing config entry.
- Recognizes home identifiers in the root payload and in `extra_params`. Tracks updates per field and rechecks ambiguous, conflicting or incomplete events before using their values.
- Preserves recent push state during stale API reads and keeps an independent 10-minute safety poll. Unknown schedules and topology changes use rate-limited reconciliation.
- Uses matching push confirmations for Home Assistant commands with API fallback, preserving the existing automatic schedule restoration flow.
- Adds bounded telemetry for direct updates, reconciliation, stale API results and local publication latency. Includes a field test and rollback guide.
- Retains existing entities, device identifiers, webhook registration, OAuth scopes and selected webhook mode on upgrade.

## 0.3.1 — Experimental diagnostics

- Adds a bounded, pseudonymized history of authenticated webhooks and timings from receipt to Home Assistant state publication.
- Separates actual Netatmo HTTP attempts from coordinator updates, grouped by origin, endpoint and method.
- Reconciles ambiguous successful registration responses with one delayed GET.
- Retains existing entities, controls, OAuth settings, polling and webhook refresh limits.

## 0.3.0 — Experimental

- Independent signed webhook v1 reception and optional rate-limited API refresh.
- Registration via GET and POST, no bulk deletion or replacement.
- Aggregated diagnostics, disabled by default.
- Retains 0.2.1 entities, OAuth scopes and tested controls.
- Live webhook delivery is not yet validated.
