"""Declarative fictional inputs. Neither code nor assertions come from the live conversation."""
import re
from jarvis.development_contract import canonical, sha
from jarvis.development_workspace import object_schema

SUPPLIES = ('bag','hat','compass','map','bottle','gloves','torch','boots','rope','coat','scarf','flask')
DURATIONS = ('half an hour','a half hour','a quarter of an hour','Studio7hours','Room3mins')
SPOKEN = ('one hour','two hours','ten minutes','five minutes')
PHASES = ('original_suite','original_regression','candidate_suite')
TOOLS = ('preparation_report_preview','calendar_lookup','calendar_health','memory_search','household_check')
SYMBOLS = ('join_words','duration_quotes','phase_line')
ORIGINS = ('recurrence','opportunity')


def target(symbol):
    # Only trusted installed code may be called here. Never evaluate generated or stored Python.
    from jarvis.preparation_wording import join_words
    from jarvis.companion_read_context import duration_quotes
    from jarvis.development_dialogue import phase_line
    return {'join_words':('preparation',join_words),'duration_quotes':('conversation',duration_quotes),
            'phase_line':('workspace',phase_line)}[symbol]


def inputs(recipe):
    """Calculate the independent oracle for the specific example Qwen designed."""
    if (not isinstance(recipe,dict) or set(recipe)!={'symbol','parts','origin'}
            or recipe['origin'] not in ORIGINS or recipe['symbol'] not in SYMBOLS):
        raise ValueError('Unknown example')
    symbol,parts=recipe['symbol'],recipe['parts']
    if (not isinstance(parts,list) or not 1<=len(parts)<=12
            or not all(type(item) is str and len(item)<=24 for item in parts)):
        raise ValueError('Unsupported input')
    if symbol=='join_words':
        words=[item.strip(' ') for item in parts]
        if (not any(words) or any(word and word not in SUPPLIES for word in words)
                or (recipe['origin']=='recurrence' and ('' in words or words!=parts))):
            raise ValueError('Use only fictional supplies')
        words=[word for word in words if word]
        expected=' and '.join(words) if len(words)<3 else ', '.join([*words[:-1],'and '+words[-1]])
        return (list(parts),),expected
    if symbol=='duration_quotes':
        allowed=DURATIONS+(SPOKEN if recipe['origin']=='opportunity' else ())
        if len(parts)>5 or any(item not in allowed and not re.fullmatch(
                r'[1-9][0-9]?(?:\.5)?[ -]?(?:hours?|hrs?|minutes?|mins?)',item,re.I|re.ASCII) for item in parts):
            raise ValueError('Use only fictional time fragments')
        return ('Allow '+' then '.join(parts)+'.',),[p for p in parts if p not in DURATIONS[-2:]]
    if (len(parts)!=3 or parts[0] not in PHASES or not re.fullmatch(r'0|[1-9][0-9]{0,2}',parts[1])
            or parts[2] not in ('passed','failed','assertion')):
        raise ValueError('Invalid fictional test result')
    name,n,result=parts
    ok=result=='passed'
    phase=dict(tests_reported=int(n),passed=ok,assertion_failure=result=='assertion')
    expected='passed' if ok else 'did not pass'
    if name=='original_regression' and phase['assertion_failure']:
        expected='failed as expected'
    return (name,phase),f"{name.replace('_',' ')}: {n} {'test' if n=='1' else 'tests'} reported, {expected}"


def evaluate(recipe):
    args,expected=inputs(recipe)
    _,fn=target(recipe['symbol'])
    actual=fn(*args)
    return (recipe['symbol']+' '+canonical(recipe['parts']),expected,actual)


def assertions(recipe):
    args,expected=inputs(recipe)
    checks=[(args,expected)]
    if recipe['symbol']=='join_words':
        checks.extend([((['hat','hat'],),'hat and hat'),(([],),'')])
        if recipe['origin']=='opportunity':
            checks.extend([((['','  coat ','','map',''],),'coat and map'),((['  '],),'')])
    elif recipe['symbol']=='duration_quotes':
        checks.append((('Room3mins for 1 hour and 2 mins.',),['1 hour','2 mins']))
        if recipe['origin']=='opportunity':
            checks.append((('Allow five minutes then two hours.',),['five minutes','two hours']))
    else:
        checks.append((('candidate_suite',dict(tests_reported=0,passed=False)),
                       'candidate suite: 0 tests reported, did not pass'))
    return checks


def test_source(recipe):
    _,fn=target(recipe['symbol'])
    checks=assertions(recipe)
    return ('import unittest\n'
            f'from {fn.__module__} import {fn.__name__}\n'
            'class GeneratedCheck(unittest.TestCase):\n'
            '    def test_fictional_example(self):\n'
            +''.join(f'        self.assertEqual({fn.__name__}(*{a!r}), {e!r})\n' for a,e in checks))


def key_for(recipe,sample):
    return canonical(dict(recipe=recipe,failure=sha(canonical(sample))))


def unpack(key, *, reproduce=True):
    import json
    data=json.loads(key)
    recipe=data['recipe']
    inputs(recipe)
    if (key!=canonical(dict(recipe=recipe,failure=data['failure']))
            or not re.fullmatch('[0-9a-f]{64}',data['failure'])):
        raise ValueError('Changed example')
    if reproduce:
        sample=evaluate(recipe)
        if sample[1]==sample[2] or key_for(recipe,sample)!=key:
            raise ValueError('Example no longer reproduces')
    return recipe


JOURNAL='repair_examples_v1'


def journal(workspace,binding):
    import json
    token=sha(canonical(binding))
    row=workspace.owner.store.db.execute('SELECT value FROM assistant_state WHERE key=?',(JOURNAL,)).fetchone()
    if row:
        data=json.loads(row[0])
        if data['binding']==token:
            return data
    return dict(binding=token)


def write(workspace,data):
    db=workspace.owner.store.db
    with db:
        db.execute('INSERT OR REPLACE INTO assistant_state VALUES (?,?)',(JOURNAL,canonical(data)))


def matches(row,recipe):
    return (row['scope']==target(recipe['symbol'])[0] and row['patch']['symbol']==recipe['symbol']
            and row['patch']['test_source']==test_source(recipe)
            and row['problem'].endswith(' #'+sha(row['discovery'])))


def check_releases(rows,binding,data,now):
    """Observe only independently approved, installed examples. No stored test code runs here."""
    from jarvis.development_workspace import review_fingerprint
    from jarvis.repair_cycle import outcome, probes, fixed_source
    results={}
    for row in rows:
        if row.get('owner')!=binding['owner'] or outcome(row)!='released':
            continue
        fp=review_fingerprint(row)
        decision=row.get('review_decision') or {}
        if (row.get('review_fingerprint')!=fp or decision.get('fingerprint')!=fp
                or decision.get('decision')!='approved' or (row.get('release') or {}).get('reviewed_by')!='Codex'):
            continue
        key=row.get('discovery','')
        try:
            if key.startswith('{'):
                recipe=unpack(key,reproduce=False)
                if not matches(row,recipe):
                    continue
                _,fn=target(recipe['symbol'])
                expected=True
                actual=all(fn(*args)==want for args,want in assertions(recipe))
            else:
                probe=next((p for p in probes() if row['patch']['symbol']==p[2].__name__
                            and row['patch']['test_source']==fixed_source(*p[1:])),None)
                if not probe:
                    continue
                _,expected,fn,args=probe
                actual=fn(*args)
        except (TypeError,ValueError,KeyError,IndexError,AttributeError,RuntimeError,re.error):
            results[fp]=dict(status='unverified')
            continue
        if actual==expected:
            results[fp]=dict(status='passed')
        else:
            since=data.get('replays',{}).get(fp,{}).get('since',now)
            results[fp]=dict(status='rollback_review' if now-since>=900 else 'recheck',since=since)
    data['replays']=results


async def explore(workspace,binding,evidence,scheduled,ready,current):
    """Bound model use to one attempt of each kind per day, including abstentions."""
    from jarvis.repair_cycle import probes
    data=journal(workspace,binding)
    now=workspace.owner.now().timestamp()
    pending=data.get('pending')
    if pending:
        if now-pending['at']<900:
            return
        recipe=pending['recipe']
        sample=evaluate(recipe)
        data.pop('pending')
        write(workspace,data)
        if sample[1]!=sample[2] and key_for(recipe,sample)==pending['key']:
            return pending['key'],sample,target(recipe['symbol'])[0]
        return
    if any(t in evidence for t in TOOLS) and now-data.get('recurrence',0)>=86400:
        origin='recurrence'
    elif scheduled and ready and now-data.get('opportunity',0)>=86400:
        origin='opportunity'
    else:
        return
    data[origin]=now
    data['status']='No new example verified.'
    write(workspace,data)
    recipe=await design(workspace,origin,evidence,data.get('last'),current)
    if not current() or not recipe or recipe==data.get('last'):
        return
    args,_=inputs(recipe)
    if any(args==p[3] and p[2].__name__==recipe['symbol'] for p in probes()):
        return
    sample=evaluate(recipe)
    data.update(last=recipe,status='New fictional example passed.')
    if sample[1]!=sample[2]:
        data.update(pending=dict(key=key_for(recipe,sample),recipe=recipe,at=workspace.owner.now().timestamp()),
                    status='New fictional example needs confirmation.')
    write(workspace,data)


async def design(workspace,origin,evidence,previous,current):
    """Qwen selects a public contract, then constructs new inputs within its vocabulary."""
    import inspect
    opportunities=origin=='opportunity'
    goals=dict(join_words='Render ordered supplies, including repeats and lists of varying lengths.',
               duration_quotes='Find duration phrases verbatim, excluding digits embedded in names.',
               phase_line='Explain reported test counts, pass and failure status accurately.')
    if opportunities:
        goals.pop('phase_line')
        goals['join_words']+=' Support imported lists with blank rows and surrounding spaces without losing valid items.'
        goals['duration_quotes']+=' Support spoken durations '+canonical(SPOKEN)
    context=dict(contracts=goals, recent_aggregate=evidence, last_example=previous)
    if opportunities:
        context['public_code']={name:inspect.getsource(target(name)[1])[:800] for name in goals}
    choice=await workspace.model(
        ('Look for a useful missing capability in the public helpers, even with no current fault. '
         if opportunities else 'Select a useful stress test related to the repeated symptoms. '
         'Counts are correlations only. Do not infer the cause. ')+
        'Choose the most useful function to test, or none if unsupported. No solution or code.',
        context,object_schema(dict(symbol=dict(type='string',enum=[*goals,'none']))))
    symbol=choice.get('symbol')
    if not isinstance(symbol,str) or symbol not in goals or not current():
        return
    data=dict(goal=goals[symbol],function=symbol,prior=previous,signals=evidence)
    if symbol=='join_words':
        options=list(SUPPLIES)
        if opportunities:
            options+=['',' map ','  bag','scarf  ']
        item=dict(type='string',enum=options)
        instruction='Invent an ordered fictional list to exercise an untested boundary. Use only the permitted tokens.'
        limit=12
    elif symbol=='duration_quotes':
        options=[*DURATIONS,'4.5 hours','7-mins','1 hr','15 minutes','20mins','3 hrs']
        if opportunities:
            options.extend(SPOKEN)
        item=dict(type='string',enum=options)
        instruction='Invent a sequence of time fragments using the permitted vocabulary.'
        limit=5
    else:
        answer=await workspace.model('Design a new fictional test result that checks a boundary.',data,
            object_schema(dict(phase=dict(type='string',enum=list(PHASES)),count=dict(type='integer',minimum=0,maximum=999),
                               result=dict(type='string',enum=['passed','failed','assertion']))))
        parts=[answer['phase'],str(answer['count']),answer['result']]
    if symbol!='phase_line':
        if opportunities:
            instruction+=' Include at least one input demonstrating the new capability in the goal.'
        answer=await workspace.model('Design a new fictional test. '+instruction+' Do not repeat an existing example.',
            data,object_schema(dict(parts=dict(type='array',items=item,minItems=1,maxItems=limit))))
        parts=answer.get('parts')
    recipe=dict(symbol=symbol,parts=parts,origin=origin)
    inputs(recipe)
    return recipe
