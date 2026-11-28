"""Keep prose guidance once while preserving every sampler constraint."""
from copy import deepcopy


def without_descriptions(schema):
    """Project schema annotations only; never traverse literal data values.

    The prompt carries the applicable annotations. Property names,
    enum/const payloads and all validation keywords retain their exact values.
    """
    if not isinstance(schema,dict):return deepcopy(schema)
    value=deepcopy(schema)
    if isinstance(value.get('description'),str):value.pop('description')
    for key in ('properties','patternProperties','$defs','definitions','dependentSchemas'):
        if isinstance(value.get(key),dict):
            value[key]={name:without_descriptions(child) for name,child in value[key].items()}
    for key in ('items','additionalProperties','propertyNames','not','if','then','else','contains'):
        if isinstance(value.get(key),dict):value[key]=without_descriptions(value[key])
    for key in ('oneOf','anyOf','allOf','prefixItems'):
        if isinstance(value.get(key),list):value[key]=[without_descriptions(child) for child in value[key]]
    return value


def tool_prompt_notes(branches):
    """Show field guidance when the exact structured format is already supplied."""
    def collect(node, path, fields):
        if path:
            notes = fields.setdefault(path, [])
            description = node.get('description')
            if description and description not in notes:
                notes.append(description)
            choices = node.get('enum')
            # The exact choices remain in the format and proof legend.
            if choices is not None and len(choices) <= 8 and choices not in notes:
                notes.append(choices)
            limits = {}
            if isinstance(node.get('maxLength'), int) and node['maxLength'] >= 2000:
                limits['maxLength'] = node['maxLength']
            if isinstance(node.get('pattern'), str):
                limits['pattern'] = node['pattern']
            if limits and limits not in notes:
                notes.append(limits)
        for key, child in node.get('properties', {}).items():
            collect(child, path + '.' + key if path else key, fields)
        if isinstance(node.get('items'), dict):
            collect(node['items'], path + '[]', fields)
        for keyword in ('oneOf', 'anyOf', 'allOf'):
            for child in node.get(keyword, []):
                collect(child, path, fields)

    notes_by_signature = {}
    for branch in branches:
        props = branch['properties']
        tool = props['tool']
        description = tool.get('description', '')
        required = [field for field in branch['required'] if field != 'tool']
        signature = (tuple(tool['enum']), description, tuple(required))
        note = notes_by_signature.setdefault(signature, {
            'tool': tool['enum'], 'description': description, 'required': required, 'fields': {}
        })
        for name, shape in props.items():
            if name != 'tool':
                collect(shape, name, note['fields'])
    return list(notes_by_signature.values())
