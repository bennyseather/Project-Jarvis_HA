"""ROOT source-identity variant, retaining actual occurrence/profile bindings.

No request parsing or additional fact extraction. Record keys and revisions
stay in the bound catalogue and review ledger; descriptive source roles,
literal clocks and supplied profile reference metadata enter the prose view.
"""
from copy import deepcopy
import re

from jarvis.assistant_source_facts import (
    catalogue as original_catalogue, digest, selected_values as original_selected_values,
    selection_schema,
)


def catalogue(packets):
    by_reference = {}
    for packet in packets:
        reference = packet['source_reference']
        if reference in by_reference:
            raise ValueError('Distinct source references are required')
        by_reference[reference] = packet['packet']
    result = original_catalogue(packets)
    for row in result['facts']:
        events = set()
        for path in row['source_field_paths']:
            match = re.match(r'^data\.events\[([0-9]+)\](?:\.|$)', path)
            if match:
                events.add(int(match[1]))
        if len(events) > 1:
            raise ValueError('A source bundle cannot cross occurrence records')
        if events:
            index = events.pop()
            data = by_reference[row['source_reference']]['data']
            event = data['events'][index]
            profile_field = ('usual_activity' if event.get('usual_activity') else
                'usual_activity_reference' if event.get('usual_activity_reference') else None)
            profile = event[profile_field] if profile_field else {}
            # The clocks belong to this exact record, not a separate unbound
            # time bundle. Preserve supplied identifiers as provenance only.
            row['scope']['appointment_clock'] = {
                name: deepcopy(event[name]) for name in ('start', 'end', 'all_day')}
            if 'source' in event:
                row['scope']['calendar_source_name'] = deepcopy(event['source'])
            literal_profile = {name: deepcopy(profile[name]) for name in
                ('id', 'person', 'source', 'title', 'activity', 'recorded_on', 'provenance') if name in profile}
            if literal_profile:
                row['scope']['supplied_usual_profile_reference'] = literal_profile
            # This is a local content fingerprint, not an invented upstream
            # profile ID or an assertion of current occurrence confirmation.
            row['source_binding'] = {
                'kind': 'literal_scoped_source_binding_not_authority',
                'record_fields': {name: deepcopy(event[name]) for name in
                    ('key', 'source_id', 'revision', 'raw_revision') if name in event},
                'event_field_path': 'data.events[' + str(index) + ']',
                'profile_field': profile_field,
                'profile_content_sha256': digest(profile) if profile_field else None,
                'source_field_paths': deepcopy(row['source_field_paths']),
            }
            profile_revision = data.get('school_context_scope', {}).get('profile_revision')
            if profile_revision is not None:
                row['source_binding']['school_context_profile_revision'] = deepcopy(profile_revision)
                row['source_binding']['school_context_profile_revision_path'] = 'data.school_context_scope.profile_revision'
                row['source_binding']['school_context_profile_revision_role'] = 'Query-context provenance only; not an activity-profile revision, permission or freshness proof.'
        row['fact_id'] = 'F' + digest({name: value for name, value in row.items() if name != 'fact_id'})[:16]
    result['catalogue_revision'] = digest(result['facts'])
    return result


def selected_values(source_catalogue, selected_ids):
    original_selected_values(source_catalogue, selected_ids)
    rows = {row['fact_id']: row for row in source_catalogue['facts']}
    return [{name: deepcopy(rows[identifier][name]) for name in
        ('kind', 'scope', 'values', 'source_roles', 'source_binding') if name in rows[identifier]}
        for identifier in selected_ids]
