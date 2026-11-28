"""Readable confirmation fields from an already validated calendar proposal.

This formats typed values only. It chooses no appointment, infers no field and
does not replace the exact pending payload or its confirmation checks.
"""
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo


def calendar_review_summary(operation,fields,people,language='en-GB'):
    norwegian=language in ('nb-NO','nn-NO')
    labels=({'title':'Tittel','members':'Personer','category':'Kategori','start':'Start','end':'Slutt',
        'all_day':'Hele dagen' if language=='nb-NO' else 'Heile dagen','location':'Sted' if language=='nb-NO' else 'Stad',
        'notes':'Notater' if language=='nb-NO' else 'Notat','date':'Dato','time':'Tid','duration':'Varighet (minutter)',
        'end_time':'Sluttid','venue_known':'Sted kjent'} if norwegian else
        {'title':'Title','members':'People','category':'Category','start':'Start','end':'End',
         'all_day':'All day','location':'Venue','notes':'Notes','date':'Date','time':'Time',
         'duration':'Duration (minutes)','end_time':'End time','venue_known':'Venue known'})
    months=('januar februar mars april mai juni juli august september oktober november desember'.split()
        if norwegian else 'January February March April May June July August September October November December'.split())
    names={person['id']:person['preferred_name'] for person in people}
    verbs=({'create':'Legg til','update':'Endre','delete':'Slett'} if norwegian else
        {'create':'Add','update':'Update','delete':'Delete'})
    header=(('Ulagret utkast' if language=='nb-NO' else 'Ulagra utkast')+' — '+verbs[operation]+' · Household'
        if norwegian else 'Unsaved draft — '+verbs[operation]+' · Household calendar')
    rows=[header]
    for key,value in fields.items():
        label=labels.get(key,key)
        if key=='end' and fields.get('all_day') is True:
            label='Siste dag' if norwegian else 'Last day'
        if isinstance(value,bool):text=('Ja' if value else 'Nei') if norwegian else ('Yes' if value else 'No')
        elif key=='members' and isinstance(value,list):text=', '.join(names.get(member,member) for member in value)
        elif key in ('start','end','date') and isinstance(value,str):
            try:
                stamp=datetime.fromisoformat(value.replace('Z','+00:00'))
                if stamp.tzinfo is not None:stamp=stamp.astimezone(ZoneInfo('Europe/Oslo'))
                # Validated preview/source end dates are half-open. Show the
                # final included day to the person reviewing the proposal.
                if key=='end' and fields.get('all_day') is True:stamp-=timedelta(days=1)
                text=f'{stamp.day} {months[stamp.month-1]} {stamp.year}'
                if 'T' in value and fields.get('all_day') is not True:
                    text+=' '+stamp.strftime('%H:%M:%S.%f' if stamp.microsecond else '%H:%M:%S' if stamp.second else '%H:%M')
            except ValueError:text=value
        else:text=str(value)
        rows.append(label+': '+(text or '—'))
    return '\n'.join(rows)
