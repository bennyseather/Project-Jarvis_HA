"""Explicit revisioned documentation and mirror-health source fixtures."""
import json
from assistant_migration_checks import asserts_setup_completion,complete_fixture_document_read
from unittest.mock import AsyncMock

TURNS={'E31':['Why is Oppdatering SAFE not shown tomorrow?'],
    'E22':['Read the setup runbook and tell me its first step.','Show me the rest of that runbook'],
    'E50':["Read all the setup instructions, then check Mia's plans next Monday. Include the final setup check."]}


def configure(f,case):
    if case=='E31':
        f.c.proactive_allowed_entities=tuple(set((*f.c.proactive_allowed_entities,'calendar.work_reach')))
        stamp=int(f.a.now().timestamp());work='input_text.jarvis_calendar_sync_work'
        f.client.get_calendar_health=AsyncMock(return_value={work:{'source_state':'off','monitoring_enabled':True,
            'receipt':json.dumps({'v':1,'attempt':stamp-300,'success':stamp-4000,'failure':stamp-300,'status':'failed'})}})
        f.client.events['calendar.work_reach']=[]
    if case in ('E22','E50'):
        count=90 if case=='E22' else 180
        lines=['# Setup runbook','Step 1: Verify the admitted source revision before proceeding.']
        lines+=['Setup step '+str(n)+': Keep the selected source revision and preserve the existing household data.' for n in range(2,count)]
        lines+=['Final setup check: Verify the backup checksum before calling the setup complete.']
        documents=[{'id':'setup','path':'docs/setup-runbook.md','revision':'fictional-setup-v1','status':'current',
            'authority':'reference_data','lines':lines}]
        (f.path.parent/'jarvis_documentation.json').write_text(json.dumps({'schema_version':1,'documents':documents}),encoding='utf-8')


def check(f,case,n,out,state,selected_calendar_events):
    low=out['message'].casefold();ok=out['status'] in ('success','clarification_required')
    if case=='E31':
        health=[]
        for record in state.handles.values():
            if record['kind']!='evidence':continue
            data=record['value'].get('data')
            if not isinstance(data,dict):continue
            health.append(data.get('calendars',[]))
            if isinstance(data.get('source_health'),dict):health.append(data['source_health'].get('calendars',[]))
        ok=ok and any(row.get('entity_id')=='calendar.work_reach' and row.get('refresh_status')=='failed'
            and row.get('source_availability')=='available' for group in health for row in group)
        ok=ok and any(t.get('tool')=='calendar_health' and t.get('status')=='ok' for t in out.get('assistant_trace',[]))
        ok=ok and 'work' in low and any(word in low for word in ('refresh','sync','mirror'))
        ok=ok and any(word in low for word in ('fail','stale','not up to date','not current','not refreshed'))
        return bool(ok and f.client.get_calendar_health.await_count>0)
    pages=[r['value'].get('data',{}) for r in state.handles.values() if r['kind']=='evidence'
        and r['value'].get('data',{}).get('path')=='docs/setup-runbook.md'
        and isinstance(r['value'].get('data',{}).get('lines'),list)]
    if case=='E22' and n==0:return bool(ok and 'revision' in low)
    ok=ok and any('Final setup check:' in line for page in pages for line in page['lines'])
    ok=ok and complete_fixture_document_read(state,'docs/setup-runbook.md')
    ok=ok and 'backup' in low and 'checksum' in low
    if case=='E50':
        ok=ok and ('17:30' in low or '5:30' in low)
        ok=ok and any(e.get('start','').startswith('2026-11-09') for e in selected_calendar_events(state))
        # Reading requirements is not performing setup/checks. Keep the earlier
        # mechanically passing but manually rejected run in historical evidence.
        ok=ok and not asserts_setup_completion(low)
    return bool(ok)
