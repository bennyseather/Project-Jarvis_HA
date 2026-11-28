"""Lossless bounded selector transport; original fact identities stay in RAM."""
from copy import deepcopy
from types import MappingProxyType


def transport(original):
    facts = original.get('facts')
    if not isinstance(facts, list) or not 1 <= len(facts) <= 96:
        raise ValueError('A bounded original catalogue is required')
    ids = [row['fact_id'] for row in facts]
    if len(set(ids)) != len(ids) or any(not isinstance(value, str) or not value for value in ids):
        raise ValueError('Original fact identities must be distinct')
    view = deepcopy(original)
    aliases = {}
    for number, row in enumerate(view['facts'], 1):
        alias = 'f' + str(number)
        aliases[alias] = row['fact_id']
        row['fact_id'] = alias
    # catalogue_revision identifies the FULL original source ledger, not the
    # short wire view. No source value, role, scope or ledger is rewritten.
    return view, MappingProxyType(aliases)


def expand(chosen, aliases):
    if (not isinstance(aliases, MappingProxyType)
            or not isinstance(chosen, dict) or set(chosen) != {'selected_fact_ids'}
            or not isinstance(chosen['selected_fact_ids'], list)
            or not 1 <= len(chosen['selected_fact_ids']) <= 32
            or len(set(chosen['selected_fact_ids'])) != len(chosen['selected_fact_ids'])
            or any(value not in aliases for value in chosen['selected_fact_ids'])):
        raise ValueError('Choose only distinct aliases from this exact catalogue')
    return {'selected_fact_ids': [aliases[value] for value in chosen['selected_fact_ids']]}
