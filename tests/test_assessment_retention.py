from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from autoquiz.course import AssessmentReport, CourseNode, CourseWorkflow, NodeKind
from autoquiz.retry_memory import RetryMemory
from tests.test_course import CourseStub, SolverStub


class ScopedCourseStub(CourseStub):
    def assessment_storage_key(self, node):
        return f'course-a/{node.key}'


class AssessmentRetentionTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'answers.sqlite3'

    def save_answer(self, assessment, quiz, answer='B'):
        RetryMemory(self.path, assessment).learn(
            quiz, {1: answer}, AssessmentReport(80, reviewed=True, correct_numbers=(1,))
        )

    def saved_answers(self, assessment, quiz):
        return RetryMemory(self.path, assessment).prepare(quiz)[1]

    def test_legacy_answers_remain_available_once_without_reappearing_after_cleanup(self):
        quiz = CourseStub().quiz
        legacy = 'netacad-exam:chapter-quiz:同名考试'
        scope = f'course-a/{legacy}'
        self.save_answer(legacy, quiz)

        migrated = RetryMemory(self.path, scope, legacy_assessment=legacy)
        self.assertEqual(migrated.prepare(quiz)[1], {1: 'B'})
        migrated.clear()

        reopened = RetryMemory(self.path, scope, legacy_assessment=legacy)
        self.assertEqual(reopened.prepare(quiz)[1], {})

    def test_full_score_cleans_only_one_assessment_in_a_mixed_run(self):
        class MixedCourse(ScopedCourseStub):
            def submit_assessment(self, _answers):
                self.submits += 1
                return AssessmentReport(100 if self.index == 0 else 80)

            def review_assessment(self):
                self.reviews += 1
                return AssessmentReport(80, wrong_numbers=(2,), reviewed=True, correct_numbers=(1, 3))

        browser = MixedCourse(nodes=[
            CourseNode('exam-a', '同名考试', NodeKind.ASSESSMENT, 'pending'),
            CourseNode('exam-b', '同名考试', NodeKind.ASSESSMENT, 'pending'),
        ])
        scopes = [browser.assessment_storage_key(node) for node in browser.nodes]
        other_course = 'course-b/exam-a'
        for scope in [*scopes, other_course]:
            self.save_answer(scope, browser.quiz)
        started = []
        finished = []

        stats = CourseWorkflow(
            browser, SolverStub(), dry_run=False, max_retries=0, answer_memory_path=self.path,
            assessment_started=started.append, assessment_finished=finished.append,
        ).run()

        self.assertEqual((stats.submitted, stats.errors), (1, 1))
        self.assertEqual(started, scopes)
        self.assertEqual(finished, [True, False])
        self.assertEqual(self.saved_answers(scopes[0], browser.quiz), {})
        self.assertEqual(self.saved_answers(scopes[1], browser.quiz), {1: 'B', 3: 'A'})
        self.assertEqual(self.saved_answers(other_course, browser.quiz), {1: 'B'})

    def test_recovered_full_score_cleans_records_in_real_mode(self):
        class RecoveredCourse(ScopedCourseStub):
            def resume_review_assessment(self):
                return None, {}, AssessmentReport(100, reviewed=True)

        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                browser = RecoveredCourse()
                scope = browser.assessment_storage_key(browser.current_node())
                self.save_answer(scope, browser.quiz)
                finished = []

                stats = CourseWorkflow(
                    browser, None, dry_run=dry_run, answer_memory_path=self.path,
                    assessment_finished=finished.append,
                ).run()

                self.assertEqual(stats.already_completed, 1)
                self.assertEqual(browser.submits, 0)
                self.assertEqual(finished, [not dry_run])
                self.assertEqual(self.saved_answers(scope, browser.quiz), {1: 'B'} if dry_run else {})

    def test_conflicting_full_score_retains_records(self):
        browser = ScopedCourseStub([AssessmentReport(100, wrong_numbers=(2,))])
        scope = browser.assessment_storage_key(browser.current_node())
        self.save_answer(scope, browser.quiz)
        finished = []

        stats = CourseWorkflow(
            browser, SolverStub(), dry_run=False, answer_memory_path=self.path,
            assessment_finished=finished.append,
        ).run()

        self.assertEqual((stats.submitted, stats.errors), (0, 1))
        self.assertEqual(finished, [False])
        self.assertEqual(self.saved_answers(scope, browser.quiz), {1: 'B'})
