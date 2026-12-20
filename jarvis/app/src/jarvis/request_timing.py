"""Bounded in-memory text processing timings, without prompts or identity data."""
import asyncio,math,time
import re
from collections import deque
from contextlib import asynccontextmanager

class RequestBusy(Exception):pass

def timing_question(text):
    value=' '.join(text.casefold().strip(' .?!').split())
    if re.search(r'\b(?:remember|save|prefer|huske|husk|foretrekker)\b',value):return False
    subject=bool(re.search(r'\b(?:you|your|jarvis|server|din|dine|du)\b',value) or re.fullmatch(r'(?:(?:show|show me|check|vis) )?(?:response times?|reply times?|svartid(?:en|er)?)',value))
    question=bool(re.match(r'^(?:how|what|show|check|hva|hvor|vis|(?:can|could) you)\b',value) or re.fullmatch(r'(?:response times?|reply times?|svartid(?:en|er)?)',value))
    return subject and question and bool(re.search(r'\b(?:response times?|reply times?|processing times?|svartid(?:en|er)?|latency)\b|\bhow (?:fast|long)\b.{0,35}\b(?:respond|reply|replies|requests?)\b',value))

def timing_answer(data):
    if not data['sample_count']:return 'I have not measured a completed text request since this restart yet.'
    n=lambda v:format(v,'.1f')
    return 'Across the last '+str(data['sample_count'])+' measured text requests, the median server processing time was '+n(data['median_seconds'])+' seconds and 95% took '+n(data['p95_seconds'])+' seconds or less. The latest took '+n(data['last_seconds'])+' seconds. These timings exclude microphone, speech generation and playback, and reset when Jarvis restarts.'

@asynccontextmanager
async def session_slot(lock,timeout=2):
    try:await asyncio.wait_for(lock.acquire(),timeout)
    except asyncio.TimeoutError as error:raise RequestBusy() from error
    try:yield
    finally:lock.release()

class LocalRecovery:
    """One bridge worker. Only a missing approved model may be loaded automatically."""

    def __init__(self, provider, store, clock=time.monotonic, slots=None):
        from jarvis.assistant_runtime import ModelSlots
        self.slots = slots or ModelSlots(1)
        self.provider, self.store, self.clock = provider, store, clock
        self.boot = None
        self.status = "checking"
        self.observed = None
        self.retry_at = 0
        self.delay = 30
        self.verified = None

    def _inspect(self, admitted=False):
        try:
            boot, status = self.provider.node_residency()
        except Exception:
            return "unknown", None, None
        restart = self.boot is not None and abs(boot - self.boot) > 10
        if status not in ("resident", "empty"):
            return status, boot, status
        now = self.clock()
        if (status == "resident" and not restart and self.status == "ready"
                and self.verified is not None and 0 <= now - self.verified < 3600):
            return "ready", boot, None
        if not restart and now < self.retry_at:
            return ("empty" if status == "empty" else "checking"), boot, None
        if not admitted:
            return "pending", boot, status
        cause = "empty" if status == "empty" else "restart" if restart else None
        if status == "empty" and not self.provider.warm(load_timeout=75)["ready"]:
            return "load_failed", boot, cause
        try:
            seconds = self.provider.check_local_answer()
        except Exception:
            return "probe_failed", boot, cause
        if not 0 <= seconds < 5:
            return "slow", boot, cause
        try:
            after, status = self.provider.node_residency()
        except Exception:
            return "unknown", boot, cause
        if abs(after - boot) > 10 or status != "resident":
            return "unverified", after, cause
        return "verified", boot, cause

    async def check(self, busy=False, container=None):
        status, boot, cause = await asyncio.to_thread(self._inspect)
        if status == "pending":
            coordinator = getattr(getattr(container, "companion", None), "coordinator", None)
            if busy or self.slots.locked() or getattr(coordinator, "active", None):
                status, cause = ("empty" if cause == "empty" else "checking"), None
            else:
                # No waiting ahead of foreground work. Re-read status under the same
                # slot, and keep it until the thread exits even on bridge shutdown.
                await self.slots.acquire()
                task = asyncio.create_task(asyncio.to_thread(self._inspect, True))
                def finished(future):
                    self.slots.release()
                    if not future.cancelled():
                        future.exception()
                task.add_done_callback(finished)
                status, boot, cause = await asyncio.shield(task)
        now = self.clock()
        restarted = boot is not None and self.boot is not None and abs(boot-self.boot)>10
        if restarted:
            coordinator=getattr(getattr(container,'companion',None),'coordinator',None)
            history=getattr(coordinator,'performance',None)
            if isinstance(history,AssistantPerformance):
                history.started=history.clock()
        if boot is not None:
            self.boot = boot
        self.observed = now
        if status == "verified":
            self.verified = now
            self.retry_at, self.delay = 0, 30
            status = "ready"
        elif status in ("load_failed", "probe_failed", "slow", "unverified"):
            self.retry_at, self.delay = now + self.delay, min(300, self.delay * 2)
        elif status in ("checking", "empty") and now < self.retry_at and not restarted:
            # Preserve the failed check during the cooldown. Do not retry on every user turn.
            return
        previous, self.status = self.status, status
        if previous != status or restarted:
            self.store.record_recovery("restart" if restarted else cause or status,
                                       status == "ready", time.time(),
                                       loaded=status == "ready" and cause == "empty")

    async def watch(self, container):
        while True:
            try:
                await self.check(container=container)
            except Exception as exc:
                self.status = "unknown"
                container.logger.warning("Local recovery check deferred: " + type(exc).__name__)
            await asyncio.sleep(30)

    def report(self):
        if self.observed is None or not 0 <= self.clock() - self.observed < 90:
            return {"state": "unknown"}
        return {"state": self.status, "last": self.store.last_recovery(time.time())}


class NodeMonitor:
    """Use only the registered Jarvis Node device and its timestamp, never a control API."""
    def __init__(self):
        self._prior=None

    def clear(self):
        self._prior=None

    @staticmethod
    def snapshot(container,rows,allowed,now):
        from datetime import datetime
        home=getattr(container,'situational_intelligence',None)
        registry=getattr(getattr(home,'_assembler',None),'_registry',{})
        prefix='sensor.jarvis_ai_node_'
        stamp=prefix+'last_update'
        device=registry.get(stamp,{}).get('device_id')
        if not device or stamp not in allowed:return None
        ids=frozenset(k for k in allowed if k.startswith((prefix,'binary_'+prefix))
                      and registry.get(k,{}).get('platform')=='jarvis_node'
                      and registry[k].get('device_id')==device)
        if stamp not in ids:return None
        values={}
        for row in rows:
            key=row.get('entity_id') if isinstance(row,dict) else None
            if key in ids:
                values[key]=row.get('state') if key not in values else None
        scope=(device,ids)
        if len(ids)==1:return scope,None,['No permitted node measurements to compare.'],set()
        try:
            captured=datetime.fromisoformat(values.get(stamp) or '')
            fresh=-10<=(now-captured).total_seconds()<=90
        except (TypeError,ValueError,OverflowError):
            fresh=False
        if not fresh:
            return scope,None,['Node readings are stale or unavailable.'],{'feed'}
        lines=[]
        issues=set()
        def percent(name):
            try:
                n=float(values.get(prefix+name))
                if 0<=n<=100:return n
            except (TypeError,ValueError,OverflowError):pass
        def show(n):
            return 'unavailable' if n is None else f'{n:g}%'
        for key,label,limit in (('cpu_usage','CPU',90),('memory_usage','RAM',90),('nvme_usage','Storage',90)):
            if prefix+key not in ids:continue
            value=percent(key)
            lines.append(f'{label} {show(value)}.')
            if value is None:issues.add('feed')
            elif value>=limit:issues.add(label)
        for gpu,label in [('2080_super','2080 Super'),('3060_ti','3060 Ti')]:
            base='nvidia_geforce_rtx_'+gpu+'_gpu_'
            readings=[]
            for suffix,metric,pressure in [('usage','GPU','load'),('memory_usage','VRAM','VRAM')]:
                if prefix+base+suffix not in ids:continue
                value=percent(base+suffix)
                readings.append(f'{metric} {show(value)}')
                if value is None:issues.add(label+' monitoring')
                elif value>=95:issues.add(label+' '+pressure)
            if readings:lines.append(label+' '+', '.join(readings)+'.')
        for key,label,good,ok,bad in [('ollama','Ollama','on','reachable','unreachable'),
                                      ('qwen_voice','Voice service','on','reachable','unreachable'),
                                      ('nvme_health','NVMe','off','no warning','warning'),
                                      ('system_health','Node','off','no warning','warning')]:
            entity='binary_'+prefix+key
            if entity not in ids:continue
            value=values.get(entity)
            status=ok if value==good else bad if value in ('on','off') else 'unknown'
            lines.append(f'{label} {status}.')
            if status!=ok:issues.add(label if status==bad else 'feed')
        return scope,captured,lines,issues

    @classmethod
    def alarm_sample(cls,container,rows,allowed,now):
        """No user input. Only the registered node and permitted technical indicators."""
        from jarvis.assistant_protocol import digest
        sample=cls.snapshot(container,rows,allowed,now)
        if not sample:return
        (device,ids),stamp,lines,issues=sample
        if len(ids)<2:return
        binding=digest((device,sorted(ids)))
        if stamp is None or stamp>now:
            return binding,None,{'feed'}
        faults={k for k in issues if k in ('Ollama','Voice service','Node','Storage','NVMe','feed')
                or k.endswith(' monitoring')}
        if 'binary_sensor.jarvis_ai_node_ollama' in ids:
            recovery=getattr(container,'local_recovery',None)
            if (recovery and 'Ollama reachable.' in lines and
                    recovery.report()['state'] not in ('ready','checking')):
                faults.add('Qwen')
        return binding,stamp.timestamp(),faults

    @classmethod
    def comparison(cls,container,rows,allowed,now):
        """A comparable, fresh observation for one permitted node. No names or raw state."""
        from jarvis.assistant_protocol import digest
        snap=cls.snapshot(container,rows,allowed,now)
        if not snap:return
        (device,ids),stamp,lines,issues=snap
        if not stamp or 'feed' in issues or not lines:return
        return dict(binding=digest((device,sorted(ids))),stamp=stamp.timestamp(),issues=sorted(issues))

    def inspect(self,container,rows,allowed,now,*,scan=False):
        # Only scheduled samples count. Asking twice cannot create a recurring incident.
        read=self.snapshot(container,rows,allowed,now)
        if not read:
            if scan:self._prior=None
            return {}
        scope,captured,lines,issues=read
        recurring=set()
        if self._prior:
            last,source,stamp,previous,confirmed=self._prior
            age=(now-last).total_seconds()
            if scope==source and 0<=age<=900:
                if scan and age>=60 and (captured is None or stamp is None or captured>stamp):
                    recurring=previous & issues
                else:
                    recurring=confirmed & issues
                    if scan and age<60:return {}
        if scan:
            self._prior=(now,scope,captured,issues,recurring)
        return dict(readings=lines,issues=sorted(issues),repeated=sorted(recurring))


class AssistantPerformance:
    """Last 100 completed jobs in RAM, partitioned by the coordinator's access digest."""
    def __init__(self,clock=time.monotonic):
        self.clock=clock
        self.started=clock()
        self.samples=deque(maxlen=100)
        self.probes=deque(maxlen=20)

    def record(self,scope,started,status,stages):
        if status in ('cancelled','forbidden') or stages.get('review'):return
        now=self.clock()
        elapsed=now-started
        if not math.isfinite(elapsed) or elapsed<0:return
        # Copy only fixed counters. Neither job objects nor tool results belong here.
        target=self.samples
        if stages.get('probe'):
            if elapsed<5 and status in ('success','clarification_required'):return
            target=self.probes
        target.append((now,scope,dict(
            total=elapsed,failed=status not in ('success','clarification_required'),
            startup=0<=started-self.started<90,correction=bool(stages.get('correction')),
            reported=bool(stages.get('reported')),
            queue=stages.get('queue',0.),model=stages.get('model',0.),reads=stages.get('reads',0.),
            overhead=stages.get('overhead',0.),server=stages.get('server',0.),
            model_error=bool(stages.get('model_error')),source_error=bool(stages.get('source_error')),
            home_failed=bool(stages.get('home_failed')),home_recovered=bool(stages.get('home_recovered')))))

    def _recent(self,scope):
        now=self.clock()
        while self.samples and now-self.samples[0][0]>=86400:self.samples.popleft()
        return [row for _,owner,row in self.samples if owner==scope]

    def summary(self,scope):
        jobs=self._recent(scope)
        slow=[r for r in jobs if r['total']>=5]
        times=sorted(r['total'] for r in jobs)
        from statistics import median
        middle=round(median(times),2) if times else None
        p95=round(times[math.ceil(.95*len(times))-1],2) if times else None
        counts={key:sum(r[key] for r in jobs) for key in
                ('failed','model_error','source_error','home_failed','home_recovered')}
        # Stage timings can overlap. Report them as observations, never a sum or a GPU diagnosis.
        peaks={key:round(max((r[key] for r in slow),default=0.),2) for key in ('queue','model','reads','overhead','server')}
        return dict(requests=len(jobs),median=middle,p95=p95,slow=len(slow),
                    slow_peak_seconds=peaks,**counts)

    def evaluation(self,scope):
        """Only scoped counters and timings from a single slow turn. No user content."""
        jobs=self._recent(scope)
        now=self.clock()
        while self.probes and now-self.probes[0][0]>=86400:self.probes.popleft()
        jobs.extend(row for _,owner,row in self.probes if owner==scope)
        counts={key:sum(row[key] for row in jobs) for key in ('failed','correction','reported')}
        slow=[r for r in jobs if r['total']>=5]
        early=[r for r in slow if r['startup']]
        review=dict(requests=len(jobs),slow=len(slow),startup_slow=len(early),**counts)
        for key in ('model_error','source_error','home_failed'):
            review[key]=sum(r['failed'] and r[key] for r in jobs)
        if slow:
            peak=max(slow,key=lambda r:r['total'])
            review['peak']={k:round(peak[k],3) for k in ('total','model','reads','queue')}
        if early:review['startup_peak']=round(max(r['total'] for r in early),3)
        return review


def startup_trial(seconds):
    """Exercise the real readiness gate with a simulated answer and a fast control.

    Treating the entire observed delay as model time is a hypothesis only.
    No connection, real provider, slots, store or production monitor is used.
    """
    class Resident:
        def node_residency(self):return (1,'resident')
        def check_local_answer(self):return self.duration
    provider=Resident()
    monitor=LocalRecovery(provider,None,clock=lambda:100.)
    def run(duration):
        provider.duration=duration
        return monitor._inspect(admitted=True)[0]
    return dict(delayed=run(seconds),control=run(1.0))


def improvement_trials(stats):
    """Replay only non-sensitive measurements. Return tested alternatives, never actions."""
    trials={}
    if 'startup_peak' in stats:
        duration=stats['startup_peak']
        check=startup_trial(duration)
        if check==dict(delayed='slow',control='verified'):
            trials['startup']=[
                f'Isolated startup test: the readiness check rejected a simulated {duration:g} s model reply '
                'and verified a 1 s control. This does not identify the cause of the original delay.',
                'Compare readiness and first-request stage timings at the next natural startup. '
                'Risk: the delay may not recur.',
                'Trial a readiness notice while verification is pending. Risk: an extra notice may be distracting.']
        else:
            trials['startup']=['Startup simulation did not verify the expected readiness behaviour.',
                               'Investigate the readiness check first. Risk: a slow model could appear ready.']
    if peak:=stats.get('peak'):
        for stage,label in [('queue','queue wait'),('model','model processing'),('reads','source reads')]:
            if peak[stage]<1:continue
            # Change only one observed duration, never sum overlapping stages.
            projected=max(0.,peak['total']-peak[stage]/2)
            trials[stage]=[
                f'Isolated estimate: halving {label} ({peak[stage]:g} s) alone would give about '
                f'{projected:.2f} s if other times stayed fixed. Stages may overlap.',
                f'Benchmark shorter {label} with synthetic requests. Risk: other stages may still dominate.',
                f'Compare {label} under idle and concurrent load. Risk: lab load may differ from real use.']
    if stats['failed'] or stats['reported']:
        # Check that repeated signals survive while diagnostic traffic stays excluded.
        control=AssistantPerformance(lambda:10)
        for _ in range(2):
            control.record('trial',9,'unavailable',{})
            control.record('trial',9,'success',dict(correction=True))
        control.record('trial',9,'unavailable',dict(review=True))
        control.record('other',9,'success',dict(correction=True))
        result=control.evaluation('trial')
        if (result['requests'],result['failed'],result['correction'])==(4,2,2):
            test=('Isolated counter test: two simulated failures and two corrections counted. '
                  'A review and another user were excluded. The original requests were not replayed.')
            if stats['failed']:
                trials['failures']=[test,
                    'Rehearse failures with synthetic inputs before changing retries. Risk: retries can repeat actions.',
                    'Compare failure categories on the next occurrence. Risk: rare faults may take time to repeat.']
            if stats['reported']:
                trials['reports']=[test,
                    'Review a redacted example before changing behaviour. Risk: missing context can mislead.']
    if stats['correction']:
        from jarvis.assistant_qualifications import memory_replacement_proven
        def proof(status,operation):
            return memory_replacement_proven([dict(status=status,effect='memory_saved',result=dict(operation=operation))])
        if (proof('confirmed','replaced_selected_record') and not proof('uncertain','replaced_selected_record')
                and not proof('confirmed','saved_detail')):
            trials['memory_corrections']=[
                'Isolated receipt test: only a definite replacement qualifies. An uncertain result or a new entry '
                'does not. The original memory was not replayed.',
                'Test a synthetic correction and fresh recall. Risk: a correction may simply reflect a changed preference.',
                'Compare the selected record with a synthetic duplicate. Risk: similar facts can concern different people.']
    return trials


class RequestTiming:
    def __init__(self,clock=time.monotonic):self.clock=clock;self.samples=deque(maxlen=100)
    def record(self,started,status):
        elapsed=self.clock()-started
        if not math.isfinite(elapsed) or elapsed<0:return None
        seconds=round(min(elapsed,3600),3)
        status=status if status in ('success','unavailable','forbidden','clarification_required','cancelled','error') else 'other'
        self.samples.append((seconds,status));return round(seconds*1000)
    def project(self):
        values=sorted(s for s,_ in self.samples)
        def percentile(p):return values[max(0,math.ceil(len(values)*p)-1)] if values else None
        return {'scope':'Server text processing; excludes microphone, speech and network playback',
                'sample_count':len(values),'last_seconds':self.samples[-1][0] if values else None,
                'median_seconds':percentile(.5),'p95_seconds':percentile(.95),
                'slow_requests':sum(s>=12 for s,_ in self.samples),
                'unavailable_requests':sum(status in ('unavailable','error') for _,status in self.samples),
                'retention':'Last 100 requests in memory; resets when Jarvis restarts'}
