import enum
import os
from datetime import timedelta
from typing import List
from unittest.mock import Mock, patch, MagicMock
from uuid import UUID, uuid4

import pytest
from PyQt6.QtCore import Qt, QEvent
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtSql import QSqlDatabase, QSqlQuery, QSqlRecord, QSqlTableModel
from PyQt6.QtWidgets import QApplication, QMenu, QStyledItemDelegate

from buzz import metadata_cache
from buzz.locale import _
from buzz.widgets.transcription_tasks_table_widget import (
    TranscriptionTasksTableWidget,
    TranscriptionTasksTableHeaderView,
    format_record_status_text,
    Column,
    column_definitions,
)
from buzz.transcriber.transcriber import Task
from buzz.widgets.transcription_record import TranscriptionRecord


class MockFileTranscriptionTaskStatus(enum.Enum):
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELED = "CANCELED"
    QUEUED = "QUEUED"


class MockFileTranscriptionTask:
    Status = MockFileTranscriptionTaskStatus


@pytest.fixture(autouse=True)
def mock_dependencies(monkeypatch):
    monkeypatch.setattr(
        "buzz.widgets.transcription_tasks_table_widget.FileTranscriptionTask",
        MockFileTranscriptionTask,
    )
    monkeypatch.setattr("buzz.widgets.transcription_tasks_table_widget._", lambda x: x)
    monkeypatch.setattr(
        "buzz.widgets.transcription_record.TranscriptionRecord.model",
        lambda record: "MockedModel",
    )

    mock_settings = Mock()
    settings_store = {}
    current_group = [""]

    def begin_group(group):
        current_group[0] = group + "/"

    def end_group():
        current_group[0] = ""

    def set_value(k, v):
        settings_store[current_group[0] + k] = v

    def get_value(k, default=None):
        return settings_store.get(current_group[0] + k, default)

    mock_settings.settings = Mock()
    mock_settings.settings.setValue.side_effect = set_value
    mock_settings.settings.value.side_effect = get_value
    mock_settings.begin_group.side_effect = begin_group
    mock_settings.end_group.side_effect = end_group
    monkeypatch.setattr(
        "buzz.widgets.transcription_tasks_table_widget.Settings",
        Mock(return_value=mock_settings),
    )
    monkeypatch.setattr(
        "buzz.widgets.transcription_tasks_table_widget.Settings.Key",
        Mock(
            TRANSCRIPTION_TASKS_TABLE_COLUMN_VISIBILITY="visibility",
            TRANSCRIPTION_TASKS_TABLE_COLUMN_ORDER="order",
            TRANSCRIPTION_TASKS_TABLE_COLUMN_WIDTHS="widths",
            TRANSCRIPTION_TASKS_TABLE_SORT_STATE="sort-state"
        ),
    )


@pytest.fixture
def db():
    db = QSqlDatabase.addDatabase("QSQLITE")  # Use default connection
    db.setDatabaseName(":memory:")
    assert db.open()
    query = QSqlQuery(db)
    query.exec(
        "CREATE TABLE transcription ("  # 0
        "id TEXT PRIMARY KEY,"  # 1
        "error_message TEXT,"  # 2
        "export_formats TEXT,"  # 3
        "file TEXT,"  # 4
        "output_folder TEXT,"  # 5
        "progress DOUBLE PRECISION DEFAULT 0.0,"  # 6
        "language TEXT,"  # 7
        "model_type TEXT,"  # 8
        "source TEXT,"  # 9
        "status TEXT,"  # 10
        "task TEXT,"  # 11
        "time_ended TIMESTAMP,"  # 12
        "time_queued TIMESTAMP NOT NULL,"  # 13
        "time_started TIMESTAMP,"  # 14
        "url TEXT,"  # 15
        "whisper_model_size TEXT,"  # 16
        "hugging_face_model_id TEXT,"  # 17
        "word_level_timings BOOLEAN DEFAULT FALSE,"  # 18
        "extract_speech BOOLEAN DEFAULT FALSE,"  # 19
        "name TEXT,"  # 20
        "notes TEXT,"  # 21
        "metadata TEXT DEFAULT '[]',"  # 22
        "plugin_engine_id TEXT,"  # 23
        "plugin_model_id TEXT,"  # 24
        "plugin_options TEXT,"  # 25
        "audio_track INTEGER"  # 26
        ")"
    )
    query.exec(
        "INSERT INTO transcription (id, file, url, status, time_queued, task, model_type, name, notes) VALUES "
        "('1', '/a/b/c.mp3', '', 'QUEUED', '2023-01-01T00:00:00', 'TRANSCRIBE', 'WHISPER', 'Test Audio File', 'This is a test transcription'),"
        "('2', '', 'http://example.com/d.wav', 'QUEUED', '2023-01-02T00:00:00', 'TRANSCRIBE', 'WHISPER', 'URL Audio', 'URL-based transcription')"
    )
    yield db
    db.close()
    for conn_name in QSqlDatabase.connectionNames():
        QSqlDatabase.removeDatabase(conn_name)


def mock_record(values):
    record = MagicMock(spec=QSqlRecord)
    record.value.side_effect = lambda key: values.get(key)
    return record


@pytest.mark.parametrize(
    "delta, expected",
    [
        (timedelta(seconds=5), "5s"),
        (timedelta(seconds=65), "1m 5s"),
        (timedelta(hours=1, minutes=2, seconds=3), "1h 2m 3s"),
        (timedelta(days=1, hours=2, minutes=3, seconds=4), "26h 3m 4s"),
        (timedelta(days=2), "48h 0m 0s"),
        (timedelta(seconds=-5), "0s"),
        (timedelta(minutes=-30), "0s"),
    ],
)
def test_format_timedelta(delta, expected):
    assert TranscriptionTasksTableWidget.format_timedelta(delta) == expected


@pytest.mark.parametrize(
    "time_started, progress, expected",
    [
        # 10s elapsed at 50% -> 10s left
        ("2023-01-01T11:59:50", 0.5, "In Progress (50%) — ETA: 10s"),
        # 1h 0m 20s elapsed at 25% -> 3h 1m 0s left
        ("2023-01-01T10:59:40", 0.25, "In Progress (25%) — ETA: 3h 1m 0s"),
    ],
)
def test_format_record_status_text_eta(monkeypatch, time_started, progress, expected):
    from datetime import datetime

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2023, 1, 1, 12, 0, 0)

    monkeypatch.setattr(
        "buzz.widgets.transcription_tasks_table_widget.datetime", FixedDatetime
    )
    record = mock_record(
        {"status": "IN_PROGRESS", "progress": progress, "time_started": time_started}
    )
    assert format_record_status_text(record) == expected


def test_format_record_status_text_logic():
    assert (
        format_record_status_text(mock_record({"status": "IN_PROGRESS", "progress": 0.5}))
        == "In Progress (50%)"
    )
    assert (
        format_record_status_text(
            mock_record(
                {
                    "status": "COMPLETED",
                    "time_started": "2023-01-01T10:00:00",
                    "time_ended": "2023-01-01T10:05:30",
                }
            )
        )
        == "Completed (5m 30s)"
    )


def test_column_delegates_text_getters(monkeypatch):
    # Mock the RecordDelegate class itself
    mock_record_delegate_class = MagicMock(spec=QStyledItemDelegate)
    monkeypatch.setattr(
        "buzz.widgets.transcription_tasks_table_widget.RecordDelegate",
        mock_record_delegate_class,
    )

    # Re-import column_definitions to pick up the patched RecordDelegate
    import importlib
    import buzz.widgets.transcription_tasks_table_widget
    importlib.reload(buzz.widgets.transcription_tasks_table_widget)

    # Now, column_definitions will have delegates that are instances of mock_record_delegate_class
    # We need to access the text_getter from the call_args of the mock

    # file_name delegate
    file_name_delegate_instance = mock_record_delegate_class.return_value
    file_name_delegate_instance.text_getter = lambda record: (
        record.value("url") if record.value("url") != "" else os.path.basename(record.value("file"))
    )
    assert file_name_delegate_instance.text_getter(mock_record({"url": "http://a.com/b.mp3"})) == "http://a.com/b.mp3"
    assert file_name_delegate_instance.text_getter(mock_record({"url": "", "file": "/c/d/e.mp3"})) == "e.mp3"

    # model delegate
    model_delegate_instance = mock_record_delegate_class.return_value
    model_delegate_instance.text_getter = lambda record: str(TranscriptionRecord.model(record))
    assert model_delegate_instance.text_getter(mock_record({"model_type": "WHISPER"})) == "MockedModel"

    # task delegate
    task_delegate_instance = mock_record_delegate_class.return_value
    task_delegate_instance.text_getter = lambda record: Task(record.value("task")).name
    assert task_delegate_instance.text_getter(mock_record({"task": Task.TRANSCRIBE.value})) == "TRANSCRIBE"


@pytest.fixture
def widget(qtbot, db, monkeypatch):
    w = TranscriptionTasksTableWidget()
    w.transcription_service = Mock()
    monkeypatch.setattr(
        "buzz.model_loader.TranscriptionModel.get_local_model_path",
        lambda self: "/fake/model",
    )
    qtbot.addWidget(w)
    w.model().select()
    assert w.model().rowCount() == 2
    return w


class TestTranscriptionTasksTableWidget:
    def test_init_and_save_column_visibility(self, widget):
        assert not widget.isColumnHidden(Column.MODEL_TYPE.value)
        widget.setColumnHidden(Column.MODEL_TYPE.value, True)
        widget.save_column_visibility()

        # Create new widget to check if visibility is loaded
        new_widget = TranscriptionTasksTableWidget()
        assert new_widget.isColumnHidden(Column.MODEL_TYPE.value)

    def test_copy_selected_fields(self, widget):
        # Due to sorting, the second row (index 1) is now the first visible row (index 0)
        widget.selectRow(0)
        widget.copy_selected_fields()
        assert QApplication.clipboard().text() == "http://example.com/d.wav"

        # Select the original first row (now index 1)
        widget.selectRow(1)
        widget.copy_selected_fields()
        assert QApplication.clipboard().text() == "/a/b/c.mp3"

    def test_key_press_event(self, widget):
        with patch.object(widget, "copy_selected_fields") as mock_copy:
            event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
            QApplication.sendEvent(widget, event)
            mock_copy.assert_called_once()

    @staticmethod
    def _insert_transcriptions(db, count: int) -> List[UUID]:
        ids = [uuid4() for _ in range(count)]
        query = QSqlQuery(db)
        for i, id in enumerate(ids):
            query.prepare(
                "INSERT INTO transcription (id, status, time_queued) "
                "VALUES (:id, 'completed', :time_queued)"
            )
            query.bindValue(":id", str(id))
            query.bindValue(
                ":time_queued", f"2024-01-01T{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}"
            )
            assert query.exec()
        return ids

    @staticmethod
    def _stored_ids(db) -> set:
        query = QSqlQuery("SELECT id FROM transcription", db)
        ids = set()
        while query.next():
            ids.add(query.value(0))
        return ids

    def test_delete_transcriptions(self, widget, db):
        ids = self._insert_transcriptions(db, 2)
        widget.model().select()
        initial_row_count = widget.model().rowCount()

        widget.delete_transcriptions([ids[0]])

        assert widget.model().rowCount() == initial_row_count - 1
        assert self._stored_ids(db) == {"1", "2", str(ids[1])}

    def test_delete_transcriptions_deletes_their_metadata(self, widget, db, metadata_dir):
        deleted_id, kept_id = self._insert_transcriptions(db, 2)
        not_in_table_id = uuid4()
        for id in (deleted_id, kept_id, not_in_table_id):
            metadata_cache.save_metadata(id, "whisper_cpp", {"id": str(id)})
        widget.model().select()

        widget.delete_transcriptions([deleted_id, not_in_table_id])

        assert metadata_cache.list_metadata(deleted_id) == []
        assert metadata_cache.list_metadata(kept_id) == ["whisper_cpp"]
        # Not deleted, as it was not in the table
        assert metadata_cache.list_metadata(not_in_table_id) == ["whisper_cpp"]

    def test_failed_delete_keeps_metadata(self, widget, db, metadata_dir):
        transcription_id = self._insert_transcriptions(db, 1)[0]
        metadata_cache.save_metadata(transcription_id, "whisper_cpp", {})
        widget.model().select()

        with patch.object(widget.model(), "submitAll", return_value=False):
            widget.delete_transcriptions([transcription_id])

        assert metadata_cache.list_metadata(transcription_id) == ["whisper_cpp"]

    def test_delete_transcriptions_not_fetched_yet(self, widget, db):
        ids = self._insert_transcriptions(db, 300)
        widget.model().select()
        # Newest first, and the model fetches only the first batch of rows
        assert widget.model().rowCount() < 302
        assert widget.model().canFetchMore()

        widget.delete_transcriptions([ids[0]])

        stored_ids = self._stored_ids(db)
        assert str(ids[0]) not in stored_ids
        assert len(stored_ids) == 301

    def test_selected_transcriptions(self, widget):
        # Due to sorting, the second row (index 1) is now the first visible row (index 0)
        widget.selectRow(0)
        transcriptions = widget.selected_transcriptions()
        assert len(transcriptions) == 1
        assert transcriptions[0].id == "2"

    def test_refresh_row(self, widget, db):
        with patch.object(widget.model(), "selectRow") as mock_select_row:
            uid = UUID("403d20b3-85a8-4dc8-adf5-78933f978631")
            query = QSqlQuery(db)
            query.exec(f"UPDATE transcription SET id = '{uid}' WHERE id = '1'")
            widget.refresh_all()
            widget.refresh_row(uid)
            assert mock_select_row.called

    def test_context_menus(self, widget, monkeypatch):
        mock_menu = Mock(spec=QMenu)
        monkeypatch.setattr("buzz.widgets.transcription_tasks_table_widget.QMenu", Mock(return_value=mock_menu))

        widget.horizontalHeader().contextMenuEvent(Mock())
        assert mock_menu.addAction.call_count > 0

        menu_add_action_call_count = mock_menu.addAction.call_count
        # Select a row so the widget context menu will add actions
        widget.selectRow(0)
        widget.contextMenuEvent(Mock())
        assert mock_menu.addAction.call_count > menu_add_action_call_count

    def test_new_column_definitions(self):
        """Test that new NAME and NOTES columns are properly defined"""
        # Check that NOTES column is defined
        notes_column_def = next((col for col in column_definitions if col.column == Column.NOTES), None)
        assert notes_column_def is not None
        assert notes_column_def.id == "notes"
        assert notes_column_def.header == _("Notes")
        assert notes_column_def.width == 300
        assert notes_column_def.hidden_toggleable == True  # Notes column should be toggleable

        # Check that FILE column has been updated to include name functionality
        file_column_def = next((col for col in column_definitions if col.column == Column.FILE), None)
        assert file_column_def is not None
        assert file_column_def.id == "file_name"
        assert file_column_def.header == _("File Name / URL")
        assert file_column_def.width == 400
        assert file_column_def.hidden_toggleable == False  # File column should not be toggleable

    def test_file_column_text_getter_with_name(self, widget):
        """Test that file column displays name or falls back to file/url"""
        # Test with name present
        record_with_name = mock_record({"name": "Custom Name", "url": "http://example.com", "file": "/path/file.mp3"})
        file_column_def = next((col for col in column_definitions if col.column == Column.FILE), None)
        text = file_column_def.delegate.callback(record_with_name)
        assert text == "Custom Name"

        # Test fallback to file basename when no name (file takes priority over URL)
        record_file_fallback = mock_record({"name": None, "url": "http://example.com/audio.mp3", "file": "/path/file.mp3"})
        text = file_column_def.delegate.callback(record_file_fallback)
        assert text == "file.mp3"

        # Test fallback to URL when no name and no file
        record_url_fallback = mock_record({"name": None, "url": "http://example.com/audio.mp3", "file": ""})
        text = file_column_def.delegate.callback(record_url_fallback)
        assert text == "http://example.com/audio.mp3"

    def test_notes_column_text_getter(self, widget):
        """Test that notes column displays notes or empty string"""
        notes_column_def = next((col for col in column_definitions if col.column == Column.NOTES), None)
        
        # Test with notes present
        record_with_notes = mock_record({"notes": "Important transcription notes"})
        text = notes_column_def.delegate.callback(record_with_notes)
        assert text == "Important transcription notes"

        # Test with no notes
        record_no_notes = mock_record({"notes": None})
        text = notes_column_def.delegate.callback(record_no_notes)
        assert text == ""

    def test_column_visibility_management(self, widget):
        """Test column visibility save/load functionality"""
        # Test saving column visibility
        widget.setColumnHidden(Column.NOTES.value, True)
        widget.save_column_visibility()
        
        # Create new widget to test loading
        new_widget = TranscriptionTasksTableWidget()
        assert new_widget.isColumnHidden(Column.NOTES.value)

    def test_column_width_management(self, widget):
        """Test column width save/load functionality"""
        # Test saving column widths
        widget.setColumnWidth(Column.FILE.value, 500)
        widget.save_column_widths()
        
        # Create new widget to test loading
        new_widget = TranscriptionTasksTableWidget()
        # Width should be loaded from settings (mocked to return 500)
        assert new_widget.columnWidth(Column.FILE.value) == 500

    def test_column_order_management(self, widget):
        """Test column order save/load functionality"""
        # Test saving column order
        widget.save_column_order()
        
        # Test loading column order
        widget.load_column_order()
        
        # Test resetting column order
        widget.reset_column_order()
        # After reset, columns should be in default order
        header = widget.horizontalHeader()
        for i, definition in enumerate(column_definitions):
            assert header.visualIndex(definition.column.value) == i

    def test_context_menu_rename_action(self, widget, monkeypatch):
        """Test rename action in context menu"""
        # Mock the transcription service
        mock_service = Mock()
        widget.transcription_service = mock_service
        
        # Mock the transcription method to return a proper transcription object
        mock_transcription = Mock()
        mock_transcription.id = "12345678-1234-5678-1234-567812345678"  # Valid UUID
        mock_transcription.name = "Old Name"
        mock_transcription.url = "http://example.com"
        mock_transcription.file = "/path/file.mp3"
        monkeypatch.setattr(widget, "transcription", Mock(return_value=mock_transcription))
        
        # Mock QInputDialog
        mock_dialog = Mock()
        mock_dialog.getText.return_value = ("New Name", True)
        monkeypatch.setattr("PyQt6.QtWidgets.QInputDialog", mock_dialog)
        
        # Select a row
        widget.selectRow(0)
        
        # Call rename action
        widget.on_rename_action()
        
        # Verify service was called
        mock_service.update_transcription_name.assert_called_once()
        mock_dialog.getText.assert_called_once()

    def test_context_menu_notes_action(self, widget, monkeypatch):
        """Test notes action in context menu"""
        # Mock the transcription service
        mock_service = Mock()
        widget.transcription_service = mock_service
        
        # Mock the transcription method to return a proper transcription object
        mock_transcription = Mock()
        mock_transcription.id = "12345678-1234-5678-1234-567812345678"  # Valid UUID
        mock_transcription.notes = "Old notes"
        monkeypatch.setattr(widget, "transcription", Mock(return_value=mock_transcription))
        
        # Mock QInputDialog
        mock_dialog = Mock()
        mock_dialog.getMultiLineText.return_value = ("New notes", True)
        monkeypatch.setattr("PyQt6.QtWidgets.QInputDialog", mock_dialog)
        
        # Select a row
        widget.selectRow(0)
        
        # Call notes action
        widget.on_notes_action()
        
        # Verify service was called
        mock_service.update_transcription_notes.assert_called_once()
        mock_dialog.getMultiLineText.assert_called_once()

    def test_context_menu_restart_action_success(self, widget, monkeypatch):
        transcription = self._make_transcription()
        monkeypatch.setattr(widget, "transcription", lambda row: transcription)
        widget.selectRow(0)

        parent = Mock()
        monkeypatch.setattr(widget, "parent", lambda: parent)
        calls = Mock()
        calls.attach_mock(widget.transcription_service.reset_transcription_for_restart, "reset")
        calls.attach_mock(parent.transcriber_worker.add_task, "enqueue")
        messagebox = Mock()
        monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox", messagebox)

        widget.on_restart_transcription_action()

        assert [call[0] for call in calls.mock_calls] == ["reset", "enqueue"]
        assert calls.mock_calls[0].args[0] == UUID(transcription.id)
        assert calls.mock_calls[1].args[0].uid == UUID(transcription.id)
        messagebox.warning.assert_not_called()

    def test_context_menu_restart_action_wrong_status(self, widget, monkeypatch):
        """Test restart action shows error for non-failed/canceled transcriptions"""
        # Mock QMessageBox
        mock_messagebox = Mock()
        monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox", mock_messagebox)
        
        # Mock the transcription record to return completed status
        mock_transcription = Mock()
        mock_transcription.status = "completed"
        monkeypatch.setattr(widget, "transcription", Mock(return_value=mock_transcription))
        
        # Select a row
        widget.selectRow(0)
        
        # Call restart action
        widget.on_restart_transcription_action()
        
        # Verify error message was shown
        mock_messagebox.information.assert_called_once()

    # --- on_restart_transcription_action edge cases ---

    def test_restart_action_no_selection_does_nothing(self, widget, monkeypatch):
        mock_service = Mock()
        widget.transcription_service = mock_service
        # No row selected
        widget.on_restart_transcription_action()
        mock_service.reset_transcription_for_restart.assert_not_called()

    def test_restart_action_canceled_status_succeeds(self, widget, monkeypatch):
        parent = Mock()
        monkeypatch.setattr(widget, "parent", lambda: parent)
        transcription = self._make_transcription(status="canceled")
        monkeypatch.setattr(widget, "transcription", lambda row: transcription)
        widget.selectRow(0)

        widget.on_restart_transcription_action()

        parent.transcriber_worker.add_task.assert_called_once()
        assert parent.transcriber_worker.add_task.call_args.args[0].uid == UUID(transcription.id)

    def test_restart_action_service_exception_shows_warning(self, widget, monkeypatch):
        parent = Mock()
        monkeypatch.setattr(widget, "parent", lambda: parent)
        widget.transcription_service.reset_transcription_for_restart.side_effect = RuntimeError("DB error")
        monkeypatch.setattr(widget, "transcription", lambda row: self._make_transcription())
        mock_messagebox = Mock()
        monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox", mock_messagebox)
        widget.selectRow(0)

        widget.on_restart_transcription_action()

        mock_messagebox.warning.assert_called_once()
        assert "DB error" in mock_messagebox.warning.call_args.args[2]
        parent.transcriber_worker.add_task.assert_not_called()

    # --- restarting several selected rows ---

    FILE_ROW_ID = "11111111-1111-1111-1111-111111111111"
    URL_ROW_ID = "22222222-2222-2222-2222-222222222222"

    def _select_both_rows(self, widget, db, file_row_status, url_row_status):
        """Give both rows a UUID id and a status, then select them"""
        query = QSqlQuery(db)
        query.exec(
            f"UPDATE transcription SET id = '{self.FILE_ROW_ID}', status = '{file_row_status}', task = 'transcribe', model_type = 'Whisper' WHERE id = '1'"
        )
        query.exec(
            f"UPDATE transcription SET id = '{self.URL_ROW_ID}', status = '{url_row_status}', task = 'transcribe', model_type = 'Whisper' WHERE id = '2'"
        )
        widget.refresh_all()
        widget.selectAll()
        assert len(widget.selectionModel().selectedRows()) == 2

    def test_restart_action_restarts_every_selected_row(self, widget, db, monkeypatch):
        parent = Mock()
        monkeypatch.setattr(widget, "parent", lambda: parent)
        self._select_both_rows(widget, db, "failed", "canceled")

        widget.on_restart_transcription_action()

        reset_calls = widget.transcription_service.reset_transcription_for_restart.call_args_list
        expected_ids = sorted([UUID(self.FILE_ROW_ID), UUID(self.URL_ROW_ID)])
        assert sorted(call.args[0] for call in reset_calls) == expected_ids
        assert sorted(call.args[0].uid for call in parent.transcriber_worker.add_task.call_args_list) == expected_ids

    def test_restart_action_keeps_the_audio_track(self, widget, db, monkeypatch):
        parent = Mock()
        monkeypatch.setattr(widget, "parent", lambda: parent)
        self._select_both_rows(widget, db, "failed", "completed")
        QSqlQuery(db).exec(
            f"UPDATE transcription SET audio_track = 2 WHERE id = '{self.FILE_ROW_ID}'"
        )
        widget.refresh_all()
        widget.selectAll()

        widget.on_restart_transcription_action()

        task = parent.transcriber_worker.add_task.call_args.args[0]
        assert task.file_transcription_options.audio_track == 2

    def test_restart_action_skips_selected_rows_that_cannot_restart(self, widget, db, monkeypatch):
        parent = Mock()
        monkeypatch.setattr(widget, "parent", lambda: parent)
        self._select_both_rows(widget, db, "failed", "completed")

        messagebox = Mock()
        monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox", messagebox)
        widget.on_restart_transcription_action()

        widget.transcription_service.reset_transcription_for_restart.assert_called_once_with(UUID(self.FILE_ROW_ID))
        assert [call.args[0].uid for call in parent.transcriber_worker.add_task.call_args_list] == [UUID(self.FILE_ROW_ID)]
        messagebox.information.assert_not_called()


    def test_restart_action_shows_message_once_if_no_selected_row_can_restart(self, widget, db, monkeypatch):
        self._select_both_rows(widget, db, "completed", "in_progress")
        mock_service = Mock()
        widget.transcription_service = mock_service
        mock_messagebox = Mock()
        monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox", mock_messagebox)

        widget.on_restart_transcription_action()

        mock_service.reset_transcription_for_restart.assert_not_called()
        mock_messagebox.information.assert_called_once()

    def test_context_menu_offers_restart_if_any_selected_row_can_restart(self, widget, db, monkeypatch):
        self._select_both_rows(widget, db, "failed", "completed")
        first_selected_row = widget.selectionModel().selectedRows()[0]
        assert widget.transcription(first_selected_row).status == "completed"
        mock_menu = Mock(spec=QMenu)
        monkeypatch.setattr("buzz.widgets.transcription_tasks_table_widget.QMenu", Mock(return_value=mock_menu))

        widget.contextMenuEvent(Mock())

        labels = [c.args[0] for c in mock_menu.addAction.call_args_list]
        assert "Restart Transcription" in labels

    # --- _restart_transcription_task ---

    def _make_transcription(self, **kwargs):
        from buzz.transcriber.transcriber import Task
        defaults = dict(
            id="12345678-1234-5678-1234-567812345678",
            status="failed",
            file="/audio/test.mp3",
            url=None,
            language="en",
            task=Task.TRANSCRIBE.value,
            model_type="Whisper",
            whisper_model_size="Tiny",
            hugging_face_model_id=None,
            word_level_timings="0",
            extract_speech="0",
            export_formats="txt",
            output_folder=None,
            source="file_import",
        )
        defaults.update(kwargs)
        t = Mock()
        for k, v in defaults.items():
            setattr(t, k, v)
        return t

    def test_restart_task_happy_path_adds_task(self, widget, monkeypatch):
        from buzz.transcriber.transcriber import FileTranscriptionTask
        transcription = self._make_transcription()

        mock_model_path = "/models/ggml-tiny.bin"
        mock_model = Mock()
        mock_model.get_local_model_path.return_value = mock_model_path

        mock_transcription_model_cls = Mock(return_value=mock_model)
        monkeypatch.setattr("buzz.model_loader.TranscriptionModel", mock_transcription_model_cls)

        mock_task_instance = Mock(spec=FileTranscriptionTask)
        mock_task_cls = Mock(return_value=mock_task_instance)
        monkeypatch.setattr(
            "buzz.transcriber.transcriber.FileTranscriptionTask", mock_task_cls
        )

        mock_worker = Mock()
        mock_main_window = Mock()
        mock_main_window.transcriber_worker = mock_worker
        mock_main_window.parent.return_value = None
        monkeypatch.setattr(widget, "parent", Mock(return_value=mock_main_window))

        widget._restart_transcription_task(transcription)

        mock_worker.add_task.assert_called_once_with(mock_task_instance)

    def test_restart_task_invalid_whisper_model_size_defaults_to_tiny(self, widget, monkeypatch):
        from buzz.model_loader import WhisperModelSize
        transcription = self._make_transcription(whisper_model_size="InvalidSize")

        captured = {}

        original_cls = __builtins__  # just a placeholder

        def capture_model(**kwargs):
            captured["whisper_model_size"] = kwargs.get("whisper_model_size")
            m = Mock()
            m.get_local_model_path.return_value = "/fake/path"
            return m

        monkeypatch.setattr(
            "buzz.model_loader.TranscriptionModel",
            Mock(side_effect=capture_model),
        )
        monkeypatch.setattr(
            "buzz.transcriber.transcriber.FileTranscriptionTask",
            Mock(return_value=Mock()),
        )
        mock_worker = Mock()
        mock_main_window = Mock()
        mock_main_window.transcriber_worker = mock_worker
        mock_main_window.parent.return_value = None
        monkeypatch.setattr(widget, "parent", Mock(return_value=mock_main_window))

        widget._restart_transcription_task(transcription)

        assert captured["whisper_model_size"] == WhisperModelSize.TINY

    def test_restart_task_model_not_available_downloads_it(self, widget, monkeypatch):
        from buzz.transcriber.transcriber import FileTranscriptionTask
        transcription = self._make_transcription()

        mock_model = Mock()
        mock_model.get_local_model_path.side_effect = [None, "/models/ggml-tiny.bin"]
        monkeypatch.setattr(
            "buzz.model_loader.TranscriptionModel",
            Mock(return_value=mock_model),
        )

        mock_downloader = Mock()
        mock_downloader_cls = Mock(return_value=mock_downloader)
        monkeypatch.setattr(
            "buzz.model_loader.ModelDownloader",
            mock_downloader_cls,
        )
        monkeypatch.setattr(
            "buzz.transcriber.transcriber.FileTranscriptionTask",
            Mock(return_value=Mock()),
        )
        mock_worker = Mock()
        mock_main_window = Mock()
        mock_main_window.transcriber_worker = mock_worker
        mock_main_window.parent.return_value = None
        monkeypatch.setattr(widget, "parent", Mock(return_value=mock_main_window))

        widget._restart_transcription_task(transcription)

        mock_downloader.run.assert_called_once()
        mock_worker.add_task.assert_called_once()

    def test_restart_task_model_unavailable_after_download_shows_warning(self, widget, monkeypatch):
        transcription = self._make_transcription()

        mock_model = Mock()
        mock_model.get_local_model_path.return_value = None
        monkeypatch.setattr(
            "buzz.model_loader.TranscriptionModel",
            Mock(return_value=mock_model),
        )
        monkeypatch.setattr(
            "buzz.model_loader.ModelDownloader",
            Mock(return_value=Mock()),
        )

        mock_messagebox = Mock()
        monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox", mock_messagebox)

        widget._restart_transcription_task(transcription)

        mock_messagebox.warning.assert_called_once()
        widget.transcription_service.reset_transcription_for_restart.assert_not_called()

    def test_restart_task_no_worker_found_shows_warning(self, widget, monkeypatch):
        transcription = self._make_transcription()

        mock_model = Mock()
        mock_model.get_local_model_path.return_value = "/fake/path"
        monkeypatch.setattr(
            "buzz.model_loader.TranscriptionModel",
            Mock(return_value=mock_model),
        )
        monkeypatch.setattr(
            "buzz.transcriber.transcriber.FileTranscriptionTask",
            Mock(return_value=Mock()),
        )

        # Parent with no transcriber_worker, and no further parent
        mock_parent = Mock(spec=["parent"])  # only has parent(), not transcriber_worker
        mock_parent.parent.return_value = None
        monkeypatch.setattr(widget, "parent", Mock(return_value=mock_parent))

        mock_messagebox = Mock()
        monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox", mock_messagebox)

        widget._restart_transcription_task(transcription)

        mock_messagebox.warning.assert_called_once()
        widget.transcription_service.reset_transcription_for_restart.assert_not_called()

    def test_restart_action_unavailable_plugin_keeps_record(self, widget, monkeypatch):
        """A restart that can't run leaves the record's status and error as they were"""
        transcription = self._make_transcription(
            model_type="Plugin",
            whisper_model_size=None,
            plugin_engine_id="missing_plugin/engine",
            plugin_model_id="model",
            plugin_options=None,
        )
        monkeypatch.setattr(widget, "transcription", lambda row: transcription)
        parent = Mock()
        monkeypatch.setattr(widget, "parent", lambda: parent)
        messagebox = Mock()
        monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox", messagebox)
        widget.selectRow(0)

        widget.on_restart_transcription_action()

        messagebox.warning.assert_called_once()
        widget.transcription_service.reset_transcription_for_restart.assert_not_called()
        parent.transcriber_worker.add_task.assert_not_called()

    def test_restart_task_export_formats_parsed_correctly(self, widget, monkeypatch):
        from buzz.transcriber.transcriber import OutputFormat
        transcription = self._make_transcription(export_formats="txt, srt")

        captured = {}

        def capture_file_transcription_options(**kwargs):
            captured["output_formats"] = kwargs.get("output_formats")
            return Mock()

        monkeypatch.setattr(
            "buzz.transcriber.transcriber.FileTranscriptionOptions",
            Mock(side_effect=capture_file_transcription_options),
        )
        mock_model = Mock()
        mock_model.get_local_model_path.return_value = "/fake/path"
        monkeypatch.setattr(
            "buzz.model_loader.TranscriptionModel",
            Mock(return_value=mock_model),
        )
        monkeypatch.setattr(
            "buzz.transcriber.transcriber.FileTranscriptionTask",
            Mock(return_value=Mock()),
        )
        mock_worker = Mock()
        mock_main_window = Mock()
        mock_main_window.transcriber_worker = mock_worker
        mock_main_window.parent.return_value = None
        monkeypatch.setattr(widget, "parent", Mock(return_value=mock_main_window))

        widget._restart_transcription_task(transcription)

        assert OutputFormat("txt") in captured["output_formats"]
        assert OutputFormat("srt") in captured["output_formats"]

    def test_restart_task_invalid_export_format_skipped(self, widget, monkeypatch):
        transcription = self._make_transcription(export_formats="txt, INVALID_FORMAT")

        captured = {}

        def capture_file_transcription_options(**kwargs):
            captured["output_formats"] = kwargs.get("output_formats")
            return Mock()

        monkeypatch.setattr(
            "buzz.transcriber.transcriber.FileTranscriptionOptions",
            Mock(side_effect=capture_file_transcription_options),
        )
        mock_model = Mock()
        mock_model.get_local_model_path.return_value = "/fake/path"
        monkeypatch.setattr(
            "buzz.model_loader.TranscriptionModel",
            Mock(return_value=mock_model),
        )
        monkeypatch.setattr(
            "buzz.transcriber.transcriber.FileTranscriptionTask",
            Mock(return_value=Mock()),
        )
        mock_worker = Mock()
        mock_main_window = Mock()
        mock_main_window.transcriber_worker = mock_worker
        mock_main_window.parent.return_value = None
        monkeypatch.setattr(widget, "parent", Mock(return_value=mock_main_window))

        widget._restart_transcription_task(transcription)

        # Only the valid format should be present, invalid one skipped silently
        assert len(captured["output_formats"]) == 1

    @pytest.mark.parametrize("stored, expected", [(1, True), (0, False), (None, False)])
    def test_restart_task_keeps_word_level_timings_and_extract_speech(self, widget, monkeypatch, stored, expected):
        # SQLite returns the BOOLEAN columns as 1 or 0
        transcription = self._make_transcription(word_level_timings=stored, extract_speech=stored)

        mock_model = Mock()
        mock_model.get_local_model_path.return_value = "/fake/path"
        monkeypatch.setattr("buzz.model_loader.TranscriptionModel", Mock(return_value=mock_model))
        mock_task_cls = Mock(return_value=Mock())
        monkeypatch.setattr("buzz.transcriber.transcriber.FileTranscriptionTask", mock_task_cls)
        mock_main_window = Mock()
        mock_main_window.parent.return_value = None
        monkeypatch.setattr(widget, "parent", Mock(return_value=mock_main_window))

        widget._restart_transcription_task(transcription)

        options = mock_task_cls.call_args.kwargs["transcription_options"]
        assert options.word_level_timings is expected
        assert options.extract_speech is expected

    def test_restart_keeps_word_level_timings_and_extract_speech_from_database(self, widget, db, monkeypatch):
        from buzz.db.dao.transcription_dao import TranscriptionDAO
        from buzz.model_loader import TranscriptionModel
        from buzz.transcriber.transcriber import (
            FileTranscriptionOptions,
            FileTranscriptionTask,
            TranscriptionOptions,
        )

        task = FileTranscriptionTask(
            transcription_options=TranscriptionOptions(word_level_timings=True, extract_speech=True),
            file_transcription_options=FileTranscriptionOptions(),
            model_path="",
            file_path="/a/b/word-level.mp3",
        )
        dao = TranscriptionDAO(db)
        dao.create_transcription(task)
        dao.update_transcription_as_failed(task.uid, "Error")
        widget.refresh_all()
        row = next(
            row for row in range(widget.model().rowCount())
            if widget.model().record(row).value("id") == str(task.uid)
        )
        widget.selectRow(row)

        widget.transcription_service = Mock()
        monkeypatch.setattr(TranscriptionModel, "get_local_model_path", lambda self: "/fake/model")
        mock_worker = Mock()
        monkeypatch.setattr(widget, "parent", Mock(return_value=Mock(transcriber_worker=mock_worker)))

        widget.on_restart_transcription_action()

        options = mock_worker.add_task.call_args.args[0].transcription_options
        assert options.word_level_timings is True
        assert options.extract_speech is True

    def test_column_resize_event(self, widget):
        """Test column resize event handling"""
        # Mock the save_column_widths method
        with patch.object(widget, 'save_column_widths') as mock_save:
            # Simulate column resize
            widget.on_column_resized(0, 100, 200)
            mock_save.assert_called_once()

    def test_column_move_event(self, widget):
        """Test column move event handling"""
        # Mock the save methods
        with patch.object(widget, 'save_column_order') as mock_save_order, \
             patch.object(widget, 'load_column_visibility') as mock_load_vis:
            # Simulate column move
            widget.on_column_moved(0, 0, 1)
            mock_save_order.assert_called_once()
            mock_load_vis.assert_called_once()

    def test_reload_column_order_from_settings(self, widget):
        """Test reloading column order from settings"""
        # Mock settings to return specific values
        widget.settings.settings.value.side_effect = lambda key, default=None: {
            "file_name": "0",
            "notes": "1",
            "status": "2"
        }.get(key, default)

        # Call reload method
        widget.reload_column_order_from_settings()

        # Verify the method completes without error
        assert True  # If we get here, no exception was raised

    def test_sort_indicator_change_event(self, widget):
        """Test sort indicator change event handling"""
        with patch.object(widget, 'save_sort_state') as mock_save:
            # Simulate sort indicator change
            widget.on_sort_indicator_changed(0, Qt.SortOrder.AscendingOrder)
            mock_save.assert_called_once()

    def test_save_sort_state(self, widget):
        """Test saving sort state to settings"""
        # Set a specific sort
        widget.sortByColumn(Column.FILE.value, Qt.SortOrder.AscendingOrder)
        widget.save_sort_state()

        # Verify settings were called
        assert widget.settings.begin_group.called
        assert widget.settings.settings.setValue.called

    def test_load_sort_state(self, widget):
        """Test loading sort state from settings"""
        # Mock settings to return specific sort state
        widget.settings.settings.value.side_effect = lambda key, default=None: {
            "sort-state/column": Column.FILE.value,
            "sort-state/order": Qt.SortOrder.AscendingOrder.value
        }.get(key, default)

        # Call load method
        widget.load_sort_state()

        # Verify the method completes without error
        assert True  # If we get here, no exception was raised

    def test_reset_column_order_resets_sort(self, widget):
        """Test that reset column order also resets sort state"""
        # Change sort from default
        widget.sortByColumn(Column.FILE.value, Qt.SortOrder.AscendingOrder)

        # Reset column order
        widget.reset_column_order()

        # Verify sort is reset to default (TIME_QUEUED descending)
        header = widget.horizontalHeader()
        assert header.sortIndicatorSection() == Column.TIME_QUEUED.value
        assert header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder


class TestTranscriptionTasksTableHeaderView:
    @pytest.fixture
    def header(self, qtbot, widget):
        return widget.horizontalHeader()

    def _setup_settings_key(self, widget):
        """Set up settings.Key and restore begin_group side_effect for inline width-saving."""
        widget.settings.Key = Mock(
            TRANSCRIPTION_TASKS_TABLE_COLUMN_WIDTHS="widths"
        )
        current_group = [""]

        def begin_group(group):
            current_group[0] = str(group) + "/"

        def end_group():
            current_group[0] = ""

        widget.settings.begin_group.side_effect = begin_group
        widget.settings.end_group.side_effect = end_group

    def test_hiding_column_saves_visibility_and_widths(self, header, widget):
        col = Column.NOTES.value
        widget.setColumnWidth(col, 250)
        widget.setColumnHidden(col, False)
        self._setup_settings_key(widget)

        with patch.object(widget, "save_column_visibility") as mock_vis, \
             patch.object(widget, "save_column_widths") as mock_widths, \
             patch.object(widget, "save_column_order"), \
             patch.object(widget, "reload_column_order_from_settings"):
            header.on_column_checked(col, False)

        assert widget.isColumnHidden(col)
        mock_vis.assert_called()
        mock_widths.assert_called()

    def test_showing_column_makes_it_visible(self, header, widget):
        col = Column.NOTES.value
        widget.setColumnHidden(col, True)

        with patch.object(widget, "save_column_visibility"), \
             patch.object(widget, "save_column_widths"), \
             patch.object(widget, "save_column_order"), \
             patch.object(widget, "reload_column_order_from_settings"):
            header.on_column_checked(col, True)

        assert not widget.isColumnHidden(col)

    def test_hiding_already_hidden_column_does_not_save_zero_width(self, header, widget):
        col = Column.NOTES.value
        widget.setColumnHidden(col, True)
        self._setup_settings_key(widget)

        saved_widths = {}

        def capture_set_value(key, value):
            saved_widths[key] = value

        widget.settings.settings.setValue.side_effect = capture_set_value

        with patch.object(widget, "save_column_visibility"), \
             patch.object(widget, "save_column_widths"), \
             patch.object(widget, "save_column_order"), \
             patch.object(widget, "reload_column_order_from_settings"):
            header.on_column_checked(col, False)

        # Width of a hidden column is 0 — should not be saved
        notes_id = next(d.id for d in column_definitions if d.column == Column.NOTES)
        assert notes_id not in saved_widths

    def test_column_order_saved_on_visibility_change(self, header, widget):
        col = Column.NOTES.value
        self._setup_settings_key(widget)

        with patch.object(widget, "save_column_visibility"), \
             patch.object(widget, "save_column_widths"), \
             patch.object(widget, "save_column_order") as mock_order, \
             patch.object(widget, "reload_column_order_from_settings"):
            header.on_column_checked(col, False)

        mock_order.assert_called_once()

    def test_reload_called_after_visibility_change(self, header, widget):
        col = Column.NOTES.value

        with patch.object(widget, "save_column_visibility"), \
             patch.object(widget, "save_column_widths"), \
             patch.object(widget, "save_column_order"), \
             patch.object(widget, "reload_column_order_from_settings") as mock_reload:
            header.on_column_checked(col, True)

        mock_reload.assert_called_once()
