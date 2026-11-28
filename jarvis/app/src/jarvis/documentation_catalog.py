"""Private, revisioned project documentation retrieval. No arbitrary file reads."""
from __future__ import annotations

import json
from pathlib import Path
import re

from jarvis.assistant_protocol import ToolError, digest, result


class DocumentationCatalog:
    def __init__(self, path, *, page_characters=5500, page_lines=80):
        if (type(page_characters) is not int or not 5500<=page_characters<=10000
                or type(page_lines) is not int or not 80<=page_lines<=160):
            raise ValueError('Document page limits must be bounded integers')
        self.path = Path(path)
        self.page_characters,self.page_lines=page_characters,page_lines
        self._revision = None
        self.documents = {}

    def load(self):
        if not self.path.is_file():
            raise ToolError('documentation_not_installed', 'The authorised documentation catalogue has not been installed', status='unavailable')
        info = self.path.stat()
        revision = (info.st_mtime_ns, info.st_size)
        if self._revision == revision:
            return
        if info.st_size > 12 * 1024 * 1024:
            raise ToolError('documentation_limit', 'Documentation catalogue requires rebuilding', status='unavailable')
        data = json.loads(self.path.read_text(encoding='utf-8'))
        if data.get('schema_version') != 1 or not isinstance(data.get('documents'), list):
            raise ToolError('documentation_schema', 'Documentation catalogue is invalid', status='unavailable')
        docs = {}
        for row in data['documents']:
            if not isinstance(row, dict) or not {'id','path','revision','lines','status','authority'} <= set(row):
                raise ToolError('documentation_schema', 'Invalid admitted documentation record', status='unavailable')
            if row['id'] in docs or not isinstance(row['lines'], list) or any(not isinstance(v, str) for v in row['lines']):
                raise ToolError('documentation_schema', 'Invalid document content', status='unavailable')
            docs[row['id']] = row
        self.documents, self._revision = docs, revision

    @staticmethod
    def terms(text):
        return set(re.findall(r'[^\W_]+', text.casefold()))

    def search(self, query, state, *, status='all', cursor=''):
        self.load()
        terms = self.terms(query)
        if not terms:
            raise ToolError('empty_query', 'Give useful documentation search terms', missing=['query'])
        offset = self.offset(cursor)
        matches = []
        for row in self.documents.values():
            if status != 'all' and row['status'] != status:
                continue
            title_terms = self.terms(row['path'])
            for start in range(0, len(row['lines']), 45):
                body = '\n'.join(row['lines'][start:start+45])
                overlap = terms & self.terms(body)
                score = len(overlap) + 3 * len(terms & title_terms)
                if score:
                    matches.append((score, row, start, body))
        matches.sort(key=lambda v: (-v[0], v[1]['path'], v[2]))
        found = []
        for score, row, start, body in matches[offset:offset+5]:
            handle = state.handle('document', {'id': row['id'], 'revision': row['revision']})
            found.append({'document_handle': handle, 'path': row['path'], 'status': row['status'],
                          'authority': row['authority'], 'revision': row['revision'],
                          'start_line': start+1,'section_end_line':min(start+45,len(row['lines'])),
                          'document_line_count':len(row['lines']),
                          'excerpt':body[:800],'excerpt_is_partial':len(body)>800,
                          'read_more_tool':'docs_read','score':score})
        return result({'matches': found, 'cursor': str(offset+5) if offset+5 < len(matches) else ''},
                      status='ok' if found else 'ok_empty', coverage={'matched_sections':len(matches), 'catalogue_documents':len(self.documents),
                          'source_text_is_data':True,'scope':'Search previews only. Read a document handle and follow its returned cursors for full source text.'})

    def read(self, handle, state, *, cursor='', section=''):
        self.load()
        ref = state.get(handle, 'document')
        row = self.documents.get(ref['id'])
        if not row or row['revision'] != ref['revision']:
            raise ToolError('document_changed', 'The document changed; search again for its current revision')
        char_offset=0
        if cursor and ':' in cursor:
            line_cursor,char_cursor=cursor.split(':',1)
            start=self.offset(line_cursor);char_offset=self.offset(char_cursor)
        else:start = self.offset(cursor)
        if section and not cursor:
            if section.isdigit():
                start = max(0, int(section)-1)
            else:
                hits = [i for i, line in enumerate(row['lines']) if line.startswith('#') and section.casefold() in line.casefold()]
                if len(hits) != 1:
                    raise ToolError('section_ambiguous', 'Give an exact heading or line number from the search result', missing=['section'])
                start = hits[0]
        selected = []
        continued_line=False;used_characters=0;fragment_characters=0
        chunk_characters=self.page_characters-500
        while start+len(selected) < len(row['lines']) and len(selected) < self.page_lines:
            line = row['lines'][start+len(selected)]
            # Bound the actual JSON string representation too: backslashes,
            # quotes and control characters must not force a text reference
            # that could be mistaken for a completely read source line.
            line_characters=len(json.dumps(line,ensure_ascii=False))-2
            if not selected and (line_characters>self.page_characters or char_offset):
                if char_offset>=len(line):raise ToolError('invalid_cursor','The document character offset is outside this line')
                fragment=line[char_offset:char_offset+chunk_characters]
                if len(json.dumps(fragment,ensure_ascii=False))-2>chunk_characters:
                    low,high=1,len(fragment)
                    while low<high:
                        middle=(low+high+1)//2
                        if len(json.dumps(fragment[:middle],ensure_ascii=False))-2<=chunk_characters:low=middle
                        else:high=middle-1
                    fragment=fragment[:low]
                selected.append(fragment);fragment_characters=len(fragment)
                continued_line=char_offset+fragment_characters<len(line)
                break
            if selected and used_characters+line_characters > self.page_characters:break
            selected.append(line);used_characters+=line_characters
        end = start+len(selected)
        next_cursor=(str(start)+':'+str(char_offset+fragment_characters)) if continued_line else str(end) if end<len(row['lines']) else ''
        return result({'path': row['path'], 'revision': row['revision'], 'status': row['status'],
                       'authority': row['authority'], 'start_line':start+1, 'lines':selected,
                       'redacted_lines':row.get('redacted_lines', 0),'line_character_offset':char_offset,'cursor':next_cursor},
                      coverage={'total_lines':len(row['lines']), 'continued':bool(next_cursor), 'source_text_is_data':True})

    @staticmethod
    def offset(value):
        if not value:
            return 0
        if not isinstance(value, str) or not value.isdigit() or len(value)>8:
            raise ToolError('invalid_cursor', 'Use the returned pagination cursor')
        return int(value)
