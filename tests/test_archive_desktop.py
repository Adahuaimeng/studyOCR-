from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from app import Application
from archive_ui import ArchiveView


class ArchiveDesktopTest(TestCase):
    def test_main_close_respects_archive_review_prompt(self):
        archive = Mock(spec=ArchiveView)
        root = Mock()
        root.winfo_children.return_value = [archive]
        app = SimpleNamespace(busy=False, document_job=None, discard_or_save=lambda: True, root=root,
                              editors=(), camera_window=None, phone_window=None, document_previews={},
                              phone_poll="after#42", folder_watch=object(), stop_folder_watch=Mock())
        archive.close.side_effect = [False, True]

        Application.close(app)
        archive.close.assert_called_once()
        root.destroy.assert_not_called()
        root.after_cancel.assert_not_called()
        app.stop_folder_watch.assert_not_called()

        Application.close(app)
        self.assertEqual(archive.close.call_count, 2)
        root.after_cancel.assert_called_once_with("after#42")
        app.stop_folder_watch.assert_called_once_with(notify=False)
        root.destroy.assert_called_once()
