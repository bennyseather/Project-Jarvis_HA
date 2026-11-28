"""Retain owned document-page coordinates when source bodies are archived.

This is an observation summary, not source selection or coverage authority.
Only the existing exact line/character coverage check can complete a document.
"""
from jarvis.assistant_request_plan import complete_document


def _observed_revisions(rows):
    groups={}
    revoked=set()
    for position,row in enumerate(rows):
        if row.get('tool')!='docs_read':continue
        data=row.get('data') or {};ref=row.get('document_ref') or {}
        if not isinstance(data,dict):continue
        identity=ref.get('id',data.get('path'))
        revision=ref.get('revision',data.get('revision'))
        if not identity or not revision:continue
        key=(identity,revision)
        if (row.get('error') or {}).get('code')=='document_changed':
            revoked.add(key);continue
        if row.get('status') not in ('ok','partial') or row.get('error'):continue
        if (not isinstance(data.get('lines'),list) or not data.get('path')
                or data.get('revision')!=revision):continue
        group=groups.setdefault(key,[])
        group.append((position,row))
    return groups,revoked


def terminal_excerpts(rows):
    """Literal prompt context from an owned, complete, current guide revision."""
    groups,revoked=_observed_revisions(rows)
    excerpts=[]
    for key,observations in groups.items():
        if key in revoked:continue
        pages=[row for _,row in observations if row['status']=='ok' and not (row.get('arguments') or {}).get('section')
            and all(isinstance(line,str) for line in row['data']['lines'])]
        if not complete_document(pages):continue
        total=max((row.get('coverage') or {}).get('total_lines',0) for row in pages)
        terminal=next((row['data'] for row in reversed(pages) if not row['data'].get('cursor')
            and row['data'].get('start_line',1)+len(row['data']['lines'])-1==total),None)
        if terminal is None:continue
        lines=[line for line in terminal['lines'] if line.strip()]
        if lines:
            excerpts.append({'path':terminal['path'],'revision':key[1],'text':'\n'.join(lines[-2:])[-320:]})
    return excerpts


def document_progress(rows):
    groups,revoked=_observed_revisions(rows)
    result=[]
    for key,observations in groups.items():
        pages=[];handles=[];continuations=[]
        for position,row in observations:
            data=row['data'];arguments=row.get('arguments') or {}
            handle=arguments.get('document_handle')
            if handle and handle not in handles:handles.append(handle)
            section=arguments.get('section','')
            page={'start_line':data.get('start_line',1),
                'start_character':data.get('line_character_offset',0),
                'returned_line_count':len(data['lines']),
                'returned_cursor':data.get('cursor',''),'section':section}
            if page not in pages:pages.append(page)
            cursor=data.get('cursor')
            if not isinstance(cursor,str) or not cursor or key in revoked:continue
            consumed=any(later>position and (other.get('arguments') or {}).get('cursor','')==cursor
                and (other.get('arguments') or {}).get('section','')==section
                for later,other in observations)
            continuation={'document_handle':handle,'cursor':cursor,'section':section}
            if handle and not consumed and continuation not in continuations:
                continuations.append(continuation)
        last=observations[-1][1]
        complete=key not in revoked and complete_document([row for _,row in observations])
        result.append({'document_id':key[0],'path':last['data']['path'],'revision':key[1],
            'document_handles':handles,'total_lines':(last.get('coverage') or {}).get('total_lines'),
            'observed_pages':pages,'revision_revoked':key in revoked,
            'exact_coverage_complete':complete,
            'unconsumed_returned_cursors':[] if complete else continuations})
    return result


def next_reads(progress_row,blocked_ids=()):
    """Callable next-page choices from actual owned returned cursors only."""
    if (progress_row['document_extent']!='full_document' or progress_row['observed_source_ready']
            or progress_row['waiting_for_outcomes'] or progress_row['outcome_id'] in blocked_ids):return []
    choices=[]
    for document in progress_row.get('document_progress',[]):
        if document['revision_revoked'] or document['exact_coverage_complete']:continue
        for arguments in document['unconsumed_returned_cursors']:
            choices.append({'tool':'docs_read','arguments':dict(arguments),
                'outcome_ids':[progress_row['outcome_id']]})
    return choices
