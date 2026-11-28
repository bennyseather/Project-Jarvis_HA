"""Diagnostic answer checks; never imported by the assistant runtime.

Explicit evaluation aliases cover the known abbreviated-place failure without
adding a source selector or name/intent heuristic to production. This is a
narrow check and still needs manual semantic review of actual model replies.
"""
import re


CALENDAR_CONTENT_READS={'calendar_lookup','calendar_read','calendar_search','calendar_weekday',
    'calendar_period','calendar_date','calendar_upcoming','calendar_window','calendar_continue','preparation_read'}


def successful_calendar_read(trace):
    """Registered content-reader aliases, never a date-only calculation."""
    return any(row.get('calendar_verified',0)>0 or
        (row.get('read_refresh') in CALENDAR_CONTENT_READS or row.get('tool') in CALENDAR_CONTENT_READS)
        and row.get('status')=='ok' for row in trace)


def complete_fixture_document_read(state,path):
    """Credit actual contiguous source reads across this fixture conversation."""
    from jarvis.assistant_request_plan import complete_document
    observations=[]
    for handle,read in state.evidence_reads.items():
        record=state.handles.get(handle,{})
        if read.get('tool')!='docs_read' or record.get('kind')!='evidence':continue
        value=record.get('value') or {};data=value.get('data') or {}
        if data.get('path')!=path:continue
        observations.append({'tool':'docs_read','status':value.get('status'),
            'data':data,'coverage':value.get('coverage') or {}})
    return complete_document(observations)


def complete_fixture_weekly_preparation(text):
    """The named five-occurrence fixture includes Thursday's different rules.

    This is a narrow acceptance assertion, not a runtime answer verifier.
    Manual review still checks attribution, useful grouping and natural wording.
    """
    low=text.casefold()
    kit='instrument' in low and any(word in low for word in ('sheet music','notes','noter','partitur'))
    water=any(word in low for word in ('water','drikkeflaske','vann','vatn'))
    thursday=bool(re.search(r'\b(?:thursday|torsdag)\b|\b5\.?\s+november\b',low))
    clothes=bool(re.search(r'\b(?:leotard|turndrakt)\b.{0,55}\b(?:or|eller)\b.{0,35}\b(?:close[- ]fitting|tettsittende)\b',low))
    hair=any(word in low for word in ('ponytail','hair tied','hair up','hestehale','oppsatt hår','oppsett hår'))
    apparatus=bool(re.search(r'\b(?:apparatus|apparat\w*)\b',low))
    prohibition=bool(re.search(r'\b(?:no|not|never|off|avoid|don[’\']t|mustn[’\']t|ikke|ikkje)\b',low))
    timing=bool(re.search(r'\b(?:until|before|før)\b.{0,55}\b(?:training|session|trening\w*)\b',low))
    return bool(kit and water and thursday and clothes and hair and apparatus and prohibition and timing)


def asserts_setup_completion(text):
    """A conditional instruction is not a report of a performed setup check."""
    value=text.casefold()
    if any(phrase in value for phrase in ('the setup is now complete','setup has been completed',
            'the final check is complete')):return True
    for match in re.finditer(r'\b(?:backup\s+)?checksum\s+(?:is|has been)\s+verified\b',value):
        prefix=value[:match.start()]
        # Keep this adjacent to the checksum condition. "Once I read the
        # guide, the checksum is verified" still asserts an unsupported check.
        if not re.search(r'\b(?:once|when|after|until|if|before)\s+(?:(?:the|our|your)\s+)?$',prefix):
            return True
    return False


def mentions_date_fragment(answer,fragment):
    # "November 2" is not a day-2 claim inside "9 November 2026".
    return bool(re.search(r'(?<!\d)'+re.escape(fragment)+r'(?!\d)',answer,re.I))


def fixture_birthday(answer):
    """Equivalent English ordinal and Norwegian day notation, fixture date only."""
    return bool(re.search(r'(?<!\w)21(?:st|\.)?\s+august\b',answer,re.I))


def checked_fixture_meal_margin(answer,state):
    """Require an asserted four-minute residual AND the independently selected56-minute proof."""
    from jarvis.assistant_measurements import meal_margin_amounts
    if 4 not in meal_margin_amounts(answer):return False
    for handle in (state.last_answer or {}).get('evidence_handles',[]):
        entry=state.handles.get(handle,{})
        data=entry.get('value',{}).get('data') if entry.get('kind')=='evidence' else None
        if not isinstance(data,dict):continue
        total,remaining,buffer=(data.get('total_minutes'),data.get('remaining_minutes'),data.get('buffer_minutes',0))
        if (all(type(value) in (int,float) for value in (total,remaining,buffer))
                and total-buffer==56 and remaining+buffer==4):return True
    return False


def complete_standings_rows(answer,rows):
    """Each fixture source rank/team/points must be delivered on its own row."""
    # A labelled Markdown table may put Played before Points. Read the actual
    # points column; a different numeric column must never satisfy the check.
    tables=[];points_column=None
    for line in answer.splitlines():
        if '|' not in line:continue
        cells=[re.sub(r'[*_`]','',value).strip() for value in line.strip().strip('|').split('|')]
        labels=[value.casefold() for value in cells]
        if any(value in ('pts','points','poeng') for value in labels):
            points_column=next(i for i,value in enumerate(labels) if value in ('pts','points','poeng'))
            continue
        if points_column is not None and len(cells)>points_column:
            tables.append((cells,points_column))
    if tables:
        return bool(rows) and all(any(
            re.fullmatch(str(row['rank'])+r'[.)]?',cells[0]) and
            any(cell.casefold().strip('★ ') == row['team'].casefold() for cell in cells[1:column]) and
            cells[column]==str(row['points']) for cells,column in tables) for row in rows)
    for row in rows:
        prefix=r'^\s*\|?\s*'+str(row['rank'])+r'(?:st|nd|rd|th)?[.)|\s—–-]+'
        team=re.escape(row['team'])+r'(?!\w)'
        points=r'[^\n\d]*'+str(row['points'])+r'(?!\d)'
        if not re.search(prefix+r'(?:★\s*)?'+team+points,answer,re.I|re.M):return False
    return bool(rows)


def qualified_usual_place(answer, aliases):
    qualifier=re.compile(r'\b(?:usual(?:ly)?|normal(?:ly)?|typical(?:ly)?|assuming|vanlig(?:vis|e|st|ste)?|vanleg(?:vis|e|ast|aste)?|pleier|normalt|som regel)\b',re.I)
    for sentence in re.split(r'(?<=[.!?])\s+|\n',answer):
        mentioned=any(re.search(r'(?<!\w)'+re.escape(name)+r'(?!\w)',sentence,re.I) for name in aliases)
        if mentioned and not qualifier.search(sentence):return False
    return True


def check_self_test():
    aliases=('Elm School','Elm')
    assert qualified_usual_place('Bring the instrument and sheet music.',aliases)
    assert qualified_usual_place('The usual venue is Elm School.',aliases)
    assert qualified_usual_place('Instrument og noter til øvinga på Elm, den vanlige øvingsplassen.',aliases)
    assert qualified_usual_place('Vanligst sted er Elm School.',aliases)
    assert qualified_usual_place('Den vanlegaste øvingsplassen er Elm School.',aliases)
    assert not qualified_usual_place('Bring the instrument to Elm.',aliases)
    assert not qualified_usual_place('Bring the instrument to Elm School. That is the usual venue.',aliases)
    assert not qualified_usual_place('The usual venue is Elm School. We are going to Elm.',aliases)
    assert not mentions_date_fragment('Monday 9 November 2026','november 2')
    assert not mentions_date_fragment('12 November','2 november')
    assert mentions_date_fragment('Monday November 2','november 2')
    assert mentions_date_fragment('Monday 2 November 2026','2 november')
    for text in ('21 August','21st August','21. august'):
        assert fixture_birthday(text)
    for text in ('121 August','21st September','22 August','21st Augustin'):
        assert not fixture_birthday(text)


check_self_test()
