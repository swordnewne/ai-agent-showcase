from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from video_review import (
    BudgetExhausted,
    BudgetLedger,
    FrameEvidence,
    ResponseValidationError,
    ReviewConfig,
    ReviewLedger,
    ReviewPlanner,
    Segment,
    validate_response,
)
from video_review.planning import risk_tags


def make_segments(count=5, cid='c1'):
    texts = ['开场白说明', '第一处提到100元', '第三处内容', '第四处讨论方向', '结尾总结']
    return [
        Segment(cid=cid, segment_id=i, start=i * 10.0, end=i * 10.0 + 8.0,
                text=texts[i], risk_tags=risk_tags(texts[i]))
        for i in range(count)
    ]


def make_frames(cid='c1'):
    return [
        FrameEvidence(cid=cid, frame_id='rf-a', time=1.0, ocr='画面文字A',
                      sha256='a' * 64, byte_size=1000),
        FrameEvidence(cid=cid, frame_id='rf-b', time=11.0, ocr='画面文字B',
                      sha256='b' * 64, byte_size=1200),
    ]


def base_item(batch, segment, **overrides):
    frame_ids = batch.segment_frames[segment.key]
    evidence = ([{'type': 'frame', 'id': frame_ids[0]}] if frame_ids
                else [{'type': 'transcript_context', 'id': segment.segment_id}])
    item = {
        'cid': segment.cid, 'segment_id': segment.segment_id,
        'candidate_text': segment.text, 'status': 'unchanged',
        'reason': '核对一致', 'evidence': evidence,
        'risk_tags': list(segment.risk_tags), 'review_required': False,
    }
    item.update(overrides)
    return item


def payload_for(batch, overrides_by_id=None):
    overrides_by_id = overrides_by_id or {}
    return {
        'candidates': [
            base_item(batch, seg, **overrides_by_id.get(seg.segment_id, {}))
            for seg in batch.target_segments
        ]
    }


class ReviewPlanningTest(unittest.TestCase):
    def test_plan_deterministic_and_frame_order_independent(self):
        planner = ReviewPlanner()
        segs = make_segments()
        frames = make_frames()
        p1 = planner.build('c1', segs, frames)
        p2 = planner.build('c1', segs, list(reversed(frames)))
        self.assertEqual(p1.plan_id, p2.plan_id)
        self.assertEqual(p1.source_fingerprint, p2.source_fingerprint)
        self.assertEqual(p1.public_summary(), p2.public_summary())

    def test_text_only_sends_zero_images_and_distinct_fingerprint(self):
        planner = ReviewPlanner()
        segs = make_segments()
        frames = make_frames()
        mm = planner.build('c1', segs, frames)
        tx = planner.build('c1', segs, frames, ReviewConfig(text_only=True))
        self.assertEqual(mm.budget_estimate['review_mode'], 'multimodal')
        self.assertEqual(tx.budget_estimate['review_mode'], 'text_only')
        self.assertTrue(all(b.image_bytes == 0 for b in tx.batches))
        self.assertTrue(all(status == 'text_only' for b in tx.batches for status in b.evidence_status.values()))
        self.assertNotEqual(mm.source_fingerprint, tx.source_fingerprint)

    def test_partial_selection_uses_unselected_as_context_only(self):
        plan = ReviewPlanner().build('c1', make_segments(5), make_frames(), max_segments=2)
        self.assertEqual(plan.budget_estimate['selection'], 'partial')
        self.assertEqual(plan.budget_estimate['unselected_segment_count'], 3)
        batch = plan.batches[0]
        self.assertEqual([s.segment_id for s in batch.target_segments], [0, 1])
        self.assertIn(2, [s.segment_id for s in batch.context_segments])
        self.assertFalse({s.segment_id for s in batch.context_segments} & {0, 1})

    def test_unmatched_frames_marked_no_match_and_not_attached(self):
        seg = [Segment(cid='c1', segment_id=0, start=50.0, end=54.0, text='孤立片段')]
        plan = ReviewPlanner().build('c1', seg, make_frames())
        batch = plan.batches[0]
        self.assertEqual(batch.evidence_status['c1:0'], 'no_match')
        self.assertEqual(batch.segment_frames['c1:0'], ())
        self.assertEqual(batch.image_bytes, 0)

    def test_batch_image_cap_rejects_oversized_batch(self):
        cfg = ReviewConfig(max_batch_image_bytes=1500)
        with self.assertRaises(ValueError):
            ReviewPlanner().build('c1', make_segments(), make_frames(), cfg)

    def test_invalid_config_rejected(self):
        for kwargs in ({'max_attempts': 0}, {'max_attempts': True}, {'context_lines': -1},
                       {'window_seconds': float('nan')}):
            with self.assertRaises(ValueError):
                ReviewConfig(**kwargs)

    def test_budget_ledger_enforces_hard_byte_and_attempt_caps(self):
        base_plan = ReviewPlanner().build('c1', make_segments(), make_frames(), ReviewConfig(max_lines_per_batch=1))
        cap = base_plan.batches[0].image_bytes
        plan = ReviewPlanner().build('c1', make_segments(), make_frames(), ReviewConfig(max_lines_per_batch=1, max_total_image_bytes=cap))
        self.assertGreater(plan.batches[1].image_bytes, 0)
        ledger = BudgetLedger(plan)
        self.assertEqual(ledger.begin_attempt(plan.batches[0].batch_id, plan.batches[0].image_bytes), 1)
        with self.assertRaises(BudgetExhausted):
            ledger.begin_attempt(plan.batches[1].batch_id, plan.batches[1].image_bytes)

        plan2 = ReviewPlanner().build('c1', make_segments(), make_frames(), ReviewConfig(max_lines_per_batch=1, max_attempts=1))
        ledger2 = BudgetLedger(plan2)
        first = plan2.batches[0]
        ledger2.begin_attempt(first.batch_id, first.image_bytes)
        with self.assertRaises(BudgetExhausted):
            ledger2.begin_attempt(plan2.batches[1].batch_id, plan2.batches[1].image_bytes)

    def test_budget_ledger_rejects_success_replay_and_wrong_bytes(self):
        plan = ReviewPlanner().build('c1', make_segments(), make_frames())
        ledger = BudgetLedger(plan)
        b0 = plan.batches[0]
        with self.assertRaises(ValueError):
            ledger.begin_attempt(b0.batch_id, b0.image_bytes + 1)
        ledger.begin_attempt(b0.batch_id, b0.image_bytes)
        ledger.complete_batch(b0.batch_id)
        self.assertTrue(ledger.is_complete(b0.batch_id))
        with self.assertRaises(ValueError):
            ledger.begin_attempt(b0.batch_id, b0.image_bytes)


class CandidateValidationTest(unittest.TestCase):
    def setUp(self):
        self.batch = ReviewPlanner().build('c1', make_segments(3), make_frames(), ReviewConfig(max_lines_per_batch=2)).batches[0]

    def validate(self, payload):
        return validate_response(self.batch, payload, review_mode='multimodal', source_fingerprint='fp1')

    def test_strict_top_level_and_required_fields(self):
        bad_top = payload_for(self.batch)
        bad_top['extra'] = True
        with self.assertRaises(ResponseValidationError):
            self.validate(bad_top)
        payload = payload_for(self.batch)
        payload['candidates'][0]['confidence'] = 0.9
        with self.assertRaises(ResponseValidationError):
            self.validate(payload)

    def test_context_and_duplicate_and_incomplete_coverage_rejected(self):
        ctx = self.batch.context_segments
        if ctx:
            payload = payload_for(self.batch)
            payload['candidates'][0] = {'cid': ctx[0].cid, 'segment_id': ctx[0].segment_id, 'candidate_text': ctx[0].text, 'status': 'unchanged', 'reason': 'x', 'evidence': [{'type': 'none'}], 'risk_tags': [], 'review_required': False}
            with self.assertRaises(ResponseValidationError):
                self.validate(payload)
        payload = payload_for(self.batch)
        payload['candidates'].append(copy.deepcopy(payload['candidates'][0]))
        with self.assertRaises(ResponseValidationError):
            self.validate(payload)
        payload = payload_for(self.batch)
        payload['candidates'].pop()
        with self.assertRaises(ResponseValidationError):
            self.validate(payload)

    def test_frame_evidence_must_be_assigned_to_segment(self):
        payload = payload_for(self.batch)
        seg0 = self.batch.target_segments[0]
        other_frames = [fid for key, fids in self.batch.segment_frames.items() if key != seg0.key for fid in fids if fid not in self.batch.segment_frames[seg0.key]]
        if other_frames:
            payload['candidates'][0]['evidence'] = [{'type': 'frame', 'id': other_frames[0]}]
            with self.assertRaises(ResponseValidationError):
                self.validate(payload)
        payload['candidates'][0]['evidence'] = [{'type': 'frame', 'id': 'rf-hallucinated'}]
        with self.assertRaises(ResponseValidationError):
            self.validate(payload)

    def test_none_evidence_must_stand_alone_and_not_correct(self):
        for evidence in ([{'type': 'none', 'id': 'x'}], [{'type': 'none'}, {'type': 'transcript_context', 'id': 0}]):
            payload = payload_for(self.batch, {self.batch.target_segments[0].segment_id: {'evidence': evidence}})
            with self.assertRaises(ResponseValidationError):
                self.validate(payload)
        payload = payload_for(self.batch)
        seg = self.batch.target_segments[0]
        payload['candidates'][0] = base_item(self.batch, seg, status='corrected', candidate_text='新文本', evidence=[{'type': 'none'}])
        with self.assertRaises(ResponseValidationError):
            self.validate(payload)

    def test_unchanged_and_corrected_semantics(self):
        payload = payload_for(self.batch)
        payload['candidates'][0]['candidate_text'] = '偷偷改了原文'
        with self.assertRaises(ResponseValidationError):
            self.validate(payload)
        payload = payload_for(self.batch)
        seg = self.batch.target_segments[0]
        payload['candidates'][0] = base_item(self.batch, seg, status='corrected', candidate_text=seg.text, reason='理由')
        with self.assertRaises(ResponseValidationError):
            self.validate(payload)

    def test_transcript_context_scoped_to_cid_and_batch(self):
        payload = payload_for(self.batch)
        payload['candidates'][0]['evidence'] = [{'type': 'transcript_context', 'id': 'othercid:0'}]
        with self.assertRaises(ResponseValidationError):
            self.validate(payload)
        payload['candidates'][0]['evidence'] = [{'type': 'transcript_context', 'id': 'c1:9999'}]
        with self.assertRaises(ResponseValidationError):
            self.validate(payload)
        ok = payload_for(self.batch)
        ok['candidates'][0]['evidence'] = [{'type': 'transcript_context', 'id': f"c1:{self.batch.context_segments[0].segment_id}"}]
        result = self.validate(ok)
        self.assertEqual(result[0].evidence_refs[0], {'type': 'transcript_context', 'id': self.batch.context_segments[0].segment_id})

    def test_high_risk_segment_forces_human_review(self):
        tagged = Segment(cid='c1', segment_id=0, start=0.0, end=5.0, text='提到100元', risk_tags=risk_tags('提到100元'))
        batch = ReviewPlanner().build('c1', [tagged]).batches[0]
        items = validate_response(batch, payload_for(batch), review_mode='text_only', source_fingerprint='fp')
        self.assertTrue(items[0].review_required)
        self.assertEqual(items[0].status, 'unchanged')


class EvidenceLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.segments = make_segments(3)
        self.plan = ReviewPlanner().build('c1', self.segments, make_frames())
        self.batch = self.plan.batches[0]
        self.candidates = validate_response(
            self.batch, payload_for(self.batch, {
                0: {'status': 'corrected', 'candidate_text': '模型校订文本',
                    'evidence': [{'type': 'transcript_context', 'id': 0}]},
            }),
            review_mode=self.plan.review_mode, source_fingerprint=self.plan.source_fingerprint,
        )

    def ledger_with_candidates(self):
        ledger = ReviewLedger()
        ledger.start_run('run-1', self.plan.source_fingerprint, self.plan.review_mode)
        ledger.complete_batch('run-1', self.batch, self.candidates)
        return ledger

    def test_only_corrected_can_be_accepted_or_edited(self):
        ledger = self.ledger_with_candidates()
        unchanged = next(c for c in self.candidates if c.status == 'unchanged')
        with self.assertRaises(ValueError):
            ledger.record_decision(unchanged.candidate_id, 'accepted', 'reviewer')
        with self.assertRaises(ValueError):
            ledger.record_decision(unchanged.candidate_id, 'edited', 'reviewer', decision_reason='r', final_text='t')

    def test_edited_requires_reason_and_text_and_latest_only_applies(self):
        ledger = self.ledger_with_candidates()
        cid = self.candidates[0].candidate_id
        with self.assertRaises(ValueError):
            ledger.record_decision(cid, 'edited', 'reviewer', final_text='终稿')
        with self.assertRaises(ValueError):
            ledger.record_decision(cid, 'edited', 'reviewer', decision_reason='原因', final_text='  ')
        d1 = ledger.record_decision(cid, 'accepted', 'reviewer')
        d2 = ledger.record_decision(cid, 'edited', 'reviewer', decision_reason='人工回听确认', final_text='人工终稿')
        with self.assertRaises(ValueError):
            ledger.apply_decisions([d1], self.segments, self.plan.source_fingerprint)
        merged, summary = ledger.apply_decisions([d2], self.segments, self.plan.source_fingerprint)
        self.assertEqual(summary['applied'], 1)
        target = next(row for row in merged if row['id'] == self.candidates[0].segment_id)
        self.assertEqual(target['text'], '人工终稿')

    def test_rejected_cannot_apply_and_old_rejected_blocks_prior_accept(self):
        ledger = self.ledger_with_candidates()
        cid = self.candidates[0].candidate_id
        d_accept = ledger.record_decision(cid, 'accepted', 'reviewer')
        d_reject = ledger.record_decision(cid, 'rejected', 'reviewer')
        with self.assertRaises(ValueError):
            ledger.apply_decisions([d_reject], self.segments, self.plan.source_fingerprint)
        with self.assertRaises(ValueError):
            ledger.apply_decisions([d_accept], self.segments, self.plan.source_fingerprint)

    def test_stale_isolated_by_review_mode_and_blocks_decision_and_apply(self):
        ledger = self.ledger_with_candidates()
        cid = self.candidates[0].candidate_id
        d1 = ledger.record_decision(cid, 'accepted', 'reviewer')
        ledger.start_run('run-tx', 'fp-tx', 'text_only')
        marked = ledger.mark_stale('fp-mm-new', review_mode='multimodal')
        self.assertEqual(marked, len(self.candidates))
        self.assertFalse(ledger.runs['run-tx']['stale'])
        with self.assertRaises(ValueError):
            ledger.apply_decisions([d1], self.segments, self.plan.source_fingerprint)
        with self.assertRaises(ValueError):
            ledger.record_decision(cid, 'accepted', 'reviewer')
        # stale 只标记，不删除历史候选与决定
        self.assertIn(cid, ledger.candidates)
        self.assertIn(d1, ledger.decisions)

    def test_superseded_run_and_repeated_batch_completion(self):
        ledger = self.ledger_with_candidates()
        ledger.start_run('run-2', 'fp2', self.plan.review_mode, supersede_run_id='run-1')
        self.assertTrue(all(entry['superseded'] for entry in ledger.candidates.values()))
        ledger2 = self.ledger_with_candidates()
        before = len(ledger2.candidates)
        ledger2.complete_batch('run-1', self.batch, self.candidates)
        self.assertEqual(len(ledger2.candidates), before)

    def test_apply_is_pure_and_refuses_conflicting_existing_or_changed_source(self):
        ledger = self.ledger_with_candidates()
        d1 = ledger.record_decision(self.candidates[0].candidate_id, 'accepted', 'reviewer')
        segments_snapshot = copy.deepcopy(self.segments)
        existing = [{'id': 99, 'cid': 'c1', 'text': '既有校订', 'reason': '人工'}]
        existing_snapshot = copy.deepcopy(existing)
        merged, _ = ledger.apply_decisions([d1], self.segments, self.plan.source_fingerprint, existing)
        self.assertEqual(self.segments, segments_snapshot)
        self.assertEqual(existing, existing_snapshot)
        self.assertEqual(len(merged), 2)

        conflict = [{'id': self.candidates[0].segment_id, 'cid': 'c1', 'text': '另一个不同校订', 'reason': 'x'}]
        with self.assertRaises(FileExistsError):
            ledger.apply_decisions([d1], self.segments, self.plan.source_fingerprint, conflict)
        changed_segments = [Segment(cid=s.cid, segment_id=s.segment_id, start=s.start, end=s.end, text='外部已改') if s.segment_id == 0 else s for s in self.segments]
        with self.assertRaises(ValueError):
            ledger.apply_decisions([d1], changed_segments, self.plan.source_fingerprint)
        with self.assertRaises(ValueError):
            ledger.apply_decisions([d1], self.segments, 'different-fingerprint')


if __name__ == '__main__':
    unittest.main()
