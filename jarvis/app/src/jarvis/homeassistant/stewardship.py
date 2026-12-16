"""Durable, policy-controlled whole-home stewardship modes."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import asyncio
import json
import math
import re
import sqlite3
import calendar
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from secrets import token_urlsafe

from jarvis.models.home_assistant_gateway import HomeAssistantActionProposal


@dataclass(frozen=True, slots=True)
class StewardshipPolicy:
    enabled: bool = True
    require_confirmation: bool = False
    reconciliation_seconds: int = 300
    maximum_targets: int = 100
    confirmation_ttl_seconds: int = 300
    manual_override_minutes: int = 30
    audit_limit: int = 100

    @classmethod
    def from_config(cls, value):
        value = {} if value is None else value
        if not isinstance(value, dict):
            raise ValueError("stewardship must be a mapping")
        enabled = value.get("enabled", True)
        require_confirmation = value.get("require_confirmation", False)
        if not isinstance(enabled, bool):
            raise ValueError("stewardship.enabled must be a boolean")
        if not isinstance(require_confirmation, bool):
            raise ValueError("stewardship.require_confirmation must be a boolean")
        bounds = {
            "reconciliation_seconds": (30, 3600, 300),
            "maximum_targets": (1, 200, 100),
            "confirmation_ttl_seconds": (30, 600, 300),
            "manual_override_minutes": (0, 1440, 30),
            "audit_limit": (10, 500, 100),
        }
        values = {}
        for name, (low, high, default) in bounds.items():
            item = value.get(name, default)
            if not isinstance(item, int) or isinstance(item, bool) or not low <= item <= high:
                raise ValueError(f"stewardship.{name} must be between {low} and {high}")
            values[name] = item
        return cls(enabled=enabled, require_confirmation=require_confirmation, **values)


@dataclass(frozen=True, slots=True)
class StewardshipMode:
    mode_id: str
    name: str
    activated_at: str
    expires_at: str | None
    lights_off: bool
    climate_temperature: float | None
    excluded_entities: tuple[str, ...]
    restore_states: tuple[dict[str, object], ...] = ()
    monitor_exceptions: bool = True
    presence_simulation: bool = False


class SQLiteStewardshipStore:
    def __init__(self, database_path: str | Path, *, audit_limit=100):
        path = Path(database_path); path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(path)
        self.audit_limit = audit_limit
        with self._connection:
            self._connection.execute("CREATE TABLE IF NOT EXISTS stewardship_state (slot INTEGER PRIMARY KEY CHECK(slot=1), payload TEXT NOT NULL)")
            self._connection.execute("CREATE TABLE IF NOT EXISTS stewardship_audit (occurred_at TEXT NOT NULL, event TEXT NOT NULL, payload TEXT NOT NULL)")
            self._connection.execute("CREATE TABLE IF NOT EXISTS stewardship_alerts (fingerprint TEXT PRIMARY KEY, occurred_at TEXT NOT NULL)")
            self._connection.execute("CREATE TABLE IF NOT EXISTS stewardship_manual (entity_id TEXT PRIMARY KEY, until_epoch REAL NOT NULL)")

            self._connection.execute("CREATE TABLE IF NOT EXISTS stewardship_visits (id TEXT PRIMARY KEY, updated REAL NOT NULL, payload TEXT NOT NULL)")
            self._connection.execute("CREATE TABLE IF NOT EXISTS stewardship_tips (slot INTEGER PRIMARY KEY CHECK(slot=1), enabled INTEGER NOT NULL, revision INTEGER NOT NULL)")

    @staticmethod
    def device_key(key):
        return sha256(key.encode()).hexdigest()

    def contact_key(self, entity):
        return self.device_key(json.dumps([entity.entity_id, entity.device_id, entity.device_class,
                                           entity.friendly_name, entity.area_id]))

    def _history(self, now):
        cutoff = (now - timedelta(days=30)).timestamp()
        return [json.loads(data) for data, in self._connection.execute(
            "SELECT payload FROM stewardship_visits WHERE updated BETWEEN ? AND ? ORDER BY updated DESC,rowid DESC LIMIT 8",
            (cutoff, now.timestamp()))]

    def _visit(self, mode):
        row = self._connection.execute("SELECT payload FROM stewardship_visits WHERE id=?", (mode.mode_id,)).fetchone()
        return json.loads(row[0]) if row else dict(id=mode.mode_id, mode=mode.name, start=mode.activated_at,
                                                  openings={}, gaps=False, results={})

    def _write_visit(self, visit, now):
        self._connection.execute("INSERT OR REPLACE INTO stewardship_visits VALUES (?,?,?)",
                                 (visit['id'], now.timestamp(), json.dumps(visit, separators=(',', ':'))))
        self._connection.execute("DELETE FROM stewardship_visits WHERE updated<? OR rowid NOT IN "
                                 "(SELECT rowid FROM stewardship_visits ORDER BY updated DESC,rowid DESC LIMIT 8)",
                                 ((now - timedelta(days=30)).timestamp(),))

    def sample(self, mode, snapshot, now):
        if mode.name not in ('away', 'vacation') or not mode.monitor_exceptions:
            return
        visit = self._visit(mode)
        if snapshot is None:
            visit['gaps'] = True
        else:
            for entity in snapshot.entities:
                if (entity.domain != 'binary_sensor' or entity.entity_id in mode.excluded_entities
                        or entity.device_class not in ('door','window','garage_door','opening')):
                    continue
                if entity.state not in ('on','off'):
                    visit['gaps'] = True
                if entity.state != 'on':
                    continue
                key = self.contact_key(entity)
                if len(visit['openings']) >= 100 and key not in visit['openings']:
                    visit['gaps'] = True
                    continue
                visit['openings'][key] = now.isoformat()
        with self._connection:
            self._write_visit(visit, now)

    def finish_visit(self, mode, results, now):
        with self._connection:
            if mode.name in ('away','vacation'):
                visit = self._visit(mode)
                visit.update(end=now.isoformat(), results={self.device_key(k):v for k,v in results.items()})
                self._write_visit(visit, now)
            self._connection.execute("DELETE FROM stewardship_state")

    def tips(self):
        row = self._connection.execute("SELECT enabled,revision FROM stewardship_tips WHERE slot=1").fetchone()
        return (bool(row[0]), row[1]) if row else (True, 0)

    def review_tips(self, token, enabled, now):
        recent = self._history(now)
        current, revision = self.tips()
        if (not recent or not recent[0].get('end') or recent[0]['id'] != token
                or self.active() or current == enabled):
            return None
        return dict(visit=token, enabled=enabled, revision=revision)

    def update_tips(self, details, now):
        with self._connection:
            if self.review_tips(details['visit'], details['enabled'], now) != details:
                return False
            return self._connection.execute(
                "INSERT INTO stewardship_tips VALUES (1,?,?) ON CONFLICT(slot) DO UPDATE SET "
                "enabled=excluded.enabled,revision=excluded.revision WHERE revision=?",
                (details['enabled'], details['revision']+1, details['revision'])).rowcount == 1

    def return_facts(self, snapshot, names, now):
        """Only current, permitted, unambiguous sources may ground a return read."""
        history = self._history(now)
        active = self.active()
        if not history or (active and active.mode_id != history[0]['id']):
            return None
        recent = history[0]
        if not active and not recent.get('end'):
            return None
        counts = dict(restored=0, left_alone=0, unverified=0)
        opened = []
        partial = recent['gaps']
        keys = Counter(e.entity_id for e in snapshot.entities)
        learning = not active and self.tips()[0]
        labels = Counter(v.casefold() for v in names.values())
        for entity in snapshot.entities:
            key = entity.entity_id
            token = self.device_key(key)
            if keys[key] != 1:
                partial = True
                continue
            if outcome := recent['results'].get(token):
                counts[outcome] += 1
            token = self.contact_key(entity)
            if token not in recent['openings']:
                continue
            if key not in names or labels[names[key].casefold()] != 1:
                partial = True
                continue
            last = datetime.fromisoformat(recent['openings'][token]).astimezone(now.tzinfo)
            current = {'on':'open','off':'closed'}.get(entity.state,'unknown')
            reading = dict(name=names[key], seen_open=last.strftime('%d %b %H:%M'), now=current)
            if learning:
                repeats = sum(1 for old in history if old.get('end') and token in old['openings'])
                if repeats > 1:
                    reading['modes_seen_open'] = repeats
            opened.append(reading)
        opened.sort(key=lambda r: ('open','unknown','closed').index(r['now']))
        def local(stamp):
            return datetime.fromisoformat(stamp).astimezone(now.tzinfo).strftime('%d %b %H:%M')
        totals_available = len(recent['results']) == sum(counts.values())
        partial = partial or not totals_available or len(opened) != len(recent['openings'])
        facts = dict(monitored_mode=recent['mode'], since=local(recent['start']),
                     until=local(recent['end']) if recent.get('end') else 'active',
                     sampled_openings=opened[:4], partial=partial or len(opened)>4,
                     open_now=sum(r['now']=='open' for r in opened))
        if recent.get('end') and totals_available:
            facts['return_results'] = counts
        return facts, recent['id'] if not active else None

    def overrides(self, now):
        with self._connection:
            self._connection.execute("DELETE FROM stewardship_manual WHERE until_epoch<=?", (now.timestamp(),))
            return {key:datetime.fromtimestamp(until,timezone.utc) for key,until in
                    self._connection.execute("SELECT entity_id,until_epoch FROM stewardship_manual")}

    def protect(self, key, until):
        with self._connection:
            self._connection.execute("INSERT OR REPLACE INTO stewardship_manual VALUES (?,?)", (key,until.timestamp()))

    def active(self):
        row = self._connection.execute("SELECT payload FROM stewardship_state WHERE slot=1").fetchone()
        if row is None: return None
        value = json.loads(row[0]); value["excluded_entities"] = tuple(value.get("excluded_entities", ())); value["restore_states"] = tuple(value.get("restore_states", ()))
        return StewardshipMode(**value)

    def save(self, mode):
        payload = json.dumps(asdict(mode), sort_keys=True, separators=(",", ":"))
        with self._connection:
            self._connection.execute("INSERT OR REPLACE INTO stewardship_state VALUES (1, ?)", (payload,))

    def clear(self):
        with self._connection: self._connection.execute("DELETE FROM stewardship_state")

    def audit(self, event, payload, occurred_at):
        with self._connection:
            self._connection.execute("INSERT INTO stewardship_audit VALUES (?, ?, ?)", (occurred_at.isoformat(), event, json.dumps(payload, sort_keys=True)))
            self._connection.execute("DELETE FROM stewardship_audit WHERE rowid NOT IN (SELECT rowid FROM stewardship_audit ORDER BY occurred_at DESC, rowid DESC LIMIT ?)", (self.audit_limit,))

    def recent(self, limit=10):
        return tuple(self._connection.execute("SELECT occurred_at,event,payload FROM stewardship_audit ORDER BY occurred_at DESC,rowid DESC LIMIT ?", (min(max(limit, 1), 50),)))

    def claim_alert(self, fingerprint, occurred_at):
        with self._connection:
            inserted = self._connection.execute(
                "INSERT OR IGNORE INTO stewardship_alerts VALUES (?,?)",
                (fingerprint, occurred_at.isoformat()),
            ).rowcount
        return bool(inserted)

    def clear_alerts(self):
        with self._connection: self._connection.execute("DELETE FROM stewardship_alerts")

    def release_alerts(self, fingerprints):
        with self._connection:
            self._connection.executemany("DELETE FROM stewardship_alerts WHERE fingerprint=?",
                                         ((key,) for key in fingerprints))

    def rearm_resolved(self, mode_id, resolved_entities):
        """A new episode may alert again only after an observed recovery."""
        if not resolved_entities:
            return
        keys = [key for key, in self._connection.execute("SELECT fingerprint FROM stewardship_alerts")
                if key.startswith(mode_id + ":") and key.split(":", 2)[1] in resolved_entities]
        self.release_alerts(keys)

    def close(self): self._connection.close()


class StewardshipController:
    """Preview, activate, reconcile and cancel bounded home modes."""
    _MODES = {"home", "away", "vacation", "sleep", "custom"}

    def __init__(self, client, assembler, gateway, store, policy, *, clock=None):
        self._client, self._assembler, self._gateway = client, assembler, gateway
        self.store, self.policy = store, policy
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._pending = {}
        self._manual = store.overrides(self._clock())
        self._operation = asyncio.Lock()

    def _protect(self, key):
        until = self._clock() + timedelta(minutes=self.policy.manual_override_minutes)
        self._manual[key] = until
        self.store.protect(key,until)

    async def handle(self, text, conversation_id, *, review=False):
        if not self.policy.enabled: return None
        normalized = " ".join(text.casefold().strip(" .?!").split())
        if normalized in {"show stewardship mode", "stewardship status", "show house mode", "what mode is the house in"}:
            return self.status()
        if normalized in {"show stewardship audit", "show stewardship history", "what has stewardship done"}:
            return self.audit_status()
        if self._is_morning_return(normalized):
            active = self.store.active()
            if active is not None and active.name == "sleep":
                return self.review_end(conversation_id)
            return None
        if self._is_return_home(normalized):
            return self.review_end(conversation_id)
        if not self._is_mode_request(normalized): return None
        mode = self._parse(normalized)
        if review and "temperature" not in normalized:
            mode = replace(mode, climate_temperature=None)
        try: snapshot, revisions = await self._snapshot()
        except Exception: return {"status": "unavailable", "message": "Home Assistant data is unavailable."}
        if self.store.active():
            return {"status": "forbidden", "message": "End the current household mode before starting another."}
        mode = replace(mode, restore_states=self._capture_restore_states(snapshot, mode, revisions))
        plan = self._plan(mode, snapshot)
        if isinstance(plan, dict): return plan
        if not (review or self.policy.require_confirmation or mode.restore_states):
            async with self._operation:
                return await self._activate(mode)
        return self._review(mode, conversation_id, plan, "start")

    def review_end(self, conversation_id):
        mode = self.store.active()
        if not mode or not self.policy.enabled:
            return {"status":"unavailable","message":"No active mode to end."}
        count = sum("expected" in item for item in mode.restore_states)
        return self._review(mode, conversation_id,
            f"End {mode.name} mode and restore up to {count} verified changes. Leave manual changes alone.", "end")

    def _review(self, mode, conversation_id, plan, operation):
        now = self._clock()
        self._pending = {k:v for k,v in self._pending.items() if v[0]>now and v[2]!=conversation_id}
        token = token_urlsafe(24)
        self._pending[token] = (now + timedelta(seconds=self.policy.confirmation_ttl_seconds), mode, conversation_id, operation)
        return {"status": "requires_confirmation", "token": token, "summary": plan, "risk": "stewardship_confirmation_required", "action_payload": {"kind": "stewardship_mode", "conversation_id": conversation_id}}

    async def confirm(self, token, payload):
        pending = self._pending.pop(token, None)
        if (not self.policy.enabled or pending is None or pending[0] <= self._clock()
                or payload.get("kind") != "stewardship_mode" or payload.get("conversation_id") != pending[2]):
            return {"status": "forbidden", "message": "Stewardship confirmation is invalid or expired."}
        async with self._operation:
            mode = pending[1]
            if pending[0] <= self._clock():
                return {"status":"forbidden","message":"The plan expired."}
            if pending[3] == "end":
                if self.store.active() != mode:
                    return {"status":"forbidden","message":"The plan changed. Review it again."}
                return await self._finish(mode, "cancelled")
            try:
                snapshot, revisions = await self._snapshot()
            except Exception:
                return {"status":"unavailable","message":"Household state could not be verified."}
            if self._capture_restore_states(snapshot, mode, revisions) != mode.restore_states or pending[0] <= self._clock():
                return {"status":"forbidden","message":"Review a fresh household plan before activation."}
            return await self._activate(mode)

    async def _activate(self, mode):
        if self.store.active():
            return {"status":"forbidden","message":"Another mode is active."}
        now = self._clock()
        if mode.expires_at:
            duration = datetime.fromisoformat(mode.expires_at) - datetime.fromisoformat(mode.activated_at)
            mode = replace(mode, expires_at=(now + duration).isoformat())
        mode = replace(mode, activated_at=now.isoformat())
        self.store.save(mode)
        self.store.clear_alerts()
        self.store.audit("activated", {"mode": mode.name, "mode_id": mode.mode_id}, self._clock())
        result = await self._reconcile()
        return {"status": result["status"], "active_mode":mode.name,
                "message": f"{mode.name.title()} stewardship mode is active. {result['message']}"}

    def return_facts(self, rows, names, now):
        if not self.policy.enabled:
            return None
        return self.store.return_facts(self._assembler.assemble(rows,captured_at=now),names,now)

    def current_mode(self, now):
        if not self.policy.enabled:
            return None
        mode = self.store.active()
        if mode and (not mode.expires_at or datetime.fromisoformat(mode.expires_at) > now):
            return mode
        return None

    def lighting_notice(self,home,states,allowed,routines,preferences):
        facts,snapshot=home.household_check(states,allowed,self._clock(),"home_overview")
        if not facts['partial'] and not facts['exception_count']:
            return self.lighting_opportunity(snapshot,routines,preferences,proactive=True,states=states)

    @staticmethod
    def _recent_motion(states, entities, now, *, by_area_id=False):
        """A permitted motion edge is evidence of room activity, never identity."""
        latest = {}
        if not now.tzinfo:
            return latest
        # Elapsed time must stay monotonic across the repeated autumn hour.
        instant = now.astimezone(timezone.utc)
        for row in states:
            sensor=entities.get(row.get('entity_id'))
            if (not sensor or sensor.domain!='binary_sensor' or sensor.device_class!='motion'
                    or not sensor.area_name or sensor.state!='on' or row.get('state')!='on'):
                continue
            try:
                at=datetime.fromisoformat(row['last_changed'])
            except (KeyError,ValueError,TypeError):
                continue
            if not at.tzinfo:
                continue
            at = at.astimezone(timezone.utc)
            if not instant-timedelta(minutes=5)<at<=instant:
                continue
            area=sensor.area_id if by_area_id else sensor.area_name.casefold()
            if not area:continue
            if area not in latest or at>latest[area][0]:
                latest[area]=(at,sensor.entity_id)
        return latest

    def lighting_opportunity(self, snapshot, routines, preferences, *, proactive=False, states=()):
        """Match a just-observed trigger with a learned sequence. Never execute it."""
        if not self.policy.enabled or not routines or not preferences or not routines.policy.enabled:
            return None
        now = snapshot.captured_at
        mode = self.current_mode(now)
        if mode and (mode.name != "home" or mode.lights_off or mode.presence_simulation):
            return None
        day, period = routines.period_at(now)
        entities = snapshot.entity_map()
        activity = self._recent_motion(states,entities,now)
        for pattern in sorted(routines.store.list(), key=lambda p:-len(set(p.evidence_days))):
            source = entities.get(pattern.trigger_entity)
            light = entities.get(pattern.action_entity)
            observed = routines.recent_transition(pattern.trigger_entity, now)
            if (not source or not light or source.domain not in {"switch","media_player","light"}
                    or source.state not in {"on","playing"}
                    or source.state != pattern.trigger_state or light.domain != "light" or light.state != "off"
                    or pattern.action_state != "on" or routines.recent_transition(light.entity_id, now)
                    or not light.area_name or light.area_name.casefold() != pattern.area.casefold()
                    or (day, period) != (pattern.day_type, pattern.time_period)
                    or not routines.eligible(pattern, now)
                    or (mode and {light.entity_id,source.entity_id}.intersection(mode.excluded_entities))
                    or self._manual.get(light.entity_id,now)>now):
                continue
            area = light.area_name.casefold()
            sources=(source.entity_id,light.entity_id)
            if observed:
                if source.state!=observed[1] or (day,period)!=routines.period_at(observed[0]):
                    continue
                expiry=observed[0].astimezone(timezone.utc)+timedelta(minutes=routines.policy.sequence_window_minutes)
                if expiry<=now.astimezone(timezone.utc):
                    continue
            else:
                # A still-active trigger alone may be hours old. Require new activity
                # in the same room as both devices and the same learned time slot.
                if area not in activity or (source.area_name or '').casefold()!=area:
                    continue
                at,sensor=activity[area]
                if (day,period)!=routines.period_at(at) or (mode and sensor in mode.excluded_entities):
                    continue
                sources+= (sensor,)
                expiry=at+timedelta(minutes=5)
            if source.friendly_name[:80].casefold() == light.friendly_name[:80].casefold():
                continue
            preference = preferences.household_lighting(area, area + " " + period)
            if preference and 0 < preference["percent"] <= 100:
                if proactive:
                    from jarvis.models.proactive import ProactiveCandidate, ProactiveSuggestionKind
                    # No personal history or executable payload in the shared M22 queue.
                    days=len(set(pattern.evidence_days))
                    percent=preference["percent"]
                    label=re.sub(r"[^\w .'-]", "", light.friendly_name[:80]).strip()
                    if not label:
                        continue
                    candidate=ProactiveCandidate(
                        ProactiveSuggestionKind.ROUTINE, "lighting:"+light.entity_id,
                        (f"{label} is off. Usual next step: {label} at {percent}%." if observed else
                         f"Recent motion near {label}. Would you like it on at {percent}%?"),
                        f"The usual trigger is active. The sequence was observed on {days} separate days "
                        f"and the shared lighting preference is {percent}%.",
                        0.9,sources)
                    return candidate, expiry
                return {"observed_now":{source.friendly_name[:80]:source.state,light.friendly_name[:80]:"off"},
                        **({} if observed else {"recent_motion_in_room":True}),
                        "usually_switched_on_next":light.friendly_name[:80],
                        "observed_days":len(set(pattern.evidence_days)), "area":area,
                        "preferred_brightness_percent":preference["percent"]}
        return None

    def status(self):
        mode = self.store.active()
        if mode is None: return {"status": "success", "message": "No stewardship mode is active."}
        expiry = "until cancelled" if mode.expires_at is None else f"until {mode.expires_at}"
        temperature = "no climate target" if mode.climate_temperature is None else f"climate at {mode.climate_temperature:.1f} degrees"
        simulation = "presence simulation enabled" if mode.presence_simulation else "presence simulation disabled"
        return {"status": "success", "message": f"{mode.name.title()} mode is active {expiry}: lights {'off' if mode.lights_off else 'unchanged'}, {temperature}, {simulation}, {len(mode.excluded_entities)} exclusions."}

    def audit_status(self):
        events = self.store.recent(10)
        if not events: return {"status": "success", "message": "The stewardship audit is empty."}
        return {"status": "success", "message": "Recent stewardship activity: " + "; ".join(f"{event} at {occurred_at}" for occurred_at, event, _payload in events) + "."}

    async def cancel(self):
        async with self._operation:
            mode = self.store.active()
            if mode is None: return {"status":"success","message":"No stewardship mode is active."}
            return await self._finish(mode, "cancelled")

    async def reconcile(self):
        async with self._operation:
            return await self._reconcile()

    async def _reconcile(self):
        mode = self.store.active()
        if mode is None: return {"status": "success", "message": "No reconciliation was required."}
        if mode.expires_at and datetime.fromisoformat(mode.expires_at) <= self._clock():
            return await self._finish(mode, "expired")
        try:
            snapshot, revisions = await self._snapshot()
            succeeded, failed, skipped = await self._supervise(mode, snapshot, revisions)
        except Exception:
            self.store.sample(mode, None, self._clock())
            self.store.audit("reconcile_unavailable", {"mode": mode.name}, self._clock())
            return {"status": "unavailable", "message": "Home Assistant state was unavailable; no action was taken."}
        self.store.sample(mode, snapshot, self._clock())
        exceptions = self._exceptions(mode, snapshot)
        if mode.monitor_exceptions:
            outstanding = {key for key, _ in exceptions}
            self.store.rearm_resolved(mode.mode_id, {
                e.entity_id for e in snapshot.entities
                if e.entity_id not in outstanding and e.entity_id not in mode.excluded_entities
                and ((e.domain == "binary_sensor" and e.state == "off")
                     or (e.domain == "lock" and e.state == "locked")
                     or (e.domain in {"light","climate"} and e.state not in {"unavailable","unknown","None",""}))
            })
        notified = await self._notify_exceptions(mode, exceptions)
        self.store.audit("reconciled", {"mode": mode.name, "succeeded": succeeded, "failed": failed, "skipped": skipped, "exceptions": len(exceptions), "notified": notified}, self._clock())
        status = "success" if not failed else "unavailable"
        exception_text = "" if not exceptions else f" {len(exceptions)} exception{'s' if len(exceptions) != 1 else ''} detected; {notified} new alert{'s' if notified != 1 else ''} issued."
        return {"status": status, "message": f"Reconciliation complete: {succeeded} corrected, {skipped} policy-skipped, {failed} unavailable.{exception_text}"}

    def _plan(self, mode, snapshot):
        count = len(mode.restore_states)
        if count > self.policy.maximum_targets:
            return {"status": "clarification_required", "message": f"That mode affects {count} entities; narrow it to {self.policy.maximum_targets} or fewer."}
        duration = "until cancelled"
        if mode.expires_at:
            minutes = (datetime.fromisoformat(mode.expires_at)-datetime.fromisoformat(mode.activated_at)).total_seconds()/60
            duration = f"for {minutes:g} minutes from approval"
        details = [duration]
        domains = {item["domain"] for item in mode.restore_states}
        if mode.lights_off: details.append("keep listed lights off" if "light" in domains else "no eligible lights")
        if mode.climate_temperature is not None:
            details.append(f"keep listed thermostats at {mode.climate_temperature:.1f} degrees" if "climate" in domains else "no eligible thermostats")
        if mode.presence_simulation: details.append("simulate evening presence with at most two authorized lights")
        if mode.monitor_exceptions: details.append("monitor safety, perimeter and availability exceptions")
        names = {e.entity_id:e.friendly_name for e in snapshot.entities}
        if count:
            details.append("devices " + ", ".join(names[r["entity_id"]] for r in mode.restore_states))
        details.append("restore only verified changes when the mode ends and respect manual overrides")
        details.append(f"exclude {len(mode.excluded_entities)} entities")
        details.append("leave locks, alarms and cameras unchanged")
        return f"Activate {mode.name} mode: " + "; ".join(details) + f". Authorized targets: {count}."

    async def _snapshot(self):
        rows = await self._client.get_states()
        snapshot = self._assembler.assemble(rows, captured_at=self._clock())
        revisions = {r["entity_id"]:r.get("last_updated") for r in rows if isinstance(r,dict) and "entity_id" in r}
        return snapshot, revisions

    @staticmethod
    def _value(entity):
        if not entity or not entity.action_allowed:
            return None
        if entity.domain == "light":
            return entity.state if entity.state in ("on","off") else None
        if entity.domain == "climate" and entity.state not in ("off","unavailable","unknown",""):
            target = entity.attributes.get("temperature")
            if type(target) in (float,int) and math.isfinite(target) and 5 <= target <= 30:
                return target
        return None

    def _capture_restore_states(self, snapshot, mode, revisions):
        # Freeze the reviewed scope. Only a verified change can earn a restoration receipt.
        values = []
        now = self._clock()
        for entity in sorted(snapshot.entities, key=lambda e:e.entity_id):
            key = entity.entity_id
            value = self._value(entity)
            if (value is None or key in mode.excluded_entities or not revisions.get(key)
                    or self._manual.get(key,now)>now):
                continue
            if entity.domain == "light":
                if mode.presence_simulation:
                    if sum(item["domain"]=="light" for item in values) >= 2:
                        continue
                elif not mode.lights_off:
                    continue
            elif mode.climate_temperature is None:
                continue
            values.append(dict(entity_id=key, domain=entity.domain, state=entity.state,
                               initial=value, revision=revisions[key], label=entity.friendly_name))
        return tuple(values)

    def _matches(self, item, entity, revisions):
        now = self._clock()
        return bool("initial" in item and not item.get("released") and entity
                    and self._manual.get(item["entity_id"],now)<=now
                    and entity.domain == item["domain"] and item["revision"] == revisions.get(item["entity_id"])
                    and (entity.domain != "climate" or entity.state == item["state"])
                    and self._value(entity) == item.get("expected",item["initial"]))

    @staticmethod
    def _proposal(domain, keys, target, purpose):
        climate = domain == "climate"
        return HomeAssistantActionProposal(domain, "set_temperature" if climate else "turn_"+target,
            tuple(keys), {"temperature":target} if climate else {}, "Stewardship: "+purpose)

    async def _verified(self, proposal, target, items):
        # A queued call or a coincidental state match after an error is not a receipt.
        try:
            if self._gateway.request(proposal).get("status") != "immediate_action":
                return {}, True
            result = await self._gateway.execute_immediate(proposal, require_ack=True)
            if result.get("status") != "success" or result.get("completion_pending"):
                return {}, False
            snapshot, revisions = await self._snapshot()
            entities = snapshot.entity_map()
            verified = {}
            for key in proposal.entity_ids:
                entity = entities.get(key)
                if (key in result.get("succeeded",()) and key not in result.get("failed",())
                        and self._value(entity) == target and revisions.get(key)
                        and revisions[key] != items[key]["revision"]
                        and (entity.domain != "climate" or entity.state == items[key]["state"])):
                    verified[key] = revisions[key]
            return verified, False
        except Exception:
            return {}, False

    async def _supervise(self, mode, snapshot, revisions):
        entries = {r["entity_id"]:dict(r) for r in mode.restore_states}
        now = self._clock()
        self._manual = {key:until for key,until in self._manual.items() if until>now}
        batches = {}
        succeeded = failed = skipped = 0
        for key,item in entries.items():
            if "initial" not in item or item.get("released"):
                continue
            target = mode.climate_temperature
            if item["domain"] == "light":
                target = "on" if mode.presence_simulation and 18 <= now.astimezone().hour < 23 else "off"
            batches.setdefault((item["domain"],target),[]).append(key)
        for (domain,target),keys in batches.items():
            for chunk in self._chunks(keys):
                if mode.expires_at and datetime.fromisoformat(mode.expires_at) <= self._clock():
                    return succeeded, failed, skipped+len(chunk)
                snapshot, revisions = await self._snapshot()
                entities = snapshot.entity_map()
                targets = []
                for key in chunk:
                    item = entries[key]
                    if not self._matches(item, entities.get(key), revisions):
                        # A changed or missing revision relinquishes control for the rest of this mode.
                        item["released"] = True
                        self._protect(key)
                        skipped += 1
                    elif target != item.get("expected",item["initial"]):
                        targets.append(key)
                if targets:
                    proposal = self._proposal(domain, targets, target, "maintain reviewed mode")
                    verified, denied = await self._verified(proposal, target, entries)
                    for key in targets:
                        item = entries[key]
                        if key in verified:
                            item.update(expected=target,revision=verified[key])
                            succeeded += 1
                        else:
                            item["released"] = True
                            item["unverified"] = not denied
                            if denied: skipped += 1
                            else: failed += 1
                self.store.save(replace(mode,restore_states=tuple(entries.values())))
        return succeeded, failed, skipped

    def _parse(self, text):
        name = self._infer_mode(text)
        lights_off = name in {"away", "vacation", "sleep"} or "lights off" in text or "keep the lights off" in text
        match = re.search(r"(?:temperature|thermostat|climate)(?:\s+\w+){0,3}?\s+(?:to|at)\s+(-?\d+(?:\.\d+)?)", text)
        temperature = float(match.group(1)) if match else (20.0 if name == "vacation" else None)
        if temperature is not None and not 5 <= temperature <= 30: temperature = None
        hours = re.search(r"(?:for|next)\s+(\d+)\s+hours?", text)
        days = re.search(r"(?:for|next)\s+(\d+)\s+days?", text)
        minutes = re.search(r"(?:for|next)\s+(\d{1,6})\s+minutes?\b", text)
        duration = timedelta()
        if hours:
            duration = timedelta(hours=int(hours.group(1)))
        elif days:
            duration = timedelta(days=int(days.group(1)))
        elif minutes:
            duration = timedelta(minutes=int(minutes.group(1)))
        expires = self._clock() + duration
        date_match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", text)
        weekday = next((index for index, day in enumerate(calendar.day_name) if re.search(rf"\b{day.casefold()}\b", text)), None)
        if date_match:
            expires = datetime.fromisoformat(date_match.group(1)).replace(tzinfo=self._clock().tzinfo) + timedelta(days=1)
        elif weekday is not None:
            delta = (weekday - self._clock().weekday()) % 7 or 7
            expires = (self._clock() + timedelta(days=delta)).replace(hour=23, minute=59, second=59, microsecond=0)
        expires_at = expires.isoformat() if hours or days or minutes or date_match or weekday is not None else None
        excluded = tuple(sorted(set(re.findall(r"\b(?:light|climate)\.[a-z0-9_]+", text)))) if "except" in text else ()
        presence = "presence simulation" in text or "simulate presence" in text
        if presence: lights_off = False
        return StewardshipMode(token_urlsafe(12), name, self._clock().isoformat(), expires_at, lights_off, temperature, excluded, (), True, presence)

    async def _finish(self, mode, event):
        results = {}
        restored, failed, preserved = await self._restore(mode, results)
        self.store.finish_visit(mode, results, self._clock())
        self.store.clear_alerts()
        totals = dict(mode=mode.name, mode_id=mode.mode_id, restored=restored, failed=failed, preserved=preserved)
        self.store.audit(event, totals, self._clock())
        return {"status":"success" if not failed else "unavailable",
                "ended_mode":mode.name, "restored":restored, "preserved":preserved, "unavailable":failed,
                "message":f"{mode.name.title()} mode ended. Restored {restored} verified changes. "
                          f"Left {preserved} overrides or unverified targets alone. {failed} unavailable."}

    async def _restore(self, mode, results):
        restored = failed = preserved = 0
        entries = {item["entity_id"]:item for item in mode.restore_states}
        batches = {}
        for key,item in entries.items():
            if item.get("released") or "initial" not in item:
                results[key] = "unverified" if item.get("unverified") else "left_alone"
                preserved += 1
            else:
                batches.setdefault((item["domain"],item["initial"]),[]).append(key)
        for (domain,target),keys in batches.items():
            for chunk in self._chunks(keys):
                try:
                    snapshot, revisions = await self._snapshot()
                    entities = snapshot.entity_map()
                except Exception:
                    results.update(dict.fromkeys(chunk, "unverified"))
                    failed += len(chunk)
                    continue
                targets = []
                for key in chunk:
                    if not self._matches(entries[key],entities.get(key),revisions):
                        self._protect(key)
                        results[key] = "left_alone"
                        preserved += 1
                    elif "expected" in entries[key] and entries[key]["expected"] != target:
                        targets.append(key)
                if targets:
                    proposal = self._proposal(domain,targets,target,"restore verified changes")
                    verified, _ = await self._verified(proposal,target,entries)
                    results.update({k:"restored" if k in verified else "unverified" for k in targets})
                    restored += len(verified)
                    failed += len(targets)-len(verified)
        return restored, failed, preserved

    @staticmethod
    def _exceptions(mode, snapshot):
        if not mode.monitor_exceptions: return ()
        exceptions = []
        safety = {"smoke", "gas", "moisture", "water", "carbon_monoxide"}
        perimeter = {"door", "window", "garage_door", "opening"}
        for entity in snapshot.entities:
            if entity.entity_id in mode.excluded_entities: continue
            if entity.state == "on" and entity.device_class in safety | perimeter:
                exceptions.append((entity.entity_id, f"{entity.friendly_name} is active"))
            elif entity.domain == "lock" and entity.state == "unlocked" and mode.name in {"away", "vacation", "sleep"}:
                exceptions.append((entity.entity_id, f"{entity.friendly_name} is unlocked"))
            elif entity.state == "unavailable" and entity.domain in {"binary_sensor", "lock", "climate", "light"}:
                exceptions.append((entity.entity_id, f"{entity.friendly_name} is unavailable"))
        return tuple(exceptions)

    async def _notify_exceptions(self, mode, exceptions):
        call_service = getattr(self._client, "call_service", None)
        if not callable(call_service): return 0
        fresh = tuple(item for item in exceptions if self.store.claim_alert(f"{mode.mode_id}:{item[0]}:{item[1]}", self._clock()))
        if not fresh: return 0
        self.store.audit("exceptions_detected", {"mode": mode.name, "exceptions": [message for _entity, message in fresh]}, self._clock())
        try:
            await call_service("persistent_notification", "create", {"title": "Jarvis stewardship alert", "message": "\n".join(message for _entity, message in exceptions), "notification_id": f"jarvis_stewardship_{mode.mode_id}"})
        except Exception:
            self.store.release_alerts(f"{mode.mode_id}:{entity}:{message}" for entity,message in fresh)
            self.store.audit("exception_notification_failed", {"mode": mode.name}, self._clock())
            return 0
        return len(fresh)

    @staticmethod
    def _temperature_differs(attributes, target):
        try: return abs(float(attributes.get("temperature")) - target) >= 0.1
        except (TypeError, ValueError): return True

    @staticmethod
    def _is_mode_request(text):
        return any(phrase in text for phrase in (
            "vacation mode", "away mode", "sleep mode", "home mode", "stewardship mode",
            "going on vacation", "going on holiday", "off on vacation", "off on holiday",
            "leaving for vacation", "leaving for holiday", "i am travelling", "i'm travelling",
            "im travelling", "i am traveling", "i'm traveling", "im traveling",
            "watch the house while", "monitor the house while", "i am leaving", "i'm leaving",
            "im leaving", "we are leaving", "we're leaving", "were leaving", "leaving home",
            "heading out", "going out", "we are going out", "we're going out", "were going out",
            "going away", "we are going away", "we're going away", "were going away",
            "going to bed", "i am going to bed", "i'm going to bed", "im going to bed",
            "we are going to bed", "we're going to bed", "were going to bed", "good night",
            "goodnight", "bedtime",
        ))

    @staticmethod
    def _infer_mode(text):
        if any(phrase in text for phrase in (
            "vacation", "holiday", "travelling", "traveling", "going away", "leaving for",
        )):
            return "vacation"
        if any(phrase in text for phrase in (
            "sleep", "going to bed", "good night", "goodnight", "bedtime",
        )):
            return "sleep"
        if any(phrase in text for phrase in (
            "away", "leaving", "leaving home", "heading out", "going out",
        )):
            return "away"
        return "home" if "home mode" in text else "custom"

    @staticmethod
    def _is_return_home(text):
        exact = {
            "cancel stewardship mode", "stop stewardship mode", "end stewardship mode",
            "end vacation mode", "end away mode", "return home", "back home",
            "i am home", "i'm home", "im home", "i am back home", "i'm back home",
            "im back home", "i am back", "i'm back", "im back", "we are home",
            "we're home", "were home", "we are back home", "we're back home",
            "home again", "back from vacation", "back from holiday",
        }
        return text in exact or bool(re.fullmatch(
            r"(?:hi jarvis,?\s+)?(?:i(?: am|'m|m)|we(?: are|'re|re))\s+(?:back\s+)?home(?:\s+now)?",
            text,
        ))

    @staticmethod
    def _is_morning_return(text):
        return text in {
            "good morning", "morning", "i am awake", "i'm awake", "im awake",
            "we are awake", "we're awake", "were awake", "wake up the house",
            "start the morning", "start morning mode",
        }

    @staticmethod
    def _chunks(values, size=20):
        return tuple(values[index:index + size] for index in range(0, len(values), size))
