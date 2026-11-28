"""Owned pagination survives archival without granting document coverage."""
from copy import deepcopy
import json,unittest
from jarvis import assistant_outcomes as outcomes
from jarvis.assistant_document_progress import terminal_excerpts
from test_assistant_outcomes import session,goal,source


class DocumentProgressTests(unittest.TestCase):
    def setUp(self):
        self.state=session(goal('Read the whole guide',document='full_document'),
            goal('Read another guide',document='full_document'))
        self.state.turn['primary_focus_enabled']=True
        self.handle=self.state.handle('document',{'id':'guide','revision':'revision-one'})

    def page(self,*,cursor='',next_cursor='1',section='',start=1,revision='revision-one',
            ids=(1,),handle=None,character=0,lines=('Fictional line.',),total=2):
        value=source(self.state,'guide.md',cursor=next_cursor,start=start,total=total,lines=lines)
        value['data'].update(revision=revision,line_character_offset=character)
        outcomes.record_call('docs_read',{'document_handle':handle or self.handle,
            'cursor':cursor,'section':section},value,list(ids),self.state,source_read=True,effect='read')
        return value

    def progress(self,number=1):
        return outcomes.progress(self.state)[number-1]['document_progress']

    def test_literal_ending_requires_current_complete_owned_pages(self):
        first=self.page(lines=('A private fictional earlier page.',))
        ending='Long fixture sentence. '*30+'Verify the fixture checksum.'
        self.page(cursor='1',next_cursor='',start=2,section='Ending',lines=(ending,))
        self.page(cursor='1',next_cursor='',start=2,ids=(2,),lines=(ending,))
        self.assertEqual(terminal_excerpts(outcomes.rows_for(self.state,1)),[])
        self.assertEqual(terminal_excerpts(outcomes.rows_for(self.state,2)),[])
        self.page(cursor='1',next_cursor='',start=2,lines=(ending,))
        self.state.handles[first['evidence_handle']]['value']={'context_archive':True}
        before=deepcopy(self.state.turn['outcome_observations'])
        self.assertEqual(terminal_excerpts(outcomes.rows_for(self.state,1)),[
            {'path':'guide.md','revision':'revision-one','text':ending[-320:]}])
        self.assertNotIn('Verify the fixture checksum',json.dumps(self.progress()))
        self.assertEqual(self.state.turn['outcome_observations'],before)
        outcomes.record_call('docs_read',{'document_handle':self.handle,'cursor':'1'},
            {'status':'conflict','error':{'code':'document_changed'}},[1],self.state,source_read=True,effect='read')
        self.assertEqual(terminal_excerpts(outcomes.rows_for(self.state,1)),[])

    def test_archived_body_keeps_exact_returned_cursor_but_no_completion_credit(self):
        value=self.page(lines=('A private fictional page body.',))
        before=deepcopy(self.state.turn['outcome_observations'])
        # Observation bodies remain in the immutable ledger when prompt pages
        # are replaced by archive references; progress must not depend on them
        # being present as live evidence packets.
        self.state.handles[value['evidence_handle']]['value']={'context_archive':True}
        progress=self.progress()[0]
        self.assertEqual(progress['unconsumed_returned_cursors'],[
            {'document_handle':self.handle,'cursor':'1','section':''}])
        self.assertFalse(progress['exact_coverage_complete'])
        self.assertFalse(outcomes.progress(self.state)[0]['ready'])
        self.assertNotIn('private fictional page body',json.dumps(progress))
        self.assertEqual(self.state.turn['outcome_observations'],before)

    def test_other_outcome_or_section_cannot_consume_the_continuation(self):
        self.page(total=3)
        self.page(cursor='1',next_cursor='2',start=2,ids=(2,),total=3)
        self.assertTrue(self.progress()[0]['unconsumed_returned_cursors'])
        self.page(cursor='1',next_cursor='2',start=2,section='Another section',total=3)
        self.assertIn({'document_handle':self.handle,'cursor':'1','section':''},
            self.progress()[0]['unconsumed_returned_cursors'])
        self.page(cursor='1',next_cursor='2',start=2,total=3)
        self.assertNotIn({'document_handle':self.handle,'cursor':'1','section':''},
            self.progress()[0]['unconsumed_returned_cursors'])
        self.page(cursor='2',next_cursor='',start=3,total=3)
        self.assertEqual(self.progress()[0]['unconsumed_returned_cursors'],[])
        self.assertTrue(outcomes.progress(self.state)[0]['ready'])
        self.assertFalse(outcomes.progress(self.state)[1]['ready'])

    def test_revoked_revision_drops_its_cursor_and_requires_complete_current_revision(self):
        self.page()
        current=self.state.handle('document',{'id':'guide','revision':'revision-two'})
        self.page(handle=current,revision='revision-two',next_cursor='1')
        self.assertEqual(len(self.progress()),2)
        outcomes.record_call('docs_read',{'document_handle':self.handle,'cursor':'1'},
            {'status':'conflict','error':{'code':'document_changed'}},[1],self.state,source_read=True,effect='read')
        old,new=self.progress()
        self.assertTrue(old['revision_revoked']);self.assertFalse(old['exact_coverage_complete'])
        self.assertEqual(old['unconsumed_returned_cursors'],[])
        self.assertTrue(new['unconsumed_returned_cursors'])
        self.assertFalse(outcomes.progress(self.state)[0]['ready'])
        self.page(handle=current,revision='revision-two',cursor='1',next_cursor='',start=2)
        self.assertTrue(outcomes.progress(self.state)[0]['ready'])

    def test_character_pages_preserve_exact_cursor_and_holes_are_not_completed(self):
        self.page(next_cursor='0:4',lines=('abcd',),total=1)
        self.assertEqual(self.progress()[0]['unconsumed_returned_cursors'][0]['cursor'],'0:4')
        self.page(cursor='0:4',next_cursor='',character=4,lines=('efgh',),total=1)
        self.assertTrue(self.progress()[0]['exact_coverage_complete'])
        self.assertEqual(self.progress()[0]['unconsumed_returned_cursors'],[])
        other=session(goal('Read a guide',document='full_document'))
        self.state=other;other.turn['primary_focus_enabled']=True
        self.handle=other.handle('document',{'id':'guide','revision':'revision-one'})
        self.page(cursor='1',next_cursor='',start=2)
        self.assertFalse(self.progress()[0]['exact_coverage_complete'])
        self.assertEqual(self.progress()[0]['unconsumed_returned_cursors'],[])
        self.assertEqual(self.progress()[0]['observed_pages'][0]['start_line'],2)

    def test_repeated_pages_do_not_grow_progress_and_legacy_output_is_unchanged(self):
        self.page();first=self.progress()
        self.page();self.assertEqual(self.progress(),first)
        self.state.turn['primary_focus_enabled']=False
        self.assertNotIn('document_progress',outcomes.progress(self.state)[0])

    def test_call_shaped_continuation_keeps_its_owner_and_actual_arguments(self):
        self.page(section='Introduction')
        row=outcomes.progress(self.state)[0]
        self.assertEqual(row['available_next_document_reads'],[{'tool':'docs_read',
            'arguments':{'document_handle':self.handle,'cursor':'1','section':'Introduction'},
            'outcome_ids':[1]}])
        self.assertEqual(outcomes.progress(self.state)[1]['available_next_document_reads'],[])
        self.state.turn['required_user_input']={'outcome_ids':[1]}
        self.assertEqual(outcomes.progress(self.state)[0]['available_next_document_reads'],[])
        self.state.turn.pop('required_user_input')
        self.state.turn['primary_outcomes'][1]['after_outcomes']=[1]
        self.page(ids=(2,))
        self.assertEqual(outcomes.progress(self.state)[1]['available_next_document_reads'],[])
