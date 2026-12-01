from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLineEdit, QMessageBox

from autoquiz.gui import MainWindow, TaskWorker
from autoquiz.models import RunStats


class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        credentials = patch('autoquiz.gui.load_api_key', return_value=None)
        credentials.start()
        self.addCleanup(credentials.stop)
        self.window = MainWindow()

    def tearDown(self) -> None:
        self.window.close_timer.stop()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.window = None

    def test_main_interface_is_simple_and_log_is_always_available(self) -> None:
        self.window.show()
        self.assertTrue(self.window.auto_close_check.isChecked())
        self.assertFalse(self.window.real_mode_radio.isChecked())
        self.assertTrue(self.window.log_output.isVisible())
        self.assertFalse(self.window.advanced_panel.isVisible())
        self.assertFalse(self.window.error_group.isVisible())

    def test_launch_opens_selected_platform_in_dedicated_edge(self) -> None:
        cdp_url = 'http://127.0.0.1:9222'
        with tempfile.TemporaryDirectory() as log_path:
            for platform, url in (('chaoxing', 'https://v8.chaoxing.com/'), ('netacad', 'https://www.netacad.com/')):
                for browser_state in ('launched', 'connected'):
                    with (
                        self.subTest(platform=platform, browser_state=browser_state),
                        patch('autoquiz.gui.log_dir', return_value=Path(log_path)),
                        patch('autoquiz.gui.ensure_debug_edge', return_value=browser_state) as launch,
                        patch('autoquiz.gui.EdgeBrowser') as edge,
                    ):
                        worker = TaskWorker('launch', {'cdp_url': cdp_url, 'platform': platform})
                        results = []
                        worker.task_result.connect(results.append)
                        worker.run()
                        launch.assert_called_once_with(cdp_url, start_url=url)
                        if browser_state == 'connected':
                            edge.return_value.__enter__.return_value.open_homepage.assert_called_once_with(url)
                        else:
                            edge.assert_not_called()
                        self.assertEqual(results, [{'status': 'browser_ready'}])

    def test_error_guidance_is_visible_and_actionable(self) -> None:
        self.window.show_error("Error code: 429 - max RPM reached")
        self.assertFalse(self.window.error_group.isHidden())
        self.assertIn("可能原因", self.window.error_cause_label.text())
        self.assertIn("等待", self.window.error_solution_label.text())

    def test_only_normal_completion_can_auto_close(self) -> None:
        self.assertTrue(self.window.should_auto_close({"status": "finished"}))
        self.assertFalse(self.window.should_auto_close({"status": "paused"}))
        self.assertFalse(self.window.should_auto_close({"status": "error"}))
        self.assertFalse(self.window.should_auto_close({"status": "stopped"}))
        self.assertFalse(self.window.should_auto_close({"status": "preview"}))
        self.window.auto_close_check.setChecked(False)
        self.assertFalse(self.window.should_auto_close({"status": "finished"}))

    def test_finished_result_starts_cancellable_five_second_timer(self) -> None:
        self.window.last_result = {"status": "finished"}
        self.window.on_finished()
        self.assertTrue(self.window.close_timer.isActive())
        self.assertEqual(self.window.close_timer.interval(), 5000)
        self.window.auto_close_check.setChecked(False)
        self.assertFalse(self.window.close_timer.isActive())

    def test_paused_result_keeps_window_open(self) -> None:
        self.window.last_result = {"status": "paused", "error": "提交后未识别到结果页"}
        self.window.on_finished()
        self.assertFalse(self.window.close_timer.isActive())
        self.assertFalse(self.window.isVisible())

    def test_netacad_defaults_and_retry_keep_real_submission_confirmation(self) -> None:
        self.window.platform_input.setCurrentIndex(1)
        self.assertEqual(self.window.platform_input.currentData(), 'netacad')
        self.assertTrue(self.window.test_mode_radio.isChecked())
        self.assertEqual(self.window.retries_input.value(), 3)
        self.window.last_task_mode = 'run'
        with patch.object(self.window, 'confirm_and_run') as confirm, patch.object(self.window, 'start_task') as start:
            self.window.retry_task()
            confirm.assert_called_once()
            start.assert_not_called()

    def test_mode_guidance_follows_platform_and_mode_without_enabling_submission(self) -> None:
        self.window.show()
        self.assertTrue(self.window.test_mode_radio.isChecked())
        self.assertEqual(self.window.run_button.text(), "开始答题")
        self.assertEqual(self.window.test_mode_radio.text(), "测试模式")
        self.assertIn("v8.chaoxing.com", self.window.homepage_label.text())

        self.window.platform_input.setCurrentIndex(1)
        self.assertTrue(self.window.mode_hint_label.isVisible())
        self.assertTrue(self.window.test_mode_radio.isChecked())
        self.assertFalse(self.window.real_mode_radio.isChecked())
        self.assertEqual(self.window.run_button.text(), "预览答题（不保存）")
        self.assertEqual(self.window.test_mode_radio.text(), "测试模式")
        self.assertIn("www.netacad.com", self.window.homepage_label.text())
        self.assertIn("逐题考试只预览当前题，不保存、不解锁后续题", self.window.mode_hint_label.text())
        self.assertIn("真实提交模式", self.window.mode_hint_label.text())

        self.window.real_mode_radio.setChecked(True)
        self.assertEqual(self.window.run_button.text(), "开始答题并提交")
        for instruction in ("保存", "解锁", "确认"):
            self.assertIn(instruction, self.window.mode_hint_label.text())

        self.window.test_mode_radio.setChecked(True)
        self.assertEqual(self.window.run_button.text(), "预览答题（不保存）")
        self.window.platform_input.setCurrentIndex(0)
        self.assertTrue(self.window.test_mode_radio.isChecked())
        self.assertEqual(self.window.run_button.text(), "开始答题")
        self.assertIn("v8.chaoxing.com", self.window.homepage_label.text())
        self.assertNotIn("逐题考试只预览当前题", self.window.mode_hint_label.text())

    def test_api_key_visibility_resets_when_switching_provider_or_running(self) -> None:
        self.window.api_input.setText('synthetic-test-key')
        self.assertEqual(self.window.api_input.echoMode(), QLineEdit.EchoMode.Password)
        self.window.api_visibility_button.click()
        self.assertEqual(self.window.api_input.echoMode(), QLineEdit.EchoMode.Normal)
        self.window.provider_input.setCurrentIndex(1)
        self.assertEqual(self.window.api_input.echoMode(), QLineEdit.EchoMode.Password)
        self.window.provider_input.setCurrentIndex(0)
        self.assertEqual(self.window.api_input.text(), 'synthetic-test-key')
        self.window.api_visibility_button.click()
        self.window.set_controls_running(True)
        self.assertEqual(self.window.api_input.echoMode(), QLineEdit.EchoMode.Password)
        self.assertFalse(self.window.api_visibility_button.isEnabled())

    def test_remember_api_keys_survive_reopening_and_can_be_removed_by_provider(self) -> None:
        stored = {}
        with (
            patch('autoquiz.gui.load_api_key', side_effect=stored.get),
            patch('autoquiz.gui.save_api_key', side_effect=stored.__setitem__),
            patch('autoquiz.gui.delete_api_key', side_effect=lambda provider: stored.pop(provider, None)),
        ):
            self.window.api_input.setText('synthetic-deepseek')
            self.window.remember_api_key_check.setChecked(True)
            self.window.provider_input.setCurrentIndex(1)
            self.assertFalse(self.window.remember_api_key_check.isChecked())
            self.window.api_input.setText('synthetic-kimi')
            self.window.remember_api_key_check.setChecked(True)
            reopened = MainWindow()
            try:
                self.assertEqual(reopened.api_input.text(), 'synthetic-deepseek')
                self.assertTrue(reopened.remember_api_key_check.isChecked())
                self.assertEqual(reopened.api_input.echoMode(), QLineEdit.EchoMode.Password)
                reopened.provider_input.setCurrentIndex(1)
                self.assertEqual(reopened.api_input.text(), 'synthetic-kimi')
                reopened.remember_api_key_check.setChecked(False)
                self.assertEqual(stored, {'deepseek': 'synthetic-deepseek'})
            finally:
                reopened.close()
                reopened.deleteLater()
            self.window.provider_input.setCurrentIndex(0)
            self.window.remember_api_key_check.setChecked(False)
            self.assertEqual(stored, {})

    def test_full_score_removes_only_its_own_assessment_log(self) -> None:
        with tempfile.TemporaryDirectory() as folder, patch('autoquiz.gui.log_dir', return_value=Path(folder)):
            worker = TaskWorker('run', {'platform': 'netacad', 'api_key': 'synthetic-secret'})
            worker._log('连接浏览器')
            worker._start_assessment_log('course-a/same-exam')
            worker._log('考试未满分，错误详情 synthetic-secret')
            pending = worker.current_log_path
            worker._finish_assessment_log(False)
            self.assertIn('[已隐藏]', pending.read_text(encoding='utf-8'))

            worker._start_assessment_log('course-b/same-exam')
            worker._log('考试成绩 100%')
            completed = worker.current_log_path
            worker._finish_assessment_log(True)
            self.assertFalse(completed.exists())
            self.assertTrue(pending.exists())
            self.assertEqual(worker.current_log_path, pending)
            self.assertIn('已清理', worker.log_path.read_text(encoding='utf-8'))

            new_run = TaskWorker('run', {'platform': 'netacad'})
            new_run._start_assessment_log('course-a/same-exam')
            new_run._finish_assessment_log(True)
            self.assertFalse(pending.exists())

    def test_netacad_preview_explains_incomplete_exam_and_keeps_window_open(self) -> None:
        self.window.show()
        self.window.platform_input.setCurrentIndex(1)
        self.window.set_controls_running(True)
        with patch.object(self.window, "start_task") as start:
            self.window.on_result({"status": "preview"})
            self.window.on_finished()
            start.assert_not_called()

        self.assertTrue(self.window.isVisible())
        self.assertTrue(self.window.auto_close_check.isChecked())
        self.assertFalse(self.window.close_timer.isActive())
        self.assertTrue(self.window.test_mode_radio.isChecked())
        self.assertFalse(self.window.real_mode_radio.isChecked())
        self.assertTrue(self.window.run_button.isEnabled())
        self.assertTrue(self.window.error_group.isHidden())
        for instruction in ("测试预览", "真实提交模式", "未完成整份测验"):
            self.assertIn(instruction, self.window.status_label.text())
        self.assertIn("真实提交模式", self.window.log_output.toPlainText())

    def test_netacad_real_submission_requires_explicit_confirmation(self) -> None:
        self.window.platform_input.setCurrentIndex(1)
        self.window.api_input.setText("synthetic-test-key")
        self.window.real_mode_radio.setChecked(True)
        for answer in (QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes):
            with self.subTest(answer=answer):
                with patch("autoquiz.gui.QMessageBox.warning", return_value=answer) as warning, patch.object(
                    self.window, "start_task"
                ) as start:
                    self.window.confirm_and_run()
                    warning.assert_called_once()
                    self.assertEqual(warning.call_args.args[-1], QMessageBox.StandardButton.No)
                    if answer == QMessageBox.StandardButton.Yes:
                        start.assert_called_once_with("run")
                    else:
                        start.assert_not_called()

    def test_netacad_preview_starts_without_changing_to_real_submission(self) -> None:
        self.window.platform_input.setCurrentIndex(1)
        self.window.api_input.setText("synthetic-test-key")
        with patch("autoquiz.gui.QMessageBox.warning") as warning, patch.object(self.window, "start_task") as start:
            self.window.confirm_and_run()
            warning.assert_not_called()
            start.assert_called_once_with("run")
        self.assertTrue(self.window.test_mode_radio.isChecked())
        self.assertFalse(self.window.real_mode_radio.isChecked())

    def test_final_exam_has_its_own_confirmation_and_stays_open_after_filling(self) -> None:
        self.window.exam_activity_button.click()
        self.assertTrue(self.window.test_mode_radio.isChecked())
        self.assertEqual(self.window.run_button.text(), "预览考试")
        self.assertEqual(self.window.real_mode_radio.text(), "填写模式")
        self.window.api_input.setText("synthetic-test-key")
        self.window.real_mode_radio.setChecked(True)
        for answer in (QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes):
            with (
                self.subTest(answer=answer),
                patch("autoquiz.gui.QMessageBox.warning", return_value=answer) as warning,
                patch.object(self.window, "start_task") as start,
            ):
                self.window.confirm_and_run()
                self.assertIn("入场后开始计时", warning.call_args.args[2])
                self.assertEqual(warning.call_args.args[-1], QMessageBox.StandardButton.No)
                if answer == QMessageBox.StandardButton.Yes:
                    start.assert_called_once_with("run")
                else:
                    start.assert_not_called()
        self.window.on_result({"status": "exam_filled"})
        self.window.on_finished()
        self.assertFalse(self.window.close_timer.isActive())
        self.assertIn("网页核对并交卷", self.window.status_label.text())

    def test_exam_detected_in_chapter_mode_switches_to_preview_without_starting_exam(self) -> None:
        self.window.real_mode_radio.setChecked(True)
        with (
            tempfile.TemporaryDirectory() as log_path,
            patch("autoquiz.gui.log_dir", return_value=Path(log_path)),
            patch("autoquiz.gui.ensure_debug_edge", return_value="connected"),
            patch("autoquiz.gui.ChaoxingCourseBrowser") as course_browser,
            patch("autoquiz.gui.FinalExamBrowser") as exam_browser,
            patch("autoquiz.gui.DeepSeekSolver") as solver,
            patch.object(self.window, "start_task") as start,
        ):
            course_browser.return_value.__enter__.return_value.page_info.return_value = {
                "title": "练习考试标题",
                "url": "https://mooc1.chaoxing.com/exam-ans/exam/test/examcode/examnotes?examId=synthetic",
            }
            worker = TaskWorker("run", {
                "platform": "chaoxing", "provider": "deepseek", "dry_run": False,
                "cdp_url": "http://127.0.0.1:9222",
            })
            worker.task_result.connect(self.window.on_result)
            worker.run()
            self.window.on_finished()
            self.assertEqual(self.window.last_result["status"], "exam_detected")
            self.assertEqual(self.window.platform_input.currentData(), "chaoxing")
            self.assertTrue(self.window.exam_activity_button.isChecked())
            self.assertEqual(self.window._selected_route(), "chaoxing_exam")
            self.assertTrue(self.window.test_mode_radio.isChecked())
            self.assertFalse(self.window.real_mode_radio.isChecked())
            self.assertFalse(self.window.close_timer.isActive())
            self.assertTrue(self.window.error_group.isHidden())
            self.assertNotIn("examId", worker.log_path.read_text(encoding="utf-8"))
            start.assert_not_called()
            exam_browser.assert_not_called()
            solver.assert_not_called()

    def test_task_buttons_group_detection_and_exams_by_platform(self) -> None:
        self.assertEqual(self.window.platform_input.count(), 2)
        self.assertTrue(self.window.check_activity_button.isChecked())
        self.window.exam_activity_button.click()
        self.assertEqual(self.window._selected_route(), 'chaoxing_exam')
        self.window.platform_input.setCurrentIndex(1)
        self.assertEqual(self.window.check_activity_button.text(), '小节检测')
        self.assertEqual(self.window.exam_activity_button.text(), '检查点考试')
        self.window.check_activity_button.click()
        self.assertEqual(self.window.activity_by_platform['netacad'], 'check')
        self.assertEqual(self.window._selected_route(), 'netacad')
        self.window.platform_input.setCurrentIndex(0)
        self.assertTrue(self.window.exam_activity_button.isChecked())
        self.assertEqual(self.window._selected_route(), 'chaoxing_exam')

    def test_verified_netacad_score_shows_switch_prompt_without_retry_or_auto_close(self) -> None:
        self.window.platform_input.setCurrentIndex(1)
        self.window.show()
        with (
            tempfile.TemporaryDirectory() as folder,
            patch('autoquiz.gui.log_dir', return_value=Path(folder)),
            patch('autoquiz.gui.ensure_debug_edge', return_value='connected'),
            patch('autoquiz.gui.NetAcadBrowser') as browser,
            patch('autoquiz.gui.CourseWorkflow') as course,
        ):
            browser.return_value.__enter__.return_value.assessment_activity.return_value = 'exam'
            course.return_value.run.return_value = RunStats(already_completed=1)
            course.return_value.last_error = ''
            course.return_value.assessment_complete = True
            worker = TaskWorker('run', {
                'platform': 'netacad', 'activity': 'exam', 'provider': 'deepseek',
                'dry_run': True, 'cdp_url': 'http://127.0.0.1:9222', 'api_key': '', 'model': '',
            })
            worker.task_result.connect(self.window.on_result)
            worker.run()
            self.window.on_finished()
            self.assertTrue(course.call_args.kwargs['stop_after_assessment'])
        self.assertEqual(self.window.last_result['status'], 'assessment_complete')
        self.assertIn('此项测试已完成（100%）', self.window.status_label.text())
        self.assertIn('请在浏览器切换', self.window.status_label.text())
        self.assertTrue(self.window.error_group.isHidden())
        self.assertFalse(self.window.close_timer.isActive())


if __name__ == "__main__":
    unittest.main()
