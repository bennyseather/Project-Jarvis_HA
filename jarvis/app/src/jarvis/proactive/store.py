"""Durable suggestion and suppression storage with hard-delete controls."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from jarvis.models.proactive import (
    ProactiveSuggestion,
    ProactiveSuggestionKind,
    ProactiveSuggestionStatus,
)


class SQLiteProactiveStore:
    def __init__(self, database_path: str | Path) -> None:
        path = Path(database_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(path)
        with self._connection:
            self._connection.execute(
                "CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)"
            )
            if self._connection.execute(
                "SELECT COUNT(*) FROM schema_version"
            ).fetchone()[0] == 0:
                self._connection.execute("INSERT INTO schema_version VALUES (1)")
            version = int(self._connection.execute(
                "SELECT version FROM schema_version LIMIT 1"
            ).fetchone()[0])
            if version > 4:
                raise RuntimeError(f"Unsupported database schema version: {version}")
            self._connection.execute(
                """CREATE TABLE IF NOT EXISTS proactive_suggestions (
                    suggestion_id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL
                )"""
            )
            self._connection.execute(
                """CREATE TABLE IF NOT EXISTS proactive_suppressions (
                    subject TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL
                )"""
            )
            self._connection.execute("CREATE TABLE IF NOT EXISTS proactive_lighting_notices (id TEXT PRIMARY KEY)")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS proactive_rate_preference (
                id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT NOT NULL CHECK(mode IN ('standard','significant')),
                revision INTEGER NOT NULL)""")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS proactive_ratings (
                topic TEXT PRIMARY KEY, notice TEXT NOT NULL, days TEXT NOT NULL,
                pause_until REAL NOT NULL, updated REAL NOT NULL)""")
            # Additive so the previous release can reopen the same database.
            self._connection.execute("""CREATE TABLE IF NOT EXISTS proactive_night_results (
                binding TEXT PRIMARY KEY, direction TEXT NOT NULL, threshold REAL NOT NULL,
                adjustment TEXT NOT NULL, earlier INTEGER NOT NULL, later INTEGER NOT NULL,
                ended REAL NOT NULL)""")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS proactive_night_controls (
                binding TEXT PRIMARY KEY, paused INTEGER NOT NULL, disputed_until REAL NOT NULL)""")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS proactive_evening_delays (
                binding TEXT PRIMARY KEY, until_at REAL NOT NULL)""")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS proactive_evening_checks (
                token TEXT PRIMARY KEY, binding TEXT NOT NULL, scope TEXT NOT NULL,
                stamp REAL NOT NULL, due REAL NOT NULL, threshold REAL NOT NULL,
                initial INTEGER NOT NULL, later INTEGER, rating INTEGER)""")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS proactive_advice_history (
                token TEXT PRIMARY KEY, kind TEXT NOT NULL, sources TEXT NOT NULL, stamp REAL NOT NULL,
                outcome TEXT, rating INTEGER)""")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS proactive_optional_advice (
                token TEXT PRIMARY KEY, scope TEXT NOT NULL)""")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS proactive_advice_trials (
                scope TEXT PRIMARY KEY, started REAL NOT NULL, ended REAL, binding TEXT NOT NULL)""")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS proactive_node_check (
                binding TEXT PRIMARY KEY, family TEXT NOT NULL, baseline TEXT NOT NULL,
                started REAL NOT NULL, sampled REAL NOT NULL, outcome TEXT NOT NULL, cleared REAL)""")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS local_model_recovery (
                id INTEGER PRIMARY KEY CHECK(id=1), fault TEXT NOT NULL, detected REAL NOT NULL, resolved REAL)""")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS node_health_history (
                id INTEGER PRIMARY KEY CHECK(id=1), binding TEXT, sampled REAL, state TEXT, notice TEXT)""")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS node_reload_proof (
                id INTEGER PRIMARY KEY CHECK(id=1), verified REAL NOT NULL)""")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS recovery_trial_state (
                id INTEGER PRIMARY KEY CHECK(id=1), ref TEXT NOT NULL,
                outcome TEXT NOT NULL CHECK(outcome IN ('pending','verified','rolled_back')))""")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS startup_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT, stamp REAL NOT NULL, phase TEXT NOT NULL,
                poll INTEGER NOT NULL, ref TEXT, ready INTEGER, elapsed REAL)""")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS performance_investigations (
                scope TEXT PRIMARY KEY, stamp REAL NOT NULL, evidence TEXT NOT NULL, choice TEXT)""")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS startup_wording_cases (
                scope TEXT PRIMARY KEY, stamp REAL NOT NULL, source TEXT NOT NULL,
                state TEXT NOT NULL, replacement TEXT, ref TEXT)""")
            self._connection.execute("""CREATE TABLE IF NOT EXISTS assistant_problem_samples (
                id INTEGER PRIMARY KEY, scope TEXT NOT NULL, stamp REAL NOT NULL,
                phase TEXT NOT NULL, probe INTEGER NOT NULL, seconds REAL NOT NULL,
                failed INTEGER NOT NULL, completed INTEGER NOT NULL, correction INTEGER NOT NULL, reported INTEGER NOT NULL,
                queue REAL NOT NULL, model REAL NOT NULL, reads REAL NOT NULL,
                poll INTEGER NOT NULL, proposal INTEGER)""")
            if version < 4:
                self._connection.execute("UPDATE schema_version SET version=4")

    def interrupt_observations(self):
        with self._connection as db:
            db.execute("UPDATE startup_observations SET ready=0 WHERE ready IS NULL")

    def start_observation(self, stamp, phase, poll, ref):
        # One observation per offline startup window, never per chat or poll.
        with self._connection as db:
            db.execute("DELETE FROM startup_observations WHERE stamp<=? OR stamp>?", (stamp-604800, stamp))
            db.execute("DELETE FROM startup_observations WHERE id IN "
                       "(SELECT id FROM startup_observations ORDER BY id DESC LIMIT -1 OFFSET 63)")
            db.execute("UPDATE startup_observations SET ready=0 WHERE ready IS NULL")
            return db.execute("INSERT INTO startup_observations(stamp,phase,poll,ref) VALUES(?,?,?,?)",
                              (stamp, phase, poll, ref)).lastrowid

    def finish_observation(self, key, ready, elapsed):
        with self._connection as db:
            db.execute("UPDATE startup_observations SET ready=?,elapsed=? WHERE id=? AND ready IS NULL",
                       (int(ready), elapsed, key))

    def recovery_comparison(self, ref, now):
        """Report same-phase observations only. Never count a later rollback as a baseline."""
        from statistics import median
        if not ref:
            return []
        with self._connection as db:
            db.execute("DELETE FROM startup_observations WHERE stamp<=? OR stamp>?", (now-604800, now))
            rows = db.execute("SELECT phase,poll,ref,ready,elapsed FROM startup_observations ORDER BY id").fetchall()
        def sample(items):
            times = [elapsed for _,_,_,ok,elapsed in items if ok]
            return dict(total=len(items), ready=len(times), median=round(median(times), 2) if times else None)
        comparisons = []
        for phase in ('assistant', 'computer'):
            group = [r for r in rows if r[0] == phase]
            first = next((i for i,r in enumerate(group) if r[1:3] == (10, ref)), None)
            if first is None:
                continue
            before = sample([r for r in group[:first] if r[1:3] == (30, None) and r[3] is not None])
            after = sample([r for r in group[first:] if r[1:3] == (10, ref) and r[3] is not None])
            state = 'waiting'
            if before['total'] and after['total']:
                difference = after['ready']*before['total'] - before['ready']*after['total']
                if difference < 0:
                    state = 'less reliable'
                elif before['median'] is not None and after['median'] is not None:
                    state = ('faster' if after['median'] < before['median'] else
                             'slower' if after['median'] > before['median'] else 'same speed')
                elif difference > 0:
                    state = 'more successful checks'
                else:
                    state = 'neither schedule reached readiness, speed cannot be compared'
            comparisons.append(dict(phase=phase, before=before, after=after, state=state))
        return comparisons

    def recovery_trial(self,ref):
        row=self._connection.execute("SELECT outcome FROM recovery_trial_state WHERE id=1 AND ref=?",(ref,)).fetchone()
        return row[0] if row else None

    def record_recovery_trial(self,ref,outcome):
        with self._connection as db:
            db.execute("INSERT OR REPLACE INTO recovery_trial_state VALUES(1,?,?)",(ref,outcome))

    def prune_problems(self,now):
        with self._connection as db:
            db.execute("DELETE FROM startup_wording_cases WHERE stamp<=? OR stamp>?",(now-604800,now))
            db.execute("DELETE FROM startup_observations WHERE stamp<=? OR stamp>?",(now-604800,now))
            db.execute("DELETE FROM performance_investigations WHERE stamp<=? OR stamp>?",(now-604800,now))
            db.execute("DELETE FROM assistant_problem_samples WHERE stamp<=? OR stamp>?",(now-604800,now))
            db.execute("""DELETE FROM assistant_problem_samples WHERE id IN
                          (SELECT id FROM assistant_problem_samples ORDER BY id DESC LIMIT -1 OFFSET 256)""")
            db.execute("DELETE FROM performance_investigations WHERE scope NOT IN "
                       "(SELECT scope FROM assistant_problem_samples)")

    def queue_wording(self, scope, stamp, source):
        self.prune_problems(stamp)
        with self._connection as db:
            db.execute("INSERT OR IGNORE INTO startup_wording_cases VALUES(?,?,?,'queued',NULL,NULL)",
                       (scope,stamp,source))
            db.execute("DELETE FROM startup_wording_cases WHERE rowid IN (SELECT rowid FROM "
                       "startup_wording_cases ORDER BY stamp DESC LIMIT -1 OFFSET 16)")

    def take_wording(self, now, source):
        self.prune_problems(now)
        with self._connection as db:
            row=db.execute("SELECT scope,stamp FROM startup_wording_cases WHERE source=? "
                           "AND state='queued' ORDER BY stamp LIMIT 1",(source,)).fetchone()
            if row:
                db.execute("UPDATE startup_wording_cases SET state='held' WHERE scope=? AND stamp=?",row)
            return row

    def save_wording(self, ticket, text, ref):
        with self._connection as db:
            db.execute("UPDATE startup_wording_cases SET state='tested',replacement=?,ref=? "
                       "WHERE scope=? AND stamp=? AND state='held'",(text,ref,*ticket))

    def wording_case(self, scope, now, source):
        row=self._connection.execute("SELECT state,replacement,ref,stamp FROM startup_wording_cases "
                                     "WHERE scope=? AND stamp>? AND stamp<=? AND source=?",
                                     (scope,now-604800,now,source)).fetchone()
        return dict(state=row[0],text=row[1],ref=row[2],stamp=row[3]) if row else None

    def review_scopes(self, now):
        self.prune_problems(now)
        return [row[0] for row in self._connection.execute("""
            SELECT p.scope FROM assistant_problem_samples p
            LEFT JOIN performance_investigations i ON i.scope=p.scope
            WHERE (i.stamp IS NULL OR i.stamp<=?) AND
                  (p.failed OR p.correction OR p.reported OR p.seconds>=5)
            GROUP BY p.scope HAVING (SUM(failed) >= 2 OR SUM(correction) >= 2 OR SUM(reported) >= 2 OR SUM(CASE WHEN seconds >= 5 THEN 1 ELSE 0 END) >= 2) AND max(p.stamp)>coalesce(i.stamp,0)
            ORDER BY max(p.stamp) DESC""",(now-21600,))]

    def investigation(self, scope, evidence, *, with_receipt=False):
        row=self._connection.execute("SELECT choice FROM performance_investigations "
                                     "WHERE scope=? AND evidence=?",(scope,evidence)).fetchone()
        # Older rows contain only the reviewed choice, never a proposal receipt.
        key, _, receipt = (row[0] if row and row[0] else '').partition('#')
        return (key or None, receipt) if with_receipt else key or None

    def note_investigation(self, scope, stamp, evidence, choice=None):
        with self._connection as db:
            db.execute("INSERT OR REPLACE INTO performance_investigations VALUES(?,?,?,?)",
                       (scope,stamp,evidence,choice))

    def record_problem(self,scope,now,phase,probe,row,poll):
        import re
        if not re.fullmatch('[0-9a-f]{64}',scope) or phase not in ('assistant','computer','ordinary'):return
        with self._connection as db:
            db.execute("""INSERT INTO assistant_problem_samples
                (scope,stamp,phase,probe,seconds,failed,completed,correction,reported,queue,model,reads,poll)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (scope,now,phase,probe,row['total'],row['failed'],row['completed'],row['correction'],row['reported'],
                 row['queue'],row['model'],row['reads'],poll))
            self.prune_problems(now)

    def problem_history(self,scope,now):
        self.prune_problems(now)
        cursor=self._connection.execute("""SELECT * FROM assistant_problem_samples
            WHERE scope=? ORDER BY id DESC""",(scope,))
        names=[field[0] for field in cursor.description]
        return [dict(zip(names,row)) for row in cursor]

    def mark_proposal(self,scope,row_id,stamp,interval):
        # A reviewed hypothesis is not an approval. Never feed this value to the monitor.
        if interval not in (5,10):return
        with self._connection as db:
            db.execute("""UPDATE assistant_problem_samples SET proposal=?
                WHERE scope=? AND id=? AND stamp=? AND phase!='ordinary' AND probe=1 AND seconds>=5
                AND proposal IS NULL""",(interval,scope,row_id,stamp))

    def record_recovery(self, fault, ready, now, *, loaded=False):
        """One operational incident. No chat, identity, sensor data or action permission."""
        with self._connection as db:
            db.execute("DELETE FROM local_model_recovery WHERE detected<=?", (now-7*86400,))
            if fault in {"empty", "restart", "unknown", "offline", "occupied", "limited",
                         "load_failed", "probe_failed", "unverified", "slow"}:
                db.execute("""INSERT INTO local_model_recovery VALUES(1,?,?,NULL)
                    ON CONFLICT(id) DO UPDATE SET fault=excluded.fault, detected=excluded.detected,
                    resolved=NULL WHERE resolved IS NOT NULL""", (fault, now))
                if fault=='restart':
                    db.execute("""UPDATE local_model_recovery SET fault=CASE
                        WHEN fault IN ('offline','offline_restart') THEN 'offline_restart'
                        ELSE 'restart' END WHERE resolved IS NULL""")
            if ready:
                db.execute("UPDATE local_model_recovery SET resolved=? WHERE resolved IS NULL AND detected<=?", (now,now))
                if loaded:db.execute("INSERT OR REPLACE INTO node_reload_proof VALUES(1,?)",(now,))

    def verified_reload(self,now):
        return bool(self._connection.execute(
            "SELECT 1 FROM node_reload_proof WHERE verified>? AND verified<=?",(now-7*86400,now)).fetchone())

    def node_history(self,binding,now):
        row=self._connection.execute(
            "SELECT state FROM node_health_history WHERE binding=? AND sampled<=? AND sampled>?",
            (binding,now,now-7*86400)).fetchone()
        return json.loads(row[0]) if row and row[0] else {}

    def scan_health(self,sample,now,interval,*,qwen_ready=False):
        """Two spaced observations to alert, two clean ones to count a recovery."""
        binding,stamp,issues=sample
        h=self.node_history(binding,now)
        elapsed=now-h.get('at',0)
        if h and (elapsed<60 or stamp is not None and stamp<=h.get('stamp',-1)):return None
        prior=set(h.get('issues',())) if elapsed<=2*interval+60 else set()
        confirmed=prior & issues
        open_faults=set(h.get('open',()))|confirmed
        ready=qwen_ready and not issues.intersection({'Ollama','Qwen','feed'}) and stamp is not None
        cleared={k:v for k,v in h.get('cleared',{}).items() if 0<=now-v<7*86400}
        # Unknown readings and gaps cannot prove a warning went away.
        if (h and elapsed<=2*interval+60 and 'feed' not in (prior|issues)
                and stamp is not None and h.get('stamp',-1)>=0):
            for key in open_faults-prior-issues:
                if key=='Qwen' and not (ready and h.get('ready')):continue
                cleared[key]=now
                open_faults.remove(key)
        state=dict(at=now,stamp=stamp if stamp is not None else h.get('stamp',-1),
                   issues=sorted(issues),open=sorted(open_faults),cleared=cleared,ready=ready,
                   announced=sorted(open_faults.intersection(h.get('announced',()))))
        with self._connection as db:
            db.execute("DELETE FROM node_reload_proof WHERE verified<=?",(now-7*86400,))
            db.execute("""INSERT INTO node_health_history VALUES(1,?,?,?,NULL)
                ON CONFLICT(id) DO UPDATE SET binding=excluded.binding,sampled=excluded.sampled,
                state=excluded.state""",(binding,now,json.dumps(state)))
        return confirmed

    def node_notice(self):
        row=self._connection.execute("SELECT notice FROM node_health_history WHERE id=1").fetchone()
        return row[0] if row else None

    def mark_node_notice(self,signature,faults=()):
        with self._connection as db:
            row=db.execute("SELECT state FROM node_health_history WHERE id=1").fetchone()
            if not row:return
            state=json.loads(row[0] or '{}')
            if faults:
                state['announced']=sorted(set(state.get('announced',())).union(faults))
            db.execute("UPDATE node_health_history SET notice=?,state=? WHERE id=1",
                       (signature,json.dumps(state)))

    def last_recovery(self, now):
        row=self._connection.execute(
            "SELECT fault,resolved FROM local_model_recovery WHERE detected<=? AND detected>?",
            (now,now-7*86400)).fetchone()
        if row:
            return {"fault":row[0], "resolved":row[1] is not None}

    def node_check(self,binding,now):
        row=self._connection.execute(
            "SELECT family,baseline,started,sampled,outcome,cleared FROM proactive_node_check "
            "WHERE binding=? AND started<=? AND started>?",(binding,now,now-7*86400)).fetchone()
        return dict(family=row[0],before=json.loads(row[1]),started=row[2],sampled=row[3],outcome=row[4],cleared=row[5]) if row else None

    def start_node_check(self,binding,family,before,previous,now):
        # Only a freshly confirmed preview can replace a comparison.
        with self._connection as db:
            db.execute("DELETE FROM proactive_node_check WHERE started<=?",(now-7*86400,))
            current=self.node_check(binding,now)
            if (current and current['started'])!=previous:return False
            if current and now<=current['started']:return False
            db.execute("INSERT OR REPLACE INTO proactive_node_check VALUES(?,?,?,?,?,?,NULL)",
                       (binding,family,json.dumps(before),now,now,'waiting'))
            return True

    def sample_node_check(self,sample,now):
        with self._connection as db:
            db.execute("DELETE FROM proactive_node_check WHERE started<=?",(now-7*86400,))
            if not sample or sample['stamp']>now:return
            case=self.node_check(sample['binding'],now)
            if not case or sample['stamp']<=case['sampled']:return
            # Clear only after distinct samples. Continued or new faults break the streak.
            outcome=('persistent' if set(case['before']).intersection(sample['issues']) else
                     'other_warning' if sample['issues'] else
                     'clear' if case['outcome'] in ('improving','clear') else 'improving')
            cleared=sample['stamp'] if outcome=='clear' else case['cleared']
            db.execute("UPDATE proactive_node_check SET sampled=?,outcome=?,cleared=? WHERE binding=? AND started=?",
                       (sample['stamp'],outcome,cleared,sample['binding'],case['started']))

    def begin_evening_check(self,token,binding,scope,stamp,due,limit,cold):
        """One compact receipt per delivered suggestion. Keep no text or sensor readings."""
        if not (16<=limit<=23 and stamp<due<=stamp+18*3600):return
        with self._connection:
            self._connection.execute("""INSERT OR IGNORE INTO proactive_evening_checks
                VALUES (?,?,?,?,?,?,?,NULL,NULL)""",(token,binding,scope,stamp,due,limit,int(cold)))
            self._connection.execute("""DELETE FROM proactive_evening_checks WHERE token IN
                (SELECT token FROM proactive_evening_checks ORDER BY stamp DESC LIMIT -1 OFFSET 64)""")

    def due_evening_checks(self,now):
        return self._connection.execute("""SELECT token,binding,due,threshold FROM proactive_evening_checks
            WHERE due BETWEEN ? AND ? AND later IS NULL""",(now-2700,now)).fetchall()

    def finish_evening_check(self,token,now,cold):
        with self._connection:
            return self._connection.execute("""UPDATE proactive_evening_checks SET later=?
                WHERE token=? AND due BETWEEN ? AND ? AND later IS NULL""",
                (int(cold),token,now-2700,now)).rowcount==1

    def has_evening_checks(self,now):
        return bool(self._connection.execute("""SELECT 1 FROM proactive_evening_checks
            WHERE stamp>? AND stamp<=? LIMIT 1""",(now-30*86400,now)).fetchone())

    def evening_results(self,binding,now,limit=None):
        rows=self._connection.execute("""SELECT initial,later,rating,due,threshold
            FROM proactive_evening_checks WHERE binding=? AND stamp>? AND stamp<=?""",
            (binding,now-30*86400,now)).fetchall()
        if limit is not None:rows=[r for r in rows if r[4]==limit]
        if not rows:return
        return dict(notices=len(rows),recovered=sum(a==1 and b==0 for a,b,*_ in rows),
                    still_cold=sum(a==b==1 for a,b,*_ in rows),
                    cooled=sum(a==0 and b==1 for a,b,*_ in rows),
                    stayed_above=sum(a==b==0 for a,b,*_ in rows),
                    waiting=sum(b is None and due>=now-2700 for _,b,_,due,_ in rows),
                    unknown=sum(b is None and due<now-2700 for _,b,_,due,_ in rows),
                    useful=sum(r[2]==1 for r in rows),unhelpful=sum(r[2]==0 for r in rows))

    def evening_unrated(self,token,binding):
        return bool(self._connection.execute("""SELECT 1 FROM proactive_evening_checks
            WHERE token=? AND binding=? AND rating IS NULL""",(token,binding)).fetchone())

    def rate_evening(self,evening_token,binding,useful):
        with self._connection:
            return self._connection.execute("""UPDATE proactive_evening_checks SET rating=?
                WHERE token=? AND binding=? AND rating IS NULL""",(int(useful),evening_token,binding)).rowcount==1

    def evening_delays(self,now):
        return {row[0] for row in self._connection.execute(
            'SELECT binding FROM proactive_evening_delays WHERE until_at>?',(now,))}

    def delay_evening(self,binding,now,until):
        # Restart-safe throttling. Never persist a prompt, a measurement or a room name.
        if not now<until<=now+6*3600:return
        with self._connection:
            self._connection.execute('DELETE FROM proactive_evening_delays WHERE until_at<=?',(now,))
            self._connection.execute("""INSERT INTO proactive_evening_delays VALUES (?,?)
                ON CONFLICT(binding) DO UPDATE SET until_at=max(until_at,excluded.until_at)""",(binding,until))
            self._connection.execute("""DELETE FROM proactive_evening_delays WHERE binding IN
                (SELECT binding FROM proactive_evening_delays ORDER BY until_at DESC LIMIT -1 OFFSET 128)""")

    def night_control(self,binding,now):
        row=self._connection.execute('SELECT paused,disputed_until FROM proactive_night_controls WHERE binding=?',
                                     (binding,)).fetchone()
        return (bool(row[0]),row[1] if row[1]>now else 0) if row else (False,0)

    def night_version(self,binding,scope,now):
        import hashlib
        data=(binding,scope,self.night_control(scope,now),self.night_result(binding,now),self.evening_results(binding,now))
        return hashlib.sha256(repr(data).encode()).hexdigest()

    def change_night(self,binding,scope,operation,version,now):
        """Revalidate the exact preview under the write lock. Never edit observed counts."""
        with self._connection:
            self._connection.execute('INSERT OR IGNORE INTO proactive_night_controls VALUES (?,0,0)',(scope,))
            if self.night_version(binding,scope,now)!=version:
                self._connection.execute('DELETE FROM proactive_night_controls WHERE binding=? AND paused=0 AND disputed_until=0',(scope,))
                return False
            paused,until=self.night_control(scope,now)
            if operation=='dispute_advice':until=now+30*86400
            elif operation=='pause_learning':paused=True
            elif operation=='resume_learning':paused=False
            elif operation=='forget_comparison':
                self._connection.execute('DELETE FROM proactive_night_results WHERE binding=?',(binding,))
            else:raise ValueError('Unknown learning operation')
            if operation=='forget_comparison':
                self._connection.execute('DELETE FROM proactive_evening_checks WHERE binding=?',(binding,))
            elif operation in ('dispute_advice','pause_learning'):
                self._connection.execute('UPDATE proactive_evening_checks SET due=0 WHERE scope=? AND later IS NULL',(scope,))
            if paused or until:
                self._connection.execute('UPDATE proactive_night_controls SET paused=?, disputed_until=? WHERE binding=?',
                                         (int(paused),until,scope))
            else:self._connection.execute('DELETE FROM proactive_night_controls WHERE binding=?',(scope,))
        return True

    def expire_nights(self,now):
        with self._connection:
            self._connection.execute('DELETE FROM proactive_evening_delays WHERE until_at<=?',(now,))
            self._connection.execute('DELETE FROM proactive_night_controls WHERE paused=0 AND disputed_until<=?',(now,))
            self._connection.execute('DELETE FROM proactive_evening_checks WHERE stamp<=?',(now-30*86400,))
            self._connection.execute('DELETE FROM proactive_advice_history WHERE stamp<=?',(now-30*86400,))
            self._connection.execute('DELETE FROM proactive_advice_trials WHERE started<=?',(now-30*86400,))
            self._connection.execute('DELETE FROM proactive_optional_advice WHERE token NOT IN (SELECT token FROM proactive_advice_history)')
        cutoff=now-30*86400
        if self._connection.execute('SELECT 1 FROM proactive_night_results WHERE ended<=?',(cutoff,)).fetchone():
            with self._connection:
                self._connection.execute('DELETE FROM proactive_night_results WHERE ended<=?',(cutoff,))

    def save_night(self,binding,direction,limit,adjustment,before,after,end):
        if (direction not in ('below','above','import') or not 0<limit<(500 if direction=='import' else 40)
                or adjustment not in ('heating','window','appliance schedule','other')
                or before not in range(4) or after not in range(4)):raise ValueError('Invalid comparison')
        with self._connection:
            self._connection.execute("""INSERT INTO proactive_night_results VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(binding) DO UPDATE SET direction=excluded.direction, threshold=excluded.threshold,
                adjustment=excluded.adjustment, earlier=excluded.earlier, later=excluded.later, ended=excluded.ended
                WHERE excluded.ended>proactive_night_results.ended""",
                (binding,direction,limit,adjustment,before,after,end))
            self._connection.execute("""DELETE FROM proactive_night_results WHERE binding IN
                (SELECT binding FROM proactive_night_results ORDER BY ended DESC LIMIT -1 OFFSET 16)""")

    def night_result(self,binding,now):
        return self._connection.execute("""SELECT direction,threshold,adjustment,earlier,later,ended
            FROM proactive_night_results WHERE binding=? AND ended>? AND ended<=?""",
            (binding,now-30*86400,now)).fetchone()

    def advice_trials(self,stamp):
        return {scope:(start,end) for scope,start,end in self._connection.execute(
            'SELECT scope,started,ended FROM proactive_advice_trials WHERE started>? AND started<=?',
            (stamp-30*86400,stamp))}

    def trial_bindings(self,stamp):
        return {scope:json.loads(binding) for scope,binding in self._connection.execute(
            'SELECT scope,binding FROM proactive_advice_trials WHERE started>? AND started<=?',
            (stamp-30*86400,stamp))}

    def change_advice_trial(self,trial_scope,operation,started,stamp,binding=None):
        with self._connection:
            if operation=='restore_advice' and started is not None:
                return self._connection.execute("""UPDATE proactive_advice_trials SET ended=?
                    WHERE scope=? AND started=? AND ended IS NULL AND started<=? AND started>?""",
                    (stamp,trial_scope,started,stamp,stamp-7*86400)).rowcount==1
            if operation!='try_quieter' or started is not None or not binding:return False
            return self._connection.execute("""INSERT INTO proactive_advice_trials
                SELECT ?,?,NULL,? WHERE NOT EXISTS (
                    SELECT 1 FROM proactive_advice_trials WHERE ended IS NULL AND started>?)
                ON CONFLICT(scope) DO UPDATE SET started=excluded.started,ended=NULL,binding=excluded.binding
                WHERE started<=?""",(trial_scope,stamp,json.dumps(binding),stamp-7*86400,stamp-30*86400)).rowcount==1

    def optional_advice(self,stamp):
        return self._connection.execute("""SELECT scope,a.token,a.stamp,a.rating FROM proactive_optional_advice
            JOIN proactive_advice_history a USING(token) WHERE a.stamp>? AND a.stamp<=?
            ORDER BY a.stamp DESC,a.token""",(stamp-30*86400,stamp)).fetchall()

    def record_advice(self,token,kind,sources,stamp,*,scope=None):
        if kind not in ('cooling','rain','unusual','routine','electricity','high_import') or not sources:return
        with self._connection:
            inserted=self._connection.execute("""INSERT OR IGNORE INTO proactive_advice_history
                VALUES (?,?,?,?,NULL,NULL)""",(token,kind,json.dumps(sources),stamp))
            if scope and inserted.rowcount:
                self._connection.execute('INSERT OR IGNORE INTO proactive_optional_advice VALUES (?,?)',(token,scope))
            self._connection.execute("""DELETE FROM proactive_advice_history WHERE token IN
                (SELECT token FROM proactive_advice_history ORDER BY stamp DESC LIMIT -1 OFFSET 128)""")
            self._connection.execute('DELETE FROM proactive_optional_advice WHERE token NOT IN (SELECT token FROM proactive_advice_history)')

    def advice_history(self,stamp):
        return self._connection.execute("""SELECT token,kind,sources,stamp,outcome,rating
            FROM proactive_advice_history WHERE stamp>? AND stamp<=? ORDER BY stamp DESC""",
            (stamp-30*86400,stamp)).fetchall()

    def record_outcome(self,token,result):
        if result not in ('closed','open','usual'):raise ValueError('Unknown outcome')
        with self._connection:
            self._connection.execute("""UPDATE proactive_advice_history SET outcome=?
                WHERE token=? AND outcome IS NULL""",(result,token))

    def feedback_available(self,token):
        return bool(self._connection.execute("""SELECT 1 FROM proactive_advice_history
            WHERE token=? AND rating IS NULL""",(token,)).fetchone())

    def rate_advice(self,advice_token,useful):
        with self._connection:
            return self._connection.execute("""UPDATE proactive_advice_history SET rating=?
                WHERE token=? AND rating IS NULL""",(int(useful),advice_token)).rowcount==1

    def rate_preference(self):
        row=self._connection.execute('SELECT mode, revision FROM proactive_rate_preference WHERE id=1').fetchone()
        return row or ('standard',0)

    def save_rate_preference(self,mode,revision):
        if mode not in ('standard','significant'):return False
        with self._connection:
            self._connection.execute("INSERT OR IGNORE INTO proactive_rate_preference VALUES (1,'standard',0)")
            change=self._connection.execute('UPDATE proactive_rate_preference SET mode=?, revision=revision+1 WHERE id=1 AND revision=?',
                                            (mode,revision))
            return change.rowcount==1 and self.rate_preference()==(mode,revision+1)

    def ratings(self,topic,now):
        row=self._connection.execute("SELECT notice,days,pause_until FROM proactive_ratings "
            "WHERE topic=? AND updated BETWEEN ? AND ?",(topic,now-30*86400,now)).fetchone()
        return (row[0],json.loads(row[1]),row[2]) if row else (None,[],0)

    def save_rating(self,topic,notice,days,pause,previous,now):
        until=now+7*86400 if pause else 0
        with self._connection:
            self._connection.execute('DELETE FROM proactive_ratings WHERE updated<?',(now-30*86400,))
            if self.ratings(topic,now)[0]!=previous or notice==previous:return False
            self._connection.execute("UPDATE proactive_advice_history SET rating=? WHERE token=? AND rating IS NULL",
                                     (int(not days and not pause),notice))
            self._connection.execute("INSERT OR REPLACE INTO proactive_ratings VALUES (?,?,?,?,?)",
                                     (topic,notice,json.dumps(days),until,now))
        return self.ratings(topic,now)==(notice,days,until)

    def lighting_notices(self):
        return {row[0] for row in self._connection.execute("SELECT id FROM proactive_lighting_notices")}

    def track_lighting(self, identifier, active):
        sql=("INSERT OR IGNORE INTO proactive_lighting_notices VALUES (?)" if active else
             "DELETE FROM proactive_lighting_notices WHERE id=?")
        with self._connection:
            self._connection.execute(sql,(identifier,))

    def upsert(self, suggestion: ProactiveSuggestion) -> None:
        payload = json.dumps(
            self._encode(suggestion), sort_keys=True, separators=(",", ":")
        )
        with self._connection:
            self._connection.execute(
                """INSERT INTO proactive_suggestions(suggestion_id, payload)
                   VALUES (?, ?)
                   ON CONFLICT(suggestion_id) DO UPDATE SET payload=excluded.payload""",
                (suggestion.suggestion_id, payload),
            )

    def get(self, suggestion_id: str) -> ProactiveSuggestion | None:
        row = self._connection.execute(
            "SELECT payload FROM proactive_suggestions WHERE suggestion_id=?",
            (suggestion_id,),
        ).fetchone()
        return None if row is None else self._decode(json.loads(row[0]))

    def list_records(self) -> tuple[ProactiveSuggestion, ...]:
        return tuple(
            self._decode(json.loads(row[0]))
            for row in self._connection.execute(
                "SELECT payload FROM proactive_suggestions ORDER BY suggestion_id"
            )
        )

    def delete(self, suggestion_id: str) -> None:
        with self._connection:
            self._connection.execute(
                "DELETE FROM proactive_suggestions WHERE suggestion_id=?",
                (suggestion_id,),
            )

    def clear(self) -> None:
        with self._connection:
            self._connection.execute("DELETE FROM proactive_suggestions")
            self._connection.execute("DELETE FROM proactive_night_results")
            self._connection.execute("DELETE FROM proactive_night_controls")
            self._connection.execute("DELETE FROM proactive_evening_delays")
            self._connection.execute("DELETE FROM proactive_evening_checks")
            self._connection.execute("DELETE FROM proactive_advice_history")
            self._connection.execute("DELETE FROM proactive_optional_advice")
            self._connection.execute("DELETE FROM proactive_advice_trials")
            self._connection.execute("DELETE FROM proactive_node_check")
            self._connection.execute("DELETE FROM local_model_recovery")
            self._connection.execute("DELETE FROM node_reload_proof")
            self._connection.execute("DELETE FROM assistant_problem_samples")
            self._connection.execute("DELETE FROM startup_observations")
            self._connection.execute("DELETE FROM performance_investigations")
            self._connection.execute("DELETE FROM startup_wording_cases")
            self._connection.execute("UPDATE node_health_history SET binding=NULL,sampled=NULL,state=NULL")

    def suppress(self, subject: str, created_at: datetime) -> None:
        with self._connection:
            self._connection.execute(
                "INSERT OR REPLACE INTO proactive_suppressions VALUES (?, ?)",
                (subject, created_at.isoformat()),
            )

    def unsuppress(self, subject: str) -> None:
        with self._connection:
            self._connection.execute(
                "DELETE FROM proactive_suppressions WHERE subject=?", (subject,)
            )

    def is_suppressed(self, subject: str) -> bool:
        return self._connection.execute(
            "SELECT 1 FROM proactive_suppressions WHERE subject=?", (subject,)
        ).fetchone() is not None

    def suppressions(self) -> tuple[str, ...]:
        return tuple(
            row[0] for row in self._connection.execute(
                "SELECT subject FROM proactive_suppressions ORDER BY subject"
            )
        )

    def clear_suppressions(self) -> None:
        with self._connection:
            self._connection.execute("DELETE FROM proactive_suppressions")

    def close(self) -> None:
        self._connection.close()

    @staticmethod
    def _encode(record: ProactiveSuggestion) -> dict[str, object]:
        return {
            "suggestion_id": record.suggestion_id,
            "kind": record.kind.value,
            "subject": record.subject,
            "message": record.message,
            "reason": record.reason,
            "confidence": record.confidence,
            "source_ids": list(record.source_ids),
            "sensitive": record.sensitive,
            "action": None if record.action is None else dict(record.action),
            "status": record.status.value,
            "created_at": record.created_at.isoformat(),
            "updated_at": record.updated_at.isoformat(),
            "expires_at": record.expires_at.isoformat(),
            "snoozed_until": (
                None
                if record.snoozed_until is None
                else record.snoozed_until.isoformat()
            ),
            "delivered_channels": list(record.delivered_channels),
            "metadata": dict(record.metadata),
        }

    @staticmethod
    def _decode(value: dict[str, object]) -> ProactiveSuggestion:
        from datetime import datetime

        return ProactiveSuggestion(
            suggestion_id=str(value["suggestion_id"]),
            kind=ProactiveSuggestionKind(str(value["kind"])),
            subject=str(value["subject"]),
            message=str(value["message"]),
            reason=str(value["reason"]),
            confidence=float(value["confidence"]),
            source_ids=tuple(value.get("source_ids", ())),
            sensitive=bool(value.get("sensitive", False)),
            action=value.get("action"),
            status=ProactiveSuggestionStatus(str(value["status"])),
            created_at=datetime.fromisoformat(str(value["created_at"])),
            updated_at=datetime.fromisoformat(str(value["updated_at"])),
            expires_at=datetime.fromisoformat(str(value["expires_at"])),
            snoozed_until=(
                None
                if value.get("snoozed_until") is None
                else datetime.fromisoformat(str(value["snoozed_until"]))
            ),
            delivered_channels=tuple(value.get("delivered_channels", ())),
            metadata=dict(value.get("metadata", {})),
        )
