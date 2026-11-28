"""A closed restore-only wire name, without changing observation authority."""
from copy import deepcopy

TOOL='restore_observed_result'
OPERATION='restore_result'


def project(branches):
    """Only an already exposed page-only schema gets the clearer wire name.

    Inspect/mixed signatures, all capability choices, actual page bounds and
    source bodies remain unchanged. Correlation/admission use canonical names.
    """
    output=deepcopy(branches)
    if any(TOOL in row['properties']['tool']['enum'] for row in output):
        raise ValueError('The observation wire name is reserved')
    for row in output:
        if row['properties']['tool']['enum']!=['assistant_context']:continue
        arguments=row['properties'].get('arguments')
        if not isinstance(arguments,dict):continue
        operations=[]
        def collect(node):
            if isinstance(node,dict):
                field=node.get('properties',{}).get('operation')
                if isinstance(field,dict):operations.append(field)
                for child in node.values():collect(child)
            elif isinstance(node,list):
                for child in node:collect(child)
        collect(arguments)
        if not operations or any(field.get('enum')!=['read_page'] for field in operations):continue
        row['properties']['tool']['enum']=[TOOL]
        row['properties']['tool']['description']=(
            'Restore one exact result already observed, using its returned page_handle. '
            'This is not a new source or project-document read and cannot advance document pagination. '
            'Discover documentation with docs_search and read its actual document_handle/cursor with docs_read.')
        for field in operations:field['enum']=[OPERATION]
    return output


def decode(name,arguments):
    if name!=TOOL:return name,arguments
    if not isinstance(arguments,dict) or arguments.get('operation')!=OPERATION:
        raise ValueError('Invalid observed-result wire operation')
    return 'assistant_context',{**arguments,'operation':'read_page'}
