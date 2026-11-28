"""ROOT-only single-correction budget, driven by actual host review results."""
from copy import deepcopy
import math
import time


class CorrectionBudget:
    def __init__(self, seconds, *, clock=time.monotonic):
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or not 0 < seconds <= 30:
            raise ValueError('Finite original post-decision cap required')
        self.clock = clock; self.started = clock(); self.deadline = self.started + seconds
        self.cap = seconds; self.writers = 0; self.closed = False
        self.rejections = []; self.last_rejection = None; self.accepted_at = None; self.rejected_writer = None

    def remaining(self):
        value = self.deadline - self.clock()
        if value <= 0:raise TimeoutError('Shared writer and review deadline exhausted')
        return value

    def request_allowance(self):
        value = self.remaining()
        if value <= .1:raise TimeoutError('Insufficient time to start another composition request')
        return value

    def can_retry(self):
        return bool(not self.closed and self.writers == 1 and self.last_rejection
            and self.deadline - self.clock() > .1)

    def begin_writer(self, *, has_effects=False):
        self.request_allowance()
        if has_effects or self.closed or self.writers >= 2 or self.writers == 1 and not self.can_retry():
            raise ValueError('No further read-only correction is eligible')
        self.writers += 1
        return self.writers

    def reject(self, code, message, *, has_effects=False, has_required_input=False, weekday_mismatch=False):
        if self.writers not in (1, 2):raise ValueError('A real writer attempt must precede review')
        if not isinstance(code, str) or not isinstance(message, str) or not 0 < len(message) <= 6000:
            self.closed = True
            raise ValueError('Bounded actual guard feedback required')
        self.last_rejection = {'code': code, 'message': message}
        self.rejected_writer = self.writers
        self.rejections.append(deepcopy(self.last_rejection))
        repairable = code == 'answer_not_grounded' or (weekday_mismatch and code == 'answer_date_mismatch')
        if not repairable or has_effects or has_required_input or self.writers == 2:
            self.closed = True

    def accept(self):
        accepted_at = self.clock()
        if accepted_at >= self.deadline:raise TimeoutError('Shared writer and review deadline exhausted')
        if self.writers not in (1, 2) or self.closed or self.rejected_writer == self.writers:
            raise ValueError('No eligible review can be accepted')
        self.accepted_at = accepted_at; self.closed = True

    def repair_input(self, draft, *, prefix, marker):
        if not self.can_retry():raise ValueError('Only a genuine first grounding rejection permits correction')
        if (not isinstance(draft, str) or not 0 < len(draft) <= 2600
                or marker.search(draft) or not isinstance(prefix, str) or not prefix):
            raise ValueError('Rejected draft cannot be wrapped safely')
        return {'unverified_completed_draft_data': prefix + draft,
            'actual_source_guard_feedback': deepcopy(self.last_rejection)}

    def snapshot(self):
        return {'original_post_decision_cap_seconds': self.cap,
            'elapsed_since_first_writer_seconds': round(self.clock() - self.started, 4),
            'writers_started': self.writers, 'actual_review_error_codes': [row['code'] for row in self.rejections],
            'accepted_review_within_shared_cap': self.accepted_at is not None and self.accepted_at < self.deadline,
            'one_correction_only': True, 'deadline_renewed': False}
