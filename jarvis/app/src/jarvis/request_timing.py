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

class AssistantPerformance:
    """Last 100 completed jobs in RAM, partitioned by the coordinator's access digest."""
    def __init__(self,clock=time.monotonic):
        self.clock=clock
        self.samples=deque(maxlen=100)

    def record(self,scope,started,status,stages):
        if status in ('cancelled','forbidden') or stages.get('probe'):return
        now=self.clock()
        elapsed=now-started
        if not math.isfinite(elapsed) or elapsed<0:return
        # Copy only fixed counters. Neither job objects nor tool results belong here.
        self.samples.append((now,scope,dict(
            total=elapsed,failed=status not in ('success','clarification_required'),
            queue=stages.get('queue',0.),model=stages.get('model',0.),reads=stages.get('reads',0.),
            overhead=stages.get('overhead',0.),server=stages.get('server',0.),
            model_error=bool(stages.get('model_error')),source_error=bool(stages.get('source_error')),
            home_failed=bool(stages.get('home_failed')),home_recovered=bool(stages.get('home_recovered')))))

    def summary(self,scope):
        now=self.clock()
        while self.samples and now-self.samples[0][0]>=86400:self.samples.popleft()
        jobs=[row for _,owner,row in self.samples if owner==scope]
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
