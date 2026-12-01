from __future__ import annotations

import unittest

from autoquiz.course import AssessmentReport, CourseNode, CourseWorkflow, NodeKind
from tests.test_course import CourseStub, SolverStub


class ManualAssessmentCompletionTests(unittest.TestCase):
    def test_verified_submission_leaves_the_course_on_the_first_result(self):
        browser = CourseStub(nodes=[
            CourseNode('first', '第一场检测', NodeKind.ASSESSMENT, 'pending'),
            CourseNode('next', '下一场检测', NodeKind.ASSESSMENT, 'pending'),
        ])
        finished = []
        workflow = CourseWorkflow(
            browser, SolverStub(), dry_run=False, stop_after_assessment=True,
            assessment_finished=finished.append,
        )

        stats = workflow.run()

        self.assertEqual(stats.submitted, 1)
        self.assertTrue(workflow.assessment_complete)
        self.assertEqual((browser.submits, browser.restarts, browser.moves), (1, 0, 0))
        self.assertEqual(finished, [True])

    def test_existing_verified_result_reports_completion_in_either_mode(self):
        class RecoveredCourse(CourseStub):
            def resume_review_assessment(self):
                return None, {}, AssessmentReport(100, reviewed=True)

        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                browser = RecoveredCourse()
                finished = []
                workflow = CourseWorkflow(
                    browser, None, dry_run=dry_run, stop_after_assessment=True,
                    assessment_finished=finished.append,
                )

                stats = workflow.run()

                self.assertEqual(stats.already_completed, 1)
                self.assertTrue(workflow.assessment_complete)
                self.assertEqual((browser.opens, browser.submits, browser.restarts, browser.moves), (0, 0, 0, 0))
                self.assertEqual(finished, [not dry_run])

    def test_partial_unknown_and_conflicting_grade_never_report_completion(self):
        reports = [
            AssessmentReport(90, wrong_numbers=(1,), reviewed=True),
            AssessmentReport(None),
            AssessmentReport(100, wrong_numbers=(1,), reviewed=True),
        ]
        for report in reports:
            with self.subTest(report=report):
                browser = CourseStub([report])
                workflow = CourseWorkflow(
                    browser, SolverStub(), dry_run=False, max_retries=0, stop_after_assessment=True,
                )

                self.assertEqual(workflow.run().errors, 1)
                self.assertFalse(workflow.assessment_complete)
                self.assertEqual(browser.moves, 0)

    def test_completed_directory_marker_does_not_establish_a_full_score(self):
        browser = CourseStub(nodes=[CourseNode('exam', '检测', NodeKind.ASSESSMENT, 'completed')])
        workflow = CourseWorkflow(browser, None, dry_run=False, stop_after_assessment=True)

        self.assertEqual(workflow.run().already_completed, 1)
        self.assertFalse(workflow.assessment_complete)
        self.assertEqual((browser.submits, browser.moves), (0, 1))
