"""Lifecycle, explanation, feedback, and action routing for suggestions."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from jarvis.models.home_assistant_gateway import HomeAssistantActionProposal
from jarvis.models.proactive import (
    ProactiveCandidate,
    ProactiveSuggestion,
    ProactiveSuggestionStatus,
)


class ProactiveAssistanceManager:
    RATE_LIMITS={'standard':(25,0.30),'significant':(50,0.75)}

    def rate_limits(self,mode=None):
        if mode is None:mode=self._store.rate_preference()[0] if self._store is not None else 'standard'
        percent,minimum=self.RATE_LIMITS[mode]
        return dict(mode=mode,minimum_percent=percent,minimum_NOK_per_kWh=minimum)

    def rate_review(self,mode):
        limits=self.rate_limits(mode)
        return (f"Shared household electricity suggestions — {mode}. Require a one-hour average rate drop of "
                f"at least {limits['minimum_percent']}% and {limits['minimum_NOK_per_kWh']:.2f} NOK/kWh. "
                "No device changes.")

    def __init__(self, store, policy, detector, action_gateway=None, clock=None):
        self._store = store
        self.policy = policy
        self._detector = detector
        self._gateway = action_gateway
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._current_by_conversation: dict[str, str] = {}
        self._verified_low = set()
        self._lighting = None
        self._window_samples = {}
        from jarvis.request_timing import NodeMonitor
        self.node_monitor=NodeMonitor()
        self._node_pending=None
        self._window_until = {}
        self._cooling_home = None
        self._room_detail={}
        self._advice = {}
        self._review_pins={}
        self._evening_notice=None
        self._import_cache = None
        self._notices = {}
        self._night_report = None
        self._retry_after = datetime.min.replace(tzinfo=timezone.utc)
        self._last_scan = None

    def set_action_gateway(self, gateway) -> None:
        self._gateway = gateway

    def window_samples(self,home,allowed,states,now,*,closed=False):
        """Pair a window in the requested state with one fresh reading in its registered room."""
        from math import isfinite
        from datetime import timezone
        states=[r for r in states if isinstance(r,dict) and r.get('entity_id') in allowed]
        facts,_=home.household_check(states,allowed,now,'home_overview')
        if facts['partial'] or any(status.endswith('sensor active') for _,status in facts['exceptions']):
            return {}
        from jarvis.assistant_sources import SourceTools
        names=SourceTools.opening_rows(states)
        sensors=[r for r in states if (r.get('attributes') or {}).get('device_class')=='temperature'
                 or r['entity_id'] in names and r['attributes'].get('device_class') in ('window','opening')]
        raw={r['entity_id']:r for r in sensors}
        if len(raw)!=len(sensors):return {}
        entities=home._assembler.assemble(sensors,captured_at=now).entities
        samples={}
        for w in entities:
            if (w.domain!='binary_sensor' or w.entity_id not in names or not w.area_id or w.state!=('off' if closed else 'on')
                    or sum(v.casefold()==w.friendly_name.casefold() for v in names.values())!=1
                    or not w.friendly_name or len(w.friendly_name)>64 or not all(c.isalnum() or c in " .-'()" for c in w.friendly_name)):
                continue
            matches=[e for e in entities if e.area_id==w.area_id and SourceTools.room_temperature_sensor(e)]
            if len(matches)!=1:continue
            sensor=matches[0]
            try:
                opened=datetime.fromisoformat(raw[w.entity_id]['last_changed'])
                updated=datetime.fromisoformat(raw[sensor.entity_id]['last_updated'])
                level=float(sensor.state)
            except (KeyError,ValueError,TypeError):
                continue
            if not opened.tzinfo or not updated.tzinfo or not isfinite(level):continue
            if sensor.attributes.get('unit_of_measurement')=='°F':level=(level-32)*5/9
            elif sensor.attributes.get('unit_of_measurement')!='°C':continue
            instant=now.astimezone(timezone.utc)
            if not (0<=level<=45 and opened<=instant and instant-timedelta(minutes=10)<=updated<=instant):
                continue
            samples[w.entity_id]=(w.area_id,w.friendly_name,sensor.entity_id,opened,instant,updated,round(level,2))
        return samples

    def _cooling_options(self,container,rows,allowed,now):
        """Retain still-valid notices and compare drops without deciding which to send."""
        previous=self._window_samples
        self._cooling_home=container
        current=self.window_samples(container.situational_intelligence,allowed,rows,now)
        self._window_samples=current
        offers={}
        for key,sample in sorted(current.items(),key=lambda entry:entry[1][-1]):
            old=previous.get(key)
            if not old or old[:4]!=sample[:4]:continue
            subject='cooling-window:'+key
            if self._store.is_suppressed(subject) or self._store.is_suppressed('insight:'+key):continue
            identifier=hashlib.sha256(subject.encode()).hexdigest()[:24]
            record=self._store.get(identifier)
            elapsed=(sample[4]-old[4]).total_seconds()
            if not 180<=elapsed<=1200 or sample[-1]>20:continue
            if record and (record.created_at>=sample[3] or record.expires_at>now):
                if (record.expires_at>now and record.status in {ProactiveSuggestionStatus.PENDING,ProactiveSuggestionStatus.SNOOZED}
                        and record.created_at>=sample[3] and tuple(record.source_ids)==(key,sample[2])
                        and sample[5]>=old[5] and sample[-1]<=old[-1] and record.message.startswith(sample[1]+' — ')):
                    self._window_until[subject]=now+timedelta(seconds=self.policy.scan_interval_seconds)
                continue
            if old[5]<sample[3] or sample[5]<=old[5] or round(old[-1]-sample[-1],2)<1:continue
            if len(offers)>=4:continue
            contact=next(r for r in rows if r['entity_id']==key)
            facts=dict(earlier_C=old[-1],current_C=sample[-1],minutes_apart=round(elapsed/60))
            facts['window_open' if self.window_sensor(contact,sample[1]) else 'opening_open']=True
            summary=f'{sample[1]} — open. Room temperature fell from {old[-1]:g} to {sample[-1]:g} °C.'
            offers['cooling_'+str(len(offers)+1)]=((key,sample[2]),sample[3],facts,summary,
                'The contact reported open across two temperature readings in the same room.')
        return offers

    def _heating_review(self,reader,rows,now):
        """One opportunity after a delivered cooling warning and sustained closure."""
        allowed=self._permitted(reader.container,now)
        parents={r.source_ids[0]:r for r in self._store.list_records()
                 if r.subject.startswith('cooling-window:') and r.status is ProactiveSuggestionStatus.PENDING
                 and 'notification' in r.delivered_channels and r.expires_at>now and r.source_ids
                 and set(r.source_ids)<=allowed and not self._store.is_suppressed(r.subject)}
        if not parents:return
        home=reader.container.situational_intelligence
        samples=self.window_samples(home,allowed,rows,now,closed=True)
        entities=home._assembler.assemble(rows,captured_at=now).entities
        by_id={r['entity_id']:r for r in rows}
        for key,r in parents.items():
            sample=samples.get(key)
            if not sample or self._store.is_suppressed('insight:'+key) or self._signature(repr(sample[:3]))!=r.metadata.get('pair'):continue
            area,name,sensor,closed,_,measured,temp=sample
            if (r.updated_at>=closed or not timedelta(minutes=30)<=now-closed<timedelta(minutes=55)
                    or measured<closed+timedelta(minutes=25) or temp>19):continue
            controls=[e for e in entities if e.area_id==area and e.domain=='climate']
            if not controls and temp<=18:
                return ((key,sensor),closed,dict(closed_at_least_minutes=30,room_C=temp),
                        f'{name} — closed for at least 30 minutes. Room temperature now {temp:g} °C.',
                        'The sensor still reports a cool room after closure. The cause is unknown.')
            if len(controls)!=1:continue
            heat=controls[0]
            attrs=heat.attributes
            row=by_id[heat.entity_id]
            stamp=reader.instant(row.get('last_reported') or row.get('last_updated'))
            target=reader.degrees(attrs.get('temperature'))
            air=reader.degrees(attrs.get('current_temperature'))
            if (not stamp or not timedelta(0)<=now-stamp<=timedelta(minutes=10) or heat.state!='heat'
                    or attrs.get('temperature_unit',attrs.get('unit_of_measurement'))!='°C'
                    or attrs.get('hvac_action')!='idle' or air is None or abs(air-temp)>1
                    or target is None or target-max(temp,air)<2):continue
            return ((key,sensor,heat.entity_id),closed,
                    dict(closed_at_least_minutes=30,room_C=temp,heating_target_C=target,heating_idle=True),
                    f'{name} — closed for at least 30 minutes. Room {temp:g} °C, heating set to {target:g} °C and idle.',
                    'After the cooling notice the contact reported closed. Two room readings remain below the heating target.')

    def _permitted(self,container,now,*,stopping=False,explicit=False):
        home=getattr(container,'situational_intelligence',None)
        guard=getattr(container,'stewardship',None)
        if (not self.policy.enabled or not home or not home.policy.enabled or not guard
                or not guard.policy.enabled or not stopping and not explicit and self.policy.is_quiet(now)):return frozenset()
        mode=guard.current_mode(now)
        if mode and mode.name!='home' and not stopping:return frozenset()
        return frozenset(container.proactive_allowed_entities).difference(mode.excluded_entities if mode else ())

    @staticmethod
    def _routine_enabled(container):
        routines=getattr(container,'contextual_routines',None)
        return bool(routines and routines.policy.enabled)

    @staticmethod
    def _learning(container):
        owner=getattr(container,'companion',None)
        adaptive=getattr(container,'adaptive_preferences',None)
        return bool(ProactiveAssistanceManager._routine_enabled(container) and owner
                    and owner.policy.data.get('automatic_learning') and adaptive and adaptive.policy.enabled
                    and 'routine' not in adaptive._disabled_categories)

    def _appliance_context(self,reader,rows,now):
        """No named people. A fresh activity sensor must be in the appliance's registered area."""
        import re
        machines=[r for r in rows if r['entity_id'].startswith('binary_sensor.')
                  and r.get('attributes',{}).get('device_class')=='running'
                  and re.search(r'dishwasher|oppvaskmaskin',r['entity_id']+' '+str(r['attributes'].get('friendly_name','')),re.I)]
        if not machines:return None  # Generic tariff comparison only
        if len(machines)!=1 or not self._learning(reader.container):return ()
        machine=machines[0]
        def fresh(row):
            stamp=reader.instant(row.get('last_reported') or row.get('last_updated'))
            return stamp and timedelta(0)<=now-stamp<=timedelta(minutes=10)
        if machine.get('state')!='off' or not fresh(machine):return ()
        entities=reader.container.situational_intelligence._assembler.assemble(rows,captured_at=now).entities
        key=machine['entity_id']
        area=next((e.area_id for e in entities if e.entity_id==key),None)
        if not area:return ()
        raw={r['entity_id']:r for r in rows}
        for e in entities:
            if (e.area_id==area and e.domain=='binary_sensor' and e.device_class in ('motion','occupancy')
                    and e.state=='on' and fresh(raw[e.entity_id])):return (key,e.entity_id)
        return ()

    def _import_key(self,reader,rows,now):
        from jarvis.assistant_sources import ZONE
        if not self._learning(reader.container) or not self.policy.notification_enabled:return
        meters=reader.import_meters(rows)
        if len(meters)!=1:return
        key=meters[0]
        if self._store.is_suppressed('insight:'+key):return
        meter=next(r for r in rows if r['entity_id']==key)
        end=now.astimezone(ZONE).replace(minute=0,second=0,microsecond=0).astimezone(timezone.utc)
        stamp=reader.instant(meter.get('last_changed'))
        if not (stamp and end<stamp<=end+timedelta(minutes=4)<=now):return
        try:value=float(meter.get('state'))
        except (ValueError,TypeError,OverflowError):return
        return key,end,value,stamp,self._permitted(reader.container,now)

    async def _import_review(self,reader,rows,now):
        import asyncio
        from jarvis.assistant_sources import ZONE
        identity=self._import_key(reader,rows,now)
        if not identity:
            self._import_cache=None
            return
        key,end,value,stamp,allowed=identity
        if key not in allowed:return
        # Keep only one completed interval in memory, scoped to current access.
        if not self._import_cache or self._import_cache[0]!=identity:
            sample=await asyncio.wait_for(reader.hourly_import(key,end),2)
            if not sample or sample[1]!=value or abs(stamp-sample[3])>timedelta(seconds=2):return
            used,_,start,stop,usual,peak,count=sample
            high=used>peak and used-usual>=max(1,usual*0.5)
            clues={}
            if high and self._import_key(reader,rows,self._clock())==identity:
                try:clues=await asyncio.wait_for(reader.import_context(rows,start,stop),1.5)
                except (OSError,TimeoutError,RuntimeError,ValueError,KeyError,TypeError,AttributeError,OverflowError):pass
            self._import_cache=(identity,used,usual,count,high,clues)
        _,used,usual,count,high,clues=self._import_cache
        if not set(clues.values())<={r['entity_id'] for r in rows}:return
        parent=self._store.get(self._signature('insight:'+key)[:24])
        token=self._signature(str(end))
        if parent and parent.expires_at>now and parent.metadata.get('episode')!=token:
            if (high or parent.metadata.get('kind')!='high_import'
                    or parent.status is not ProactiveSuggestionStatus.PENDING
                    or 'notification' not in parent.delivered_channels
                    or not set(parent.source_ids)<=allowed
                    or not timedelta(0)<end-parent.created_at<=timedelta(hours=4)):return
        elif not high and (not parent or parent.expires_at<=now or parent.metadata.get('episode')!=token
                           or parent.metadata.get('kind')!='normal_import'):return
        if not high and abs(used-usual)>max(0.25,usual*0.2):return
        period=f'{(end-timedelta(hours=1)).astimezone(ZONE):%H:%M}–{end.astimezone(ZONE):%H:%M}'
        summary=('Unusually high electricity import' if high else 'Electricity import is back in the usual range for this hour')
        summary+=f' — {period}, about {used:.2f} kWh versus a median of {usual:.2f} kWh across {count} recent days.'
        signals=dict(hour_kWh=used,same_hour_median_kWh=usual,days=count,**dict.fromkeys(clues,True))
        reason=('Electricity import was unusually high compared with the same hour on recent days. '
                if high else 'After an earlier alert, electricity import returned to the usual range for that hour. ')
        reason+='The meter cannot identify the cause.'
        kind='high_import' if high else 'normal_import'
        return kind,((key,*clues.values()),end,signals,summary,reason)

    async def _opportunities(self,reader,rows,now,*,tariff=None):
        """Bounded evidence only. The assistant chooses among supported suggestions."""
        import asyncio
        from jarvis.assistant_sources import ZONE
        names=reader.opening_rows(rows)
        contacts={}
        closed=[]
        for row in rows:
            key=row['entity_id']
            if not (key in names and key.startswith('binary_sensor.') and row.get('state') in ('on','off')
                    and (row.get('attributes') or {}).get('device_class') in ('window','opening')
                    and list(names.values()).count(names[key])==1 and 'cooling-window:'+key not in self._window_until
                    and not self._store.is_suppressed('insight:'+key)):continue
            start=reader.instant(row.get('last_changed'))
            if row['state']=='off':
                if start and start<=now and self._routine_enabled(reader.container):closed.append(key)
                continue
            if start and timedelta(minutes=10)<=now-start<=timedelta(hours=24):
                contacts[key]=start
        long_open=[k for k,t in contacts.items() if now-t>=timedelta(minutes=90)]
        async def bounded(coro):
            try:return await asyncio.wait_for(coro,2)
            except (TimeoutError,OSError,RuntimeError,AttributeError,ValueError,TypeError,KeyError,OverflowError):return None
        local=now.astimezone(ZONE)
        baseline,rain,prices=await asyncio.gather(
            bounded(reader.closed_at_this_hour(long_open,local)),
            bounded(reader.rain_ahead(rows,local)) if contacts or closed else asyncio.sleep(0),
            bounded(reader.energy_prices(rows,local,compare=True)))
        options={}
        # HA withdraws stale notices on the next scan. Allow time for both
        # reviews and delivery before a recommended start or forecast hour.
        next_review=now.astimezone(timezone.utc)+timedelta(seconds=self.policy.scan_interval_seconds+120)
        for key,opened in sorted(contacts.items(),key=lambda item:item[1]):
            minutes=int((now-opened).total_seconds()//60)
            if key in (baseline or ()):
                options.setdefault('unusual',((key,),opened,
                    dict(open_minutes=minutes,previous_days_closed_this_hour=3),
                    f'{names[key]} — reported open for at least {minutes} minutes. '
                    'It was closed this hour on the previous three days.',
                    'The same contact was closed during this local hour on three consecutive days.'))
            if rain and rain[1]>next_review and not self._store.is_suppressed('insight:'+rain[0]):
                weather,at=rain
                options.setdefault('rain',((key,weather),opened,
                    dict(open_minutes=minutes,rain_forecast_in_minutes=int((at-now).total_seconds()//60)),
                    f'{names[key]} — reported open. Rain forecast for {at.astimezone(ZONE):%H:%M}.',
                    'Rain is forecast soon. The contact does not establish exposure to rain.'))
        if closed and rain and rain[1]>next_review and 'rain' not in options:
            weather,at=rain
            hour=at.astimezone(ZONE)
            if not (hour.minute or hour.second or hour.microsecond or self.policy.is_quiet(hour)):
                repeated=await bounded(reader.opened_at_this_hour(closed,hour))
                if repeated:
                    key=sorted(repeated)[0]
                    options['routine']=((key,weather),local.date(),
                        dict(previous_days_opened_this_hour=3,currently_closed=True,
                             rain_forecast_in_minutes=int((at-now).total_seconds()//60)),
                        f'{names[key]} — opened during the {hour:%H:%M} hour on each of the past three days. '
                        f'Rain forecast for {hour:%H:%M}.',
                        'Rain was forecast for the hour when the contact opened on each of the previous three days.')
        if prices and tariff is not None and 'source' in prices:
            tariff.update(source=prices['source'],current_NOK_per_kWh=prices['current_NOK_per_kWh'])
        if prices and 'best_hour_start' in prices:
            start=prices['best_hour_start']
            earlier=prices['first_hour_start']
            first=prices['first_hour_mean']
            best=prices['cheapest_remaining_hour_today']['mean_NOK_per_kWh']
            limits=self.rate_limits()
            from decimal import Decimal
            drop=Decimal(str(first))-Decimal(str(best))
            if (earlier>next_review and timedelta(minutes=60)<=start-earlier<=timedelta(hours=6)
                    and drop>=max(Decimal(str(limits['minimum_NOK_per_kWh'])),abs(Decimal(str(first)))*limits['minimum_percent']/100)
                    and not self.policy.is_quiet(start) and not self.policy.is_quiet(start+timedelta(minutes=59))):
                # Share only comparisons that met the same full-precision household threshold.
                if tariff is not None and not self.policy.is_quiet(earlier):tariff.update(prices)
                first,best=round(first,3),round(best,3)
                options['electricity']=((prices['source'],),local.date(),
                    dict(first_hour_NOK_kWh=first,later_hour_NOK_kWh=best,wait_minutes=int((start-earlier).total_seconds()//60)),
                    f'One-hour electricity averages today — {earlier.astimezone(ZONE):%H:%M}: {first:g} vs '
                    f'{start.astimezone(ZONE):%H:%M}: {best:g} NOK/kWh.',
                    'The later hour has a lower average rate. Actual cost depends on usage.')
                devices=self._appliance_context(reader,rows,now)
                if devices is None and self._learning(reader.container) and not self.policy.is_quiet(earlier):
                    meters=reader.import_meters(rows)
                    if (len(meters)==1 and not self.paused(reader.container,'electricity',prices['source'])
                            and not self._store.is_suppressed('insight:'+prices['source'])
                            and await bounded(reader.recurring_load(meters[0],earlier))):
                        ids,episode,signals,summary,reason=options['electricity']
                        signals.update(repeated_household_import_days=3,individual_devices_unknown=True)
                        options['electricity']=(ids+tuple(meters),episode,signals,
                            summary+' Household use was about 1 kWh or more in the earlier slot on each of the last three days.',
                            reason+' Repeated household usage does not identify an appliance.')
                if devices is not None:
                    ids,episode,signals,summary,reason=options.pop('electricity')
                    if devices and not self.policy.is_quiet(earlier):
                        repeated=await bounded(reader._contact_history([devices[0]],earlier,opened=True,exact_start=True))
                        if repeated and devices[0] in repeated:
                            signals.update(dishwasher_starts_last_three_days=3,currently_idle=True,area_activity=True)
                            options['electricity']=(ids+devices,episode,signals,
                                summary+' The dishwasher started in the earlier time slot on each of the last three days.',
                                reason+' The timing is a pattern, not a scheduled start.')
        return options

    def rating_topic(self,container,kind,key):
        owner=getattr(container,'companion',None)
        adaptive=getattr(container,'adaptive_preferences',None)
        if (kind in ('electricity','routine') and owner and owner.policy.data.get('automatic_learning')
                and adaptive and adaptive.policy.enabled and 'routine' not in adaptive._disabled_categories):
            return self._signature(kind+':'+key)

    def paused(self,container,kind,key):
        # The household confirmed this pause. A later learning opt-out must
        # prevent new observations without cancelling that instruction.
        if kind not in ('electricity','routine'):return False
        topic=self._signature(kind+':'+key)
        now=self._clock().timestamp()
        return self._store.ratings(topic,now)[2]>now

    def rating_preview(self,container,token,useful):
        from jarvis.assistant_sources import ZONE
        records=self.recent_notices(container)
        if set(records)!={token}:return
        r=records[token]
        kind=r.metadata['kind']
        if kind=='evening':
            area,name,*_=self._evening_notice[0]
            binding=self.night_binding(r.source_ids[0],self.night_label(area,name))
            if not self._store.evening_unrated(token,binding):return
            change=dict(evening_token=token,binding=binding,useful=useful)
            return change,(f"Shared evening heating suggestion for {name} — mark as "
                           f"{'useful' if useful else 'unhelpful'} for future advice. "
                           "Keep feedback for up to 30 days from delivery. No device changes.")
        if kind in ('cooling','unusual','rain','high_import'):
            if (not self._shared_advice(container) or kind=='cooling' and 'temperature' in container.adaptive_preferences._disabled_categories
                    or not self._store.feedback_available(token)):return
            subject={'cooling':'room cooling','rain':'rain','unusual':'opening','high_import':'electricity import'}[kind]
            return (dict(advice_token=token,useful=useful),
                    f"Shared {subject} advice — mark as {'useful' if useful else 'unhelpful'} for future suggestions. "
                    "Keep feedback up to 30 days from delivery. No device changes.")
        topic=self.rating_topic(container,kind,r.source_ids[0])
        if not topic:return
        now=self._clock()
        previous,days,until=self._store.ratings(topic,now.timestamp())
        if previous==token:return
        today=now.astimezone(ZONE).date().toordinal()
        days=[] if useful else sorted({d for d in days if today-30<d<=today}|{today})
        pause=len(days)>=3
        change=dict(topic=topic,notice=token,days=[] if pause else days,pause=pause,previous=previous)
        subject='electricity price' if kind=='electricity' else 'routine opening'
        effect=('Reset the unhelpful count.' if useful else
                'Pause matching suggestions for 7 days.' if pause else
                f'{len(days)} of 3 days. Three unhelpful days in 30 pause matching suggestions for 7 days.')
        return change,(f"Shared {subject} suggestion — mark as {'useful' if useful else 'unhelpful'}. "
                      f"{effect} No changes to warnings or device settings.")

    @staticmethod
    def window_sensor(row,name):
        import re
        kind=row['attributes'].get('device_class')
        return kind=='window' or kind=='opening' and bool(re.search(r'\b(window|vindu\w*)\b',name,re.I))

    def night_watch(self,*,delivered=False):
        if not self._store:return
        return max((r for r in self._store.list_records() if r.metadata.get('kind')=='overnight'
                     and r.status is ProactiveSuggestionStatus.PENDING and r.expires_at>self._clock()
                     and (delivered or 'notification' not in r.delivered_channels)),key=lambda r:r.created_at,default=None)

    @staticmethod
    def night_label(area,name):
        return ProactiveAssistanceManager._signature(repr((area,name)))

    def night_binding(self,key,label):
        return self._signature(repr((key,label)))

    def night_scope(self,area):
        # Controls follow the HA area ID or aggregate import, even after a sensor swap.
        # Results stay pinned to the original source and exact area label.
        return self._signature(repr(('overnight',area)))

    def night_learning_allowed(self,container,key,at,area):
        return (self._store is not None and self._learning(container) and key in self._permitted(container,at)
                and not any(self._store.is_suppressed('insight:'+key+suffix) for suffix in ('',':overnight'))
                and not self.paused(container,'electricity',key)
                and not any(self._store.night_control(self.night_scope(area),at.timestamp())))

    def previous_nights(self,key,area,name,at):
        from jarvis.assistant_sources import ZONE
        binding=self.night_binding(key,self.night_label(area,name))
        if any(self._store.night_control(self.night_scope(area),at.timestamp())):return
        saved=self._store.night_result(binding,at.timestamp())
        if not saved:return
        direction,limit,adjustment,before,after,end=saved
        if (direction=='import')!=(area is None):return
        return dict(direction=direction,limit=limit,last=datetime.fromtimestamp(end,ZONE).date(),
                    result=dict(adjustment=adjustment,before=before,after=after))

    def review_night(self,reader,rows,request):
        from jarvis.assistant_sources import ZONE
        now=self._clock()
        allowed=self._permitted(reader.container,now,stopping=True)
        current=self.night_watch()
        ref=request['reference'].strip()
        if request['value']=='stop_comparison':
            if (not current or not current.metadata.get('comparison')
                    or not set(current.source_ids)<=allowed):return
            meta=current.metadata
            if meta['direction']=='import':
                topic='electricity import'
            else:
                names=reader.container.situational_intelligence._assembler._area_names
                topic=next((v for k,v in names.items() if self.night_label(k,v)==meta['label']),None)
                if not topic:return
            unit='kWh' if meta['direction']=='import' else '°C'
            relation='below' if meta['direction']=='below' else 'above'
            return (dict(overnight='stop',comparison=True,previous=current.created_at.isoformat()),
                    f'Stop the shared three-night {topic} comparison '
                    f"({relation} {meta['limit']:g} {unit}). No device changes.")
        if not ref and request['value']!='compare_import':return
        if request['value']=='stop_overnight':
            if current and current.metadata.get('comparison'):return
            if not current or current.source_ids[0] not in allowed:return
            areas=reader.container.situational_intelligence._assembler._area_names
            for area,name in areas.items():
                if (self.night_label(area,name)==current.metadata['label']
                        and ref.casefold()==name.casefold()):
                    return dict(overnight='stop',previous=current.created_at.isoformat()),f'Stop the shared overnight temperature check for {name}.'
            return
        if current or not self.policy.notification_enabled:return
        permitted=[r for r in rows if r.get('entity_id') in allowed]
        comparison=request['value'].startswith('compare_')
        energy=request['value']=='compare_import'
        if energy:
            meters=reader.import_meters(permitted)
            if len(meters)!=1:return
            area,name,sources=None,'Electricity import',{'room':meters[0]}
        else:
            room=reader.night_room(permitted,now,ref)
            if not room:return
            area,name,sources=room
            if comparison:sources={'room':sources['room']}
        key=sources['room']
        if any(self._store.is_suppressed('insight:'+key+suffix) for suffix in ('',':overnight')):return
        row=next(r for r in permitted if r['entity_id']==key)
        value=row['attributes'].get('current_temperature') if key.startswith('climate.') else row['state']
        stamp=reader.instant(row.get('last_reported') or row.get('last_updated') or row.get('last_changed'))
        if (not stamp or not timedelta(0)<=now-stamp<=timedelta(hours=1)
                or row['state'] in ('unknown','unavailable') or not energy and reader.degrees(value) is None):return
        limit=float(request['limit'].replace(',','.'))
        direction=request['value'].split('_',1)[1]
        if not 0<limit<(500 if energy else 40) or direction not in ('above','below','import'):return
        local=now.astimezone(ZONE)
        if comparison:
            if not 7<=local.hour<22:return
            end=local.replace(hour=7,minute=5,second=0,microsecond=0)+timedelta(days=3)
            details=dict(overnight=direction,label=self.night_label(area,name),sources=sources,
                         limit=limit,end=end.astimezone(timezone.utc).isoformat(),comparison=True)
            retention=''
            change=request.get('adjustment')
            if change and change!='private' and self.night_learning_allowed(reader.container,key,now,area):
                if change not in (('appliance schedule','other') if energy else ('heating','window','other')):return
                details['adjustment']=change
                category=change if change!='other' else 'unspecified'
                retention=(f'Keep the {category} adjustment category, limit and verified counts locally for '
                           '30 days for shared briefings and advice. ')
            unit='kWh' if energy else '°C'
            relation='below' if direction=='below' else 'above'
            return details,(f'{name} — count nights {relation} {limit:g} {unit} from 22:00 to 07:00 Oslo time. '
                            f'Compare the last 3 nights with the next 3 relative to approval. '
                            f'An early change today may overlap the first period. '
                            f'One shared report after {end:%d %b %H:%M}. {retention}No device changes.')

        start=local.replace(hour=22,minute=0,second=0,microsecond=0)
        if local.hour<7:start-=timedelta(days=1)
        end=start+timedelta(hours=9)
        when=f'{start:%d %b %H:%M}' if local<start else 'approval'
        details=dict(overnight=direction,label=self.night_label(area,name),sources=sources,
                     limit=limit,end=end.astimezone(timezone.utc).isoformat())
        return details,(f'{name} — check recorded temperatures {direction} {limit:g} °C from {when} until '
                        f'{end:%d %b %H:%M} Oslo time. Review available window, heating and weather history. '
                        'One shared Home Assistant report after quiet hours. No device changes.')

    def update_night(self,overnight,*,previous=None,label=None,sources=None,limit=None,end=None,comparison=False,adjustment=None):
        from jarvis.models.proactive import ProactiveSuggestionKind
        now=self._clock()
        current=self.night_watch()
        if overnight=='stop':
            if not current or previous!=current.created_at.isoformat():return False
            self._store.delete(current.suggestion_id)
            self._advice.pop(current.subject,None)
            self._night_report=None
            return self._store.get(current.suggestion_id) is None
        until=datetime.fromisoformat(end)
        if current or not now<until or not self.policy.notification_enabled:return False
        subject='insight:'+sources['room']+':overnight'
        topic='three-night comparison' if comparison else 'overnight temperature check'
        candidate=ProactiveCandidate(ProactiveSuggestionKind.ATTENTION,subject,
            topic.capitalize()+'.',f'A shared {topic} was requested.',1.0,
            tuple(dict.fromkeys(sources.values())))
        if not self.policy.permits_candidate(candidate,suppressed=self._store.is_suppressed(subject)):return False
        record=replace(self._suggestion(candidate,None,now),expires_at=until+timedelta(hours=6),
            metadata=dict(kind='overnight',comparison=comparison,direction=overnight,label=label,sources=sources,
                          limit=limit,end=end,**({'adjustment':adjustment} if adjustment and comparison else {})))
        self._advice.pop(subject,None)
        self._night_report=None
        self._store.upsert(record)
        return self.night_watch()==record

    async def _check_night(self,reader,rows,now):
        record=self.night_watch(delivered=True)
        if not record or not self.policy.notification_enabled:
            self._night_report=None
            return
        meta=record.metadata
        end=datetime.fromisoformat(meta['end'])
        if now<end:return
        container=reader.container
        owner=container.companion
        sources=meta['sources']
        def authorized(at):
            return (self.policy.notification_enabled and self.night_watch(delivered=True)==record
                    and set(record.source_ids)<=self._permitted(container,at)
                    and not self._store.is_suppressed(record.subject)
                    and not self._store.is_suppressed('insight:'+sources['room']))
        if not authorized(now):return
        names=container.situational_intelligence._assembler._area_names
        energy=meta['direction']=='import'
        area=None if energy else next((k for k,v in names.items() if self.night_label(k,v)==meta['label']),None)
        name='Electricity import' if energy else names.get(area)
        if not name:return
        def verified_sources(items,at):
            if energy:
                return sources if reader.import_meters(items)==[sources['room']] else None
            room=reader.night_room(items,at,name)
            if (not room or self.night_label(*room[:2])!=meta['label']
                    or room[2].get('room')!=sources['room']):return
            return {k:v for k,v in sources.items() if room[2].get(k)==v}
        available_sources=verified_sources(rows,now)
        if not available_sources:return
        def valid(at):
            return authorized(at) and verified_sources(rows,at)==available_sources
        cache_key=(record.created_at,available_sources)
        if self._night_report and self._night_report[0]==cache_key:
            self._show_advice(record,container,now,self._night_report[1])
            return
        if 'notification' in record.delivered_channels:return
        # Defer the entire investigation while interactive work is active.
        if owner.foreground or owner.clock()-owner.last_activity<10:return
        outcome={}
        if meta.get('comparison'):
            summary=await self._comparison_summary(reader,record,name,end,owner,valid,outcome)
        else:
            summary=await self._night_summary(reader,record,name,end,owner,valid,available_sources,now)
        if not summary:return
        import asyncio
        if not valid(self._clock()):return
        latest=await asyncio.wait_for(container.home_assistant.get_states_isolated(),3)
        at=self._clock()
        allowed=self._permitted(container,at)
        current=[r for r in latest if r.get('entity_id') in allowed]
        if (valid(at) and verified_sources(current,at)==available_sources
                and not owner.foreground and timedelta(0)<=at-now<=timedelta(seconds=25)):
            if outcome and not self.night_learning_allowed(container,sources['room'],at,area):outcome.clear()
            self._night_report=(cache_key,summary,outcome,area)
            self._show_advice(record,container,at,summary)

    async def _comparison_summary(self,reader,record,name,end,owner,valid,outcome=None):
        from jarvis.assistant_single_day import coordinator_for
        from jarvis.assistant_sources import ZONE
        meta=record.metadata
        direction=meta['direction']
        limit=meta['limit']
        last=end.astimezone(ZONE).date()
        days=[last-timedelta(days=n) for n in range(5,-1,-1)]
        import asyncio
        try:
            series=await asyncio.wait_for(reader.night_series(record.source_ids[0],days,direction,limit,
                valid=lambda:valid(self._clock())),9)
        except TimeoutError:
            if self._clock()<record.expires_at-timedelta(minutes=30):return
            return f'{name} — history unavailable. I could not verify a before-and-after result.'
        if not valid(self._clock()):return
        relation='below' if direction=='below' else 'above'
        unit='kWh' if direction=='import' else '°C'
        heading=f'{name} — nights {relation} {limit:g} {unit} (22:00–07:00).'
        if None in series:
            return heading+' Incomplete readings. I cannot verify a change across all six nights.'
        before=sum(hit for hit,_ in series[:3])
        after=sum(hit for hit,_ in series[3:])
        counts=(f' Before approval (nights ending {days[0]:%d %b}–{days[2]:%d %b}) {before} of 3. '
                f'After approval ({days[3]:%d %b}–{days[5]:%d %b}) {after} of 3.')
        if not hasattr(owner,'coordinator'):owner.coordinator=coordinator_for(owner)
        coordinator=owner.coordinator
        def interpret():
            if not owner.background.slot.acquire(blocking=False):return
            try:
                if not owner.foreground and owner.clock()-owner.last_activity>=10:
                    return owner.provider.compare_nights(before=before,after=after)
            finally:owner.background.slot.release()
        if owner.foreground or coordinator.inferences or coordinator.inference_slots.locked():return
        try:line=await coordinator.inference(interpret)
        except (OSError,RuntimeError,TimeoutError,ValueError):
            if self._clock()<end+timedelta(minutes=30):return
            line='A change in frequency alone cannot establish cause.'
        if line:
            if outcome is not None and meta.get('adjustment'):
                outcome.update(before=before,after=after,end=end.timestamp())
            return heading+counts+' '+line

    async def _night_summary(self,reader,record,name,end,owner,valid,available_sources,now):
        from jarvis.assistant_sources import ZONE
        from jarvis.assistant_single_day import coordinator_for
        meta=record.metadata
        sources=meta['sources']
        start=max(record.created_at,(end.astimezone(ZONE)-timedelta(hours=9)).astimezone(timezone.utc))
        readings,gaps=await reader.night_readings(sources['room'],start,end)
        if not valid(self._clock()):return
        below=meta['direction']=='below'
        limit=meta['limit']
        summary=f"{name} — {start.astimezone(ZONE):%H:%M}–{end.astimezone(ZONE):%H:%M}."
        if readings is None:
            if now<record.expires_at-timedelta(minutes=30):return
            summary+=' The temperature history could not be retrieved.'
        elif not readings:
            summary+=' No reliable temperature readings were available.'
        else:
            stamp,temp=(min if below else max)(readings,key=lambda pair:pair[1])
            crossed=temp<limit if below else temp>limit
            extreme='Lowest' if below else 'Highest'
            summary+=f' {extreme} recorded temperature {temp:g} °C at {stamp.astimezone(ZONE):%H:%M}.'
            summary+=(' A reading was' if crossed else ' No reading was recorded')+f" {meta['direction']} {limit:g} °C."
            if gaps:summary+=' Coverage was incomplete.'
            available=tuple(role for role in available_sources if role!='room')
            if crossed and available:
                if not hasattr(owner,'coordinator'):owner.coordinator=coordinator_for(owner)
                coordinator=owner.coordinator
                facts=dict(direction=meta['direction'],threshold_C=limit,extreme_C=temp,available=available)
                def decide(**kwargs):
                    if not owner.background.slot.acquire(blocking=False):return
                    try:
                        if not owner.foreground and owner.clock()-owner.last_activity>=10:
                            return owner.provider.night_investigation(facts=facts,available=available,**kwargs)
                    finally:owner.background.slot.release()
                if owner.foreground or coordinator.inferences or coordinator.inference_slots.locked():return
                try:
                    selected=await coordinator.inference(decide)
                    if selected is None or not valid(self._clock()):return
                    clues=await reader.night_clues(available_sources,selected,start,stamp)
                    if not valid(self._clock()) or owner.foreground or coordinator.inference_slots.locked():return
                    line=await coordinator.inference(decide,observations=clues) if clues else None
                except (OSError,RuntimeError,TimeoutError,ValueError):
                    if now<end+timedelta(minutes=30):return
                    line=None
                summary+=' '+(line or 'The available readings do not establish a cause.')
        return summary

    def has_watch(self,container):
        allowed=self._permitted(container,self._clock(),stopping=True)
        return any(r.metadata.get('kind')=='watch' and r.source_ids and r.source_ids[0] in allowed
                   and self.watch(r.source_ids[0]) for r in self._store.list_records())

    def watch(self,key):
        subject='insight:'+key+':watch'
        row=self._store.get(self._signature(subject)[:24])
        if (row and row.subject==subject and row.metadata.get('kind')=='watch'
                and row.status is ProactiveSuggestionStatus.PENDING and row.expires_at>self._clock()
                and 'notification' not in row.delivered_channels):
            return row

    def update_watch(self,key,label,previous):
        from jarvis.models.proactive import ProactiveSuggestionKind
        current=self.watch(key)
        if previous:
            if not current or previous!=current.created_at.isoformat():return False
            self._store.delete(current.suggestion_id)
            self._advice.pop(current.subject,None)
            return True
        if current or not self.policy.notification_enabled:return False
        candidate=ProactiveCandidate(ProactiveSuggestionKind.ATTENTION,'insight:'+key+':watch',
            'Reported closed.','A shared check was requested until this contact reported closed.',1.0,(key,))
        if not self.policy.permits_candidate(candidate,suppressed=self._store.is_suppressed(candidate.subject)):return False
        now=self._clock().astimezone(timezone.utc)
        record=replace(self._suggestion(candidate,None,now),expires_at=now+timedelta(hours=24),
                       metadata={'kind':'watch','label':label})
        self._advice.pop(record.subject,None)
        self._store.upsert(record)
        return self.watch(key)==record

    async def _check_watches(self,reader,rows,now):
        """Only surface a closure after a second permitted read of the same opening."""
        container=reader.container
        if not self.policy.notification_enabled:return
        watches={r['entity_id']:w for r in rows if r.get('state')=='off'
                 and r['entity_id'].startswith('binary_sensor.') and (w:=self.watch(r['entity_id']))}
        if not watches:return
        import asyncio
        try:
            latest=await asyncio.wait_for(container.home_assistant.get_states_isolated(),3)
        except (OSError,RuntimeError,TimeoutError,ValueError,AttributeError,TypeError):
            return
        if not isinstance(latest,(list,tuple)) or not all(isinstance(r,dict) for r in latest):return
        at=self._clock()
        allowed=self._permitted(container,at)
        latest=[r for r in latest if r.get('entity_id') in allowed]
        names=reader.opening_rows(latest)
        for key,record in watches.items():
            name=names.get(key)
            if (not name or sum(n.casefold()==name.casefold() for n in names.values())!=1 or self._signature(name)!=record.metadata['label']
                    or self.watch(key)!=record or self._store.is_suppressed('insight:'+key)):continue
            matches=[r for r in latest if r['entity_id']==key]
            if len(matches)!=1 or matches[0].get('state')!='off' or not self.window_sensor(matches[0],name):continue
            stamp=reader.instant(matches[0].get('last_changed'))
            if stamp and record.created_at<=stamp<=at:
                self._show_advice(record,container,at,name+' —')

    def _track_evening(self,token,record,now):
        from jarvis.assistant_sources import ZONE
        area,name,limit,_,_=self._evening_notice[0]
        binding=self.night_binding(record.source_ids[0],self.night_label(area,name))
        due=now.astimezone(ZONE)+timedelta(minutes=45)
        # Late suggestions get a morning check, never an overnight interruption.
        if due.hour>=22:due=(due+timedelta(days=1)).replace(hour=7,minute=0,second=0,microsecond=0)
        self._store.begin_evening_check(token,binding,self.night_scope(area),now.timestamp(),
                                        due.timestamp(),limit,self._evening_initial)

    @staticmethod
    def _evening_temperature(reader,row):
        raw=row['attributes'].get('current_temperature') if row['entity_id'].startswith('climate.') else row['state']
        return reader.degrees(raw,precise=True)

    def _follow_evening(self,reader,rows,now):
        """Sample only the same unambiguous source on a later permitted home scan."""
        container=reader.container
        stamp=now.timestamp()
        due=self._store.due_evening_checks(stamp)
        if not due or not self._evening_learning(container,now):return
        topology=container.situational_intelligence._assembler
        snapshot=topology.assemble(rows,captured_at=now)
        indexed={r['entity_id']:r for r in rows}
        for name in topology._area_names.values():
            room=reader.night_room(rows,now,name,snapshot=snapshot)
            if not room or room[1]!=name:continue
            area,_,sources=room
            key=sources['room']
            binding=self.night_binding(key,self.night_label(area,name))
            if not self.night_learning_allowed(container,key,now,area):continue
            if self._store.is_suppressed('insight:'+key+':evening'):continue
            row=indexed[key]
            seen=reader.instant(row.get('last_reported') or row.get('last_updated'))
            if (not seen or not 0<=stamp-seen.timestamp()<=900
                    or row.get('state') in (None,'unavailable','unknown')):continue
            value=self._evening_temperature(reader,row)
            if value is None:continue
            for token,expected,start,limit in due:
                if expected==binding and start<=seen.timestamp():
                    self._store.finish_evening_check(token,stamp,value<limit)

    def _evening_enabled(self,container,now):
        from jarvis.assistant_sources import ZONE
        return 16<=now.astimezone(ZONE).hour<22 and self._evening_learning(container,now)

    def _evening_learning(self,container,now):
        from jarvis.household_speaker import shared_knowledge_enabled
        owner=getattr(container,'companion',None)
        return (self.policy.notification_enabled
                and owner and owner.policy.data.get('enabled')
                and owner.policy.data.get('conversation_mode')=='qwen_assistant'
                and self._learning(container) and 'temperature' not in container.adaptive_preferences._disabled_categories
                and shared_knowledge_enabled(owner.profile._data) and not self.night_watch()
                and bool(self._permitted(container,now)))

    def _evening_basis(self,container,area,name,key,now):
        """Only shared evidence. Never infer a household preference from a person's record."""
        if not self.night_learning_allowed(container,key,now,area):return
        preferences=container.adaptive_preferences
        names=container.situational_intelligence._assembler._area_names
        if names.get(area)!=name:return
        slug=preferences._scope(name)
        if not slug or sum(preferences._scope(n)==slug for n in names.values() if n)!=1:return
        previous=self.previous_nights(key,area,name,now)
        for period in ('__night','__evening',''):
            scope='household__'+slug+period
            item=preferences.store.get_by_key('temperature.'+scope)
            if (item and item.status=='approved' and item.category=='temperature' and item.scope==scope
                    and not any(item.context.get(k) for k in ('person','person_id','speaker','user_id'))):
                return ('shared preference',float(item.value),previous)
        if previous and previous['direction']=='below':
            return ('shared comparison limit',previous['limit'],previous)
        return ('thermostat target',None,None)

    def _evening_rooms(self,reader,rows,now):
        container=reader.container
        if not self._evening_enabled(container,now):return {}
        topology=container.situational_intelligence._assembler
        snapshot=topology.assemble(rows,captured_at=now)
        indexed={r['entity_id']:r for r in rows}
        rooms={}
        for name in topology._area_names.values():
            room=reader.night_room(rows,now,name,snapshot=snapshot)
            if not room or room[1]!=name:continue
            area,_,sources=room
            key=sources['room']
            if 'weather' not in sources or self._store.is_suppressed('insight:'+key+':evening'):continue
            basis=self._evening_basis(container,area,name,key,now)
            if not basis:continue
            label,limit,previous=basis
            if limit is None:
                heat=indexed.get(sources.get('heating'))
                if not heat or heat['state']!='heat':continue
                limit=reader.degrees(heat['attributes'].get('temperature'),precise=True)
            if limit is None or not 16<=limit<=23:continue
            windows=tuple(sorted(e.entity_id for e in snapshot.entities if e.area_id==area
                          and e.domain=='binary_sensor' and e.attributes.get('device_class')=='window'))
            if any(indexed[k]['state']!='off' for k in windows):continue
            rooms[key]=(area,name,limit,basis,tuple(dict.fromkeys((*sources.values(),*windows))))
        return rooms

    async def _evening_option(self,reader,rows,now,prices):
        """One room per scan. Measure first, then offer the decision to local Qwen."""
        from jarvis.assistant_sources import ZONE
        container=reader.container
        local=now.astimezone(ZONE)
        if not self._evening_enabled(container,now):return
        if any(r.metadata.get('kind')=='evening' and r.created_at.astimezone(ZONE).date()==local.date()
               for r in self._store.list_records()):return
        rooms=self._evening_rooms(reader,rows,now)
        delayed=self._store.evening_delays(now.timestamp())
        eligible=[k for k in rooms if self.night_scope(rooms[k][0]) not in delayed]
        if not eligible:return
        key=min(eligible,key=lambda k:(rooms[k][3][0]=='thermostat target',k))
        area,name,limit,basis,ids=rooms[key]
        self._store.delay_evening(self.night_scope(area),now.timestamp(),now.timestamp()+45*60)
        allowed=self._permitted(container,now)
        def valid():
            at=self._clock()
            return (allowed==self._permitted(container,at) and self._evening_enabled(container,at)
                    and not container.companion.foreground
                    and basis==self._evening_basis(container,area,name,key,at))
        rate=(prices or {}).get('source')
        if (not rate or rate not in allowed or self._store.is_suppressed('insight:'+rate)
                or self.paused(container,'electricity',rate)):prices={}
        facts,_=await reader.heating_outlook(rows,local,('below',name,limit),access=valid,passive_prices=prices)
        if (not valid() or facts.get('unavailable') or facts.get('advice_paused') or facts.get('window_not_closed')
                or basis[0]=='thermostat target' and facts.get('setpoint')!=limit):return
        if facts['below_last_five']<2 or facts['room_now']>limit+1.5:return
        if prices:ids=tuple(dict.fromkeys((*ids,rate)))
        summary=(f"{name} now {facts['room_now']:g} °C. Below the {basis[0]} of {limit:g} °C on "
                 f"{facts['below_last_five']} of 5 nights. Forecast outdoor low {facts['outside_low']:g} °C.")
        signals={k:v for k,v in facts.items() if k not in ('subject','local_time','cheaper_at','cheaper_price')}
        prior_checks=self._store.evening_results(self.night_binding(key,self.night_label(area,name)),now.timestamp(),limit)
        if prior_checks:signals['followups']=prior_checks
        signals['basis']=basis[0]
        signals['room_above_limit_C']=round(facts['room_now']-limit,2)
        signals['forecast_low_above_limit_C']=round(facts['outside_low']-limit,2)
        if prior:=facts.get('previous'):
            summary+=(f" Last {prior['adjustment']} comparison, nights below the limit went from "
                      f"{prior['before']} of 3 to {prior['after']} of 3. Cause uncertain.")
        if prices:
            summary+=f" Current rate {facts['current_price']:g} NOK/kWh."
            if facts.get('cheaper_at') and 'first_hour_mean' in prices:
                first=prices['first_hour_start'].astimezone(ZONE).strftime('%H:%M')
                signals.update(cheaper_at=facts['cheaper_at'],cheaper_price=round(facts['cheaper_price'],3),
                               comparison_at=first,comparison_price=round(prices['first_hour_mean'],3))
                summary+=(f" Hourly averages at {first} and {facts['cheaper_at']} are "
                          f"{prices['first_hour_mean']:.3f} and {facts['cheaper_price']:.3f} NOK/kWh.")
        reason='The room was compared with five complete nights and the overnight outdoor forecast. No change was scheduled.'
        return (ids,local.date(),signals,summary,reason),(rooms[key],rate if prices else None)

    def _evening_valid(self,container,key,now,binding):
        if not binding or not self._evening_enabled(container,now):return False
        (area,name,_,basis,_),rate,revision=binding
        return (revision==self._store.rate_preference()[1]
                and not self._store.is_suppressed('insight:'+key+':evening')
                and (not rate or not self._store.is_suppressed('insight:'+rate)
                     and not self.paused(container,'electricity',rate))
                and basis==self._evening_basis(container,area,name,key,now))

    def _review_sources(self,reader,rows,now,*,explicit=False):
        """Rebind anonymous receipts to permitted entities before counting or learning."""
        if not self._shared_advice(reader.container):return {}
        allowed=self._permitted(reader.container,now,explicit=explicit)
        home=reader.container.situational_intelligence
        active={}
        for e in home._assembler.assemble(rows,captured_at=now).entities:
            key=e.entity_id
            if (key not in allowed or e.state in ('unknown','unavailable')
                    or self._store.is_suppressed('insight:'+key)
                    or self._store.is_suppressed('cooling-window:'+key)):continue
            active[key]=self._signature(repr((key,e.area_id,e.friendly_name,e.device_class)))
        return active

    def _home_history(self,reader,rows,now,*,sample=False,explicit=False):
        import json
        records=self._store.advice_history(now.timestamp())
        if not records:return []
        keys={v:k for k,v in self._review_sources(reader,rows,now,explicit=explicit).items()}
        raw={r['entity_id']:r for r in rows}
        history=[]
        for token,kind,encoded,stamp,result,rating in records:
            if kind=='cooling' and 'temperature' in reader.container.adaptive_preferences._disabled_categories:continue
            pins=json.loads(encoded)
            if not pins or not all(pin in keys for pin in pins):continue
            key=keys[pins[0]]
            if (sample and not result and kind in ('cooling','rain','unusual')
                    and 900<=now.timestamp()-stamp<=3600):
                row=raw[key]
                observed=reader.instant(row.get('last_reported') or row.get('last_updated'))
                if (observed and stamp+900<=observed.timestamp()<=now.timestamp()<=observed.timestamp()+600
                        and row.get('state') in ('on','off')):
                    result='closed' if row['state']=='off' else 'open'
                    self._store.record_outcome(token,result)
            history.append((token,kind,key,result,rating))
        return history

    @staticmethod
    def _advice_totals(history):
        totals={}
        for _,kind,_,result,rating in history:
            group=totals.setdefault(kind,dict(delivered=0,useful=0,unhelpful=0))
            group['delivered']+=1
            if rating is not None:group['useful' if rating else 'unhelpful']+=1
            if result:group[result]=group.get(result,0)+1
        return totals

    def advice_review(self,reader,rows,now):
        history=self._home_history(reader,rows,now,explicit=True)
        totals=self._advice_totals(history)
        if (self._shared_advice(reader.container) and self._permitted(reader.container,now,explicit=True)
                and self._store.has_evening_checks(now.timestamp())):
            for record in reader.night_records(rows,now).values():
                item=record['facts']
                checks=item.get('followups')
                if checks and not (item['paused'] or item['disputed']):
                    group=totals.setdefault('evening',dict(delivered=0,useful=0,unhelpful=0,recovered=0,still_cold=0))
                    group['delivered']+=checks['notices']
                    for k in ('useful','unhelpful','recovered','still_cold'):group[k]+=checks[k]
        return totals

    @staticmethod
    def _advice_period(at):
        from jarvis.assistant_sources import ZONE
        return ('00–06','06–12','12–18','18–24')[at.astimezone(ZONE).hour//6]

    def _advice_scope(self,kind,pins,at):
        return self._signature(repr((kind,tuple(pins),self._advice_period(at))))

    @staticmethod
    def _optional(kind,signals):
        # Never lower priority for rain, larger drops, cold rooms or requested checks.
        return (kind=='electricity' or kind=='cooling' and signals['current_C']>=18
                and round(signals['earlier_C']-signals['current_C'],2)<2
                and 'rain_forecast_in_minutes' not in signals.get('context',{}))

    def _trial_context(self,reader,rows,now,choices,cooling,options):
        active={s for s,(start,end) in self._store.advice_trials(now.timestamp()).items()
                if end is None and now.timestamp()<start+7*86400}
        optional=self._store.optional_advice(now.timestamp())
        if not optional and not active:return {}
        pins=self._review_sources(reader,rows,now)
        context={}
        for name,facts in choices.items():
            kind='cooling' if name in cooling else name
            if not self._optional(kind,facts):continue
            if kind=='cooling' and not self._cooling_learning(reader.container):continue
            ids=options[name][0]
            if not all(k in pins for k in ids):continue
            scope=self._advice_scope(kind,[pins[k] for k in ids],now)
            ratings=[r for s,_,_,r in optional if s==scope]
            if ratings or scope in active:
                context[name]=dict(same_source_and_time=dict(useful=ratings.count(1),unhelpful=ratings.count(0)),
                                   trial_lower_priority=scope in active)
        return context

    def advice_adjustments(self,reader,rows,now):
        """Compare optional notices for one unchanged set of sources in a local time band."""
        from jarvis.assistant_sources import ZONE
        stamp=now.timestamp()
        trials=self._store.advice_trials(stamp)
        samples=self._store.optional_advice(stamp)
        if not samples and not trials:return []
        if len({r['entity_id'] for r in rows})!=len(rows):return []
        import json
        keys={v:k for k,v in self._review_sources(reader,rows,now,explicit=True).items()}
        if not keys:return []
        records=self._store.advice_history(stamp)
        pins={token:json.loads(encoded) for token,_,encoded,_,_,_ in records}
        visible={t:(k,key) for t,k,key,_,_ in self._home_history(reader,rows,now,explicit=True)}
        names={r['entity_id']:str(r.get('attributes',{}).get('friendly_name') or '') for r in rows}
        groups={}
        for scope,token,when,rating in samples:
            if token in visible:groups.setdefault(scope,[]).append((token,when,rating))
        # The approval outlives individual receipts. Rebind it independently so a full
        # history can never strand an active trial without the restore operation.
        bindings=self._store.trial_bindings(stamp)
        for scope in bindings:groups.setdefault(scope,[])
        results=[]
        for scope,events in groups.items():
            binding=bindings.get(scope)
            if binding:
                if not all(p in keys for p in binding['pins']):continue
                kind=binding['kind']
                if kind=='cooling' and not self._cooling_learning(reader.container):continue
                key=keys[binding['pins'][0]]
                period=binding['period']
            else:
                token,when,_=events[0]
                kind,key=visible[token]
                period=self._advice_period(datetime.fromtimestamp(when,ZONE))
            name=' '.join(names[key].split())
            if not name or len(name)>64 or kind not in ('cooling','electricity'):continue
            label='mild cooling' if kind=='cooling' else 'price tips'
            start,end=trials.get(scope,(None,None))
            boundary=start if start is not None else stamp
            before=[(t,r) for _,t,r in events if boundary-7*86400<t<=boundary]
            down={datetime.fromtimestamp(t,ZONE).date() for t,r in before if r==0}
            if start is None and (len(down)<3 or any(r==1 for _,r in before)):continue
            active=start is not None and end is None and stamp<start+7*86400
            after=[r for _,t,r in events if start is not None and start<t<min(end or stamp+1,start+7*86400)]
            def report(values):
                return dict(sent=len(values),useful=values.count(1),unhelpful=values.count(0))
            status='available' if start is None else 'active' if active else 'restored' if end else 'expired'
            info=dict(label=f'{name} · {label} · {period} local',status=status,kind=kind,negative_days=len(down),
                      before=report([r for _,r in before]),after=report(after))
            if binding:
                info.update(before=binding['before'],negative_days=binding['negative_days'])
                info['until']=datetime.fromtimestamp(end or start+7*86400,ZONE).strftime('%d %b %H:%M')
                if len(records)>=128 and records[-1][3]>=start:
                    info['partial_trial']=True
            else:
                binding=dict(kind=kind,pins=pins[token],period=period,before=info['before'],negative_days=len(down))
            info['binding']=binding
            ref=self._signature(repr((scope,events,info,start,end)))
            results.append((info,ref,scope,start))
        if sum(1 for info,_,_,_ in results if info['status']=='active')>1:return []
        return sorted(results,key=lambda x:(x[0]['status']!='active',x[0]['status']!='available'))

    def advice_preview(self,reader,rows,now,ref,operation):
        for info,current,scope,start in self.advice_adjustments(reader,rows,now):
            if current!=ref:continue
            if operation=='try_quieter' and info['status']=='available':
                if any(end is None and now.timestamp()<begin+7*86400
                       for begin,end in self._store.advice_trials(now.timestamp()).values()):return
                change=('Give these shared suggestions lower priority for 7 days, then automatically restore normal priority. '
                        'Mild cooling means at least 18 °C, a drop below 2 °C and no linked rain warning. '
                        if info['kind']=='cooling' else
                        'Give these shared price tips lower priority for 7 days, then automatically restore normal priority. ')
            elif operation=='restore_advice' and info['status']=='active':
                change='End this shared trial now and restore normal priority. '
            else:return
            return (dict(trial_scope=scope,operation=operation,started=start,binding=info['binding']),
                    info['label']+' — '+change+'Keep trial history up to 30 days. No device or safety alert changes.')

    def _pin_advice(self,reader,rows,now,record,kind,ids):
        pins=self._review_sources(reader,rows,now)
        if pins and kind=='cooling' and 'temperature' in reader.container.adaptive_preferences._disabled_categories:return
        if all(k in pins for k in ids):
            binding=tuple(pins[k] for k in ids)
            optional=kind=='electricity' or record.metadata.get('optional_cooling')
            scope=self._advice_scope(kind,binding,now) if optional else None
            self._review_pins[record.subject]=(record.created_at,kind,binding,scope)

    def _shared_advice(self,container):
        from jarvis.household_speaker import shared_knowledge_enabled
        return (self.policy.notification_enabled and self._learning(container)
                and shared_knowledge_enabled(container.companion.profile._data))

    def _cooling_learning(self,container):
        return self._shared_advice(container) and 'temperature' not in container.adaptive_preferences._disabled_categories

    def _room_signals(self,reader,rows,now,sample,tariff):
        """Only anonymous, permitted observations. Activity never establishes identity."""
        container=reader.container
        if not self._shared_advice(container):return {},()
        allowed=self._permitted(container,now)
        def permitted(key):
            return key in allowed and not self._store.is_suppressed('insight:'+key)
        entities=container.situational_intelligence._assembler.assemble(rows,captured_at=now).entities
        current={r['entity_id']:r for r in rows}
        signals={}
        evidence=[]
        if 'temperature' in container.adaptive_preferences._disabled_categories:return {},()
        for e in entities:
            if not permitted(e.entity_id) or e.state in ('unavailable','unknown'):continue
            row=current[e.entity_id]
            at=reader.instant(row.get('last_reported') or row.get('last_updated'))
            if not at or not timedelta(0)<=now-at<=timedelta(minutes=10):continue
            if (e.area_id==sample[0] and e.domain=='binary_sensor' and e.device_class in ('motion','occupancy')
                    and e.state=='on' and 'recent_activity' not in signals):
                signals['recent_activity']=True
                evidence.append(e.entity_id)
            if e.domain=='weather' and sum(x.domain=='weather' for x in entities)==1:
                outside=reader.degrees(e.attributes.get('temperature'),outside=True)
                if outside is not None and e.attributes.get('temperature_unit')=='°C':
                    signals['outside_C']=outside
                    evidence.append(e.entity_id)
        rate=tariff.get('source')
        if (rate and permitted(rate) and not self.paused(container,'electricity',rate)
                and 'first_hour_mean' in tariff):
            signals.update(first_hour_NOK=round(tariff['first_hour_mean'],3),
                           later_hour_NOK=round(tariff['cheapest_remaining_hour_today']['mean_NOK_per_kWh'],3))
            evidence.append(rate)
        return signals,tuple(sorted(evidence))

    def _combine_rooms(self,reader,rows,now,choices,options,cooling,tariff):
        """Link only observations of the very same open contact and episode."""
        joined={}
        if not self._cooling_learning(reader.container):return joined
        for kind,(ids,episode,signals,_,_) in cooling.items():
            if kind not in choices or not signals.get('window_open'):continue
            source=ids[0]
            facts,keys=self._room_signals(reader,rows,now,self._window_samples[source],tariff)
            related=[]
            for topic in ('rain','unusual'):
                if topic in choices and options[topic][0][0]==source and options[topic][1]==episode:
                    related.append(topic)
                    facts.update(choices.pop(topic))
            if facts:
                choices[kind]=dict(signals,context=facts)
                joined[kind]=(keys,tuple(related))
        return joined

    def node_comparison(self,container,rows,now):
        from jarvis.household_speaker import shared_knowledge_enabled
        allowed=self._permitted(container,now,explicit=True)
        if not allowed or not shared_knowledge_enabled(container.companion.profile._data):return None
        return self.node_monitor.comparison(container,rows,allowed,now)

    def node_outcome(self,container,rows,now):
        sample=self.node_comparison(container,rows,now)
        if not sample or sample['stamp']>now.timestamp():return
        case=self._store.node_check(sample['binding'],now.timestamp())
        if not case:return
        status=case['outcome']
        if sample['stamp']<case['sampled'] or sample['stamp']<=case['started']:status='waiting'
        elif set(case['before']).intersection(sample['issues']):status='persistent'
        elif sample['issues']:status='other_warning'
        elif status!='clear':status='improving'
        return dict(before=case['before'],status=status,prior_clear=case['cleared'] is not None,
                    one_clear=case['outcome']=='improving')

    def node_preview(self,container,rows,now,family):
        sample=self.node_comparison(container,rows,now)
        if not sample or sample['stamp']>now.timestamp():return
        issues=sample['issues']
        if family=='gpu' and any(k.endswith(' monitoring') for k in issues):
            plan=('Check the loaded NVIDIA driver against the installed driver and library. If only the loaded '
                  'driver is older, seek separate approval for a manual reboot. Local AI may be interrupted. '
                  'If needed, restore the last working driver and library pair.')
        elif family=='service' and any(k in issues for k in ('Voice service','Ollama')):
            plan=('Check the affected local listener and its logs before requesting a supervised service restart. '
                  'Active requests could be interrupted. Keep the last working service configuration for rollback.')
        elif family=='resource' and any(k in ('CPU','RAM','Storage') or k.endswith((' load',' VRAM')) for k in issues):
            plan=('Compare idle and busy readings before requesting a change to nonessential workload schedules. '
                  'Background work could be delayed. Restore the prior schedule if pressure persists.')
        else:return
        binding=sample['binding']
        prior=self._store.node_check(binding,now.timestamp())
        details=dict(node_family=family,binding=binding,before=issues,previous=prior and prior['started'])
        summary=('Approval only tracks shared readings for seven days. No system changes. '
                 'Two clear scans required. Warnings: '+', '.join(issues)+'. '+plan)
        if prior:summary+=' This replaces the last comparison.'
        summary+=' Ask for a node health check to see the result.'
        return details,summary

    def _health_scope(self,container,at):
        from jarvis.household_speaker import shared_knowledge_enabled
        owner=getattr(container,'companion',None)
        if (not owner or not owner.policy.data.get('enabled')
                or owner.policy.data.get('conversation_mode')!='qwen_assistant'
                or not self.policy.notification_enabled or not getattr(container,'local_recovery',None)
                or self._store.is_suppressed('node-health')
                or not shared_knowledge_enabled(owner.profile._data)):
            return frozenset()
        return self._permitted(container,at,explicit=True)

    def _observe_node(self,container,states,at):
        self._node_pending=None
        allowed=self._health_scope(container,at)
        if not allowed:return
        sample=self.node_monitor.alarm_sample(container,states,allowed,at)
        if sample is None:return
        ready=('binary_sensor.jarvis_ai_node_ollama' in allowed
               and container.local_recovery.report()['state']=='ready')
        confirmed=self._store.scan_health(sample,at.timestamp(),self.policy.scan_interval_seconds,qwen_ready=ready)
        self._node_pending=(container,allowed,sample,confirmed,at)

    def incident_context(self,container,sample,at):
        if not sample or not self._health_scope(container,at) or not self._shared_advice(container):
            return {}
        binding,stamp,faults=sample
        if stamp is None:return {}
        history=self._store.node_history(binding,at.timestamp())
        returned=sorted(key for key in faults if 0<=at.timestamp()-history.get('cleared',{}).get(key,0)<7*86400)
        return dict(returned=returned,reload_verified=bool(
            faults.intersection({'Qwen','Ollama'}) and self._store.verified_reload(at.timestamp())))

    async def deliver_node(self,client):
        """One replaceable, text-only HA notice. Never call a repair or voice service."""
        from jarvis.assistant_single_day import coordinator_for
        from jarvis.assistant_protocol import digest
        old=self._store.node_notice()
        identifier='jarvis_node_health'
        async def withdraw():
            if old:
                await client.call_service('persistent_notification','dismiss',{'notification_id':identifier})
                self._store.mark_node_notice(None)
        pending=self._node_pending
        if not pending:
            await withdraw()
            return
        container,allowed,sample,confirmed,at=pending
        binding,stamp,faults=sample
        def permitted():
            return self._health_scope(container,self._clock())==allowed
        if not permitted() or not faults:
            await withdraw()
            return
        if confirmed is None:return
        if not confirmed:
            await withdraw()
            return
        signature=digest((binding,sorted(confirmed)))
        if old==signature:return
        if old:
            await withdraw()
        # Notice visibility is independent of episode state. One clear scan can
        # remove an obsolete card but cannot re-arm it for the same warning.
        history=self._store.node_history(binding,at.timestamp())
        if not confirmed.difference(history.get('announced',())):return
        if self.policy.is_quiet(self._clock()):return
        owner=container.companion
        facts=self.incident_context(container,(binding,stamp,confirmed),at)
        labels={'Ollama':'Ollama unreachable','Voice service':'voice service unreachable',
                'Qwen':'Qwen readiness unconfirmed','Node':'computer health warning',
                'Storage':'storage at least 90% full','NVMe':'drive health warning',
                'feed':'incomplete or stale readings','2080 Super monitoring':'2080 Super readings missing',
                '3060 Ti monitoring':'3060 Ti readings missing'}
        message='Still present on separate checks: '+', '.join(labels[k] for k in sorted(confirmed))+'.'
        if facts.get('returned'):
            message+=' Seen again after recovery: '+', '.join(labels[k] for k in facts['returned'])+'.'
        if facts.get('reload_verified'):
            message+=' An automatic Qwen reload previously passed verification.'
        # A failed or unavailable local model cannot assess its own outage.
        # In that case HA can still show the observed facts, without guessed advice.
        if ('Ollama' not in faults and 'feed' not in faults and container.local_recovery.report()['state']=='ready'
                and 'binary_sensor.jarvis_ai_node_ollama' in allowed):
            if not hasattr(owner,'coordinator'):owner.coordinator=coordinator_for(owner)
            coordinator=owner.coordinator
            if (owner.foreground or owner.clock()-owner.last_activity<10
                    or coordinator.inferences or coordinator.inference_slots.locked()):return
            def decide():
                if not owner.background.slot.acquire(blocking=False):return
                try:
                    if not owner.foreground:
                        return owner.provider.node_advice(sorted(confirmed),facts)
                finally:owner.background.slot.release()
            try:advice=await coordinator.inference(decide)
            except (RuntimeError,TimeoutError,OSError,ValueError,KeyError,TypeError):
                advice=None
            if advice:message+=' '+advice
        if not permitted() or self.policy.is_quiet(self._clock()):return
        latest=await container.home_assistant.get_states_isolated()
        now=self._clock()
        current=self.node_monitor.alarm_sample(container,latest,allowed,now)
        if (not current or not permitted() or self.policy.is_quiet(now)
                or not timedelta(0)<=now-at<=timedelta(seconds=60)
                or current[0]!=binding or current[2]!=faults
                or (stamp is not None and (current[1] is None or current[1]<stamp))):return
        await client.call_service('persistent_notification','create',dict(
            notification_id=identifier,title='Jarvis computer',message=message))
        self._store.mark_node_notice(signature,confirmed)

    async def review_windows(self,container,states):
        """One Qwen choice across eligible suggestions. Requested watches remain independent."""
        self._advice={}
        self._room_detail={}
        self._review_pins={}
        self._window_until={}
        from jarvis.assistant_single_day import coordinator_for,provider_class,AgendaProvider
        from jarvis.assistant_sources import SourceTools
        from jarvis.models.proactive import ProactiveSuggestionKind
        now=self._clock()
        allowed=self._permitted(container,now)
        owner=getattr(container,'companion',None)
        self._node_pending=None
        if owner and isinstance(getattr(owner,'provider',None),AgendaProvider) and provider_class(owner.provider.policy)==AgendaProvider:
            self._observe_node(container,states,now)
        if (not allowed or not owner or not owner.policy.data.get('enabled')
                or owner.policy.data.get('conversation_mode')!='qwen_assistant'
                or not isinstance(owner.provider,AgendaProvider) or provider_class(owner.provider.policy)!=AgendaProvider):
            self._window_samples={}
            self.node_monitor.clear()
            return
        rows=[r for r in states if isinstance(r,dict) and r.get('entity_id') in allowed]
        self.node_monitor.inspect(container,rows,allowed,now,scan=True)
        if hasattr(self._store,'sample_node_check'):
            self._store.sample_node_check(self.node_comparison(container,rows,now),now.timestamp())
        def usable(rows,at):
            facts,_=container.situational_intelligence.household_check(rows,allowed,at,'home_overview')
            return (len({r['entity_id'] for r in rows})==len(rows) and not facts['partial']
                    and not any(status.endswith('sensor active') for _,status in facts['exceptions']))
        if not usable(rows,now):
            self._window_samples={}
            return
        cooling=self._cooling_options(container,rows,allowed,now)
        reader=SourceTools(owner)
        await self._check_watches(reader,rows,now)
        history=self._home_history(reader,rows,now,sample=True)
        try:self._follow_evening(reader,rows,now)
        except (AttributeError,KeyError,ValueError,TypeError,OverflowError):
            pass  # Incomplete evidence is never a recovery.
        try:await self._check_night(reader,rows,now)
        except (OSError,RuntimeError,TimeoutError,ValueError,KeyError,TypeError,AttributeError,OverflowError):
            pass  # A missing night report must not block other suggestions.
        rate_revision=self._store.rate_preference()[1]
        tariff={}
        options=await self._opportunities(reader,rows,now,tariff=tariff)
        if rate_revision!=self._store.rate_preference()[1]:options.pop('electricity',None)
        if follow:=self._heating_review(reader,rows,now):
            options['heating' if len(follow[0])==3 else 'still_cool']=follow
        try:usage=await self._import_review(reader,rows,now)
        except (OSError,TimeoutError,RuntimeError,ValueError,KeyError,TypeError,AttributeError,OverflowError):usage=None
        if usage:options[usage[0]]=usage[1]
        options.update(cooling)
        if (not cooling and not self._window_until and now>=self._retry_after
                and not owner.foreground and owner.clock()-owner.last_activity>=10
                and rate_revision==self._store.rate_preference()[1]):
            try:
                plan=await self._evening_option(reader,rows,now,tariff)
                if plan:
                    options['evening'],binding=plan
                    evening=(*binding,rate_revision)
            except (OSError,RuntimeError,TimeoutError,ValueError,KeyError,TypeError,AttributeError,OverflowError):
                pass  # Missing room evidence must not silence an unrelated alert.
        choices={}
        for kind,(ids,episode,signals,summary,reason) in options.items():
            if kind in cooling:
                choices[kind]=signals
                continue
            if kind in ('rain','unusual'):
                prior=self._store.get(self._signature('cooling-window:'+ids[0])[:24])
                if (prior and 'notification' in prior.delivered_channels and prior.created_at>=episode
                        and kind in prior.metadata.get('combined',())):continue
            if self.paused(container,kind,ids[0]):continue
            subject='insight:'+ids[0]+(':evening' if kind=='evening' else '')
            if self._store.is_suppressed(subject):continue
            identifier=hashlib.sha256(subject.encode()).hexdigest()[:24]
            record=self._store.get(identifier)
            token=hashlib.sha256(str(episode).encode()).hexdigest()
            if record and record.metadata.get('episode')==token:
                if (record.metadata.get('kind')==kind and tuple(record.source_ids)==ids and record.expires_at>now
                        and record.status in (ProactiveSuggestionStatus.PENDING,ProactiveSuggestionStatus.SNOOZED)
                        and (kind=='unusual' or record.metadata.get('match')==self._signature(summary))):
                    self._show_advice(record,container,now,summary)
                    if kind in ('rain','unusual','electricity','routine','high_import'):
                        self._pin_advice(reader,rows,now,record,kind,ids)
                continue
            if record and (record.updated_at+timedelta(minutes=self.policy.cooldown_minutes)>now
                           or record.snoozed_until and record.snoozed_until>now):continue
            choices[kind]=signals
        if (not choices or self._window_until or (now<self._retry_after and not cooling)
                or owner.foreground or owner.clock()-owner.last_activity<10):return
        if rate_revision!=self._store.rate_preference()[1]:
            tariff.clear()
            choices.pop('electricity',None)
        joined=self._combine_rooms(reader,rows,now,choices,options,cooling,tariff)
        if not choices:return
        context=self._trial_context(reader,rows,now,choices,cooling,options)
        for kind in choices:
            if kind in context:choices[kind]=dict(choices[kind],**context[kind])
            category='cooling' if kind in cooling else kind
            if category=='cooling' and not self._optional(category,choices[kind]):continue
            topic=options[kind][0][0]
            prior=self._advice_totals(r for r in history if r[1:3]==(category,topic))
            if category in prior:
                choices[kind]=dict(choices[kind],past=prior[category])
        if not hasattr(owner,'coordinator'):owner.coordinator=coordinator_for(owner)
        coordinator=owner.coordinator
        if coordinator.inferences or coordinator.inference_slots.locked():return
        def decide():
            if not owner.background.slot.acquire(blocking=False):return
            try:
                if not owner.foreground and owner.clock()-owner.last_activity>=10:
                    if len(choices)==1 and cooling and not joined and not context and not any('past' in o for o in choices.values()) and next(iter(choices.values())).get('window_open'):
                        name,drop=next(iter(choices.items()))
                        question=owner.provider.window_advice(before=drop['earlier_C'],after=drop['current_C'],
                                                              minutes=drop['minutes_apart'])
                        return (name,question) if question else None
                    return owner.provider.household_advice(choices)
            finally:owner.background.slot.release()
        self._retry_after=now+timedelta(minutes=15)
        answer=await coordinator.inference(decide)
        if not answer:return
        kind,question=answer
        if kind=='quiet' and 'evening' in choices:
            from jarvis.assistant_sources import ZONE
            key=options['evening'][0][0]
            if self._evening_valid(container,key,self._clock(),evening):
                until=now.astimezone(ZONE).replace(hour=22,minute=0,second=0,microsecond=0)
                self._store.delay_evening(self.night_scope(evening[0][0]),now.timestamp(),until.timestamp())
        if kind not in choices:return
        ids,episode,_,summary,reason=options[kind]
        subject=('cooling-window:' if kind in cooling else 'insight:')+ids[0]+(':evening' if kind=='evening' else '')
        if self._permitted(container,self._clock())!=allowed:return
        # The existing single cooling observation uses the just-captured pair.
        single_window=kind in cooling and kind not in joined and kind not in context and 'past' not in choices[kind] and len(choices)==1 and choices[kind].get('window_open')
        latest=rows if single_window else await container.home_assistant.get_states_isolated()
        current=[r for r in latest if r.get('entity_id') in allowed]
        at=self._clock()
        if (owner.foreground or owner.clock()-owner.last_activity<10 or not timedelta(0)<=at-now<=timedelta(seconds=15)
                or self._permitted(container,at)!=allowed or not usable(current,at)):return
        combined=()
        if kind in joined:
            keys,combined=joined[kind]
            ids=tuple(dict.fromkeys((*ids,*keys,*(k for topic in combined for k in options[topic][0]))))
        def snapshot(items):
            return {r['entity_id']:(r.get('state'),r.get('last_changed'),r.get('attributes')) for r in items if r['entity_id'] in ids}
        if snapshot(current)!=snapshot(rows):return
        if context!=self._trial_context(reader,current,at,choices,cooling,options):return
        if any('past' in item for item in choices.values()) and self._home_history(reader,current,at)!=history:return
        if kind in cooling:
            if any(self._store.is_suppressed('insight:'+key) for key in ids):return
            sample=self._window_samples.get(ids[0])
            if (not sample or sample[3]!=episode or self._store.is_suppressed('insight:'+ids[0])
                    or self.window_samples(container.situational_intelligence,allowed,current,at).get(ids[0],())[:4]!=sample[:4]):return
            if kind in joined:
                if not self._cooling_learning(container):return
                facts,support=self._room_signals(reader,current,at,sample,tariff)
                extra=''
                if support!=keys or rate_revision!=self._store.rate_preference()[1]:return
                if 'first_hour_NOK' in facts:
                    if tariff['first_hour_start']<=at+timedelta(seconds=self.policy.scan_interval_seconds):return
                    extra+=' A cheaper electricity hour is ahead.'
                if 'outside_C' in facts:extra+=f" Outside {facts['outside_C']:g} °C."
                for topic in combined:
                    facts.update(options[topic][2])
                    if topic=='rain':
                        if self._store.is_suppressed('insight:'+options[topic][0][1]):return
                        extra+=' Rain is forecast soon.'
                    else:extra+=' It was closed at this hour on the previous three days.'
                if choices[kind]['context']!=facts:return
                self._room_detail[subject]=(extra,rate_revision,tariff.get('source') if 'first_hour_NOK' in facts else None,ids)
            candidate=ProactiveCandidate(ProactiveSuggestionKind.ATTENTION,subject,
                summary+' '+question,reason,0.9,(ids[0],sample[2]))
            if self.policy.permits_candidate(candidate,suppressed=self._store.is_suppressed(subject)):
                until=at+timedelta(seconds=self.policy.scan_interval_seconds)
                self._window_until[subject]=until
                window_record=replace(self._suggestion(candidate,None,at),
                    metadata={'pair':self._signature(repr(sample[:3])),'combined':list(combined),'kind':'cooling',
                              'optional_cooling':self._optional('cooling',choices[kind]),
                              'label':self._signature(sample[1])},
                    expires_at=max(until,at+timedelta(minutes=self.policy.cooldown_minutes)))
                self._store.upsert(window_record)
                self._pin_advice(reader,current,at,window_record,'cooling',window_record.source_ids)
                self._bound_pending()
            return
        if kind in ('high_import','normal_import'):
            if self._import_key(reader,current,at)!=self._import_cache[0]:return
            if await self._import_review(reader,current,at)!=(kind,options[kind]):return
            parent=self._store.get(self._signature(subject)[:24])
            if parent and (parent.updated_at+timedelta(minutes=self.policy.cooldown_minutes)>at
                           or parent.snoozed_until and parent.snoozed_until>at):return
        if kind in ('heating','still_cool'):
            fresh=self._heating_review(reader,current,at)
            if not fresh or fresh!=options[kind]:return
        if self.paused(container,kind,ids[0]):return
        if kind=='electricity':
            if rate_revision!=self._store.rate_preference()[1]:return
            if len(ids)>1 and not self._learning(container):return
            if len(ids)==2:
                if reader.import_meters(current)!=[ids[1]] or self._appliance_context(reader,current,at) is not None:return
            elif self._appliance_context(reader,current,at)!=(ids[1:] or None):return
        if kind=='evening':
            if (not self._evening_valid(container,ids[0],at,evening)
                    or self._evening_rooms(reader,current,at).get(ids[0])!=evening[0]):return
            check_key=self.night_binding(ids[0],self.night_label(*evening[0][:2]))
            if self._store.evening_results(check_key,at.timestamp(),evening[0][2])!=choices[kind].get('followups'):return
            self._evening_notice=evening
            reading=self._evening_temperature(reader,next(r for r in current if r['entity_id']==ids[0]))
            if reading is None:return
            self._evening_initial=reading<evening[0][2]
        if kind=='routine' and not self._routine_enabled(container):return
        candidate=ProactiveCandidate(ProactiveSuggestionKind.ATTENTION,subject,question,reason,0.9,ids)
        if not self.policy.permits_candidate(candidate,suppressed=self._store.is_suppressed(subject)):return
        record=replace(self._suggestion(candidate,None,at),
            metadata={'episode':hashlib.sha256(str(episode).encode()).hexdigest(),'kind':kind,
                      'label':self._signature(reader.opening_rows(rows).get(ids[0],'')),
                      'match':self._signature(summary)})
        self._store.upsert(record)
        if kind in ('rain','unusual','electricity','routine','high_import'):
            self._pin_advice(reader,current,at,record,kind,ids)
        if kind=='normal_import' and parent:
            origin=self._signature(parent.suggestion_id+parent.created_at.isoformat())
            if any(r[:3]==(origin,'high_import',ids[0]) for r in history):
                self._store.record_outcome(origin,'usual')
        self._show_advice(record,container,now,summary)
        self._bound_pending()

    @staticmethod
    def _signature(summary):
        return hashlib.sha256(summary.encode()).hexdigest()

    def _show_advice(self,record,container,now,summary):
        revision=self._store.rate_preference()[1] if record.metadata.get('kind') in ('electricity','evening') else None
        self._advice[record.subject]=(container,now+timedelta(seconds=self.policy.scan_interval_seconds),
                                      summary+' '+record.message,revision)

    def _visible(self,record,now):
        if record.subject.startswith('cooling-window:'):
            if detail:=self._room_detail.get(record.subject):
                _,revision,rate,ids=detail
                if (not set(ids)<=self._permitted(self._cooling_home,now)
                        or any(self._store.is_suppressed('insight:'+k) for k in ids)
                        or not self._cooling_learning(self._cooling_home)):return False
                if revision!=self._store.rate_preference()[1]:return False
                if rate and self.paused(self._cooling_home,'electricity',rate):return False
            return bool(self._cooling_home and set(record.source_ids)<=self._permitted(self._cooling_home,now)
                        and not self._store.is_suppressed(record.subject)
                        and not self._store.is_suppressed('insight:'+record.source_ids[0]))
        if not record.subject.startswith('insight:'):return True
        info=self._advice.get(record.subject)
        return bool(info and now<info[1] and set(record.source_ids)<=self._permitted(info[0],now)
                    and not self.paused(info[0],record.metadata.get('kind'),record.source_ids[0])
                    and (record.metadata.get('kind') not in ('watch','overnight') or self.policy.notification_enabled
                         and not self._store.is_suppressed('insight:'+record.source_ids[0]))
                    and (record.metadata.get('kind')!='evening'
                         or self._evening_valid(info[0],record.source_ids[0],now,self._evening_notice))
                    and (info[3] is None or info[3]==self._store.rate_preference()[1])
                    and (info[3] is None or len(record.source_ids)==1 or self._learning(info[0]))
                    and (record.metadata.get('kind') not in ('high_import','normal_import')
                         or self.policy.notification_enabled and self._learning(info[0])
                         and info[1]-timedelta(seconds=self.policy.scan_interval_seconds)<=now
                         and self._signature(str(now.astimezone(timezone.utc).replace(minute=0,second=0,microsecond=0)))==record.metadata['episode'])
                    and (record.metadata.get('kind')!='routine' or self._routine_enabled(info[0]))
                    and not self._store.is_suppressed(record.subject))

    def _display(self,record):
        if detail:=self._room_detail.get(record.subject):
            return replace(record,message=record.message+detail[0])
        if record.subject.startswith('insight:'):
            return replace(record,message=self._advice[record.subject][2])
        return record


    def lighting_notices(self):
        return self._store.lighting_notices()

    def track_lighting(self, identifier, active):
        self._store.track_lighting(identifier,active)

    def refresh(self, *, states=(), timeline_events=(), reflections=(), lighting=...):
        now = self._clock()
        self._expire(now)
        if not self.policy.enabled:
            return ()
        states = tuple(states)
        candidates = self._detector.detect(
            states=states,
            timeline_events=timeline_events,
            reflections=reflections,
        )
        if lighting is not ...:
            self._lighting = None
            if lighting and now < lighting[1] and not self.policy.is_quiet(now):
                candidate,until = lighting
                self._lighting = (candidate.subject,min(until,now+timedelta(seconds=self.policy.scan_interval_seconds)))
                candidates=(*candidates,candidate)
        pending_subjects = {
            record.subject: record
            for record in self._store.list_records()
            if record.status in {
                ProactiveSuggestionStatus.PENDING,
                ProactiveSuggestionStatus.SNOOZED,
            }
        }
        from jarvis.proactive.detector import ProactiveOpportunityDetector
        readings = ProactiveOpportunityDetector.battery_readings(states)
        self._verified_low = {c.subject for c in candidates if c.subject.startswith("low-battery:")}
        self._last_scan = now
        # Keep snooze and delivery history through an unknown reading, but
        # retire the old episode as soon as a healthy value is observed.
        for entity, (level, _) in readings.items():
            subject = f"low-battery:{entity}"
            if level > self.policy.low_battery_threshold and subject not in self._verified_low:
                old = pending_subjects.get(subject)
                if old is not None:
                    self._store.delete(old.suggestion_id)
        for candidate in candidates:
            if not self.policy.permits_candidate(
                candidate, suppressed=self._store.is_suppressed(candidate.subject)
            ):
                continue
            existing = pending_subjects.get(candidate.subject)
            identifier = hashlib.sha256(candidate.subject.encode()).hexdigest()[:24]
            previous = self._store.get(identifier)
            if (
                existing is None
                and previous is not None
                and previous.status is not ProactiveSuggestionStatus.EXPIRED
                and previous.updated_at + timedelta(
                    minutes=self.policy.cooldown_minutes
                ) > now
            ):
                continue
            suggestion = self._suggestion(candidate, existing, now)
            if candidate.subject.startswith("lighting:"):
                # Keep feedback across separate triggers. Visibility is independently
                # limited to the verified trigger and a single scan interval.
                until=max(lighting[1],now+timedelta(minutes=self.policy.cooldown_minutes),
                          suggestion.snoozed_until or now)
                suggestion=replace(suggestion,expires_at=until)
            self._store.upsert(suggestion)
        self._bound_pending()
        return self.pending()

    def pending(self) -> tuple[ProactiveSuggestion, ...]:
        now = self._clock()
        return tuple(sorted(
            (
                self._display(record) for record in self._store.list_records()
                if record.expires_at > now and self._visible(record,now)
                and (not record.subject.startswith('cooling-window:') or
                     (self._window_until.get(record.subject,now)>now and not self.policy.is_quiet(now)))
                and (not record.subject.startswith("lighting:") or (
                    self._lighting and self._lighting[0]==record.subject and now<self._lighting[1]
                    and not self.policy.is_quiet(now)))
                and (not record.subject.startswith("low-battery:") or (
                    record.subject in self._verified_low
                    and self._last_scan is not None
                    and now - self._last_scan <= timedelta(seconds=2*self.policy.scan_interval_seconds)
                    and (record.snoozed_until is None or self._last_scan >= record.snoozed_until)))
                and (record.status is ProactiveSuggestionStatus.PENDING
                or (
                    record.status is ProactiveSuggestionStatus.SNOOZED
                    and record.snoozed_until is not None
                     and record.snoozed_until <= now
                ))
            ),
            key=lambda item: (-item.confidence, item.created_at, item.suggestion_id),
        ))[:self.policy.maximum_pending]

    def attention(self, conversation_id: str) -> dict[str, object]:
        records = self.pending()
        if not records:
            return {"status": "success", "message": "Nothing currently needs your attention."}
        self._current_by_conversation[conversation_id] = records[0].suggestion_id
        details = "; ".join(record.message for record in records[:5])
        suffix = "" if len(records) <= 5 else f" {len(records) - 5} more are pending."
        return {
            "status": "success",
            "message": f"{len(records)} suggestions: {details}.{suffix}",
            "suggestion_ids": tuple(record.suggestion_id for record in records),
        }

    def explain_current(self, conversation_id: str) -> dict[str, object]:
        record = self._current(conversation_id)
        if record is None:
            return {
                "status": "clarification_required",
                "message": "Ask what needs your attention first, or name a pending suggestion.",
            }
        return {
            "status": "success",
            "message": f"I suggested that because {record.reason}",
            "suggestion_id": record.suggestion_id,
        }

    def household_pending(self, allowed):
        """Return only permitted, unexpired device suggestions, excluding personal reflections."""
        if not self.policy.enabled:
            return ()
        now = self._clock()
        return tuple(r for r in self.pending() if not r.sensitive and r.expires_at > now
                     and not self._store.is_suppressed(r.subject)
                     and r.subject.partition(":")[0] in {"low-battery", "routine", "lighting","cooling-window","insight"}
                     and (not r.subject.startswith(("lighting:","cooling-window:","insight:")) or set(r.source_ids)<=set(allowed))
                     and r.subject.partition(":")[2].split(":",1)[0] in allowed)

    def feedback(self, record, operation, allowed):
        """Recheck the exact suggestion without falling back to another pending item."""
        if record not in self.household_pending(allowed):
            return False
        if operation == "snooze_suggestion":
            self._snooze(record)
            updated = self._store.get(record.suggestion_id)
            return bool(updated and updated.status is ProactiveSuggestionStatus.SNOOZED
                        and updated.snoozed_until > self._clock())
        if operation == "suppress_suggestion":
            self._suppress(record)
            return self._store.is_suppressed(record.subject) and self._store.get(record.suggestion_id) is None
        return False

    def snooze_current(self, conversation_id: str) -> dict[str, object]:
        record = self._current(conversation_id)
        if record is None:
            return self._missing()
        return self._snooze(record)

    def _snooze(self, record):
        now = self._clock()
        if record.subject.startswith('insight:'):
            record=self._store.get(record.suggestion_id)
        self._store.upsert(replace(
            record,
            status=ProactiveSuggestionStatus.SNOOZED,
            snoozed_until=now + timedelta(minutes=self.policy.snooze_minutes),
            updated_at=now,
        ))
        return {"status": "success", "message": "Understood. I will leave that for now."}

    def suppress_current(self, conversation_id: str) -> dict[str, object]:
        record = self._current(conversation_id)
        if record is None:
            return self._missing()
        return self._suppress(record)

    def _suppress(self, record):
        now = self._clock()
        self._store.suppress(record.subject, now)
        self._store.delete(record.suggestion_id)
        for key, selected in tuple(self._current_by_conversation.items()):
            if selected == record.suggestion_id:
                self._current_by_conversation.pop(key, None)
        return {
            "status": "success",
            "message": "Understood. I will not suggest that again.",
        }

    def clear_pending(self) -> dict[str, object]:
        count = 0
        now = self._clock()
        for record in self._store.list_records():
            if record.status in {
                ProactiveSuggestionStatus.PENDING,
                ProactiveSuggestionStatus.SNOOZED,
            }:
                self._store.upsert(replace(
                    record,
                    status=ProactiveSuggestionStatus.CLEARED,
                    updated_at=now,
                ))
                count += 1
        self._current_by_conversation.clear()
        return {"status": "success", "message": f"Cleared {count} pending suggestions."}

    def show_suppressions(self) -> dict[str, object]:
        subjects = self._store.suppressions()
        if not subjects:
            return {"status": "success", "message": "No suggestion topics are suppressed."}
        return {
            "status": "success",
            "message": "Suppressed suggestion topics: " + "; ".join(subjects),
        }

    def clear_suppressions(self) -> dict[str, object]:
        count = len(self._store.suppressions())
        self._store.clear_suppressions()
        return {
            "status": "success",
            "message": f"Removed {count} suggestion suppressions.",
        }

    async def accept_current(self, conversation_id: str) -> dict[str, object]:
        record = self._current(conversation_id)
        if record is None:
            return self._missing()
        if record.action is None:
            return {
                "status": "success",
                "message": (
                    "That suggestion is informational and has no automatic action. "
                    "No Home Assistant changes were made."
                ),
            }
        if self._gateway is None:
            return {"status": "not_supported", "message": "Home Assistant actions are unavailable."}
        try:
            proposal = HomeAssistantActionProposal(**dict(record.action))
        except (TypeError, ValueError):
            return {"status": "forbidden", "reason_code": "invalid_suggestion_action"}
        result = self._gateway.request(proposal)
        if result.get("status") == "immediate_action":
            result = await self._gateway.execute_immediate(proposal)
        elif result.get("status") == "requires_confirmation":
            result["action_payload"] = dict(record.action)
        if result.get("status") == "success":
            now = self._clock()
            self._store.upsert(replace(
                record,
                status=ProactiveSuggestionStatus.ACCEPTED,
                updated_at=now,
            ))
        return result

    def context_for(self, query: str, limit: int = 3):
        terms = set(query.casefold().split())
        ranked = []
        for record in self.pending():
            overlap = len(terms & set(
                (record.subject + " " + record.message).casefold().split()
            ))
            ranked.append((-overlap, -record.confidence, record.suggestion_id, record))
        return tuple({
            "suggestion_id": item[3].suggestion_id,
            "kind": item[3].kind.value,
            "message": item[3].message,
            "confidence": item[3].confidence,
        } for item in sorted(ranked)[:limit])

    def recent_notices(self,container):
        """Short-lived references to actual shared notifications, never transcripts."""
        now=self._clock()
        allowed=self._permitted(container,now)
        records={}
        for token,(identifier,created,when) in tuple(self._notices.items()):
            if not timedelta(0)<=now-when<timedelta(minutes=20):
                del self._notices[token]
                continue
            r=self._store.get(identifier)
            if (r and r.created_at==created and 'notification' in r.delivered_channels
                    and (r.metadata.get('kind')!='cooling' or self._cooling_learning(container)
                         and not self._store.is_suppressed('insight:'+r.source_ids[0]))
                    and (r.metadata.get('kind')!='evening'
                         or self._evening_valid(container,r.source_ids[0],now,self._evening_notice))
                    and (r.metadata.get('kind')!='overnight' or self.policy.notification_enabled
                         and not self._store.is_suppressed('insight:'+r.source_ids[0]))
                    and (r.metadata.get('kind') not in ('high_import','normal_import')
                         or self._learning(container) and self.policy.notification_enabled)
                    and (r.metadata.get('kind')!='routine' or self._routine_enabled(container))
                    and (r.metadata.get('kind')!='electricity' or len(r.source_ids)==1 or self._learning(container))
                    and r.status is ProactiveSuggestionStatus.PENDING and r.expires_at>now
                    and r.source_ids and set(r.source_ids)<=allowed and not self._store.is_suppressed(r.subject)):
                records[token]=r
        return records

    def mark_delivered(self, suggestion_id: str, channel: str) -> None:
        record = self._store.get(suggestion_id)
        if record is None or channel in record.delivered_channels:
            return
        pin=self._review_pins.get(record.subject)
        if pin and pin[1]=='cooling' and not self._cooling_learning(self._cooling_home):pin=None
        if (channel=='notification' and (record.subject.startswith('insight:') or pin)
                and self._visible(record,self._clock())):
            meta=record.metadata
            if (meta.get('comparison') and meta.get('adjustment') and self._night_report
                    and self._night_report[0]==(record.created_at,meta['sources']) and self._night_report[2]):
                key=meta['sources']['room']
                container=self._advice[record.subject][0]
                area=self._night_report[3]
                names=container.situational_intelligence._assembler._area_names
                name=names.get(area) if area is not None else 'Electricity import'
                if (name and self.night_label(area,name)==meta['label']
                        and self.night_learning_allowed(container,key,self._clock(),area)):
                    binding=self.night_binding(key,meta['label'])
                    self._store.save_night(binding,meta['direction'],meta['limit'],meta['adjustment'],**self._night_report[2])
                record=replace(record,metadata={k:v for k,v in meta.items() if k!='adjustment'})
            token=hashlib.sha256((suggestion_id+record.created_at.isoformat()).encode()).hexdigest()
            if (pin and pin[0]==record.created_at and self._shared_advice(self._cooling_home)
                    and (pin[1]!='cooling' or self._cooling_learning(self._cooling_home))):
                stamp=self._clock()
                scope=pin[3] if self._advice_period(stamp)==self._advice_period(record.created_at) else None
                self._store.record_advice(token,pin[1],pin[2],stamp.timestamp(),scope=scope)
            if meta.get('kind')=='evening':self._track_evening(token,record,self._clock())
            self._notices[token]=(suggestion_id,record.created_at,self._clock())
            while len(self._notices)>self.policy.maximum_pending:
                del self._notices[next(iter(self._notices))]
        self._store.upsert(replace(
            record,
            delivered_channels=tuple(sorted((*record.delivered_channels, channel))),
            updated_at=self._clock(),
        ))

    def _suggestion(self, candidate, existing, now):
        identifier = hashlib.sha256(candidate.subject.encode()).hexdigest()[:24]
        return ProactiveSuggestion(
            suggestion_id=identifier,
            kind=candidate.kind,
            subject=candidate.subject,
            message=candidate.message,
            reason=candidate.reason,
            confidence=float(candidate.confidence),
            source_ids=tuple(candidate.source_ids),
            sensitive=candidate.sensitive,
            action=None if candidate.action is None else dict(candidate.action),
            status=(
                existing.status
                if existing is not None
                else ProactiveSuggestionStatus.PENDING
            ),
            created_at=existing.created_at if existing is not None else now,
            updated_at=now,
            expires_at=now + timedelta(hours=self.policy.expiry_hours),
            snoozed_until=(
                existing.snoozed_until if existing is not None else None
            ),
            delivered_channels=(
                existing.delivered_channels if existing is not None else ()
            ),
        )

    def _expire(self, now):
        if hasattr(self._store,'expire_nights'):self._store.expire_nights(now.timestamp())
        for record in self._store.list_records():
            if (
                record.status in {
                    ProactiveSuggestionStatus.PENDING,
                    ProactiveSuggestionStatus.SNOOZED,
                }
                and record.expires_at <= now
            ):
                self._store.upsert(replace(
                    record,
                    status=ProactiveSuggestionStatus.EXPIRED,
                    metadata={k:v for k,v in record.metadata.items() if k!='adjustment'},
                    updated_at=now,
                ))

    def _bound_pending(self):
        records = sorted(
            (
                record for record in self._store.list_records()
                if record.metadata.get('kind') not in ('watch','overnight') and record.status in {
                    ProactiveSuggestionStatus.PENDING,
                    ProactiveSuggestionStatus.SNOOZED,
                }
            ),
            key=lambda item: (-item.confidence, item.created_at, item.suggestion_id),
        )
        for record in records[self.policy.maximum_pending:]:
            self._store.delete(record.suggestion_id)

    def _current(self, conversation_id):
        identifier = self._current_by_conversation.get(conversation_id)
        if identifier is not None:
            record = self._store.get(identifier)
            if record is not None and record.subject.startswith('insight:'):
                return next((r for r in self.pending() if r.suggestion_id==identifier),None)
            if record is not None:
                return record
        records = self.pending()
        if not records:
            return None
        self._current_by_conversation[conversation_id] = records[0].suggestion_id
        return records[0]

    @staticmethod
    def _missing():
        return {
            "status": "clarification_required",
            "message": "There is no current suggestion to apply.",
        }
