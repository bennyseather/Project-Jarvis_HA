"""Attributed information tools. Qwen owns language; these adapters own sources."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from copy import deepcopy
from dataclasses import asdict, is_dataclass
from datetime import datetime, timedelta
import json
import math
import re
import time
from zoneinfo import ZoneInfo

from jarvis.assistant_date_claims import WEEKDAY_PERIODS, weekday_occurrence_start
from jarvis.assistant_protocol import ToolError, digest, result, redact_data
from jarvis.calendar_context import current_calendar_access
from jarvis.household_speaker import age_fields, shared_knowledge_enabled

ZONE = ZoneInfo('Europe/Oslo')
CALENDARS = {'family':'calendar.familiekalender', 'work':'calendar.work_reach', 'travel':'calendar.jarvis_travels'}


def plain(value):
    if is_dataclass(value):
        value = asdict(value)
    return json.loads(json.dumps(value, ensure_ascii=False, default=lambda x: getattr(x, 'value', str(x))))


class SourceTools:
    def __init__(self, owner, inference=None):
        self.owner, self.container, self.profile = owner, owner.container, owner.profile
        self.inference = inference
        self.note_cache = OrderedDict()
        self.tip_cooldowns = OrderedDict()

    def request_time(self,state):
        value=state.turn.get('requested_at')
        return (datetime.fromisoformat(value) if value else self.owner.now()).astimezone(ZONE)

    async def explain_notes(self, rows, *, allow_inference=True):
        """Attach a checked source translation; keep the exact originals.

        This is source preparation, independent of the user's intent/language.
        It never supplies an appointment, permission or new practical advice.
        The bounded cache is private RAM and keyed by model and full source.
        """
        if getattr(self.owner.provider,'assistant_primary_note_translation',False):
            self.require_household()
            return  # Original notes remain intact for the primary and its self-check.
        from jarvis.organiser_english import NORWEGIAN
        method=getattr(getattr(self.owner,'provider',None),'organiser_summary',None)
        if not self.inference or not callable(method):allow_inference=False
        deadline=time.monotonic()+18
        for row in rows:
            self.require_household()
            if row['source_id'] not in self.allowed:
                raise ToolError('calendar_forbidden','Calendar access changed',status='forbidden')
            row.pop('organiser_translation',None)
            source=redact_data(row.get('notes',''))
            if not source or not NORWEGIAN.search(source):continue
            key=digest([getattr(getattr(self.owner.provider,'policy',None),'model',''),source])
            cached=self.note_cache.pop(key,None)
            if not cached or time.monotonic()-cached[0]>(600 if cached[1]['status']=='checked' else 30):
                if not allow_inference:continue
                try:
                    remaining=deadline-time.monotonic()
                    if len(source)>3000 or remaining<1:raise ValueError('notes_bound')
                    text=await self.inference(method,source=source,timeout_seconds=remaining)
                    cached=(time.monotonic(),{'status':'checked','language':'en','text':text,
                        'basis':'Same-model translation and bilingual check of these original notes; not independent verification.'})
                except asyncio.CancelledError:raise
                except Exception:
                    cached=(time.monotonic(),{'status':'unavailable','language':'en',
                        'basis':'Checked translation unavailable; original organiser notes remain authoritative.'})
            self.require_household()
            if row['source_id'] not in self.allowed:
                raise ToolError('calendar_forbidden','Calendar access changed',status='forbidden')
            self.note_cache[key]=cached
            while len(self.note_cache)>32:self.note_cache.popitem(last=False)
            row['organiser_translation']=deepcopy(cached[1])

    def require_household(self):
        access = current_calendar_access.get()
        if not access.actor or not access.read or not shared_knowledge_enabled(self.profile._data):
            raise ToolError('household_read_forbidden', 'This session does not have household read access', status='forbidden')

    @property
    def allowed(self):
        return frozenset(getattr(self.container, 'proactive_allowed_entities', ()))

    def people(self, members):
        valid = {p['id'] for p in self.profile._data['members']}
        if not isinstance(members, list) or not set(members) <= valid:
            raise ToolError('unknown_member', 'Choose member IDs returned by the household directory')
        return set(members) or valid

    def source(self, name, revision, **kw):
        return {'source_id':name, 'revision':str(revision), 'observed_at':self.owner.now().isoformat(), **kw}

    @staticmethod
    def calendar_information(entity):
        name=next((k for k,v in CALENDARS.items() if v==entity),None)
        return {'source_kind':'Work Reach mirror' if name=='work' else 'connected calendar',
            'ownership':'shared household' if name=='family' else 'Benny owner calendar' if name in ('work','travel') else 'not inferred',
            'upstream_completeness':'Not established by an HA event read. Read existing refresh telemetry with calendar_health; this does not provide corporate-mailbox access.'}

    def sources_list(self, a, state):
        self.require_household()
        rows = []
        entities = sorted(e for e in self.allowed if e.startswith('calendar.'))
        for entity in entities:
            name = next((k for k,v in CALENDARS.items() if v == entity), 'calendar')
            rows.append({'source_handle':state.handle('source', {'entity':entity, 'name':name}),
                         'source_id':entity, 'kind':'calendar', 'status':'authorised_connectivity_checked_on_read',
                         **self.calendar_information(entity),
                         'owner_member_ids':['benny'] if name in ('work','travel') else [],
                         'shared_with_member_ids':[p['id'] for p in self.profile._data['members']] if name=='family' else [],
                         'scope': 'shared household' if name=='family' else 'Benny owner calendar' if name in ('work','travel') else 'connected calendar, ownership not inferred'})
        documentation={'status':'unavailable','search_tool':'docs_search','read_tool':'docs_read',
            'meaning':'Documentation is a separate admitted source, not the household profile or calendar.'}
        catalogue=getattr(self,'documentation',None)
        if catalogue is not None:
            try:
                catalogue.load()
                documentation.update(status='available',document_count=len(catalogue.documents))
            except (ToolError,ValueError,OSError):
                documentation['meaning']='The admitted documentation catalogue could not be read. This does not mean the requested document does not exist.'
        home={}
        for entity in sorted(self.allowed):
            domain=entity.split('.')[0]
            if domain=='calendar':continue
            home.setdefault(domain,[]).append(entity)
        # The same bounded name directory is supplied for every turn. It is
        # policy metadata, not a state read or a choice based on user wording.
        names=[]
        for offset in range(4):
            for domain,entities in sorted(home.items()):
                if offset<len(entities) and len(names)<96:
                    names.append({'entity_id':entities[offset],'domain':domain})
        return result({'sources':rows, 'documentation':documentation,
                       'home_entity_directory':{'entries':names,'total':sum(map(len,home.values())),
                           'omitted':sum(map(len,home.values()))-len(names),
                           'meaning':'Permitted entity names/IDs only. These can name household devices, not people. Discover full names with home_discover, then read state with home_read; no current state has been observed here.'},
                       'other_sources':['shared household profile','retained memory','confirmed activity catalogue','dated preparation reports','permitted HA state','documentation','public research','football'],
                       'missing_coverage':'Unconnected personal calendars and excluded tenant spaces are not covered.'})

    async def calendar_health(self,a,state):
        self.require_household()
        from jarvis.calendar_freshness import collect,SOURCES
        requested=a.get('source_handles',[])
        entities=set()
        for handle in requested:
            entity=handle if handle in CALENDARS.values() else state.get(handle,'source')['entity']
            if entity not in self.allowed or entity not in CALENDARS.values():
                raise ToolError('calendar_forbidden','Choose an authorised calendar with existing refresh telemetry.',status='forbidden')
            entities.add(entity)
        if not requested:entities={e for e in CALENDARS.values() if e in self.allowed}
        names=[name for name,row in SOURCES.items() if row[0] in entities]
        records=await collect(self.container.home_assistant,names,self.owner.now(),include_metadata=True) if names else {}
        # Access can be revoked while the bounded read is in flight.
        self.require_household()
        if not entities<=self.allowed:
            raise ToolError('calendar_forbidden','Calendar access changed during the health read.',status='forbidden')
        rows=[]
        for name in names:
            record=records.get(name,{'entity_id':SOURCES[name][0],'name':SOURCES[name][2],
                'status':'unknown','last_success':None,'last_attempt':None,'last_failure':None,
                'basis':'Refresh telemetry is not available from this client.'})
            record=deepcopy(record);combined=record.pop('status')
            refresh=record.pop('receipt_status',combined if combined in ('fresh','stale','failed','refreshing','incomplete') else 'unknown')
            source_state=record.pop('source_state','unknown')
            monitored=record.pop('monitoring_enabled',None)
            rows.append({**record,'refresh_status':refresh,
                'source_availability':'available' if source_state in ('on','off') else 'unavailable' if source_state=='unavailable' else 'unknown',
                'refresh_monitoring':'configured' if monitored is True else 'not_configured' if monitored is False else 'unknown',
                'meaning':'Refresh status describes the last Jarvis-requested source refresh; availability describes the current HA calendar response. A failed refresh does not show that an appointment was deleted or never added.',
                'ownership':'shared household' if name=='family' else 'Benny owner calendar',
                'source_kind':'Work Reach mirror' if name=='work' else 'connected calendar'})
        return result({'calendars':rows,'observed_at':self.owner.now().isoformat()},
            status='ok' if rows else 'ok_empty',
            sources=[self.source('calendar_refresh_telemetry',digest(rows))],coverage={
                'scope':'Existing Jarvis-requested refresh receipts and source connectivity only.',
                'limitations':'A fresh receipt does not prove upstream publication or a complete calendar. '
                    'Unknown telemetry is not a calendar outage. No corporate mailbox was read and no refresh was requested.'})

    async def included_calendar_health(self,entities,state):
        """Package bounded provenance for only the primary-selected calendars."""
        if not getattr(self.owner.provider,'assistant_compact_context',False):return None
        known=sorted(set(entities)&set(CALENDARS.values()))
        if not known:return None
        health=await self.calendar_health({'source_handles':known},state)
        state.last_trace.append({'tool':'calendar_health','status':health['status'],
            'included_with_selected_calendar_read':True})
        state.turn.setdefault('read_observations',[]).append({'tool':'calendar_health','status':health['status'],
            'data':deepcopy(health['data']),'coverage':deepcopy(health['coverage']),
            'basis':'Actual telemetry read included with the primary-selected calendar read'})
        return health

    def observed_read(self,name,value,state):
        """Credit an actual nested source read, not an inferred tool alias."""
        if getattr(self.owner.provider,'assistant_compact_context',False):
            state.turn.setdefault('read_observations',[]).append({'tool':name,
                'status':value['status'],'data':deepcopy(value.get('data')),
                'coverage':deepcopy(value.get('coverage')),'error':deepcopy(value.get('error')),
                'basis':'Actual source read, including when called inside a combined tool'})
        return value

    def household_read(self, a, state):
        self.require_household()
        selected = self.people(a.get('member_ids', []))
        today=self.owner.now().astimezone(ZONE).date()
        as_of=today
        if a.get('as_of_date'):
            from datetime import date
            try:
                as_of=date.fromisoformat(a['as_of_date'])
                if abs((as_of-today).days)>730:raise ValueError()
            except (TypeError,ValueError):raise ToolError('invalid_age_date','Choose a valid age date within two years of today')
        context = self.profile.context()
        context['confirmed_routine_overrides']=[deepcopy(r) for r in self.profile._data.get('routine_overrides',[])
            if r['person'] in selected and (r['kind']!='no_school' or r['on']>=today.isoformat() or a.get('as_of_date')==r['on'])]
        names = {p['preferred_name'] for p in self.profile._data['members'] if p['id'] in selected}
        context['household_profiles'] = [p for p in context.get('household_profiles',[]) if p['id'] in selected]
        for p in context['household_profiles']:
            raw = next(r for r in self.profile._data['members'] if r['id']==p['id'])
            calculated=age_fields(raw.get('birth_date',{}),today=as_of)
            p.update(calculated)
            if raw['preferred_name'] in context.get('approved_personal_details',{}):
                context['approved_personal_details'][raw['preferred_name']].update(calculated)
        context['approved_personal_details'] = {k:v for k,v in context.get('approved_personal_details',{}).items() if k in names}
        context['confirmed_activity_profiles'] = [p for p in context.get('confirmed_activity_profiles',[]) if p['person'] in selected]
        # The profile's local day affects birthday/age facts; wall-clock ticks
        # are observation metadata, not a new version of those same facts.
        context['household_local_date'] = today.isoformat()
        context['age_as_of']=as_of.isoformat()
        # Exact topic selection is a projection, never another intent parser.
        topics = set(a.get('topics', []))
        keys = {'household_profiles','approved_personal_details','shared_facts','knowledge_policy','household_local_date','age_as_of'}
        if topics & {'all','routine','routines','school','work'}:
            keys.update(k for k in context if 'routine' in k or 'household' in k)
        if topics & {'all','rooms','relationships','directory'}:
            keys.add('directory')
        if topics & {'all','activities'}:
            keys.add('confirmed_activity_profiles')
        if topics & {'all','notes','preferences'}:
            keys.add('shared_household_notes')
        data = {k:v for k,v in context.items() if k in keys}
        # One person-focused read spans the existing authorised knowledge
        # sources; a preference need not live in the static profile file.
        details = self.owner.store.relevant(' '.join(a.get('topics',[])),sorted(selected),maximum=8)
        if details:
            data['retained_details'] = [{k:v for k,v in r.items() if k!='id'} |
                {'memory_handle':state.handle('memory',{'id':r['id'],'revision':digest(r)})} for r in details]
        manager = getattr(self.container,'personality_manager',None)
        if manager and topics & {'all','personality','style'}:
            data['personality'] = manager.profile().context()
        if getattr(self.owner.provider,'assistant_agent_api',False):
            data['profile_read_scope']={
                'requested_sections':sorted(topics),'returned_sections':sorted(data),
                'not_returned_sections':sorted(set(context)-set(data)),
                'meaning':'Only the requested usual/profile sections were read. An unreturned section is not an empty search. No dated calendar appointments were read here.'}
        return result(data, sources=[self.source('household_profile', self.profile._data['revision']),
                                     self.source('household_memory',self.owner.store.revision)])

    def _personal_lighting(self, area, subject, text):
        """Supply only one unambiguous current quotation for Qwen to assess."""
        adaptive = self.container.adaptive_preferences
        period = adaptive.lighting_period(text)
        if not period:
            return None
        matches = []
        for item in self.owner.store.relevant(area, [subject], maximum=5000):
            quote = item.get('quote') or ''
            if (item.get('kind') != 'preference' or item.get('subjects') != [subject]
                    or not item.get('currently_applicable') or item.get('temporal_state') != 'current'
                    or any(item.get(k) for k in ('when_quote','valid_from','valid_until','date_unresolved'))
                    or len(quote)>320 or adaptive.mentioned_areas(quote) != [area]
                    or adaptive.lighting_period(quote) not in (period,'general')
                    or len(adaptive.brightness_values(quote)) != 1):
                continue
            matches.append(quote)
        if len(matches)==1:
            return {'subject':subject,'area':area,'quotation':matches[0]}

    def memory_search(self, a, state):
        state.turn.pop('shared_correction_target',None)
        self.require_household()
        members = self.people(a.get('member_ids', []))
        query = a['query']
        area = state.turn.get('approved_lighting_area')
        if area and a == state.turn.get('selected_memory_search'):
            if a.get('member_ids'):
                if len(a['member_ids'])!=1 or query!=area:
                    raise ToolError('ambiguous_preference','Choose one member and one area')
                personal=self._personal_lighting(area,a['member_ids'][0],state.turn['text'])
                return result({'approved_lighting':personal},status='ok' if personal else 'ok_empty',
                              sources=[self.source('household_memory',self.owner.store.revision)])
            setting = self.container.adaptive_preferences.household_lighting(area,state.turn['text'])
            return result({'approved_lighting':setting},status='ok' if setting else 'ok_empty',
                          sources=[self.source('adaptive_preferences',digest(setting))])
        memories = self.owner.store.relevant(query, sorted(members), maximum=5000,include_historical=True)
        if not a.get('include_historical',False):
            memories=[m for m in memories if m.get('status') not in ('superseded','retracted')]
        if query=='*' and not a.get('member_ids'):
            known_ids={r['id'] for r in memories}
            memories.extend(m for m in self.owner.store.memories(include_historical=True) if not m.get('subjects') and m['id'] not in known_ids
                and (a.get('include_historical') or m.get('status') not in ('superseded','retracted')))
        rows = []
        for item in memories:
            if state.turn.get('shared_fact_search') and (item.get('scope') != 'household' or item.get('subjects')
                    or item.get('kind') != 'fact' or not item.get('currently_applicable')):
                continue
            row = deepcopy(item)
            row.pop('id',None)
            row['_reference']={'kind':'memory','value':{'id':item['id'], 'revision':digest(item)}}
            rows.append(row)
        # Older explicit knowledge/episodes remain reachable, not copied away.
        terms = set(re.findall(r'[^\W_]+',query.casefold()))
        legacy_revisions={}
        for name in ('memory_store','knowledge_store'):
            if state.turn.get('shared_fact_search'):
                break
            store = getattr(self.container,name,None)
            if not store:
                continue
            records=store.list_records()
            legacy_revisions[name]=digest([plain(r) for r in records])
            for record in records:
                value = plain(record)
                if isinstance(value,dict):
                    if value.get('status','active')!='active' and not a.get('include_historical'):continue
                    expiry=value.get('expires_at')
                    expired=bool(expiry and datetime.fromisoformat(expiry.replace('Z','+00:00'))<=self.owner.now())
                    if expired and not a.get('include_historical'):continue
                if isinstance(value,dict) and (query=='*' or terms.intersection(re.findall(r'[^\W_]+',str(value.get('content','')).casefold()))):
                    # Approved records, not credentials or arbitrary store metadata.
                    content = value.get('content','')
                    from jarvis.companion_store import secret
                    if not secret(content):
                        rows.append({'kind':name, 'content':content, 'source':value.get('source'),
                                     'created_at':value.get('created_at'),'status':value.get('status'),
                                     'currently_applicable':not expired and value.get('status','active')=='active',
                                     '_reference':{'kind':'legacy_memory','value':{'store':name,'id':value.get('memory_id') or value.get('knowledge_id'),'revision':digest(value)}}})
        revision=digest([self.owner.store.revision,legacy_revisions])
        key_parts=[query,sorted(members),bool(a.get('include_historical'))]
        if state.turn.get('shared_fact_search'):
            key_parts.append('current_shared_facts')
        query_key=digest(key_parts)
        offset=0
        if a.get('cursor'):
            page=state.get(a['cursor'],'memory_search_cursor')
            if page['revision']!=revision or page['query']!=query_key:
                raise ToolError('memory_search_changed','Retained details or the query changed; start the search again')
            offset=page['offset']
        selected=deepcopy(rows[offset:offset+30])
        for row in selected:
            ref=row.pop('_reference');row['memory_handle']=state.handle(ref['kind'],ref['value'])
        if (state.turn.get('shared_fact_search') and a==state.turn.get('selected_memory_search')
                and 'replace_selected_detail' in (state.turn.get('primary_governed_choices') or {}).values()
                and len(rows)==1 and len(selected)==1):
            state.turn['shared_correction_target']=selected[0]['memory_handle']
        cursor=state.handle('memory_search_cursor',{'query':query_key,'revision':revision,'offset':offset+30}) if offset+30<len(rows) else ''
        return result({'memories':selected,'cursor':cursor}, status='ok' if selected else 'ok_empty',
                      sources=[self.source('household_memory',self.owner.store.revision)]+[self.source(k,v) for k,v in legacy_revisions.items()],
                      coverage={'returned':len(selected),'total_matches':len(rows),'truncated':bool(cursor),'retention':'until corrected/deleted; validity is separate'})

    def activity_read(self, a, state):
        self.require_household()
        member = a['member_id']
        self.people([member])
        rows = deepcopy([r for r in self.profile._data.get('activity_profiles',[]) if r['person']==member])
        if a.get('activity_handle'):
            selected=state.get(a['activity_handle'],'activity')
            rows=[row for row in rows if row['id']==selected]
        for row in rows:
            row['activity_handle'] = state.handle('activity', row['id'])
            row['basis'] = 'Confirmed usual knowledge, not an appointment or proof of attendance'
            row['equipment_labels']=self.equipment_labels(row.get('equipment',[]))
        return result({'scope':'usual_activity_defaults_only','dated_organiser_notes':'not_read_here',
            'activities':rows}, status='ok' if rows else 'ok_empty',
            sources=[self.source('activity_profiles',self.profile._data['revision'])])

    @staticmethod
    def equipment_labels(items):
        # Localisation of existing source values only: no guessed kit, intent
        # routing, translated proper names or automatic profile edits.
        known={'sheet music':{'en-GB':'sheet music','nb-NO':'noter','nn-NO':'notar'},
            'instrument':{'en-GB':'instrument','nb-NO':'instrument','nn-NO':'instrument'},
            'water':{'en-GB':'water','nb-NO':'vann','nn-NO':'vatn'},
            'water bottle':{'en-GB':'water bottle','nb-NO':'vannflaske','nn-NO':'vassflaske'}}
        return [{'source':item,**known[item.casefold()]} for item in items if item.casefold() in known]

    def time_resolve(self, a, state):
        # Qwen proposes explicit intervals. No phrase parser can change them.
        now = self.request_time(state)
        period=a.get('period')
        if period and period!='explicit':
            day=now.replace(hour=0,minute=0,second=0,microsecond=0)
            monday=day-timedelta(days=day.weekday())
            if period in ('today','tomorrow'):
                start=day+timedelta(days=period=='tomorrow');end=start+timedelta(days=1)
            elif period in ('this_week','next_week'):
                start=monday+timedelta(days=7*(period=='next_week'));end=start+timedelta(days=7)
            elif period in ('this_weekend','next_weekend'):
                start=monday+timedelta(days=5+7*(period=='next_weekend'));end=start+timedelta(days=2)
            elif period in ('next_weekday','weekday_this_week','upcoming_weekday'):
                if 'weekday' not in a:
                    raise ToolError('weekday_missing','Use weekday0=Monday through6=Sunday',missing=['weekday'])
                start=weekday_occurrence_start(day,a['weekday'],period)
                end=start+timedelta(days=1)
            else:
                ref=state.get(a.get('task_handle',''),'task')
                anchor=datetime.fromisoformat(ref['start']).astimezone(ZONE).replace(hour=0,minute=0,second=0,microsecond=0)
                start=anchor-timedelta(days=anchor.weekday())+timedelta(days=7)
                end=start+timedelta(days=7)
            value={'start':start.isoformat(),'end':end.isoformat(),'original_phrase':a['original_phrase'],'period':period}
            handle=state.handle('date_range',value)
            state.turn['date_handles']=list(dict.fromkeys(state.turn.get('date_handles',[])+[handle]))
            return result({'date_handle':handle,**value,
                           'start_weekday':start.strftime('%A'),'timezone':'Europe/Oslo'})
        if not a.get('proposed_start') or not a.get('proposed_end'):
            raise ToolError('date_parameters_missing','Choose period and weekday for relative dates, or proposed_start/end for explicit dates',missing=['period'])
        start, end = self.range(a['proposed_start'], a['proposed_end'])
        value={'start':start.isoformat(),'end':end.isoformat(),'original_phrase':a['original_phrase'],'period':'explicit'}
        handle=state.handle('date_range',value)
        state.turn['date_handles']=list(dict.fromkeys(state.turn.get('date_handles',[])+[handle]))
        return result({'date_handle':handle,**value,'end_exclusive':end.isoformat(),'weekday':start.strftime('%A'),'timezone':'Europe/Oslo'})

    def date_weekday(self,a,state):
        weekdays=['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday']
        return self.time_resolve({'period':WEEKDAY_PERIODS[a['occurrence']],
            'weekday':weekdays.index(a['weekday']),'original_phrase':a['occurrence']+' '+a['weekday'],'timezone':'Europe/Oslo'},state)

    def date_period(self,a,state):
        args={'period':a['period'],'original_phrase':a['period'],'timezone':'Europe/Oslo'}
        if a.get('task_handle'):args['task_handle']=a['task_handle']
        elif a['period']=='following_week' and state.tasks:args['task_handle']=state.tasks[-1]['task_handle']
        return self.time_resolve(args,state)

    def date_days_ahead(self,a,state):
        start=self.request_time(state);end=start+timedelta(days=a['days'])
        return self.date_validate({'start':start.isoformat(),'end':end.isoformat()},state)

    def date_validate(self,a,state):
        return self.time_resolve({'period':'explicit','proposed_start':a['start'],'proposed_end':a['end'],
            'original_phrase':'Explicit supplied interval','timezone':'Europe/Oslo'},state)

    async def calendar_lookup(self,a,state):
        from jarvis.assistant_agent_api import calendar_lookup
        return await calendar_lookup(self,a,state)

    async def calendar_weekday(self,a,state):
        interval=self.date_weekday(a,state)['data']
        return await self.calendar_search({**{k:v for k,v in a.items() if k in ('member_ids','source_handles','query')},
            'date_handle':interval['date_handle']},state)

    async def calendar_period(self,a,state):
        interval=self.date_period(a,state)['data']
        return await self.calendar_search({**{k:v for k,v in a.items() if k in ('member_ids','source_handles','query')},
            'date_handle':interval['date_handle']},state)

    async def calendar_upcoming(self,a,state):
        interval=self.date_days_ahead({'days':a.get('days',31)},state)['data']
        return await self.calendar_search({**{k:v for k,v in a.items() if k in ('member_ids','source_handles','query')},
            'date_handle':interval['date_handle']},state)

    async def calendar_date(self,a,state):
        from datetime import date
        try:
            day=date.fromisoformat(a['date'])
            if day.isoformat()!=a['date']:raise ValueError()
        except (ValueError,TypeError):
            raise ToolError('invalid_calendar_date','Choose the explicit YYYY-MM-DD date yourself; no calendar was read') from None
        start=datetime(day.year,day.month,day.day,tzinfo=ZONE)
        interval=self.date_validate({'start':start.isoformat(),'end':(start+timedelta(days=1)).isoformat()},state)['data']
        return await self.calendar_search({**{k:v for k,v in a.items() if k in ('member_ids','source_handles','query')},
            'date_handle':interval['date_handle']},state)

    async def calendar_window(self,a,state):
        interval=self.date_validate(a,state)['data']
        return await self.calendar_search({**{k:v for k,v in a.items() if k in ('member_ids','source_handles','query')},
            'date_handle':interval['date_handle']},state)

    def range(self, start, end, maximum=32):
        try:
            a, b = (datetime.fromisoformat(x.replace('Z','+00:00')) for x in (start,end))
            if not a.tzinfo or not b.tzinfo or not 0 < b.timestamp()-a.timestamp() <= maximum*86400+3600:
                raise ValueError()
            if abs((a.astimezone(ZONE).date()-self.owner.now().astimezone(ZONE).date()).days)>730:
                raise ValueError()
            return a.astimezone(ZONE), b.astimezone(ZONE)
        except (ValueError,TypeError):
            raise ToolError('invalid_interval','Give explicit timezone-aware start/end within a bounded calendar window')

    def default_calendar_sources(self, selected):
        entities=sorted(e for e in self.allowed if e.startswith('calendar.'))
        if getattr(self.owner.provider,'assistant_compact_context',False) and 'benny' not in selected:
            entities=[e for e in entities if e not in {CALENDARS['work'],CALENDARS['travel']}]
        return entities

    async def calendar_search(self, a, state):
        self.require_household()
        a=deepcopy(a)
        if not any(a.get(k) for k in ('date_handle','start','end')) and len(state.turn.get('date_handles',[]))==1:
            a['date_handle']=state.turn['date_handles'][0]
        if a.get('date_handle'):
            interval=state.get(a['date_handle'],'date_range')
            start,end=self.range(interval['start'],interval['end'])
        elif a.get('start') and a.get('end'):
            start,end = self.range(a['start'],a['end'])
        else:
            raise ToolError('calendar_interval_required','Resolve the requested relative date with date_weekday or date_period first; then use its date_handle',missing=['date_handle'])
        selected = self.people(a.get('member_ids', []))
        entities = [h if h in self.allowed and h.startswith('calendar.') else state.get(h,'source')['entity'] for h in a.get('source_handles',[])] or self.default_calendar_sources(selected)
        assigned_only = (state.turn.get('single_day_agenda') and len(a.get('member_ids', [])) == 1
                         and not state.turn.get('fresh_appointment_request') and not state.turn.get('selected_agenda_detail'))
        if any(e not in self.allowed for e in entities):
            raise ToolError('calendar_forbidden','That calendar is not shared',status='forbidden')
        if assigned_only and not entities:
            raise ToolError('calendar_forbidden','No calendar is shared for this read.',status='forbidden')
        rows, failures = [], []
        planner = getattr(self.profile,'_planner',None)
        failed_reads = state.turn.setdefault('failed_calendar_reads', {})
        detail = state.turn.get('selected_agenda_detail')
        for entity in entities:
            read_key = (entity,start.isoformat(),end.isoformat())
            if read_key in failed_reads:
                failures.append(dict(failed_reads[read_key]))
                continue
            try:
                raw = await self.fetch_calendar(entity,start,end)
                from jarvis.calendar_membership import identity, uid_identity
                state.calendar_observations=(state.calendar_observations+[{'source_id':entity,'start':start.isoformat(),'end':end.isoformat(),
                    'keys':{identity(e):digest(e) for e in raw if e.get('status')!='cancelled'},'status':'ok'}])[-32:]
                for original in raw:
                    if original.get('status')=='cancelled':
                        continue
                    row = self.event(original,entity,planner)
                    if state.turn.get('single_day_agenda') or detail:
                        occurrence = uid_identity(original)
                        if occurrence:
                            row['occurrence_id'] = occurrence
                    if detail and (selected != {detail['member']} or detail['member'] not in row['members']
                                   or (row.get('occurrence_id') or row['raw_revision']) != detail['occurrence']
                                   or (entity,row['key'],row['title'],row['start']) !=
                                      (detail['source'],detail['key'],detail['title'],detail['start'])):
                        continue
                    if (row['members'] or assigned_only) and not selected.intersection(row['members']):
                        continue
                    if datetime.fromisoformat(row['end'])<=start or datetime.fromisoformat(row['start'])>=end:
                        continue
                    rows.append(row)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failure = {'source_id':entity,'status':'unavailable','code':type(exc).__name__}
                failed_reads[read_key] = failure
                failures.append(failure)
                state.calendar_observations=(state.calendar_observations+[{'source_id':entity,'start':start.isoformat(),'end':end.isoformat(),'status':'unavailable'}])[-32:]
        rows.sort(key=lambda r:(r['start'],r['title']))
        state.turn.setdefault('calendar_queries',[]).append({'start':start.isoformat(),'end':end.isoformat(),
            'members':sorted(selected),'sources':entities,'complete':not failures})
        # Only explicit activity equivalence may coalesce distinct source events.
        unique = []
        for row in rows:
            equivalent = next((r for r in unique if row.get('equivalence') and row['equivalence']==r.get('equivalence')
                              and row['start']==r['start'] and row['end']==r['end'] and row['members']==r['members']),None)
            if equivalent:
                equivalent['notes'] += '\n'+row['notes']
                equivalent.setdefault('_equivalents',[]).append(row)
            else:
                unique.append(row)
        scope=digest([start.isoformat(),end.isoformat(),sorted(selected),sorted(entities)])
        routines=self.calendar_school_context(selected,start,end) if state.turn.get('primary_focus_enabled') else {}
        revision=digest([[(r['source_id'],r['key'],r['revision']) for r in rows],failures,
            routines] if routines else [[(r['source_id'],r['key'],r['revision']) for r in rows],failures])
        offset=0
        if a.get('cursor'):
            cursor=state.get(a['cursor'],'calendar_cursor')
            if cursor['scope']!=scope or cursor['revision']!=revision:
                raise ToolError('calendar_page_changed','The calendar window, profile or source changed; restart this search before continuing')
            offset=cursor['offset']
        page=deepcopy(unique[offset:offset+16])
        await self.explain_notes(page)
        def reference(row):
            return {'entity':row['source_id'],'key':row['key'],'revision':row['revision'],'raw_revision':row['raw_revision'],
                'start':start.isoformat(),'end':end.isoformat(),'event':deepcopy(row)}
        for row in page:
            equivalents=row.pop('_equivalents',[])
            if equivalents:
                row['equivalent_event_handles']=[state.handle('event',reference(other)) for other in equivalents]
            ref=reference(row)
            ref['equivalent_event_handles']=row.get('equivalent_event_handles',[])
            row['event_handle']=state.handle('event',ref)
        cursor=state.handle('calendar_cursor',{'scope':scope,'revision':revision,'offset':offset+16,
            'arguments':{'start':start.isoformat(),'end':end.isoformat(),'member_ids':sorted(selected),'source_handles':entities}}) if offset+16<len(unique) else ''
        task = {'members':sorted(selected),'start':start.isoformat(),'end':end.isoformat(),
                'goal':a.get('query',''), 'events':[{'handle':r['event_handle'],'title':r['title'],'start':r['start'],'end':r['end']} for r in page]}
        task['task_handle']=state.handle('task',{'members':sorted(selected),'start':start.isoformat(),'end':end.isoformat()})
        if not a.get('_bootstrap') and (not state.tasks or digest(state.tasks[-1])!=digest(task)):
            state.tasks = (state.tasks+[task])[-12:]
        last_day=end-timedelta(microseconds=1)
        human=lambda value:value.strftime('%A ')+str(value.day)+value.strftime(' %B %Y')
        health=await self.included_calendar_health(entities,state)
        refresh_limited=bool(health and any(row['refresh_status'] in ('failed','stale','incomplete')
            or row['source_availability']=='unavailable' for row in health['data']['calendars']))
        limitations=[{'source_id':row['entity_id'],'refresh_status':row['refresh_status'],
            'source_availability':row['source_availability']} for row in health['data']['calendars']
            if row['refresh_status'] in ('failed','stale','incomplete') or row['source_availability']=='unavailable'] if health else []
        return result({**({'source_limitations':limitations} if health else {}),
                      **({'occurrence_selection':'Only the previously selected occurrence still assigned to this member is included. An empty result means that occurrence could not be verified for this member.'} if detail else {}),
                      'query_scope':{'start':start.isoformat(),'start_weekday':start.strftime('%A'),
                          'end_exclusive':end.isoformat(),'end_exclusive_weekday':end.strftime('%A'),
                          'last_included_date':last_day.date().isoformat(),'last_included_weekday':last_day.strftime('%A'),
                          'human_included_dates':human(start)+' through '+human(last_day),
                          'member_ids':sorted(selected),'source_ids':entities,'timezone':'Europe/Oslo',
                          'meaning':'Only these connected calendars, people and dates were searched. An empty result is not a claim about other sources or dates.'},
                      'events':page,'cursor':cursor,'next_page_tool':'calendar_continue' if cursor else '',
                      **routines,
                      **({'source_health':health['data']} if health else {})},
                      status='partial' if failures or refresh_limited else 'ok' if page else 'ok_empty',
                      sources=[self.source(e,digest([r['revision'] for r in rows if r['source_id']==e]),valid_for=[start.isoformat(),end.isoformat()]) for e in entities if not any(f['source_id']==e for f in failures)]+(health['sources'] if health else [])+
                          ([self.source('household_profile',self.profile._data['revision'])] if routines else []),
                      coverage={'failures':failures,'total_returned':len(unique),'truncated':offset+16<len(unique),
                                **({'upstream_creation_or_deletion':'not_determined_by_this_read','refresh_limited':refresh_limited} if health else {}),
                                'source_information':{e:self.calendar_information(e) for e in entities},
                                'missing_event_meaning':'Not returned in this scoped read is not proof that an appointment was never created, deleted, or absent upstream. Check ownership, query scope and calendar_health before diagnosing missing appointments.',
                                'scope':('Connected calendars only; only events assigned to the selected member are included.'
                                         if assigned_only else 'Connected calendars only; routines are separate; unassigned events remain visible.'),
                                **({'assigned_only':True,
                                    'unrestricted_member_day':not any(a.get(k) for k in ('source_handles','query','cursor'))
                                        and start.time() == end.time() == datetime.min.time()
                                        and end.date() == start.date() + timedelta(days=1)}
                                   if assigned_only else {})})

    def calendar_school_context(self,selected,start,end):
        """Read usual school context for the primary's exact calendar people.

        Use the existing field-authorised profile projection, not raw personal
        fields or a language-intent guess. This is additional actual local
        source data; it never supplies attendance, a dated event or family credit.
        """
        self.require_household()
        start,end=self.range(start.isoformat(),end.isoformat())
        last_day=(end-timedelta(microseconds=1)).date()
        weekday_names=('monday','tuesday','wednesday','thursday','friday','saturday','sunday')
        queried_weekdays=set();day=start.date()
        while day<=last_day:
            queried_weekdays.add(weekday_names[day.weekday()]);day+=timedelta(days=1)
        context=self.profile.context()
        details=context.get('approved_personal_details',{})
        schools={}
        for member in self.profile._data['members']:
            if member['id'] not in selected:continue
            approved=details.get(member['preferred_name'],{})
            schools[member['preferred_name']]={key:deepcopy(approved[key])
                for key in ('school','school_routine') if key in approved}
            school=schools[member['preferred_name']].get('school')
            if isinstance(school,dict) and isinstance(school.get('weekly_hours'),dict):
                # This is the primary-selected query's local date projection,
                # not an inference from its question or an attendance record.
                school['weekly_hours']={day:hours for day,hours in school['weekly_hours'].items()
                    if day in queried_weekdays}
        # Include recorded dated exceptions for this requested window, even
        # when the window is not today. Other people and dates stay out.
        last=last_day.isoformat()
        overrides=[deepcopy(row) for row in self.profile._data.get('routine_overrides',[])
            if row['person'] in selected and row['kind']=='no_school'
            and start.date().isoformat()<=row['on']<=last]
        day_rows=[]
        if start.date()==last_day:
            weekday=weekday_names[last_day.weekday()]
            for member in self.profile._data['members']:
                fields=schools.get(member['preferred_name'])
                if not fields:continue
                school=fields.get('school')
                weekly_hours=school.get('weekly_hours') if isinstance(school,dict) else None
                hours=weekly_hours.get(weekday) if isinstance(weekly_hours,dict) else None
                finish=hours.get('end') if isinstance(hours,dict) else None
                status='recorded_usual_finish' if finish else 'no_recorded_usual_finish'
                if any(row['person']==member['id'] and row['on']==last and row.get('value') is True for row in overrides):
                    status='recorded_no_school_exception'
                day_rows.append({'member_id':member['id'],'date':last,'weekday':weekday,
                    'usual_finish':finish,'boundary_status':status})
        return {'approved_personal_details':schools,'confirmed_routine_overrides':overrides,
            **({'school_query_days':day_rows} if day_rows else {}),
            'school_context_scope':{'profile_revision':str(self.profile._data['revision']),
                'member_ids':sorted(selected),'start':start.isoformat(),'end_exclusive':end.isoformat(),
                'weekly_hours_projection':'Only weekdays intersecting this local query; full timetable remains in household_read.',
                'meaning':'Usual school timetable and recorded exceptions only. Attendance and holidays remain unconfirmed. '
                    'An unlisted weekday has no recorded usual school-finish boundary; do not invent an after-school window. '
                    'school_query_days is a literal date/weekday projection; a missing finish does not prove no school. '
                    'This profile read supplies no dated calendar appointment.'}}

    async def calendar_continue(self,a,state):
        cursor=state.get(a['cursor'],'calendar_cursor')
        return await self.calendar_search({**cursor['arguments'],'cursor':a['cursor']},state)

    async def fetch_calendar(self, entity, start, end):
        client = self.container.home_assistant
        if callable(getattr(client,'get_calendar_events',None)):
            raw = await asyncio.wait_for(client.get_calendar_events(entity,start,end),12)
        else:
            data = await asyncio.wait_for(client.call_service_response('calendar','get_events',
                {'entity_id':entity,'start_date_time':start.isoformat(),'end_date_time':end.isoformat()}),12)
            raw = data[entity]['events']
        if not isinstance(raw,list) or len(raw)>1000:
            raise ToolError('calendar_response','Calendar result exceeded its supported bound')
        return raw

    async def bootstrap(self, state, *, include_calendar=True):
        """Small shared context for every turn, independent of user phrasing.

        Source assembly, not classification. Other periods/sources remain
        tool-readable; this neither predicts intent nor caches action consent.
        """
        self.require_household()
        if getattr(self.owner.provider,'assistant_directory_bootstrap',False):
            # Source availability is broad, but a cold conversation need not
            # dump every member's unrelated facts into the model's context.
            # Qwen chooses the member/topic through the same permitted tools.
            known=[m for m in self.owner.store.memories(include_historical=True)
                if m.get('status') not in ('superseded','retracted')]
            preview=[]
            for memory in known:
                row={k:memory.get(k) for k in ('kind','subjects','quote','status','valid_from','valid_until','temporal_state')}
                if len(preview)>=6 or len(json.dumps(preview+[row],ensure_ascii=False).encode())>4800:break
                preview.append(row)
            people=[]
            for person in self.profile._data['members']:
                fields=[fact['key'] for fact in person.get('facts',[]) if fact.get('key')]
                if person.get('birth_date'):fields+=['birth_date','calculated_age']
                if person.get('schedule'):fields+=['usual_schedule']
                schedule=person.get('schedule')
                if (isinstance(schedule,dict) and isinstance(schedule.get('school'),dict)
                        and schedule['school'].get('weekly_hours')):
                    fields+=['usual_school_timetable']
                people.append({'id':person['id'],'preferred_name':person['preferred_name'],
                    'profile_fields':list(dict.fromkeys(fields))})
            directory=result({'household_directory':people,
                'retained_details_preview':preview,
                'personal_facts_read_tool':'household_read','retained_details_read_tool':'memory_search'},
                sources=[self.source('household_profile',self.profile._data['revision']),
                         self.source('household_memory',self.owner.store.revision)],
                coverage={'scope':'Profile field directory plus a bounded attributed memory preview. Read full personal facts with household_read and other retained knowledge with memory_search. This is not a negative search.',
                    'retained_preview_shown':len(preview),'retained_total':len(known),'retained_preview_complete':len(preview)==len(known)})
            catalogue=self.sources_list({},state)
            if getattr(self.owner.provider,'assistant_outcome_ledger',False):
                index=catalogue['data']
                devices=index['home_entity_directory']
                if len(json.dumps(devices['entries'],ensure_ascii=False).encode())>2048:
                    # Keep the exact permitted names discoverable on demand. This
                    # directory is included on every step, even in non-home chats.
                    devices.update(entries=[],omitted=devices['total'],
                        meaning='Permitted device names are available with home_discover. No device state was read.')
                sources=index['sources']
                if sources:
                    # These two statements apply identically to every listed
                    # calendar. Present them once, keeping each source and owner.
                    for field in ('status','upstream_completeness'):
                        common=sources[0].get(field)
                        if common and all(row.get(field)==common for row in sources):
                            index.setdefault('calendar_source_defaults',{})[field]=common
                            for row in sources:
                                del row[field]
            catalogue['data']['ownership_is_access_restriction']=False
            catalogue['data']['read_scope']='Current authorised household conversation; ownership identifies whose plans, not private knowledge.'
            catalogue['coverage']={'scope':'Permitted source catalogue only, not an observation of appointments or household facts.'}
            state.turn.setdefault('read_observations',[]).append({'tool':'sources_list','status':catalogue['status'],
                'data':deepcopy(catalogue['data']),'coverage':deepcopy(catalogue['coverage']),'basis':'current_bootstrap'})
            refresh=[] if getattr(self.owner.provider,'assistant_compact_context',False) else await self.refresh_selected_context(state)
            if getattr(self.owner.provider,'assistant_outcome_ledger',False):
                directory['data'].pop('retained_details_preview',None)
                directory['coverage']['scope']='Household member and available-field directory only; actual retained-fact contents are in a separate preview packet. Read personal fields with household_read.'
                directory['supplied_source_role']='index';catalogue['supplied_source_role']='index'
                memory=result({'retained_details':preview},
                    sources=[self.source('household_memory',self.owner.store.revision)],
                    coverage={'scope':'Actual bounded retained-fact preview, not a complete or negative search.',
                        'shown':len(preview),'total':len(known),'complete':len(preview)==len(known)})
                memory['supplied_source_role']='content'
                return [state.evidence(directory),state.evidence(catalogue),state.evidence(memory),*refresh]
            return [state.evidence(directory),state.evidence(catalogue),*refresh]
        profile=self.household_read({'topics':['all'],'member_ids':[]},state)
        keep={'household_profiles','approved_personal_details','retained_details','usual_household_routines','shared_household_notes',
              'confirmed_routine_overrides','routine_override_rules'}
        profile['data']={k:v for k,v in profile['data'].items() if k in keep}
        for person in profile['data'].get('household_profiles',[]):
            person.pop('professional_biography',None)
            person.pop('age_years',None);person.pop('age_as_of',None)
        for details in profile['data'].get('approved_personal_details',{}).values():
            birth=details.pop('birth_date',None)
            details.pop('age_years',None);details.pop('age_as_of',None)
            if birth:
                try:value=datetime.fromisoformat(birth)
                except (ValueError,TypeError):details['birthday']={'status':'unavailable','read_more_tool':'household_read'}
                else:details['birthday']={'day':value.day,'month':value.month,'month_name':value.strftime('%B')}
        profile['data'].pop('shared_household_notes',None)
        profile['coverage']={'scope':'Compact shared profile with birthday day/month. Full birth dates, host-calculated ages, biography, notes and routines remain available through household_read.',
                             'shared_note_count':len(self.profile._data.get('conversation_notes',[]))}
        known=[m for m in self.owner.store.memories(include_historical=True) if m.get('status') not in ('superseded','retracted')]
        other_stores=[name for name in ('memory_store','knowledge_store') if getattr(self.container,name,None) is not None]
        profile['coverage']['retained_detail_preview']={'shown':min(6,len(known)),'total':len(known),
            'scope':'Conversation memory preview; other authorised retained stores require search.',
            'other_retained_stores':other_stores,'complete':len(known)<=6 and not other_stores,'read_more_tool':'memory_search',
            'notice':'This is a bounded preview, not a negative search. Search retained details before saying a reported fact is unknown.'}
        if known:
            profile['data']['retained_details']=[{k:r.get(k) for k in ('kind','subjects','quote','status','valid_from','valid_until','temporal_state')} for r in known[:6]]
        if not include_calendar:
            for key in ('usual_household_routines','confirmed_routine_overrides','routine_override_rules'):
                profile['data'].pop(key,None)
            # Member school/work timetables are already part of this actual
            # profile read. Keep them as usual routines, so a missing calendar
            # appointment cannot look like missing timetable knowledge. Broad
            # household rules/overrides remain on-demand above.
        # Credit exactly the scope actually supplied before primary planning;
        # a compact preview is not a complete household or negative search.
        state.turn.setdefault('read_observations',[]).append({'tool':'household_read','status':profile['status'],
            'data':deepcopy(profile['data']),'coverage':deepcopy(profile['coverage']),'basis':'current_compact_bootstrap'})
        if not include_calendar:
            catalogue=self.sources_list({},state)
            catalogue['coverage']={'scope':'Permitted source catalogue, not an observation of appointments. Read dated calendars for schedule/preparation claims.'}
            state.turn['read_observations'].append({'tool':'sources_list','status':catalogue['status'],
                'data':deepcopy(catalogue['data']),'coverage':deepcopy(catalogue['coverage']),'basis':'current_bootstrap'})
            return [state.evidence(profile),state.evidence(catalogue),*await self.refresh_selected_context(state)]
        now=self.owner.now().astimezone(ZONE).replace(hour=0,minute=0,second=0,microsecond=0)
        sources=[e for e in CALENDARS.values() if e in self.allowed]
        # One busy work calendar must not push every family appointment out
        # of the shared first page. Fetch bounded source pages independently.
        pages=[await self.calendar_search({'start':now.isoformat(),'end':(now+timedelta(days=15)).isoformat(),
                'source_handles':[source],'_bootstrap':True},state) for source in sources]
        calendar=result({'events':[],'source_continuations':[]},sources=[],coverage={'failures':[],
            'scope':'Bounded first pages of family, work and travel; other dates/sources remain tool-readable.'})
        for source,page in zip(sources,pages):
            quota=16 if source==CALENDARS['family'] else 4
            calendar['data']['events'].extend(page['data']['events'][:quota])
            calendar['sources'].extend(page['sources'])
            calendar['coverage']['failures'].extend(page['coverage']['failures'])
            if page['data']['cursor'] or len(page['data']['events'])>quota:
                calendar['data']['source_continuations'].append({'source_id':source,'first_omitted_offset':quota})
        calendar['data']['events'].sort(key=lambda e:(e['start'],e['title']))
        concise=[]
        for event in calendar['data']['events']:
            value={k:event[k] for k in ('event_handle','title','start','end','members','location')}
            value['weekday']=datetime.fromisoformat(event['start']).strftime('%A')
            if event.get('usual_activity'):
                value['usual_activity']={k:event['usual_activity'].get(k) for k in ('activity','equipment','preparation','usual_venue')}
            value['organiser_notes_present']=bool(event['notes'])
            concise.append(value)
        calendar['data']['events']=concise
        return [state.evidence(profile),state.evidence(calendar),*await self.refresh_selected_context(state)]

    async def refresh_selected_context(self,state):
        """Refresh a bounded view of appointments already selected by Qwen.

        No user text is examined and no new person, date or topic is selected.
        These reads help the primary resume its own task after a detour. It
        still chooses which current evidence applies to the latest request.
        """
        self.require_household()
        chosen=[]
        for task in reversed(state.tasks[-8:]):
            for event in task.get('events',[]):
                handle=event.get('handle');ref=state.handles.get(handle,{})
                if ref.get('kind')=='event' and ref['value']['entity'] in self.allowed and handle not in chosen:
                    chosen.append(handle)
                if len(chosen)==2:break
            if len(chosen)==2:break
        if not chosen:return []
        arguments={'event_handles':chosen}
        try:
            # Source preparation must not start model work before the primary
            # turn. Exact original notes remain present; explicit tools can
            # request their existing checked translation when needed.
            fresh=await asyncio.wait_for(self.calendar_read(arguments,state,translate_notes=False),8)
            self.require_household()
            if any(state.get(handle,'event')['entity'] not in self.allowed for handle in chosen):
                raise ToolError('calendar_forbidden','Calendar access changed',status='forbidden')
        except ToolError as exc:
            if exc.status=='forbidden':raise
            code=exc.code
        except Exception:
            code='selected_context_unavailable'
        else:
            fresh=state.evidence(fresh)
            state.turn.setdefault('read_observations',[]).append({'tool':'calendar_read','status':fresh['status'],
                'data':deepcopy(fresh.get('data')),'coverage':deepcopy(fresh.get('coverage',{})),'basis':'primary_previously_selected_context_refresh'})
            state.evidence_reads[fresh['evidence_handle']]={'tool':'calendar_read','arguments':arguments}
            state.last_trace.append({'tool':'calendar_read','status':'ok','selected_context_refresh':True})
            return [{'context_role':'previous_primary_selection_only',
                'scope_notice':'These are previously selected appointments at their unchanged absolute dates, not a complete calendar search for the new request. A corrected person/date requires a new dated read; absence from this selection proves nothing about another date.',
                **fresh}]
        state.last_trace.append({'tool':'calendar_read','status':'unavailable','selected_context_refresh':True,'error':code})
        unavailable=result({'selected_event_handles':chosen},status='unavailable',coverage={
            'error':code,'notice':'Previously selected appointments could not be refreshed. This is not current calendar evidence; read or search again before appointment advice.'})
        return [state.evidence(unavailable)]

    def event(self, raw, entity, planner=None):
        from jarvis.household_briefing import interval
        from jarvis.calendar_membership import identity, assignment
        from jarvis.household_activities import calendar_meaning, equivalence_key, title_key
        name = next((k for k,v in CALENDARS.items() if v==entity),'calendar')
        parsed = interval(raw,event_context=True)
        if name=='family':
            meta = planner.assign(raw) if planner else assignment(raw,{p['id'] for p in self.profile._data['members']})
        else:
            meta = {'members':['benny'] if name in ('work','travel') else [],'notes':parsed.get('description',''), 'category':name}
        meaning = calendar_meaning(self.profile._data,parsed['title'],meta['members'],name,parsed.get('description',''))
        row = {'key':identity(raw), 'source_id':entity, 'source':name,'title':parsed['title'],
               'start':parsed['start'].isoformat(),'end':parsed['end'].isoformat(),'all_day':parsed['all_day'],
               'start_weekday':parsed['start'].astimezone(ZONE).strftime('%A'),
               'end_weekday':parsed['end'].astimezone(ZONE).strftime('%A'),
               'start_human_date':parsed['start'].astimezone(ZONE).strftime('%A ')+str(parsed['start'].astimezone(ZONE).day)+parsed['start'].astimezone(ZONE).strftime(' %B %Y'),
               'end_human_date':parsed['end'].astimezone(ZONE).strftime('%A ')+str(parsed['end'].astimezone(ZONE).day)+parsed['end'].astimezone(ZONE).strftime(' %B %Y'),
               'local_start_date':parsed['start'].astimezone(ZONE).date().isoformat(),'timezone':'Europe/Oslo',
               'members':meta['members'],'category':meta.get('category','other'),
               'location':parsed.get('location','') or meta.get('extracted_location',''),
               'notes':meta.get('notes',parsed.get('description','')), 'raw_revision':digest(raw),
               'revision':digest([raw,meta.get('members'),meta.get('category'),meta.get('extracted_location')]),
               'observed_at':self.owner.now().isoformat()}
        if meaning:
            profile = next(r for r in self.profile._data['activity_profiles'] if r['id']==meaning['id'])
            row['usual_activity'] = deepcopy(profile)
            row['usual_activity']['equipment_labels']=self.equipment_labels(profile.get('equipment',[]))
            row['equivalence'] = equivalence_key(self.profile._data,profile)
        elif (getattr(self.owner.provider,'assistant_compact_context',False)
                and shared_knowledge_enabled(self.profile._data)):
            # Supply the real catalogue reference even when the older display
            # annotator cannot derive a meaning from the current notes. This
            # is only an exact person/calendar/title join, never compatibility
            # inference, an occurrence assignment or an automatic route input.
            reference=next((r for r in self.profile._data.get('activity_profiles',[])
                if meta['members']==[r['person']] and name==r['source']
                and title_key(parsed['title'])==title_key(r['title'])),None)
            if reference:
                row['usual_activity_reference']={k:deepcopy(reference[k]) for k in
                    ('id','person','source','title','activity','equipment','preparation','usual_venue',
                     'duration_minutes','recorded_on','provenance') if k in reference}
                row['usual_activity_reference']['equipment_labels']=self.equipment_labels(reference.get('equipment',[]))
                row['usual_activity_reference']['basis']='Saved usual profile; compare with current notes. Not an occurrence confirmation or current override.'
        row['qualifications']={
            'venue':'Appointment venue supplied.' if row['location'] else (
                'The calendar location field is blank. The activity profile supplies a usual venue; confirmation for this occurrence is unknown.'
                if row.get('usual_activity') else 'The calendar location field is blank; the occurrence venue is unknown.'),
            'preparation':'The usual activity is a saved default. Current organiser instructions and dated exceptions replace or qualify corresponding defaults; add only compatible usual details. Required items are not reported packed. Missing notes do not mean no preparation is needed.',
            'attendance':'A calendar booking does not confirm actual attendance.'}
        row['qualifications']['journeys']='Calendar times and gaps exclude journeys. They do not establish whether a meal plus travel fits. Resolve the actual legs and use plan_calculate; unknown journeys are not zero minutes.'
        if getattr(self.owner.provider,'assistant_compact_context',False):
            # Derived provenance, not prewritten answer prose. Keep original
            # notes, kit and locations untouched and all final checks active.
            row['qualifications']={
                'venue_basis':'calendar_location' if row['location'] else (
                    'usual_profile_only_occurrence_unconfirmed' if row.get('usual_activity') else
                    'saved_reference_only_compatibility_unconfirmed' if row.get('usual_activity_reference') else 'unknown'),
                'instruction_priority':['current_organiser_notes','dated_exceptions','compatible_usual_defaults'],
                'required_items_prove_packed':False,'booking_proves_attendance':False,
                'calendar_gap_includes_journeys':False}
        if name in CALENDARS:
            from jarvis.planning_context import source_context
            row['reported_preparation'] = source_context(self.profile,raw,name,meta,self.owner.now().astimezone(ZONE))
        revision=[row['revision'],row.get('usual_activity'),row.get('reported_preparation')]
        if row.get('usual_activity_reference'):revision.append(row['usual_activity_reference'])
        row['revision']=digest(revision)
        return row

    async def calendar_read(self, a, state, *, translate_notes=True):
        self.require_household()
        if not a.get('event_handles'):
            raise ToolError('event_selection_required','This operation rereads selected appointments. No calendar was queried. Choose a dated calendar search, or ask for a genuinely missing day/person; an empty selection is not evidence of no plans.',missing=['event_handles'])
        rows = [];sources=[]
        fetched={}
        async def read_one(handle):
            ref = state.get(handle,'event')
            if ref['entity'] not in self.allowed:
                raise ToolError('calendar_forbidden','Calendar access changed',status='forbidden')
            start,end = self.range(ref['start'],ref['end'])
            cache_key=(ref['entity'],start.isoformat(),end.isoformat())
            if cache_key not in fetched:
                fetched[cache_key]=await self.fetch_calendar(ref['entity'],start,end)
                from jarvis.calendar_membership import identity
                state.calendar_observations=(state.calendar_observations+[{'source_id':ref['entity'],'start':start.isoformat(),'end':end.isoformat(),
                    'keys':{identity(e):digest(e) for e in fetched[cache_key] if e.get('status')!='cancelled'},'status':'ok'}])[-32:]
            from jarvis.calendar_membership import identity
            matches = [r for r in fetched[cache_key] if identity(r)==ref['key'] and r.get('status')!='cancelled']
            if len(matches)!=1:
                raise ToolError('event_changed','That appointment is missing or ambiguous; search again')
            row = self.event(matches[0],ref['entity'],getattr(self.profile,'_planner',None))
            if row['revision']!=ref['revision']:
                raise ToolError('event_changed','That appointment changed; search again before advising or writing')
            row['event_handle']=handle
            ref['event']=deepcopy(row)
            sources.append(self.source(row['source_id'],row['revision']))
            return row
        for handle in a['event_handles']:
            ref=state.get(handle,'event')
            row=await read_one(handle)
            equivalent_handles=ref.get('equivalent_event_handles',[])
            for other_handle in equivalent_handles:
                other=await read_one(other_handle)
                if not row.get('equivalence') or row['equivalence']!=other.get('equivalence') or any(row[k]!=other[k] for k in ('start','end','members')):
                    raise ToolError('equivalence_changed','The saved activity equivalence changed; search again before combining appointments')
                if other['notes'] and other['notes'] not in row['notes']:row['notes']+='\n'+other['notes']
            if equivalent_handles:row['equivalent_event_handles']=equivalent_handles
            ref['event']=deepcopy(row)
            rows.append(row)
        # Bootstrap may reuse an unchanged, still-valid checked translation,
        # but can never start inference. Never discard that source-bound result
        # merely because this refresh is not allowed to create a new one.
        await self.explain_notes(rows,allow_inference=translate_notes)
        for row in rows:state.get(row['event_handle'],'event')['event']=deepcopy(row)
        health=await self.included_calendar_health({row['source_id'] for row in rows},state)
        return self.observed_read('calendar_read',result({'events':rows,**({'source_health':health['data']} if health else {})},
            sources=sources+(health['sources'] if health else [])),state)

    async def preparation_read(self, a, state):
        data = await self.calendar_read(a,state)
        for row in data['data']['events']:
            row['preparation_rules'] = 'Organiser notes and dated exceptions qualify usual kit; no reported-ready fact means readiness unknown.'
        return data

    async def football_read(self, a, state):
        await self.owner.football.refresh()
        kind = {'update':'brief','table':'standings'}.get(a['topic'],a['topic'])
        # Facts only. The unified coordinator writes the final answer.
        from jarvis.football_wording import board
        data = board(self.owner.football,kind)
        if kind=='standings':
            from jarvis.football_updates import TEAM
            table=self.owner.football.current('standings')
            data['standings']=[{k:r[k] for k in ('team','rank','points','gamesPlayed','wins','ties','losses') if k in r} |
                {'supported_team':r['id']==TEAM} for r in table] if table is not None else []
        return result(data, status='ok' if data.get('sources') else 'unavailable', sources=data.get('sources',[]))

    async def home_discover(self, a, state):
        query = a.get('query','').casefold()
        if a.get('browse_catalogue') and query:
            raise ToolError('invalid_value','Catalogue browsing omits the name query. Choose browsing or a literal name filter.')
        domains = set(a.get('domains',[]))
        rows = await asyncio.wait_for(self.container.home_assistant.get_states(),10)
        found = []
        for row in rows:
            entity = row.get('entity_id','')
            attrs = row.get('attributes',{})
            if entity not in self.allowed or domains and entity.split('.')[0] not in domains:
                continue
            if query and query not in (entity+' '+str(attrs.get('friendly_name',''))).casefold():
                continue
            found.append({'entity_id':entity,'name':attrs.get('friendly_name',entity),
                'domain':entity.split('.')[0],'device_class':attrs.get('device_class')})
        found.sort(key=lambda r:r['entity_id'])
        scope=digest([query,sorted(domains),sorted(self.allowed)])
        revision=digest(found);offset=0
        if a.get('cursor'):
            cursor=state.get(a['cursor'],'home_cursor')
            if cursor['scope']!=scope or cursor['revision']!=revision:raise ToolError('home_catalogue_changed','The discovery scope or entity catalogue changed; start the search again')
            offset=cursor['offset']
        page=found[offset:offset+30]
        for row in page:row['entity_handle']=state.handle('entity',row['entity_id'])
        cursor=state.handle('home_cursor',{'scope':scope,'revision':revision,'offset':offset+30}) if offset+30<len(found) else ''
        broader={}
        if state.turn.get('primary_focus_enabled') and not found and (query or domains):
            broader['broader_discovery_call']={'tool':'home_discover','arguments':{'browse_catalogue':True}}
        return result({'entities':page,'cursor':cursor,
            'available_domains':sorted({entity.split('.')[0] for entity in self.allowed}),
            'applied_filters':{'literal_substring':a.get('query',''),'domains':sorted(domains)},**broader},
            status='ok' if page else 'ok_empty',coverage={'total':len(found),'truncated':bool(cursor),
                'scope':'Permitted entity catalogue matching these filters; not a device-state or availability read.'})

    def conversation_tip(self,state,advice,snapshot,data):
        """Personalise only in this conversation. Never enqueue or publish personal choices."""
        from jarvis.assistant_actions import ActionTools
        from jarvis.household_speaker import current_speaker
        manager=getattr(self.container,'proactive_manager',None)
        if not manager:return advice
        now=snapshot.captured_at
        if not manager.policy.enabled or manager.policy.is_quiet(now):
            return
        lights=[e for e in snapshot.entities if e.domain=='light' and e.friendly_name[:80]==advice['usually_switched_on_next']
                and (e.area_name or '').casefold()==advice['area'] and e.state=='off']
        if len(lights)!=1:return
        subject='lighting:'+lights[0].entity_id
        if manager._store.is_suppressed(subject) or any(
                r.subject==subject and (r.snoozed_until and r.snoozed_until>now or r.delivered_channels and r.expires_at>now)
                for r in manager._store.list_records()):
            return
        action=ActionTools(self.owner,self)
        if not current_speaker.get().member_id or not action.lighting_member(state):
            return advice
        key=action.reaction_key(state,advice['area'],'lighting')
        if not key:return advice
        history=action.lighting_reactions(key)
        if not history:return advice
        if (data['partial'] or data['exception_count'] or data['unknown_count'] or history['avoid_percent']
                or self.tip_cooldowns.get(key,now)>now):
            return
        level=history.get('usual_percent')
        if not level or level!=history['last_verified_percent']:return
        # Reserve the slot before yielding to inference, including concurrent chats.
        self.tip_cooldowns[key]=now+timedelta(minutes=manager.policy.cooldown_minutes)
        self.tip_cooldowns.move_to_end(key)
        if len(self.tip_cooldowns)>64:self.tip_cooldowns.popitem(last=False)
        return {**advice,'preferred_brightness_percent':level,'personal_verified_days':history['verified_days']}

    @staticmethod
    def instant(value):
        try:
            stamp=datetime.fromisoformat(value)
            if stamp.utcoffset() is not None:return stamp.astimezone(ZoneInfo('UTC'))
        except (ValueError,TypeError,OverflowError):
            pass

    @staticmethod
    def opening_rows(rows):
        found={}
        for row in rows:
            attrs=row.get('attributes') or {}
            key=row['entity_id']
            if not (key.startswith('binary_sensor.') and attrs.get('device_class') in
                    ('opening','window','door','garage_door') or key.startswith('cover.') and
                    attrs.get('device_class') in ('window','door','garage')):continue
            name=attrs.get('friendly_name','')
            if (isinstance(name,str) and re.fullmatch(r"[\w .()'-]{1,60}",name)
                    and redact_data(name)==name):found[key]=name
        return found

    async def recorded_openings(self,rows,now,scope,query):
        """Recorder start rows describe initial state, never an arrival or departure."""
        utc=now.astimezone(ZoneInfo('UTC'))
        names=self.opening_rows(rows)
        labels={'on':'open','off':'closed','open':'open','closed':'closed'}
        if scope=='opening_duration':
            matching=[r for r in rows if r['entity_id'] in names and
                      re.search(r'(?<!\w)'+re.escape(names[r['entity_id']])+r'(?!\w)',query,re.I)]
            if len(matching)!=1:return {'unique_sensor':False}
            row=matching[0]
            status=labels.get(row.get('state'),'unknown')
            stamp=self.instant(row.get('last_changed'))
            minutes=int((utc-stamp).total_seconds()//60) if stamp and stamp<=utc and status=='open' else None
            return {'device':names[row['entity_id']],'sensor_state':status,'reported_open_minutes':minutes}
        start=now.replace(hour=0,minute=0,second=0,microsecond=0)
        if scope=='events_since':
            if not re.fullmatch(r'(?:[01]?\d|2[0-3]):[0-5]\d',query):return {'time_unverified':True}
            hh,mm=map(int,query.split(':'))
            start=start.replace(hour=hh,minute=mm)
            if start.replace(fold=0).utcoffset()!=start.replace(fold=1).utcoffset() or start>=now:
                return {'time_unverified':True}
        begin=max(start.astimezone(ZoneInfo('UTC')),utc-timedelta(hours=24))
        facts={'from_local':begin.astimezone(ZONE).strftime('%H:%M'),'recorded_changes':[],
               'coverage':'limited to recorded opening sensors','record_available':False}
        if scope=='away_events':facts['departure_time']='unknown'
        history=getattr(self.container.home_assistant,'get_targeted_history',None)
        if not names or not callable(history) or begin>=utc:return facts
        keys=sorted(names)[:8]
        try:
            groups=await asyncio.wait_for(history(keys,begin,utc),1.5)
            changes=[]
            seen=set()
            for group in groups:
                if not group:continue
                key=group[0].get('entity_id')
                if key not in keys or key in seen:return facts
                seen.add(key)
                last=previous=None
                for entry in group:
                    if entry.get('entity_id',key)!=key:return facts
                    stamp=self.instant(entry.get('last_changed') or entry.get('last_updated'))
                    if not stamp or stamp>utc or last and stamp<last:return facts
                    status=labels.get(entry.get('state'))
                    if stamp>begin and status and previous and previous!=status and list(names.values()).count(names[key])==1:
                        changes.append((stamp,names[key],status))
                    last,previous=stamp,status
            facts.update(record_available=bool(seen),total=len(changes),
                         recorded_changes=[[when.astimezone(ZONE).strftime('%H:%M'),name,status]
                                           for when,name,status in sorted(changes,reverse=True)[:5]])
        except (OSError,RuntimeError,ValueError,TypeError,TimeoutError,AttributeError):
            pass
        return facts

    async def closed_at_this_hour(self,keys,now):
        return await self._contact_history(keys,now,opened=False)

    async def opened_at_this_hour(self,keys,now):
        return await self._contact_history(keys,now,opened=True)

    async def _contact_history(self,keys,now,*,opened,exact_start=False):
        """Match the same local hour on all three days. An initial state isn't an event."""
        utc=ZoneInfo('UTC')
        hour=now.astimezone(ZONE).replace(second=0,microsecond=0)
        if not exact_start:hour=hour.replace(minute=0)
        if not keys or len(keys)>8 or hour.replace(fold=0).utcoffset()!=hour.replace(fold=1).utcoffset():return set()
        candidates=set(keys)
        try:
            for day in (1,2,3):
                start=hour-timedelta(days=day)
                if start.replace(fold=0).utcoffset()!=start.replace(fold=1).utcoffset():return set()
                begin=start.astimezone(utc)
                end=begin+timedelta(hours=1)
                if exact_start and end.astimezone(ZONE).utcoffset()!=start.utcoffset():return set()
                groups=await self.container.home_assistant.get_targeted_history(sorted(candidates),begin,end)
                seen=set()
                received=set()
                for group in groups:
                    if not group:continue
                    key=group[0].get('entity_id')
                    if key not in candidates or key in received:return set()
                    received.add(key)
                    stamps=[self.instant(r.get('last_changed') or r.get('last_updated')) for r in group]
                    if (not all(stamps) or stamps[0]>begin or stamps[-1]>end or group[0].get('state')!='off'
                            or any(r.get('entity_id',key)!=key or r.get('state') not in ('on','off') for r in group)
                            or any(t<=max(begin,prev) for prev,t in zip(stamps,stamps[1:]))):continue
                    if opened:
                        if any(r['state']=='on' and t<end for r,t in zip(group,stamps)):seen.add(key)
                    elif all(r['state']=='off' for r in group):seen.add(key)
                candidates.intersection_update(seen)
                if not candidates:break
        except (OSError,RuntimeError,ValueError,TypeError,AttributeError,KeyError):
            return set()
        return candidates

    async def rain_ahead(self,rows,now):
        forecasts=[r for r in rows if r['entity_id'].startswith('weather.')]
        if len(forecasts)!=1 or forecasts[0].get('state') in (None,'unknown','unavailable'):return
        key=forecasts[0]['entity_id']
        try:
            data=await self.container.home_assistant.call_service_response(
                'weather','get_forecasts',{'entity_id':key,'type':'hourly'})
            utc=now.astimezone(ZoneInfo('UTC'))
            times=[]
            for item in data[key]['forecast'][:4]:
                at=self.instant(item.get('datetime'))
                if not at or times and at-times[-1]!=timedelta(hours=1):return
                times.append(at)
            if not times or abs(times[0]-utc)>timedelta(hours=1):return
            for at,item in zip(times,data[key]['forecast']):
                if not timedelta(minutes=15)<=at-utc<=timedelta(hours=2):continue
                if item.get('condition') not in ('rainy','pouring','lightning-rainy'):continue
                if isinstance(item.get('precipitation'),bool) or not 60<=float(item['precipitation_probability'])<=100:continue
                if not 0<float(item['precipitation'])<=500:continue
                if at.astimezone(ZONE).date()==now.astimezone(ZONE).date():return key,at
        except (OSError,RuntimeError,ValueError,TypeError,AttributeError,KeyError,OverflowError):
            return

    @staticmethod
    def tariff_prices(prices,now,current,home,*,compare=False):
        """Compare complete, equally spaced hours in today's verified tariff."""
        if not isinstance(home,str) or not home.strip() or not isinstance(prices,dict) or set(prices)!={home}:return
        rows=prices[home]
        if not isinstance(rows,list) or not 23<=len(rows)<=200 or not math.isfinite(current):return
        utc=ZoneInfo('UTC')
        start=now.replace(hour=0,minute=0,second=0,microsecond=0)
        end=(start+timedelta(days=1)).astimezone(utc)
        begin=start.astimezone(utc)
        # Local wall-clock labels must be unambiguous for an appliance start.
        if end-begin!=timedelta(days=1):return
        moment=now.astimezone(utc)
        slots={}
        for row in rows:
            if not isinstance(row,dict):return
            when=SourceTools.instant(row.get('start_time'))
            if not when or when in slots:return
            if begin<=when<end:
                if isinstance(row.get('price'),bool):return
                try:price=float(row.get('price'))
                except (TypeError,ValueError,OverflowError):return
                if not math.isfinite(price) or abs(price)>100:return
                slots[when]=price
        if len(slots) not in (24,96):return
        step=timedelta(days=1)/len(slots)
        times=sorted(slots)
        if any(t!=begin+i*step for i,t in enumerate(times)):return
        current_slot=max(t for t in times if t<=moment)
        active=slots[current_slot]
        if abs(active-current)>.011:return
        span=len(times)//24
        costs=[(math.fsum(slots[t] for t in times[i:i+span])/span,times[i])
               for i in range(len(times)-span+1) if times[i]>=moment]
        # The rolling cost is linear between tariff boundaries. Also compare
        # the first remaining whole minute, prorating the two partial slots.
        first=moment.replace(second=0,microsecond=0)
        if first<moment:first+=timedelta(minutes=1)
        if current_slot<first<current_slot+step and first+timedelta(hours=1)<=end:
            i=times.index(current_slot)
            fraction=(first-current_slot)/step
            cost=sum(slots[t] for t in times[i:i+span])+fraction*(slots[times[i+span]]-active)
            costs.append((cost/span,first))
        facts={'current_NOK_per_kWh':round(current,3),'today_mean_NOK_per_kWh':round(sum(slots.values())/len(times),3)}
        # Passive notices need time to be read. Use future tariff boundaries
        # with at least ten minutes of lead time. Direct queries still include now.
        if compare:costs=[pair for pair in costs if pair[1]>=moment+timedelta(minutes=10)]
        if costs:
            price,at=min(costs)
            if compare:
                initial,beginning=min(costs,key=lambda pair:pair[1])
                facts.update(first_hour_mean=initial,first_hour_start=beginning,best_hour_start=at)
            facts['cheapest_remaining_hour_today']={'start':at.astimezone(ZONE).strftime('%H:%M'),
                'end':(at+timedelta(hours=1)).astimezone(ZONE).strftime('%H:%M'),
                'window_minutes':60,'mean_NOK_per_kWh':price if compare else round(price,3)}
        return facts

    async def energy_prices(self,rows,now,*,compare=False):
        # Only use the response-only feed with one permitted matching home and rate.
        rates=[r for r in rows if r['entity_id'].startswith('sensor.')
               and str((r.get('attributes') or {}).get('unit_of_measurement','')).casefold()=='nok/kwh'
               and 'intraday_price_ranking' in r['attributes']]
        if len(rates)!=1:return {}
        reading=rates[0]
        stamp=self.instant(reading.get('last_updated'))
        if not stamp or not timedelta(0)<=now.astimezone(ZoneInfo('UTC'))-stamp<=timedelta(minutes=70):return {}
        try:
            current=float(reading['state'])
            if not math.isfinite(current) or abs(current)>100:return {}
        except (TypeError,ValueError,KeyError):return {}
        try:
            client=self.container.home_assistant
            response=await asyncio.wait_for(client.call_service_response('tibber','get_prices',{}),1.5)
            tariff=self.tariff_prices(response.get('prices'),now,current,reading['attributes'].get('app_nickname'),compare=compare)
            if tariff:
                if compare:tariff['source']=reading['entity_id']
                return tariff
        except (TimeoutError,RuntimeError,OSError,KeyError,ValueError,TypeError,AttributeError,OverflowError):
            pass
        return {'current_NOK_per_kWh':round(current,3)}

    @staticmethod
    def import_meters(rows):
        meters=[]
        for row in rows:
            attrs=row.get('attributes') or {}
            label=(row['entity_id']+' '+str(attrs.get('friendly_name',''))).casefold()
            if (row['entity_id'].startswith('sensor.') and attrs.get('device_class')=='energy'
                    and attrs.get('state_class')=='total_increasing' and attrs.get('unit_of_measurement')=='kWh'
                    and all(word in label for word in ('tibber','meter','consumption'))):
                meters.append(row['entity_id'])
        return meters

    async def _import_kwh(self,meters,a,b,*,verify_units=False):
        groups=await asyncio.wait_for(self.container.home_assistant.get_targeted_history(meters,a,b),1.5)
        if len(groups)!=1 or len(groups[0])<2 or groups[0][0].get('entity_id')!=meters[0]:return
        series=[]
        for sample in groups[0]:
            if verify_units and (not series or 'attributes' in sample):
                if sample.get('attributes',{}).get('unit_of_measurement')!='kWh':return
            t=self.instant(sample.get('last_changed') or sample.get('last_updated'))
            value=float(sample['state'])
            if (not t or sample.get('entity_id',meters[0])!=meters[0] or not math.isfinite(value)
                    or value<0 or t>b or t<a-timedelta(minutes=15)
                    or series and (t<=series[-1][0] or value<series[-1][1])):return
            series.append((t,value))
        if series[0][0]-a>timedelta(minutes=15) or b-series[-1][0]>timedelta(minutes=15):return
        if verify_units:
            # Exclude the recorder's pre-period state. Only observed increases
            # wholly inside the hour count towards the recurring-load threshold.
            observed=[value for stamp,value in series if a<=stamp<=b]
            if len(observed)<2:return
            return observed[-1]-observed[0]
        return round(series[-1][1]-series[0][1],2)

    async def hourly_import(self,meter,end):
        """Compare actual hourly updates. HA can insert a synthetic state at the query start."""
        from statistics import median
        utc=ZoneInfo('UTC')
        local=end.astimezone(ZONE)
        async def read(day):
            stop=local-timedelta(days=day)
            start=stop-timedelta(hours=1)
            if (start.utcoffset()!=stop.utcoffset() or any(
                    t.replace(fold=0).utcoffset()!=t.replace(fold=1).utcoffset() for t in (start,stop))):return
            a,b=start.astimezone(utc),stop.astimezone(utc)
            try:
                groups=await self.container.home_assistant.get_targeted_history([meter],a,b+timedelta(minutes=4))
                if len(groups)!=1 or not groups[0] or groups[0][0].get('entity_id')!=meter:return
                points=[]
                for row in groups[0]:
                    if row.get('entity_id',meter)!=meter:return
                    if ('attributes' in row or row is groups[0][0]) and row['attributes'].get('unit_of_measurement')!='kWh':return
                    stamp=self.instant(row.get('last_changed') or row.get('last_updated'))
                    value=float(row['state'])
                    if not stamp or stamp<a or not math.isfinite(value) or value<0:return
                    if stamp==a:continue
                    points.append((stamp,value))
                if len(points)!=2:return
                (t,x),(u,y)=points
                if not (t<=a+timedelta(minutes=4) and b<u<=b+timedelta(minutes=4)
                        and abs((u-t).total_seconds()-3600)<=60 and x<=y):return
                return round(y-x,3),y,t,u
            except (OSError,TimeoutError,RuntimeError,ValueError,KeyError,TypeError,AttributeError,OverflowError):
                return
        current=await read(0)
        if not current:return
        samples=await asyncio.gather(*(read(day) for day in (1,2,3,4,7)))
        past=[s[0] for s in samples if s]
        if len(past)>=3:return (*current,median(past),max(past),len(past))

    async def import_context(self,rows,start,end):
        """Only observations within the metered interval. No names or device-level kWh estimates."""
        systems=[r['entity_id'] for r in rows if r['entity_id'].startswith('climate.')]
        machines=[r['entity_id'] for r in rows if r['entity_id'].startswith('binary_sensor.')
                  and (r.get('attributes') or {}).get('device_class')=='running']
        weather=[r['entity_id'] for r in rows if r['entity_id'].startswith('weather.')]
        keys=systems+machines+(weather if len(weather)==1 else [])
        found={}
        for offset in range(0,min(len(keys),16),8):
            batch=keys[offset:offset+8]
            groups=await self.container.home_assistant.get_targeted_history(batch,start,end,include_attributes=True)
            for group in groups:
                if not group:continue
                key=group[0]['entity_id']
                if key not in batch:return {}
                for sample in group:
                    if sample.get('entity_id',key)!=key:return {}
                    stamp=self.instant(sample.get('last_updated') or sample.get('last_changed'))
                    if not stamp or not start<stamp<=end or sample['state'] in ('unknown','unavailable'):continue
                    attrs=sample.get('attributes') or {}
                    if key in systems and sample['state'] in ('heat','auto','heat_cool') and attrs.get('hvac_action')=='heating':
                        found['heating_active']=key
                    if key in machines and sample['state']=='on' and attrs.get('device_class')=='running':
                        found['equipment_running']=key
                    if key in weather and attrs.get('temperature_unit')=='°C':
                        temp=self.degrees(attrs.get('temperature'),outside=True)
                        if temp is not None and temp<=0:found['freezing_outside']=key
        if 'heating_active' not in found:found.pop('freezing_outside',None)
        return found

    async def recurring_load(self,meter,start):
        """A repeated level of household import says nothing about particular devices."""
        utc=ZoneInfo('UTC')
        local=start.astimezone(ZONE)
        for day in (1,2,3):
            hour=local-timedelta(days=day)
            if hour.replace(fold=0).utcoffset()!=hour.replace(fold=1).utcoffset():return False
            a=hour.astimezone(utc)
            b=a+timedelta(hours=1)
            if b.astimezone(ZONE).utcoffset()!=hour.utcoffset():return False
            kwh=await self._import_kwh([meter],a,b,verify_units=True)
            if kwh is None or kwh<1:return False
        return True

    async def electricity_use(self,rows,now):
        """One cumulative import meter. No device attribution or adding nested meters."""
        meters=self.import_meters(rows)
        if len(meters)!=1:return {}
        end=now.replace(minute=0,second=0,microsecond=0)
        start=end.replace(hour=0)
        utc=ZoneInfo('UTC')
        async def read(day):
            a,b=((x-timedelta(days=day)).astimezone(utc) for x in (start,end))
            if not end.hour or b-a!=timedelta(hours=end.hour):return
            return await self._import_kwh(meters,a,b)
        try:
            today,yesterday=await asyncio.gather(read(0),read(1))
        except (OSError,TimeoutError,RuntimeError,ValueError,KeyError,TypeError,AttributeError,OverflowError):
            return {}
        if today is None or yesterday is None:return {}
        return {'approx_from_midnight_until':end.strftime('%H:%M'),'today_kWh':today,
                'yesterday_kWh':yesterday,'difference_kWh':round(today-yesterday,2)}

    async def forecast_today(self,rows,now):
        locations=[r['entity_id'] for r in rows if r['entity_id'].startswith('weather.')
                   and r.get('state') not in ('unknown','unavailable')]
        if len(locations)!=1:return
        key=locations[0]
        try:
            result=await asyncio.wait_for(self.container.home_assistant.call_service_response(
                'weather','get_forecasts',{'entity_id':key,'type':'daily'}),1.5)
            for row in result[key]['forecast'][:3]:
                stamp=self.instant(row.get('datetime'))
                if stamp and stamp.astimezone(ZONE).date()==now.date():
                    condition=row.get('condition','')
                    if condition in ('clear-night','cloudy','fog','hail','lightning','lightning-rainy',
                            'partlycloudy','pouring','rainy','snowy','snowy-rainy','sunny','windy',
                            'windy-variant','exceptional'):
                        return condition
        except (OSError,TimeoutError,RuntimeError,ValueError,TypeError,KeyError,AttributeError):
            return

    async def daily_brief(self,rows,permitted,now,service,mode):
        data,_=service.household_check(rows,permitted,now,'home_overview',mode)
        async def overnight():
            # Optional. Never delay a safety warning or displace the ordinary briefing.
            if any(status.endswith('sensor active') for _,status in data['exceptions']):return
            try:return await asyncio.wait_for(self.brief_nights(rows,now),0.8)
            except (TimeoutError,OSError,RuntimeError,ValueError):return
        prices,weather,events,pattern=await asyncio.gather(self.energy_prices(rows,now),self.forecast_today(rows,now),
            self.recorded_openings(rows,now,'today_events',''),overnight())
        issues=data['exceptions']
        mentioned={name for name,_ in issues}
        changes=[event for event in events['recorded_changes'] if event[1] not in mentioned]
        best=prices.get('cheapest_remaining_hour_today')
        return {'current_issues':issues,'limited':bool(data['partial'] or data['exception_count']>len(issues)
                    or data['unknown_count']),'latest_recorded_change_today':changes[:1],
                'forecast_today':weather,'current_NOK_per_kWh':prices.get('current_NOK_per_kWh'),
                'cheapest_hour_today_remaining':best,**({'night_issue':pattern[0]} if pattern and pattern[1]() else {})}

    def notice_facts(self,rows,scope,context):
        manager=self.container.proactive_manager
        records=manager.recent_notices(self.container)
        tokens=context.get('notices',())
        if not tokens or not set(tokens)<=set(records):return {'unavailable':True}
        names=self.opening_rows(rows)
        matches=[]
        ref=context.get('reference','').casefold()
        for token in tokens:
            record=records[token]
            key=record.source_ids[0]
            if record.metadata['kind'] in ('overnight','evening'):
                if scope=='notice_reason' and not ref:
                    matches.append({'reason':record.reason})
                continue
            if record.metadata['kind'] in ('high_import','normal_import'):
                if scope=='notice_reason' and not ref:
                    if self.import_meters(rows)!=[key]:return {'unavailable':True}
                    matches.append({'reason':record.reason,'hourly_import':True})
                continue
            if record.metadata['kind']=='electricity':
                if scope=='notice_reason' and not ref:
                    matches.append({'reason':record.reason})
                continue
            target=[r for r in rows if r.get('entity_id')==key]
            if len(target)!=1 or key not in names:continue
            item=target[0]
            name=names[key]
            if record.metadata.get('label')!=manager._signature(name):return {'unavailable':True}
            if ref and ref!=name.casefold():continue
            if (scope=='notice_window' and item['attributes'].get('device_class')!='window'
                    and not re.search(r'\b(window|vindu\w*)\b',name,re.I)):continue
            matches.append({'device':name,'current_reading':{'on':'open','off':'closed'}.get(item.get('state'),'unknown'),
                            'reason':record.reason})
        if len(matches)!=1 or len(tokens)>1 and not ref:return {'clarify':True}
        return matches[0]

    @staticmethod
    def degrees(value,*,outside=False,precise=False):
        if isinstance(value,bool):return None
        try:v=float(value)
        except (ValueError,TypeError,OverflowError):return None
        if (-60 if outside else -5)<=v<=55:return v if precise else round(v,1)

    async def temperature_sample(self,key,at):
        # Only an actual measurement near the same local hour. A recorder's
        # older initial state is not proof of a measurement at that hour.
        try:
            groups=await self.container.home_assistant.get_targeted_history([key],at-timedelta(minutes=30),at)
            group,=groups
            if (group[0]['entity_id']!=key or
                    group[0].get('attributes',{}).get('unit_of_measurement')!='°C'):return
            samples=[]
            for r in group:
                stamp=self.instant(r.get('last_updated') or r.get('last_changed'))
                if (r.get('entity_id',key)!=key or not stamp or stamp>at
                        or r.get('attributes',{}).get('unit_of_measurement','°C')!='°C'):return
                if samples and stamp<=samples[-1][0]:return
                if stamp>=at-timedelta(minutes=30):samples.append((stamp,self.degrees(r['state'])))
            if samples and all(v is not None for _,v in samples):return max(samples,key=lambda x:x[0])[1]
        except (OSError,RuntimeError,ValueError,KeyError,IndexError,TypeError,AttributeError):
            return None

    async def window_outcome(self,key,contact,start,now):
        """Evidence of a temperature change following closure, not proof of cause."""
        end=start+timedelta(minutes=95)
        if end>now or now-start>timedelta(days=8):return
        try:
            groups=await self.container.home_assistant.get_targeted_history(sorted([key,contact]),start,end)
            series={}
            for group in groups:
                source=group[0]['entity_id']
                if source in series or source not in (key,contact):return
                if source==key and group[0].get('attributes',{}).get('unit_of_measurement')!='°C':return
                rows=series[source]=[]
                for r in group:
                    stamp=self.instant(r.get('last_changed') or r.get('last_updated'))
                    if (r.get('entity_id',source)!=source or not stamp or stamp>end
                            or rows and stamp<=rows[-1][0]):return
                    value=r['state']
                    if source==key:
                        if r.get('attributes',{}).get('unit_of_measurement','°C')!='°C':return
                        value=self.degrees(value)
                        if value is None:return
                    elif value not in ('on','off'):return
                    rows.append((stamp,value))
            windows=series[contact]
            if not start-timedelta(hours=1)<=windows[0][0]<=start or windows[0][1]!='on':return
            closed=next(t for t,v in windows if v=='off')
            if not start<closed<=start+timedelta(hours=1):return
            if any(v!='off' for t,v in windows if closed<=t<=closed+timedelta(minutes=35)):return
            before=[v for t,v in series[key] if closed-timedelta(minutes=10)<=t<=closed]
            after=[(t,v) for t,v in series[key] if timedelta(minutes=30)<=t-closed<=timedelta(minutes=35)]
            if before and after:
                t,value=after[0]
                return round(value-before[-1],1),round((t-closed).total_seconds()/60)
        except (StopIteration,KeyError,TypeError,IndexError,ValueError,AttributeError,OSError,RuntimeError):
            return None

    @staticmethod
    def room_temperature_sensor(entity):
        if (entity.domain!='sensor' or entity.device_class!='temperature' or not entity.area_id
                or re.search(r'\b(outdoors?|outside|garden|patio|balcony|terrace|ute|hage|terrasse|balkong)\b',
                             entity.area_name or '',re.I)):return False
        label=' '.join(str(v or '') for v in (entity.entity_id,entity.friendly_name,entity.device_name))
        return not re.search(r'gpu|cpu|battery|batteri|water|pipe|floor|outdoor|outside|boiler|fridge|freezer|'
                             r'gulv|ute.temp|utetemp|vann|kjøle|kjole|frys|refriger|radiator|oven|stekeovn|'
                             r'probe|chipset|processor|exhaust|nvme|heatsink|hotend',label,re.I)

    def night_room(self,rows,now,reference,*,snapshot=None):
        """Resolve one indoor room and pin its sources for a single approved night."""
        if not reference or len({r['entity_id'] for r in rows})!=len(rows):return
        home=self.container.situational_intelligence
        topology=home._assembler
        names={k:v for k,v in topology._area_names.items() if v and
               re.search(r'(?<!\w)'+re.escape(reference)+r'(?!\w)',v,re.I)}
        exact={k:v for k,v in names.items() if v.casefold()==reference.casefold()}
        if len(exact or names)!=1:return
        area,name=next(iter((exact or names).items()))
        if (not re.fullmatch(r"[\w .()'-]{1,48}",name) or redact_data(name)!=name
                or re.search(r'\b(outdoors?|outside|garden|patio|balcony|terrace|ute|hage|terrasse|balkong)\b',name,re.I)):return
        temps,heat,windows,weather=[],[],[],[]
        for e in (snapshot or topology.assemble(rows,captured_at=now)).entities:
            attrs=e.attributes
            if e.domain=='weather':weather.append(e.entity_id)
            if e.area_id!=area:continue
            if self.room_temperature_sensor(e) and attrs.get('unit_of_measurement')=='°C':temps.append(e.entity_id)
            if e.domain=='climate' and attrs.get('temperature_unit',attrs.get('unit_of_measurement'))=='°C':
                heat.append(e.entity_id)
            if e.domain=='binary_sensor' and attrs.get('device_class')=='window':windows.append(e.entity_id)
        key=temps[0] if len(temps)==1 else heat[0] if len(heat)==1 else None
        if not key:return
        sources={'room':key}
        for role,ids in [('heating',heat),('window',windows),('weather',weather)]:
            if len(ids)==1:sources[role]=ids[0]
        return area,name,sources

    async def night_readings(self,key,start,end,*,context=False):
        """Exclude the recorder's carry-in row. Never interpolate across missing measurements."""
        try:
            groups=await asyncio.wait_for(self.container.home_assistant.get_targeted_history(
                [key],start,end,include_attributes=True),3)
            if groups==[]:return [],True
            group,=groups
            readings=[]
            previous=start
            gaps=False
            for row in group:
                if row.get('entity_id')!=key:return [],True
                stamp=self.instant(row.get('last_updated') or row.get('last_changed'))
                if not stamp or stamp>end:return [],True
                if stamp<=start:continue
                if stamp<=previous:return [],True
                attrs=row.get('attributes') or {}
                if row.get('state') in (None,'unavailable','unknown'):
                    if context:readings.clear()
                    gaps=True
                    continue
                if context:
                    value=(row['state'],attrs)
                else:
                    climate=key.startswith('climate.')
                    unit=attrs.get('temperature_unit') if climate else None
                    value=attrs.get('current_temperature') if climate else row['state']
                    if ((unit or attrs.get('unit_of_measurement'))!='°C' or self.degrees(value) is None):
                        gaps=True
                        continue
                    value=float(value)
                gaps|=stamp-previous>timedelta(hours=1)
                readings.append((stamp,value))
                previous=stamp
            return readings,gaps or end-previous>timedelta(hours=1)
        except (OSError,TimeoutError,RuntimeError,TypeError,KeyError,ValueError,AttributeError,OverflowError):
            return None,True

    @staticmethod
    def night_bounds(day):
        """The date identifies the local morning. Exclude unequal clock-change nights."""
        utc=ZoneInfo('UTC')
        end=datetime(day.year,day.month,day.day,7,tzinfo=ZONE)
        start=(end-timedelta(hours=9)).astimezone(utc)
        return start,end.astimezone(utc)

    async def night_import(self,key,start,end):
        """Use actual cumulative readings near both boundaries. Never count the carry-in state."""
        from decimal import Decimal,InvalidOperation
        groups=await asyncio.wait_for(self.container.home_assistant.get_targeted_history(
            [key],start,end+timedelta(minutes=4),include_attributes=True),3)
        if len(groups)!=1:return
        values=[]
        for row in groups[0]:
            stamp=self.instant(row.get('last_changed') or row.get('last_updated'))
            if not stamp or row.get('entity_id')!=key:return
            if stamp<=start:continue
            if (row.get('attributes') or {}).get('unit_of_measurement')!='kWh':return
            try:value=Decimal(str(row.get('state')))
            except InvalidOperation:return
            if not value.is_finite() or not 0<=value<10**10:return
            if values and (value<values[-1][1] or not timedelta(0)<stamp-values[-1][0]<=timedelta(minutes=65)):return
            values.append((stamp,value))
        if (len(values)<2 or values[0][0]>start+timedelta(minutes=4)
                or not end<values[-1][0]<=end+timedelta(minutes=4)
                or abs((values[-1][0]-values[0][0]).total_seconds()-32400)>60):return
        return float(values[-1][1]-values[0][1])

    async def night_series(self,key,days,direction,limit,*,valid=None):
        """One threshold result per distinct full local night, never per sample."""
        slots=asyncio.Semaphore(2)
        async def read(day):
            start,end=self.night_bounds(day)
            if end-start!=timedelta(hours=9):return None
            async with slots:
                if valid is not None and not valid():return None
                if direction=='import':
                    value=await self.night_import(key,start,end)
                    if limit is None:return None if value is None else (value,value)
                    return None if value is None else (value>limit,None)
                samples,gaps=await self.night_readings(key,start,end)
                if samples is None:raise TimeoutError('Night history unavailable')
                if gaps or not samples:return None
                if limit is None:
                    values=[v for _,v in samples]
                    return min(values),max(values)
                stamp,value=(min if direction=='below' else max)(samples,key=lambda point:point[1])
                return (value<limit if direction=='below' else value>limit,stamp)
        if len(days)>6 or len(set(days))!=len(days):raise ValueError('Invalid comparison dates')
        results=await asyncio.gather(*(read(d) for d in days),return_exceptions=True)
        if any(isinstance(r,BaseException) for r in results):raise TimeoutError('Incomplete history request')
        return results

    @staticmethod
    def night_shift(series,energy):
        """Require separation from all three baseline nights, with complete coverage."""
        if len(series)!=6 or None in series:return
        prior,recent=series[:3],series[3:]
        if energy:
            peak=max(high for _,high in prior)
            if min(high for _,high in recent)>=peak+max(1,peak*.25):return 'import'
        elif max(low for low,_ in recent)<=min(low for low,_ in prior)-2:return 'below'
        elif min(high for _,high in recent)>=max(high for _,high in prior)+2:return 'above'

    async def brief_nights(self,rows,now):
        manager=getattr(self.container,'proactive_manager',None)
        if not manager or not manager._learning(self.container):return
        home=self.container.situational_intelligence
        allowed=manager._permitted(self.container,now)
        if not allowed:return
        # Choose the coldest currently measured, unambiguous indoor room by default.
        rooms=[]
        by_id={r['entity_id']:r for r in rows}
        snapshot=home._assembler.assemble(rows,captured_at=now)
        for area,name in home._assembler._area_names.items():
            if not name:continue
            room=self.night_room(rows,now,name,snapshot=snapshot)
            if not room or room[0]!=area:continue
            key=room[2]['room']
            row=by_id[key]
            stamp=self.instant(row.get('last_reported') or row.get('last_updated') or row.get('last_changed'))
            value=self.degrees(row['attributes'].get('current_temperature') if key.startswith('climate.') else row['state'])
            if value is not None and stamp and timedelta(0)<=now-stamp<=timedelta(hours=1):
                rooms.append((value,room))
        meters=self.import_meters(rows)
        targets=[room for _,room in sorted(rooms,key=lambda pair:pair[0])]
        if len(meters)==1:targets.append((None,'Electricity import',{'room':meters[0]}))
        day=now.date()-timedelta(days=int((now.hour,now.minute)<(7,5)))
        days=[day-timedelta(days=n) for n in range(5,-1,-1)]
        async def check(target,prior):
            area,name,sources=target
            key=sources['room']
            energy=area is None
            def valid():
                self.require_household()
                return (self.container.proactive_manager is manager and self.container.situational_intelligence is home
                        and manager.night_learning_allowed(self.container,key,self.owner.now(),area)
                        and (self.import_meters(rows)==[key] if energy else self.night_room(rows,now,name)==target))
            if not valid():return
            try:
                series=await self.night_series(key,days,'import' if energy else 'below',None,valid=valid)
            except TimeoutError:return
            if not valid():return
            if prior and day>=prior['last']+timedelta(days=3):
                direction=prior['direction']
                limit=prior['limit']
                if all(v and (v[0]<limit if direction=='below' else v[1]>limit) for v in series[3:]):
                    return dict(subject=name,direction=direction,nights=3,threshold=limit,
                                previous=prior['result']),valid
            direction=self.night_shift(series,energy)
            if direction:return dict(subject=name,direction=direction,nights=3,baseline_nights=3),valid
        selected={}
        for target in targets:
            area,name,sources=target
            key=sources['room']
            if key not in allowed or not manager.night_learning_allowed(self.container,key,now,area):continue
            prior=manager.previous_nights(key,area,name,now)
            group=area is None
            if group not in selected or prior and (not selected[group][1] or prior['last']>selected[group][1]['last']):
                selected[group]=(target,prior)
        findings=await asyncio.gather(*(check(*pair) for pair in selected.values()))
        return max((r for r in findings if r and r[1]()),key=lambda r:'previous' in r[0],default=None)

    async def forecast_low(self,rows,key,now):
        """Require one Celsius forecast sample per real hour of the local night."""
        row=next((r for r in rows if r['entity_id']==key),{})
        if (row.get('state') in (None,'unknown','unavailable')
                or row.get('attributes',{}).get('temperature_unit')!='°C'):return
        start,end=self.night_bounds(now.date()+timedelta(days=1))
        try:
            response=await asyncio.wait_for(self.container.home_assistant.call_service_response(
                'weather','get_forecasts',{'entity_id':key,'type':'hourly'}),1.5)
            samples={}
            for item in response[key]['forecast']:
                stamp=self.instant(item.get('datetime'))
                if not stamp or not start<=stamp<end:continue
                if stamp in samples:return
                value=self.degrees(item.get('temperature'),outside=True)
                if value is None:return
                samples[stamp]=value
            if sorted(samples)==[start+timedelta(hours=i) for i in range((end-start)//timedelta(hours=1))]:
                return min(samples.values())
        except (OSError,RuntimeError,TimeoutError,TypeError,AttributeError,KeyError,ValueError):
            return

    def heating_binding(self,rows,now,name):
        """Rebuild the exact permitted state without waiting on history or forecasts."""
        room=self.night_room(rows,now,name)
        if not room:return
        area,label,sources=room
        topology=self.container.situational_intelligence._assembler
        if sources.get('heating') not in topology._actions:return
        by_id={r['entity_id']:r for r in rows}
        heater=by_id[sources['heating']]
        sensor=by_id[sources['room']]
        windows=sorted((e.entity_id,e.state) for e in topology.assemble(rows,captured_at=now).entities
                       if e.area_id==area and e.domain=='binary_sensor' and e.attributes.get('device_class')=='window')
        if heater['state']!='heat' or any(v!='off' for _,v in windows):return
        for row in (heater,sensor):
            stamp=self.instant(row.get('last_reported') or row.get('last_updated') or row.get('last_changed'))
            if not stamp or not timedelta(0)<=now-stamp<=timedelta(hours=1):return
        return digest([area,label,sources,windows,sensor['state'],sensor['attributes'].get('current_temperature'),
                       heater['state'],heater['attributes'].get('temperature'),heater.get('last_updated')])

    async def heating_outlook(self,rows,now,query,*,access,passive_prices=None):
        _,reference,limit=query
        missing={'unavailable':True}
        room=self.night_room(rows,now,reference)
        if not room or not 7<=now.hour<22 or not 0<limit<40:return missing,None
        area,name,sources=room
        key=sources['room']
        by_id={r['entity_id']:r for r in rows}
        current=by_id[key]
        def fresh(row):
            stamp=self.instant(row.get('last_reported') or row.get('last_updated') or row.get('last_changed'))
            return (stamp and timedelta(0)<=now-stamp<=timedelta(hours=1)
                    and row['state'] not in ('unknown','unavailable'))
        reading=self.degrees(current['attributes'].get('current_temperature') if key.startswith('climate.') else current['state'])
        if reading is None or not fresh(current):return missing,None
        def valid():
            return access() and self.night_room(rows,now,reference)==room
        days=[now.date()-timedelta(days=i) for i in range(5)]
        try:
            series,low,prices=await asyncio.wait_for(asyncio.gather(
                self.night_series(key,days,'below',limit,valid=valid),
                self.forecast_low(rows,sources.get('weather'),now),
                self.energy_prices(rows,now) if passive_prices is None else asyncio.sleep(0,result=passive_prices)),3)
        except (TimeoutError,OSError,RuntimeError):return missing,None
        if low is None or not valid() or any(v is None for v in series):return missing,None
        facts=dict(subject=name,minimum=limit,room_now=reading,outside_low=low,
                   below_last_five=sum(bool(v[0]) for v in series),local_time=now.strftime('%H:%M'))
        if 'current_NOK_per_kWh' in prices:facts['current_price']=prices['current_NOK_per_kWh']
        offer=prices.get('cheapest_remaining_hour_today')
        if offer and offer['start']<='21:00' and offer['start']>facts['local_time'] and offer['mean_NOK_per_kWh']<facts['current_price']:
            facts.update(cheaper_at=offer['start'],cheaper_price=offer['mean_NOK_per_kWh'])
        manager=self.container.proactive_manager
        if not manager.night_learning_allowed(self.container,key,now,area):
            facts['advice_paused']=True
            return facts,None
        previous=manager.previous_nights(key,area,name,now)
        if previous and previous['direction']=='below' and previous['limit']==limit:
            facts['previous']=previous['result']
        if 'heating' not in sources:return facts,None
        heater=by_id[sources['heating']]
        attrs=heater['attributes']
        target=self.degrees(attrs.get('temperature'),precise=passive_prices is not None)
        if heater['state']!='heat' or target is None or not fresh(heater):return facts,None
        facts['setpoint']=target
        topology=self.container.situational_intelligence._assembler
        windows=[e for e in topology.assemble(rows,captured_at=now).entities
                 if e.area_id==area and e.domain=='binary_sensor' and e.attributes.get('device_class')=='window']
        if any(e.state!='off' for e in windows):
            facts['window_not_closed']=True
            return facts,None
        if passive_prices is not None:return facts,None
        # One explicit minimum, only a modest rise in an already heated room.
        if (reading>limit or not 16<=limit<=23 or not 0<limit-target<=2 or limit*2!=int(limit*2)
                or heater['entity_id'] not in topology._actions or manager.night_watch()
                or not manager.policy.notification_enabled or not current_calendar_access.get().write
                or heater.get('last_updated') is None):return facts,None
        request=dict(value='compare_below',reference=name,limit=str(limit),adjustment='heating')
        review=manager.review_night(self,rows,request)
        if not review or review[0].get('adjustment')!='heating':return facts,None
        binding=self.heating_binding(rows,now,name)
        if not binding:return facts,None
        facts['preview_available']=True
        plan=dict(binding=binding,room=name,heater=heater['entity_id'],target=limit,old=target,source=key,
                  version=digest([sources,area,heater.get('last_updated'),attrs.get('temperature'),{k:v for k,v in facts.items() if k!='local_time'},review]),
                  comparison=review[0],report=review[1].removesuffix(' No device changes.'))
        return facts,plan

    async def night_pattern(self,rows,now,query,*,access):
        direction,reference,limit=query
        energy=direction=='import'
        if energy:
            meters=self.import_meters(rows)
            if len(meters)!=1:return dict(unavailable=True)
            name='Electricity import'
            sources={'room':meters[0]}
        else:
            room=self.night_room(rows,now,reference)
            if not room:return dict(unavailable=True)
            _,name,sources=room
        day=now.date()-timedelta(days=int((now.hour,now.minute)<(7,5)))
        days=[day-timedelta(days=i) for i in range(5)]
        def valid():
            return access() and (self.import_meters(rows)==meters if energy
                                 else self.night_room(rows,now,reference)==room)
        try:
            series=await asyncio.wait_for(self.night_series(sources['room'],days,direction,limit,valid=valid),4)
        except TimeoutError:return dict(unavailable=True)
        hits=[i for i,v in enumerate(series) if v and v[0]]
        complete=sum(v is not None for v in series)
        facts=dict(nights=len(days),start_time='22:00',end_time='07:00',timezone='Europe/Oslo',
                   subject=name,threshold=limit,unit='kWh' if energy else '°C',
                   relation='below' if direction=='below' else 'above',valid=complete,
                   crossings=len(hits),missing=5-complete,repeated=len(hits)>=3)
        if facts['repeated'] and not energy:
            # Investigate at most three distinct extremes. Only repeated observations
            # can support a specific recommendation. Never send entity IDs to Qwen.
            roles=[k for k in ('window','heating') if k in sources]
            if roles:
                for i in hits[:3]:
                    if not valid():return dict(unavailable=True)
                    for clue in await self.night_clues(sources,roles,self.night_bounds(days[i])[0],series[i][1],valid=valid):
                        facts[clue]=facts.get(clue,0)+1
        if not valid():
            return dict(unavailable=True)
        manager=getattr(self.container,'proactive_manager',None)
        key=sources['room']
        if facts['repeated'] and manager:
            area=None if energy else room[0]
            if any(manager._store.night_control(manager.night_scope(area),now.timestamp())):
                facts['omit_tip']=True
                return facts
            if not manager.night_learning_allowed(self.container,key,now,area):return facts
            prior=manager.previous_nights(key,None if energy else room[0],name,now)
            if (prior and prior['direction']==direction and prior['limit']==limit
                    and sum(days[i]>prior['last'] for i in hits)>=3):
                facts['previous']=prior['result']
        return facts

    def night_records(self,rows,now,*,subject=None):
        """Only resolve comparisons through currently readable, unambiguous sources."""
        self.require_household()
        manager=getattr(self.container,'proactive_manager',None)
        if not manager or not manager.policy.enabled:return {}
        home=self.container.situational_intelligence
        allowed=manager._permitted(self.container,now,stopping=True)
        rows=[r for r in rows if r.get('entity_id') in allowed]
        if not rows:return {}
        snapshot=home._assembler.assemble(rows,captured_at=now)
        rooms=[]
        for name in home._assembler._area_names.values():
            if not name or subject and name!=subject:continue
            room=self.night_room(rows,now,name,snapshot=snapshot)
            if room and room[1]==name:rooms.append(room)
        meters=self.import_meters(rows)
        if len(meters)==1 and subject in (None,'Electricity import'):
            rooms.append((None,'Electricity import',{'room':meters[0]}))
        items={}
        for area,name,sources in rooms:
            if sum(v[1].casefold()==name.casefold() for v in rooms)!=1:continue
            key=sources['room']
            binding=manager.night_binding(key,manager.night_label(area,name))
            store=manager._store
            scope=manager.night_scope(area)
            paused,until=store.night_control(scope,now.timestamp())
            saved=store.night_result(binding,now.timestamp())
            # Explicit review can display retained results even while new learning is paused.
            checks=None
            if (area is not None and not store.is_suppressed('insight:'+key+':evening')
                    and not store.is_suppressed('insight:'+key)
                    and not store.is_suppressed('insight:'+key+':overnight')):
                checks=store.evening_results(binding,now.timestamp())
            if not subject and not (paused or until or saved or checks):continue
            row=dict(subject=name,paused=paused,disputed=bool(until))
            if checks:row['followups']=checks
            if saved:
                direction,limit,change,earlier,later,_=saved
                if (direction=='import')!=(area is None):continue
                row.update(direction=direction,threshold=limit,previous=dict(adjustment=change,before=earlier,after=later))
            items[name]=dict(binding=binding,scope=scope,version=store.night_version(binding,scope,now.timestamp()),
                             sources=digest(sources),facts=row)
        return items

    def night_review(self,rows,now,request):
        ref=request['reference']
        current=self.night_records(rows,now,subject=ref).get(ref)
        if not current or digest(current)!=request['token']:
            raise ToolError('review_required','Review the latest overnight results again.')
        return current

    async def night_clues(self,sources,roles,start,stamp,*,valid=None):
        """Use only actual reports in the half hour leading up to the selected reading."""
        async def read(role):
            if valid is not None and not valid():return
            series,_=await self.night_readings(sources[role],max(start,stamp-timedelta(minutes=30)),stamp,context=True)
            if not series:return
            _,(state,attrs)=series[-1]
            if role=='window' and state=='on' and attrs.get('device_class')=='window':return 'window_open'
            if role=='heating' and state in ('heat','auto','heat_cool') and attrs.get('hvac_action') in ('idle','heating'):
                return 'heating_'+attrs['hvac_action']
            if role=='weather' and attrs.get('temperature_unit')=='°C':
                value=self.degrees(attrs.get('temperature'),outside=True)
                if value is not None:return ('outside',value)
        selected=[r for r in ('window','heating','weather') if r in roles and r in sources]
        return [v for v in await asyncio.gather(*(read(r) for r in selected)) if v]

    async def thermal_facts(self,rows,now,service,state):
        """Compare a single measured room. Never join unrelated sensors by name."""
        utc=now.astimezone(ZoneInfo('UTC'))
        rooms={}
        outside=[]
        by_id={r['entity_id']:r for r in rows}
        openings=self.opening_rows(rows)
        for e in service._assembler.assemble(rows,captured_at=now).entities:
            key=e.entity_id
            row=by_id[key]
            a=e.attributes
            stamp=self.instant(row.get('last_reported') or row.get('last_updated') or row.get('last_changed'))
            if (not stamp or not timedelta(0)<=utc-stamp<=timedelta(hours=1)
                    or e.state in ('unknown','unavailable','none','')):continue
            if e.domain=='weather' and a.get('temperature_unit')=='°C':
                if (v:=self.degrees(a.get('temperature'),outside=True)) is not None:outside.append(v)
                continue
            if not (e.area_id and e.area_name and re.fullmatch(r"[\w .()'-]{1,48}",e.area_name)
                    and redact_data(e.area_name)==e.area_name):continue
            room=rooms.setdefault((e.area_id,e.area_name),dict(temps=[],heat=[],windows=[]))
            if e.domain=='climate' and a.get('temperature_unit',a.get('unit_of_measurement'))=='°C':
                room['heat'].append((key,self.degrees(a.get('current_temperature')),self.degrees(a.get('temperature')),
                                     a.get('hvac_action')))
            if (self.room_temperature_sensor(e) and a.get('unit_of_measurement')=='°C'
                    and (v:=self.degrees(e.state)) is not None):
                room['temps'].append((key,v))
            if (key in openings and e.domain=='binary_sensor' and e.state in ('on','off')
                    and (a.get('device_class')=='window' or a.get('device_class')=='opening'
                         and re.search(r'\b(window|vindu)\b',openings[key],re.I))):
                room['windows'].append((key,openings[key],e.state))
        candidates=[]
        for (area,name),room in rooms.items():
            heat=room['heat'][0] if len(room['heat'])==1 else None
            if re.search(r'\b(outdoors?|outside|garden|patio|balcony|terrace|ute|hage|terrasse|balkong)\b',name,re.I):continue
            if len(room['temps'])==1:
                key,v=room['temps'][0]
                if heat and heat[1] is not None and abs(v-heat[1])>2:continue
            elif heat and heat[1] is not None:
                key,v=heat[:2]
            else:continue
            candidates.append((v,key,area,name,heat,room['windows']))
        if not candidates:return {'measurement_unavailable':True}
        def signature(entry):
            _,key,area,name,_,windows=entry
            return digest([area,name,key,by_id[key].get('attributes',{}).get('friendly_name'),
                           sorted(w[:2] for w in windows)])
        from jarvis.assistant_actions import ActionTools
        recent=ActionTools(self.owner,self).home_topics(state,recent=True)
        thermal=[r for r in recent if r['topic']=='thermal_check']
        if state.turn.get('rechecked_topic'):
            if len({r['room'] for r in thermal})!=1:return {'measurement_unavailable':True}
            candidates=[v for v in candidates if signature(v)==thermal[0]['room']]
            if not candidates:return {'measurement_unavailable':True}
            selected=candidates[0]
        else:
            choice=state.turn.get('thermal_selection')
            if choice in ('warmest','coldest'):
                selected=(max if choice=='warmest' else min)(candidates)
            else:
                matching=[v for v in candidates if v[3].casefold()==choice]
                if len(matching)!=1:return {'measurement_unavailable':True}
                selected=matching[0]
        state.turn['thermal_room']=signature(selected)
        temp,key,area,name,heat,windows=selected
        details={'one_room':name,'current_C':temp}
        if len(outside)==1:details['outside_C']=outside[0]
        if heat:
            if heat[2] is not None:details['setpoint_C']=heat[2]
            if heat[3] in ('idle','heating','off','cooling'):details['hvac']=heat[3]
        if len(windows)==1:details['window_sensor']='open' if windows[0][2]=='on' else 'closed'
        if key.startswith('sensor.'):
            times=[(now-timedelta(days=d)).astimezone(ZoneInfo('UTC')) for d in (1,2,3)]
            if any(t.astimezone(ZONE).hour!=now.hour for t in times):return details
            jobs=[self.temperature_sample(key,t) for t in times]
            advice=next((r for r in thermal if r['room']==state.turn['thermal_room'] and 'advice_at' in r),None)
            if advice and len(windows)==1 and (start:=self.instant(advice['advice_at'])):
                jobs.append(self.window_outcome(key,windows[0][0],start,utc))
            samples=await asyncio.gather(*(asyncio.wait_for(job,1) for job in jobs),return_exceptions=True)
            if all(isinstance(s,float) for s in samples[:3]):
                details['previous_three_days_same_time_mean_C']=round(sum(samples[:3])/3,1)
            if len(samples)>3:
                if isinstance(samples[3],tuple):
                    delta,minutes=samples[3]
                    details.update(last_window_advice_change_C=delta,after_closure_minutes=minutes,
                                   temperature_direction='rose' if delta>0 else 'fell' if delta<0 else 'unchanged')
                else:details['last_window_advice_change_C']='unverified'
                if recent!=ActionTools(self.owner,self).home_topics(state,recent=True):
                    raise ToolError('topic_expired','Prior advice is no longer available.')
        return details

    async def checked_states(self,state):
        """Retry just an idempotent state read, never the surrounding turn."""
        client=self.container.home_assistant
        from jarvis.assistant_runtime import _job
        stages=(_job.get() or {}).get('performance')
        probe=state.turn.get('home_check')=='check_performance'
        transient=(ConnectionError,TimeoutError)
        if callable(getattr(type(client),'get_states_isolated',None)):
            from websockets.exceptions import ConnectionClosed
            transient+=(ConnectionClosed,)
        read=client.get_states_isolated if callable(getattr(type(client),'get_states_isolated',None)) else client.get_states
        allowed=self.allowed
        def readable():
            guard=getattr(self.container,'stewardship',None)
            mode=guard.current_mode(self.owner.now().astimezone(ZONE)) if guard else None
            return allowed.difference(mode.excluded_entities if mode else ())
        permitted=readable()
        stamp=(state.generation,state.context_revision,current_calendar_access.get())
        for attempt in range(2):
            self.require_household()
            if allowed!=self.allowed or permitted!=readable() or stamp!=(state.generation,state.context_revision,current_calendar_access.get()):
                raise ToolError('home_access_changed','Home access changed. Please ask again.',status='forbidden')
            try:
                rows=await asyncio.wait_for(read(),.85 if probe else 5)
                # A completed socket exchange alone is not a successful state read.
                if not isinstance(rows,list) or not rows or any(
                        not isinstance(r,dict) or not isinstance(r.get('entity_id'),str)
                        or not isinstance(r.get('state'),str) for r in rows):
                    raise ConnectionError('Invalid state snapshot')
                if (probe or attempt) and not any(r['entity_id'] in permitted
                        and r['state'].strip().lower() not in ('','unavailable','unknown') for r in rows):
                    raise ConnectionError('No usable permitted reading')
            except PermissionError:
                raise ToolError('home_access_changed','Home Assistant refused the read. Check the account permissions.',status='forbidden') from None
            except transient:
                if attempt:
                    if stages is not None:stages['home_failed']=True
                    raise ToolError('home_read_exhausted','Home Assistant did not respond after two attempts. Check its connection, then resume the check.',status='unavailable') from None
                state.turn['home_read_retry']=True
                await asyncio.sleep(.25)
                continue
            self.require_household()
            if allowed!=self.allowed or permitted!=readable() or stamp!=(state.generation,state.context_revision,current_calendar_access.get()):
                raise ToolError('home_access_changed','Home access changed. Please ask again.',status='forbidden')
            if attempt and stages is not None:stages['home_recovered']=True
            return rows

    def node_status(self,rows,now):
        guard=getattr(self.container,'stewardship',None)
        mode=guard.current_mode(now) if guard else None
        allowed=self.allowed.difference(mode.excluded_entities if mode else ())
        monitor=getattr(getattr(self.container,'proactive_manager',None),'node_monitor',None)
        if monitor:return monitor.inspect(self.container,rows,allowed,now)
        return {}

    async def performance_check(self,state):
        from jarvis.assistant_runtime import _job
        job=_job.get()
        coordinator=self.owner.coordinator
        scope=coordinator.work_scope(state.binding)
        if not job or job.get('owner')!=scope or not self.allowed:
            raise ToolError('household_read_forbidden','A permitted household session is required.',status='forbidden')
        job['performance']['probe']=True
        if state.turn.get('home_check') in ('review_performance','test_startup_patch','review_startup_wording'):
            job['performance']['review']=True
            from jarvis.request_timing import improvement_trials,LocalRecovery
            from jarvis.development_dialogue import wording_ref
            monitor=getattr(self.container,'local_recovery',None)
            if not isinstance(monitor,LocalRecovery):monitor=None
            approval=getattr(monitor,'wording_approval',None)
            selected=approval==wording_ref()
            if state.turn['home_check']=='review_startup_wording':
                from jarvis.assistant_runtime import wording_proposal
                self.require_household()
                proposal=wording_proposal(coordinator,scope,selected)
                review=getattr(monitor,'wording_review',None)
                facts=dict(scope='review_startup_wording',selected=selected,proposal=proposal,
                           endorsed=bool(proposal and review and proposal.get('ref')==review))
                return result(facts,sources=[self.source('local_performance',digest(facts))])
            patch=None
            if state.turn['home_check']=='test_startup_patch':
                policy=getattr(coordinator.provider,'policy',None)
                if (not policy or policy.model!='qwen3.5:9b-q4_K_M' or policy.context_tokens!=16384
                        or policy.fallback_to_openai or policy.assistant_profile!='qwen9b_primary_v10'):
                    raise ToolError('local_model_required','The approved local model is required.',status='unavailable')
                try:
                    patch=await recovery_proposal(coordinator,monitor)
                except (ValueError,KeyError,OSError,SyntaxError,AttributeError):
                    pass
                self.require_household()
            if coordinator.work_scope(coordinator.binding(state.binding[1],state.binding[2]))!=scope:
                raise ToolError('home_access_changed','Home access changed. Please ask again.',status='forbidden')
            if state.turn['home_check']=='test_startup_patch':
                facts=dict(scope='test_startup_patch',patch=patch,trial=monitor.trial if monitor else 'unavailable',selected=selected)
                if monitor and monitor.patch_ref and hasattr(monitor.store,'recovery_comparison'):
                    import sqlite3
                    try:
                        facts['observations']=monitor.store.recovery_comparison(monitor.patch_ref,time.time())
                    except sqlite3.Error:
                        facts['observations']=None
                return result(facts,sources=[self.source('local_performance',digest(facts))])
            stats=coordinator.performance.evaluation(scope,active_poll=monitor.interval if monitor else None)
            if 'agenda' in stats:
                stats['agenda']['enabled']=job.get('calendar_line_check',True)
            history = coordinator.performance
            if history.store and not stats.get('incomplete') and getattr(
                    getattr(self.container,'proactive_manager',None),'policy',None) and self.container.proactive_manager.policy.enabled:
                import sqlite3
                from jarvis.assistant_runtime import improvement_proposal, investigation_options
                try:
                    evidence, options = investigation_options(history.store.problem_history(scope,history.wall()))
                    key, receipt = history.store.investigation(scope,evidence,with_receipt=True)
                    proposals = coordinator.owner.policy.data.get('improvement_proposals')
                    if key in options and proposals is not False:
                        stats['automatic_review'] = options[key]
                        if proposals is True and receipt:
                            trial = improvement_proposal(evidence, options, key)
                            if trial and trial[0] == receipt:
                                stats['automatic_review'] += ' ' + trial[1]
                except sqlite3.Error:
                    stats['incomplete'] = True
            facts=dict(scope='review_performance',evaluation=stats,trials=improvement_trials(stats))
            return result(facts,sources=[self.source('local_performance',digest(facts))])
        connection='ok'
        try:
            rows=await self.checked_states(state)
            if state.turn.get('home_read_retry'):connection='retry'
        except ToolError as exc:
            if exc.code!='home_read_exhausted':raise
            connection='failed'
        self.require_household()
        if coordinator.work_scope(coordinator.binding(state.binding[1],state.binding[2]))!=scope:
            raise ToolError('home_access_changed','Home access changed. Please ask again.',status='forbidden')
        facts=dict(scope='check_performance',performance=coordinator.performance.summary(scope),connection=connection)
        if connection!='failed' and (node:=self.node_status(rows,self.owner.now())):
            manager=self.container.proactive_manager
            if hasattr(manager,'incident_context'):
                at=self.owner.now()
                allowed=manager._permitted(self.container,at,explicit=True).intersection(self.allowed)
                sample=manager.node_monitor.alarm_sample(self.container,rows,allowed,at)
                history=manager.incident_context(self.container,sample,at)
                if history.get('returned') or history.get('reload_verified'):
                    node['incident_context']=history
            recovery=getattr(self.container,'local_recovery',None)
            if recovery and any(line.startswith('Ollama ') for line in node['readings']):
                # Only a fresh and permitted Ollama metric can accompany recovery history.
                status=recovery.report()
                if 'Ollama reachable.' not in node['readings']:
                    status={'state':'offline' if 'Ollama unreachable.' in node['readings'] else 'unknown'}
                node['recovery']=status
            if hasattr(manager,'node_outcome'):
                outcome=manager.node_outcome(self.container,rows,self.owner.now())
                if outcome:node['comparison']=outcome
            facts['node']=node
        return result(facts,sources=[self.source('local_performance',digest(facts))])

    async def home_read(self, a, state):
        if state.turn.get('home_check'):
            self.require_household()
            scope=state.turn['home_check']
            if scope=='plan_reason' and a=={'entity_handles':[]}:
                reason=(state.turn.get('house_context') or {}).get('plan_reason')
                if not reason:raise ToolError('plan_unavailable','No reviewed plan is available.')
                facts={'scope':scope,**reason}
                return result(facts,sources=[self.source('reviewed_plan',digest(facts))])
            if scope=='plan_exception' and a=={'entity_handles':[]}:
                facts={'scope':scope,'single_exception_verified':False}
                return result(facts,sources=[self.source('home_assistant',digest(facts))])
            service=getattr(self.container,'situational_intelligence',None)
            if scope in ('check_performance','review_performance','test_startup_patch','review_startup_wording') and a=={'entity_handles':[]} and service and service.policy.enabled:
                return await self.performance_check(state)
            special={'heating_outlook','night_pattern','review_home_advice','inspect_overnight','explain_overnight','clarify_topic','thermal_check','today_events','away_events','events_since','opening_duration','energy_use','energy_prices','daily_brief',
                     'notice_reason','notice_window','notice_contact'}
            if (a!={'entity_handles':[]} or scope not in special|{'home_overview','recent_changes','bedtime_check','leaving_check','relax_check','routine_advice','lights_on','unknown_devices','exceptions','unfinished_devices'}
                    or not service or not service.policy.enabled):
                raise ToolError('home_check_unavailable','No permitted whole-home check is available.',status='unavailable')
            rows=await self.checked_states(state)
            now=self.owner.now().astimezone(ZONE)
            stewardship=getattr(self.container,'stewardship',None)
            mode=stewardship.current_mode(now) if stewardship else None
            if scope in special:
                def check_topics():
                    from jarvis.assistant_actions import ActionTools
                    recent=ActionTools(self.owner,self).home_topics(state,recent=True)
                    topics=sorted({r['topic'] for r in recent})
                    if (digest(recent)!=state.turn.get('topic_version') or not topics
                            or scope!='clarify_topic' and topics!=[scope]):
                        raise ToolError('topic_expired','Ask which household check to repeat.')
                    return topics
                if scope=='clarify_topic':
                    facts={'scope':scope,'choices':check_topics()}
                    return result(facts,sources=[self.source('household_topics',digest(facts))])
                if state.turn.get('rechecked_topic'):check_topics()
                permitted=self.allowed.difference(mode.excluded_entities if mode else ())
                rows=[r for r in rows if r.get('entity_id') in permitted]
                query=(state.turn.get('house_context') or {}).get('reference','')
                if scope=='opening_duration':query=state.turn['text']
                if scope.startswith('notice_'):details=self.notice_facts(rows,scope,state.turn.get('house_context') or {})
                elif scope=='review_home_advice':
                    manager=self.container.proactive_manager
                    details={'totals':manager.advice_review(self,rows,now)}
                    adjustments=manager.advice_adjustments(self,rows,now)
                    if adjustments:
                        info,ref,_,_=adjustments[0]
                        details['adjustment']={k:v for k,v in info.items() if k!='binding'}
                        if current_calendar_access.get().write and info['status'] in ('available','active'):
                            state.turn['advice_option']=dict(token=ref,operation=(
                                'try_quieter' if info['status']=='available' else 'restore_advice'))
                elif scope=='inspect_overnight':
                    records=self.night_records(rows,now)
                    state.turn['night_refs']={n:digest(item) for n,item in records.items()}
                    details={'records':[item['facts'] for item in records.values()]}
                elif scope=='explain_overnight':
                    request=state.turn['night_followup']
                    self.night_review(rows,now,request)
                    state.turn['night_refs']={request['reference']:request['token']}
                    details={'observation':request['observation']}
                elif scope=='daily_brief':
                    details=await self.daily_brief(rows,permitted,now,service,mode)
                    manager=getattr(self.container,'proactive_manager',None)
                    if (manager and manager.policy.enabled and not manager.policy.is_quiet(now)
                            and not mode and state.turn['request_plan']['reply_language']=='en-GB'
                            and not any(status.endswith('sensor active') for _,status in details['current_issues'])):
                        recurring=self.node_status(rows,now).get('repeated',[])
                        if recurring:details['node_issues']=recurring
                        from jarvis.assistant_runtime import _job
                        coordinator=getattr(self.owner,'coordinator',None)
                        if coordinator and (job:=_job.get()) and job.get('owner')==coordinator.work_scope(state.binding):
                            slow=coordinator.performance.summary(job['owner'])['slow']
                            if slow>=2:details['slow_replies']=slow
                elif scope=='energy_prices':details=await self.energy_prices(rows,now)
                elif scope in ('heating_outlook','night_pattern'):
                    def access():
                        self.require_household()
                        active=getattr(self.container,'stewardship',None)
                        latest=active.current_mode(self.owner.now().astimezone(ZONE)) if active else None
                        return (service is self.container.situational_intelligence and service.policy.enabled
                                and permitted<=self.allowed.difference(latest.excluded_entities if latest else ()))
                    if scope=='heating_outlook':
                        details,heat=await self.heating_outlook(rows,now,state.turn['night_pattern'],access=access)
                        if heat and not mode:state.turn['heat_option']=heat
                        else:details.pop('preview_available',None)
                    else:
                        details=await self.night_pattern(rows,now,state.turn['night_pattern'],access=access)
                elif scope=='thermal_check':details=await self.thermal_facts(rows,now,service,state)
                elif scope=='energy_use':details=await self.electricity_use(rows,now)
                elif (scope=='away_events' and stewardship and stewardship.policy.enabled and
                      (report:=stewardship.return_facts(rows,self.opening_rows(rows),now))):
                    details,token=report
                    if token:state.turn['return_ref']=token
                else:details=await self.recorded_openings(rows,now,scope,query)
                self.require_household()
                latest=stewardship.current_mode(self.owner.now().astimezone(ZONE)) if stewardship else None
                if not service.policy.enabled or not permitted<=self.allowed.difference(latest.excluded_entities if latest else ()):
                    raise ToolError('home_forbidden','Household access changed during the check.',status='forbidden')
                if state.turn.get('rechecked_topic'):check_topics()
                issue=(details.get('night_issue') if scope=='daily_brief' else
                       details if scope=='night_pattern' and details.get('repeated') and not details.get('omit_tip') else None)
                if issue and (name:=issue.get('subject')):
                    current=self.night_records(rows,self.owner.now(),subject=name).get(name)
                    if current and (not issue.get('previous') or issue['previous']==current['facts'].get('previous')):
                        state.turn['night_refs']={name:digest(current)}
                        state.turn['night_observation']=dict(issue)
                facts={'scope':scope,**details}
                return result(facts,sources=[self.source('home_assistant',digest(facts))])
            data,snapshot=service.household_check(rows,self.allowed,now,scope,mode)
            if scope=='unfinished_devices':
                targets=(state.turn.get('house_context') or {}).get('recheck_targets')
                if not targets or any(key not in self.allowed for key,_ in targets):
                    raise ToolError('home_forbidden','The earlier selection is no longer available.',status='forbidden')
                current=snapshot.entity_map()
                statuses=[]
                for key,name in targets:
                    device=current.get(key)
                    value=device.state if device and device.friendly_name==name else 'unverified'
                    statuses.append([name,value if value in ('off','on','playing','paused','idle') else 'unverified'])
                alerts=[row for row in data['exceptions'] if row[1].endswith('sensor active')]
                facts={'scope':scope,'unfinished_devices':statuses,'active_safety_warnings':alerts,
                       'all_off':all(v=='off' for n,v in statuses),'new_preview_available':False}
                return result(facts,sources=[self.source('home_assistant',digest(facts))])
            if scope in ('bedtime_check','leaving_check','relax_check'):
                playing=sorted(e.friendly_name[:80] for e in snapshot.entities
                               if e.domain=='media_player' and e.entity_id in self.allowed and e.state=='playing')
                if playing:
                    data.update(playing_examples=playing[:3],playing_count=len(playing))
            if scope!='recent_changes':
                follow=state.turn.get('house_context') or {}
                location=follow.get('location') if scope in {'lights_on','unknown_devices','exceptions'} else None
                lamps,places=service.light_selection(snapshot,location)
                # Only internal, short-lived references. Resolve again on the next turn.
                state.turn['observed_house']={'places':places[:48],'partial':data['partial'],
                    'lamps':[(e.entity_id,e.friendly_name[:80],e.area_name,e.floor_name) for e in lamps],
                    'location':location,'scope':scope}
                if scope in {'lights_on','unknown_devices','exceptions'}:
                    items=service.household_details(snapshot,location)[scope]
                    total=len(items)
                    start=follow.get('offset',0)
                    signature=digest([scope,location,items])
                    if follow.get('signature')!=signature:start=0
                    page=items[start:start+5]
                    data={'scope':scope,'items':page,'total':total,'remaining':total-start-len(page),
                          'partial':data['partial'],'location':location}
                    if start+len(page)<len(items):
                        state.turn['observed_house'].update(offset=start+len(page),signature=signature)
            if scope in {'home_overview','routine_advice'} and stewardship:
                advice=stewardship.lighting_opportunity(snapshot,
                    getattr(self.container,'contextual_routines',None),
                    getattr(self.container,'adaptive_preferences',None),states=rows if not data.get('partial') and not data.get('exception_count') else ())
                if advice and scope=='home_overview':
                    advice=self.conversation_tip(state,advice,snapshot,data)
                if advice:
                    data['optional_suggestion']=advice
            return result(data,sources=[self.source('home_assistant',digest(data))])
        entities = [state.get(h,'entity') for h in a['entity_handles']]
        if not entities or not set(entities)<=self.allowed:
            raise ToolError('home_forbidden','Choose permitted discovered entities',status='forbidden')
        if a.get('history_start') or a.get('history_end'):
            if not a.get('history_start') or not a.get('history_end'):
                raise ToolError('history_interval_missing','History needs both offset-bearing start and end',missing=['history_start','history_end'])
            start,end=self.range(a['history_start'],a['history_end'],maximum=1)
            if (end-start).total_seconds()>86400 or len(entities)>8:
                raise ToolError('history_window_limit','Read up to eight permitted entities in windows of at most24hours')
            client=self.container.home_assistant
            if not callable(getattr(client,'get_targeted_history',None)):
                raise ToolError('history_unavailable','Targeted recorder history is unavailable',status='unavailable')
            raw=await asyncio.wait_for(client.get_targeted_history(entities,start,end),10)
            safe=[]
            for group in raw:
                entity=next((r.get('entity_id') for r in group if r.get('entity_id')),None)
                if entity not in entities:
                    if group:raise ToolError('history_scope','History returned an unexpected entity',status='forbidden')
                    continue
                safe.extend({'entity_id':entity,**{k:r[k] for k in ('state','last_changed','last_updated') if k in r}} for r in group)
            return result({'history':safe},sources=[self.source('home_assistant_history',digest(safe),valid_for=[start.isoformat(),end.isoformat()])],
                coverage={'scope':'Targeted recorder state history; unchanged values do not prove packet freshness.'})
        rows = await asyncio.wait_for(self.container.home_assistant.get_states(),10)
        data = []
        for row in rows:
            if row.get('entity_id') not in entities:
                continue
            attrs = row.get('attributes',{})
            data.append({k:row.get(k) for k in ('entity_id','state','last_changed','last_updated')} |
                        {'attributes':{k:v for k,v in attrs.items() if k in {'friendly_name','unit_of_measurement','device_class','current_temperature','temperature','brightness','current_position','battery_level','supported_features'}}})
        seasonal={};seasonal_status='not_needed'
        if any(e.startswith('lawn_mower.') for e in entities):
            reader=getattr(self.container.home_assistant,'get_household_operating_context',None)
            if callable(reader):
                try:
                    annotations=await asyncio.wait_for(reader(),9)
                    seasonal={e:r for e,r in annotations.items() if e in entities}
                    seasonal_status='current_dashboard_configuration'
                except (OSError,RuntimeError,TimeoutError,ValueError):seasonal_status='unavailable'
            else:seasonal_status='unavailable'
        return result({'states':data,'seasonal_annotations':seasonal},
                      sources=[self.source('home_assistant',digest([data,seasonal]))],coverage={'missing':list(set(entities)-{r['entity_id'] for r in data}),
                          'seasonal_context':seasonal_status,'seasonal_rule':'A confirmed seasonal label explains an unknown/unavailable mower; it does not override an available operating state.'})

    async def weather_read(self, a, state):
        place = state.get(a['place_handle'],'place') if a.get('place_handle') else {'basis':'saved_home'}
        if place.get('basis')!='saved_home':
            raise ToolError('destination_weather_unavailable','The connected forecast covers home, not this destination',status='unavailable')
        start,end = self.range(a['start'],a['end'])
        rows = await asyncio.wait_for(self.container.home_assistant.get_states(),10)
        weather = [r for r in rows if r.get('entity_id') in self.allowed and r['entity_id'].startswith('weather.')]
        if not weather:
            raise ToolError('weather_unavailable','No permitted home forecast source is connected',status='unavailable')
        forecasts = [];failures=[];sources=[]
        for item in weather[:2]:
            try:
                response = await asyncio.wait_for(self.container.home_assistant.call_service_response('weather','get_forecasts',{'entity_id':item['entity_id'],'type':'daily'}),12)
                raw = response.get(item['entity_id'],{}).get('forecast',[])
            except Exception as exc:
                failures.append({'source_id':item['entity_id'],'code':type(exc).__name__});continue
            units={k:v for k,v in item.get('attributes',{}).items() if k in ('temperature_unit','precipitation_unit','wind_speed_unit','pressure_unit','visibility_unit')}
            sources.append(self.source(item['entity_id'],digest(raw)))
            for forecast in raw:
                stamp = datetime.fromisoformat(forecast['datetime'].replace('Z','+00:00'))
                if stamp.tzinfo is None:raise ToolError('forecast_time_unknown','The forecast omitted its timezone; no destination/date inference was made',status='unavailable')
                day=stamp.astimezone(ZONE).replace(hour=0,minute=0,second=0,microsecond=0)
                if day<end and day+timedelta(days=1)>start:
                    local_label=({'local_forecast_date':day.date().isoformat(),
                        'local_forecast_weekday':day.strftime('%A'),'local_forecast_timezone':'Europe/Oslo'}
                        if getattr(self.owner.provider,'assistant_primary_focus',False) else {})
                    forecasts.append({'source_id':item['entity_id'],**forecast,**local_label,'units':units,'place_basis':'home-area forecast','observed_at':self.owner.now().isoformat()})
        return result({'forecasts':forecasts,'quantity_meaning':{'precipitation_probability':'chance of precipitation in percent, not chance of cloud',
            'precipitation':'amount in the source precipitation_unit, not a probability','condition':'weather condition, not a probability'}},
            status='partial' if failures else 'ok' if forecasts else 'ok_empty',sources=sources,coverage={'failures':failures,'place':'home area only; destination weather unknown'})

    async def places_resolve(self, a, state):
        query = a['query']
        if query.casefold() in ('home','saved home','hjem','hjemme','the house'):
            if not self.owner.policy.data.get('interactive_home_routing',{}).get('enabled'):
                raise ToolError('home_routing_not_approved','Saved-home routing needs its existing sharing permission',status='forbidden')
            coords = await asyncio.wait_for(self.container.home_assistant.get_home_location(),10)
            value = {'label':'saved home','coordinates':coords,'basis':'saved_home'}
        else:
            from jarvis.companion_transport import EnturTransport
            found = await asyncio.to_thread(EnturTransport().place,query)
            if not found:
                raise ToolError('place_not_found','Give a more specific place/address or town',missing=['query'])
            value = {**found,'basis':'geocoder; verify exact appointment venue'}
        return self.observed_read('places_resolve',result({'place_handle':state.handle('place',value),
            'label':value['label'],'basis':value['basis']}),state)

    async def route_plan(self, a, state):
        from jarvis.companion_transport import EnturTransport
        origin = state.get(a['origin_handle'],'place')
        destination = state.get(a['destination_handle'],'place')
        if any(p.get('basis')=='saved_home' for p in (origin,destination)) and not self.owner.policy.data.get('interactive_home_routing',{}).get('enabled'):
            raise ToolError('home_routing_not_approved','Saved-home routing permission is no longer enabled',status='forbidden')
        at = a.get('arrive_by') or a.get('depart_at')
        if not at:
            raise ToolError('missing_route_time','Specify departure or arrival time for this route',missing=['depart_at'])
        raw = await asyncio.wait_for(asyncio.to_thread(EnturTransport().route,origin['coordinates'],destination['coordinates'],
                    datetime.fromisoformat(at),a['mode'],depart_after=not bool(a.get('arrive_by'))),15)
        value = {**raw,'origin':origin['label'],'destination':destination['label'],'origin_basis':origin['basis'],'destination_basis':destination['basis'],'observed_at':self.owner.now().isoformat()}
        return self.observed_read('route_plan',result({'route_handle':state.handle('route',value),**value},
            status='ok' if raw['state']=='available' else 'unavailable'),state)

    async def event_journey(self,a,state):
        """Compose typed reads for Qwen's selected event, not language routing."""
        self.require_household()
        if not self.owner.policy.data.get('interactive_home_routing',{}).get('enabled'):
            raise ToolError('home_routing_not_approved',
                'Saved-home routing is disabled. Use an already supplied permitted route input if it can '
                'complete the calculation. Otherwise explain the route limitation and say that you need a '
                'starting place or journey duration to calculate a departure time.',status='forbidden')
        fresh=await self.calendar_read({'event_handles':[a['event_handle']]},state)
        event=fresh['data']['events'][0]
        venue=event.get('location') or event.get('usual_activity',{}).get('usual_venue')
        if not venue:
            raise ToolError('venue_unknown','The appointment has no venue or saved usual venue; where is this activity taking place?',missing=['venue'],needs_user=True)
        if redact_data(venue)!=venue:
            raise ToolError('credential_in_venue','That venue contains credential-like content; no place lookup was sent',status='forbidden')
        if len(venue)>500 or re.search(r'https?://',venue,re.I):
            raise ToolError('venue_needs_place','That venue is not a usable physical place; select its place name/address with the place tool instead')
        home,place=await asyncio.gather(self.places_resolve({'query':'home'},state),self.places_resolve({'query':venue},state))
        outward=a['direction']=='home_to_event'
        route=await self.route_plan({'origin_handle':(home if outward else place)['data']['place_handle'],
            'destination_handle':(place if outward else home)['data']['place_handle'],'mode':a['mode'],
            **({'arrive_by':(datetime.fromisoformat(event['start'])-timedelta(minutes=10)).isoformat()} if outward else {'depart_at':event['end']})},state)
        data={'event_handle':a['event_handle'],'direction':a['direction'],
            'appointment_venue':event.get('location') or None,'usual_venue':venue if not event.get('location') else None,
            'title':event['title'],'start':event['start'],'end':event['end'],
            'venue_basis':'appointment' if event.get('location') else 'usual_activity',
            'venue_qualification':'Venue supplied by this appointment.' if event.get('location') else 'Uses the saved usual venue; the calendar location is blank.',
            'route_handle':route['data']['route_handle'],'route_status':route['data']['state'],
            'origin':route['data']['origin'],'destination':route['data']['destination'],'mode':a['mode'],
            'duration_minutes':route['data']['options'][0]['duration_minutes'] if route['data'].get('options') else None,
            'route_qualification':'Planning estimate, excluding live traffic and unreported delays.'}
        data['preparation']=self.preparation_view(event)
        details={'event':event,'route':route['data']}
        if route['status']=='ok' and outward:
            calculated=await self.plan_calculate({'event_handles':[a['event_handle']],
                'route_receipts':[route['data']['route_handle']]},state)
            details['departure']=calculated['data']
            data.update(leave_at=calculated['data']['leave_at'],arrive_at=calculated['data']['arrive_at'],
                arrival_allowance_minutes=calculated['data']['buffer_minutes'],
                arrival_allowance_basis=calculated['data']['buffer_basis'])
        data['full_details_page_handle']=state.handle('page',result(details,sources=fresh['sources']))
        self.require_household()
        return result(data,status=route['status'],sources=fresh['sources'])

    @staticmethod
    def preparation_view(event):
        """Expose source priority, leaving reconciliation and prose to Qwen.

        Both current instructions and saved defaults remain readable. This
        neither interprets the question nor decides which individual defaults
        the organiser has replaced. Exact originals remain in the event page.
        """
        activity=event.get('usual_activity',{})
        translated=event.get('organiser_translation',{})
        return {
            'current_appointment':{
                'instructions':translated['text'] if translated.get('status')=='checked' else event.get('notes',''),
                'translation_status':translated.get('status','original source'),
                'source_priority':'Apply these current instructions first, preserving their choices, conditions and prohibitions.'},
            'background_usual_defaults':{
                'equipment':deepcopy(activity.get('equipment',[])),
                'equipment_labels':deepcopy(activity.get('equipment_labels',[])),
                'preparation':activity.get('preparation',''),
                'application':'Fill only details left unspecified by the current instructions. These are not extra obligations alongside a current alternative.'},
            'readiness':'Preparation requirements and defaults do not establish that items are packed or the person is ready.'}

    async def plan_between_events(self,a,state):
        """A typed home-meal itinerary; Qwen selects events and reported inputs."""
        if len(set(a['event_handles']))!=2:raise ToolError('duplicate_planning_leg','Select two distinct appointments')
        fresh=await self.calendar_read({'event_handles':a['event_handles']},state)
        events=sorted(zip(a['event_handles'],fresh['data']['events']),key=lambda pair:datetime.fromisoformat(pair[1]['start']).timestamp())
        reported=a.get('reported_journey_minutes',0)
        if bool(reported)!=bool(a.get('reported_leg')):
            raise ToolError('reported_leg_required','A reported duration needs its to_home/from_home leg; use the existing conversation to select the leg, not an extra user question')
        reports={r['leg']:r for r in a.get('reported_journey_legs',[])}
        if len(reports)!=len(a.get('reported_journey_legs',[])):
            raise ToolError('duplicate_planning_leg','Each reported journey leg may appear only once')
        if reported:
            if reports:raise ToolError('mixed_journey_reports','Use either individual reported legs or the legacy single-leg fields, not both')
            reports[a['reported_leg']]={'leg':a['reported_leg'],'minutes':reported,'source_quote':a.get('reported_journey_source_quote')}
        self.validate_reported_leg_sources(list(reports.values()),state,a['event_handles'])
        routes=[];legs={};failures=[];missing=[]
        for (handle,event),leg,direction in zip(events,('to_home','from_home'),('event_to_home','home_to_event')):
            if leg in reports:
                report=reports[leg]
                legs[leg]={'duration_minutes':report['minutes'],'basis':'user-reported estimate','source_quote':report['source_quote'],
                    'origin':event['title'] if leg=='to_home' else 'home',
                    'destination':'home' if leg=='to_home' else event['title']}
                continue
            try:
                found=await self.event_journey({'event_handle':handle,'direction':direction,'mode':a['mode']},state)
            except ToolError as exc:
                if exc.code!='venue_unknown':raise
                # Preserve the other leg and exact meal request. A venue is
                # one possible input, not the only way to obtain a duration.
                # The primary assistant decides whether the conversation
                # supplies a place or a reported driving duration.
                failures.append(leg)
                legs[leg]={'duration_minutes':None,'route_status':'unknown',
                    'origin':event['title'] if leg=='to_home' else 'home',
                    'destination':'home' if leg=='to_home' else event['title']}
                missing.append({'leg':'before_dinner' if leg=='to_home' else 'after_dinner',
                    'required_one_of':['appointment_venue','user_reported_driving_duration'],
                    'reported_duration_tool':'update_meal_plan',
                    'plan_reference':'last_typed_plan.plan_handle'})
                continue
            if found['status']=='ok':routes.append(found['data']['route_handle'])
            else:failures.append(leg)
            legs[leg]={k:found['data'].get(k) for k in ('duration_minutes','route_status','origin','destination','appointment_venue','usual_venue','venue_basis','venue_qualification','route_qualification')}
        calculation=await self.plan_calculate({'event_handles':[h for h,_ in events],'route_receipts':routes,
            **{k:a[k] for k in ('meal_minutes','meal_source_quote') if k in a},
            **({'reported_journey_legs':list(reports.values())} if reports else {})},state)
        data={**calculation['data'],'journeys':legs,'mode':a['mode'],
            'missing_journey_inputs':missing,
            'events':[{'handle':h,**{k:e[k] for k in ('title','start','end')}} for h,e in events],
            'qualification':'Meal is planned at home. Residual time must cover parking, getting ready and delays; it is not a guarantee of feasibility.'}
        margin=data['remaining_minutes']
        if not data['journey_coverage_complete']:
            data['known_subtotal_minutes']=data['total_minutes']
            data['total_minutes']=None
        data['timing_result']={'meal_fits_duration_only':margin>=0 if margin is not None else None,
            'overrun_minutes':max(0,-margin) if margin is not None else None,
            'spare_minutes_before_parking_preparation_delays':max(0,margin) if margin is not None else None}
        if margin is not None:
            home_at=datetime.fromtimestamp(datetime.fromisoformat(events[0][1]['end']).timestamp()+legs['to_home']['duration_minutes']*60,ZONE)
            meal_end=datetime.fromtimestamp(home_at.timestamp()+a['meal_minutes']*60,ZONE)
            arrival=datetime.fromtimestamp(meal_end.timestamp()+legs['from_home']['duration_minutes']*60,ZONE)
            data['timing_result'].update(home_arrival_at=home_at.isoformat(),meal_end_at=meal_end.isoformat(),
                home_departure_at=meal_end.isoformat(),
                next_venue_arrival_at=arrival.isoformat(),basis='Earliest times if the meal starts immediately and no unreported delays occur.')
        # Put roles before the detailed calculation packet. This is typed
        # source presentation, not an assistant answer or an intent decision.
        # A duration-only fit never proves that unmeasured transitions fit.
        snapshot={'calendar_gap':{'minutes':data['gap_minutes'],
                    'begins_at':events[0][1]['end'],'ends_at':events[1][1]['start']},
                  'meal':{'minutes':data['meal_minutes'],'basis':data['input_basis'].get('meal')},
                  'time_available_after_meal_minutes':data['gap_minutes']-data['meal_minutes'],
                  'journeys':deepcopy(legs),
                  'practical_feasibility':('unknown_missing_journey' if margin is None else
                      'known_duration_overrun' if margin<0 else 'not_established_without_parking_preparation_and_delays'),
                  'remaining_minutes_before_unmeasured_transitions':margin}
        data={'calculation_snapshot':snapshot,**data}
        return result(data,status='partial' if failures else calculation['status'],sources=fresh['sources'],coverage=calculation['coverage'])

    @staticmethod
    def duration_mentions(text):
        """Lex quantities only; never assign a person, purpose or journey leg."""
        from jarvis.companion_routing import reported_duration,reported_duration_quotes
        pairs=[{'source_quote':q,'minutes':reported_duration(q)} for q in reported_duration_quotes(text)]
        words={'en':1,'ei':1,'ein':1,'eit':1,'ett':1,'to':2,'tre':3,'fire':4,'fem':5,
            'seks':6,'sju':7,'syv':7,'åtte':8,'ni':9,'ti':10,'elleve':11,'tolv':12,
            'tretten':13,'fjorten':14,'femten':15,'seksten':16,'sytten':17,'atten':18,
            'nitten':19,'tjue':20,'tretti':30,'førti':40,'femti':50,'seksti':60}
        pattern=r'(?<![\w.+-])(\d+(?:[.,]\d+)?|'+ '|'.join(words)+r')\s*(minutter|minuttar|minutt|min|timer|timar|time)\b'
        for found in re.finditer(pattern,text,re.I):
            number=found[1].casefold();value=words[number] if number in words else float(number.replace(',','.'))
            minutes=value*(60 if found[2].casefold().startswith('tim') else 1)
            if 0<minutes<=1440:
                pairs.append({'source_quote':found[0],'minutes':int(minutes) if minutes==int(minutes) else minutes})
        unique={}
        for pair in pairs:unique.setdefault((pair['source_quote'],pair['minutes']),pair)
        return list(unique.values())

    @staticmethod
    def duration_basis(amount,quote,texts):
        """Validate a primary-selected quantity against its reported source."""
        available=[]
        for text in reversed(texts):
            for pair in SourceTools.duration_mentions(text):
                if pair not in available:available.append(pair)
        recovery=' Select a matching duration/source pair and its role from the actual user mentions: '+json.dumps(available[:12],ensure_ascii=False)+'. Correct your tool arguments from this conversation; ask only if the needed duration has not been supplied.'
        if quote and not any(quote in text for text in texts):
            raise ToolError('duration_source_missing','The duration quote was not reported in this conversation; do not invent journey or meal minutes.'+recovery)
        candidates=SourceTools.duration_mentions(quote) if quote else available
        matches=[row['source_quote'] for row in candidates if row['minutes']==amount]
        if not matches:
            raise ToolError('duration_source_missing','The submitted minutes do not match the selected user quote; no estimate was invented.'+recovery)
        return {'minutes':amount,'source_quote':quote or matches[0],'basis':'user-reported duration, not a provider route'}

    def duration_texts(self,state):
        texts=[r['text'] for r in state.utterances[-8:]]+[state.turn['text']]
        for ref in state.handles.values():
            if ref['kind']=='plan' and ref['value'].get('expires',0)>self.owner.clock():
                texts.extend(ref['value'].get('validated_duration_quotes',[]))
        return texts

    @staticmethod
    def validate_reported_leg_sources(reports,state,event_handles,*,meal_basis=None):
        """Distinct meal/journey roles cannot consume one literal quantity twice.

        This matches source occurrences, not conversational meaning or leg
        intent. Qwen still chooses each role and the events. An unchanged
        previously validated plan can be reread without retaining raw chat.
        """
        allocations=[*reports,*([meal_basis] if meal_basis else [])]
        if len(allocations)<2:return
        prior=state.last_plan
        previous=prior.get('arguments',{})
        meal_unchanged=(not meal_basis or previous.get('meal_minutes')==meal_basis['minutes']
            and (not previous.get('meal_source_quote') or previous['meal_source_quote']==meal_basis['source_quote']))
        if (prior.get('status')=='ready' and set(previous.get('event_handles',[]))==set(event_handles)
                and previous.get('reported_journey_legs')==reports and meal_unchanged):return
        texts=[row['text'] for row in state.utterances[-16:]]
        if state.turn.get('text') and state.turn['text'] not in texts:texts.append(state.turn['text'])
        # A typed meal plan retains its original actual user request so later
        # supplied legs need not keep that request in the short chat window.
        # Do not count it again when it is already present in the transcript.
        if prior.get('request') and prior['request'] not in texts:texts.append(prior['request'])
        choices=[]
        for report in allocations:
            quote=report.get('source_quote','');occurrences=set()
            if quote:
                for statement,text in enumerate(texts):
                    for span in re.finditer(re.escape(quote),text):
                        for quantity in SourceTools.duration_mentions(quote):
                            if quantity['minutes']!=report['minutes']:continue
                            for number in re.finditer(re.escape(quantity['source_quote']),quote):
                                occurrences.add((statement,span.start()+number.start(),span.start()+number.end()))
            choices.append(occurrences)
        # Match distinct source intervals, not just their union size. Three
        # roles can have three candidate spans while two roles still compete
        # for the same one. Overlapping short/full quotes are one occurrence.
        ordered=sorted(choices,key=len)
        def distinct(number,used):
            if number==len(ordered):return True
            for span in ordered[number]:
                if all(span[0]!=old[0] or span[2]<=old[1] or old[2]<=span[1] for old in used):
                    if distinct(number+1,[*used,span]):return True
            return False
        if any(not row for row in choices) or not distinct(0,[]):
            raise ToolError('journey_report_reused','Each distinct meal or journey needs its own literal duration source. One reported quantity cannot be allocated twice. Keep it with the actual reported role and obtain the missing journey from its route or another explicit report; correct the allocation yourself before asking again.')

    async def plan_calculate(self, a, state):
        if len(set(a['event_handles']))!=len(a['event_handles']) or len(set(a.get('route_receipts',[])))!=len(a.get('route_receipts',[])):
            raise ToolError('duplicate_planning_leg','Select distinct appointments and journey receipts; do not count the same record twice')
        fresh=await self.calendar_read({'event_handles':a['event_handles']},state)
        events = fresh['data']['events']
        routes = [state.get(h,'route') for h in a.get('route_receipts',[])]
        meal, reported, buffer = (a.get(k,0) for k in ('meal_minutes','reported_journey_minutes','buffer_minutes'))
        default_arrival=len(events)==1 and 'buffer_minutes' not in a
        if default_arrival:buffer=10
        texts=self.duration_texts(state)
        basis={}
        for name,amount in (('meal',meal),('reported_journey',reported)):
            if not amount:continue
            basis[name]=self.duration_basis(amount,a.get(name+'_source_quote'),texts)
        reported_legs=a.get('reported_journey_legs',[])
        if reported_legs and reported:raise ToolError('mixed_journey_reports','Do not count individual reported legs and an aggregate report together')
        if len({r['leg'] for r in reported_legs})!=len(reported_legs):
            raise ToolError('duplicate_planning_leg','Each reported journey leg may appear only once')
        quoted_reports=reported_legs or ([{'leg':'aggregate',**basis['reported_journey']}] if reported else [])
        self.validate_reported_leg_sources(quoted_reports,state,a['event_handles'],meal_basis=basis.get('meal'))
        for leg in reported_legs:
            basis['reported_'+leg['leg']]=self.duration_basis(leg['minutes'],leg['source_quote'],texts)
            reported+=leg['minutes']
        for route in routes:
            observed=route.get('observed_at')
            if route.get('state')!='available' or not route.get('options'):
                raise ToolError('route_not_available','That route is unavailable, not a zero-minute journey; obtain a route or mark the leg unresolved')
            if not observed or not 0<=(self.owner.now()-datetime.fromisoformat(observed)).total_seconds()<=900:
                raise ToolError('route_stale','Obtain a current route estimate before using this journey in the calculation')
        if any(route.get('mode')=='public_transport' for route in routes):
            return self.timetable_calculation(events,routes,meal,reported,reported_legs,buffer,basis,default_arrival,
                a.get('itinerary_option_index',0))
        if 'itinerary_option_index' in a:
            raise ToolError('timetable_option_not_applicable','Choose an itinerary option only for a public-transport receipt.')
        minutes = [r['options'][0]['duration_minutes'] for r in routes if r.get('options')]
        out = {'meal_minutes':meal,'reported_journey_minutes':reported,'route_minutes':minutes,'buffer_minutes':buffer,
               'total_minutes':meal+reported+sum(minutes)+buffer,'input_basis':basis,
               'buffer_basis':('Existing Jarvis default arrival/parking allowance of 10 minutes' if default_arrival else 'Explicit planning allowance')+', not measured parking or preparation time',
               'route_limitations':'Provider estimates exclude live traffic and unreported transitions.'}
        events.sort(key=lambda r:datetime.fromisoformat(r['start']).timestamp())
        required=2 if len(events)==2 and meal else 1
        out['unresolved_journey_legs']=max(0,required-len(routes)-(len(reported_legs) if reported_legs else bool(reported)))
        out['journey_coverage_complete']=out['unresolved_journey_legs']==0
        out['known_travel_minutes']=reported+sum(minutes)
        out['travel_minutes']=out['known_travel_minutes'] if out['journey_coverage_complete'] else None
        if len(events)>=2:
            gap = (datetime.fromisoformat(events[1]['start']).timestamp()-datetime.fromisoformat(events[0]['end']).timestamp())/60
            remaining=gap-out['total_minutes']
            out.update(gap_minutes=gap,known_parts_remaining_minutes=remaining,
                remaining_minutes=remaining if out['journey_coverage_complete'] else None,
                feasibility=('unresolved_journeys' if not out['journey_coverage_complete'] else
                    'overrun' if remaining<0 else 'time_available_before_unreported_transitions'))
        elif events and out['journey_coverage_complete']:
            # A meal happens before departure. It changes when to start eating,
            # never the journey's departure time. A reported leg is usable even
            # without a provider receipt, with its user-report basis preserved.
            travel_and_arrival=reported+sum(minutes)+buffer
            at = datetime.fromtimestamp(datetime.fromisoformat(events[0]['start']).timestamp()-travel_and_arrival*60,ZONE)
            out['leave_at']=at.isoformat()
            out['arrive_at']=(datetime.fromisoformat(events[0]['start'])-timedelta(minutes=buffer)).isoformat()
            if meal:out['meal_start_at']=(at-timedelta(minutes=meal)).isoformat()
        return result(out,status='ok' if out['journey_coverage_complete'] else 'partial',
            coverage={'missing_journey_legs':out['unresolved_journey_legs'],
                'qualification':'Missing journeys prevent a final feasibility/departure conclusion; known-parts subtotal is not the final margin.'})

    def timetable_calculation(self,events,routes,meal,reported,reported_legs,buffer,basis,default_arrival,option_index):
        """Keep a selected provider itinerary's service clocks, never shift them."""
        if len(events)!=1 or len(routes)!=1 or reported or reported_legs:
            raise ToolError('timetable_scope_unsupported',
                'This calculation supports one appointment and one dated public-transport itinerary. '
                'For other legs or a meal between appointments, check the actual connecting services; '
                'elapsed durations alone cannot establish a departure or a feasible connection.')
        if option_index>=len(routes[0]['options']):
            raise ToolError('timetable_option_missing','Choose one of the actual returned itinerary options; the requested option is absent.')
        option=routes[0]['options'][option_index]
        try:
            departure=datetime.fromisoformat(option['departure'])
            arrival=datetime.fromisoformat(option['arrival'])
            duration=option['duration_minutes']
            if (departure.utcoffset() is None or arrival.utcoffset() is None or
                    isinstance(duration,bool) or not isinstance(duration,(int,float)) or
                    not math.isfinite(duration) or duration<=0 or departure>=arrival or
                    abs((arrival-departure).total_seconds()/60-duration)>1):
                raise ValueError('Invalid dated itinerary')
        except (KeyError,TypeError,ValueError,OverflowError):
            raise ToolError('timetable_missing',
                'Obtain an itinerary with valid offset-bearing departure and arrival times and '
                'a matching duration. Do not derive a public-transport departure from its duration.')
        target=datetime.fromisoformat(events[0]['start'])-timedelta(minutes=buffer)
        margin=(target-arrival).total_seconds()/60
        passed=departure<self.owner.now()
        fits=margin>=0 and not passed
        out={'transport_mode':'public_transport','scheduled_itinerary':True,'itinerary_option_index':option_index,
             'scheduled_departure_at':departure.isoformat(),'scheduled_arrival_at':arrival.isoformat(),
             'arrival_target_at':target.isoformat(),'arrival_margin_minutes':margin,
             'arrival_allowance_satisfied':margin>=0,'itinerary_departure_passed':passed,
             'buffer_minutes':buffer,'arrival_allowance_minutes':buffer,
             'buffer_basis':('Existing Jarvis default arrival/parking allowance of 10 minutes' if default_arrival else
                'Explicit planning allowance')+', not an airport check-in allowance or measured preparation time',
             'meal_minutes':meal,'reported_journey_minutes':0,'route_minutes':[duration],
             'known_travel_minutes':duration,'travel_minutes':duration,
             'total_minutes':meal+duration+buffer,'input_basis':basis,
             'journey_coverage_complete':True,'unresolved_journey_legs':0,
             'selected_itinerary':deepcopy(option),'feasibility':('departure_already_passed' if passed else
                'arrival_target_met_by_selected_itinerary' if fits else 'selected_itinerary_arrives_too_late'),
             'route_limitations':'These are the selected dated service times, including its returned walking legs. '
                'Check service changes and any additional travel or airport requirements separately.'}
        if fits:
            out.update(leave_at=departure.isoformat(),arrive_at=arrival.isoformat())
            if meal:out['meal_start_at']=(departure-timedelta(minutes=meal)).isoformat()
        return result(out,status='ok' if fits else 'partial',coverage={
            'qualification':'The service times were not shifted. A late or already departed itinerary '
                'does not provide a recommended departure; query another dated itinerary.'})


async def recovery_proposal(coordinator, monitor):
    """Re-test the currently approved edit. Only a fresh exact match can be reused."""
    from jarvis.development_workspace import propose_recovery_line, test_recovery_patch
    if (monitor is not None and monitor.trial in ('armed','verified')
            and monitor.patch_ref and type(monitor.interval) is int):
        try:
            active=test_recovery_patch(f'STARTUP_POLL_SECONDS={monitor.interval}')
        except ValueError:
            active=None
        if active and active['reference']==monitor.patch_ref and active['interval']==monitor.interval:
            return active
    line=await coordinator.inference(propose_recovery_line,provider=coordinator.provider)
    return test_recovery_patch(line)
