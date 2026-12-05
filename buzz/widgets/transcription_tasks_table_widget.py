import enum
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional, List
from uuid import UUID

from PyQt6 import QtGui
from PyQt6.QtCore import Qt, QThreadPool
from PyQt6.QtCore import pyqtSignal, QModelIndex
from PyQt6.QtSql import QSqlTableModel, QSqlRecord
from PyQt6.QtGui import QKeySequence
from PyQt6.QtWidgets import (
    QApplication,
    QWidget,
    QMenu,
    QHeaderView,
    QTableView,
    QAbstractItemView,
    QStyledItemDelegate,
)

from buzz import metadata_cache
from buzz.db.entity.transcription import Transcription
from buzz.locale import _
from buzz.model_loader import ModelType
from buzz.settings.settings import Settings
from buzz.transcriber.transcriber import FileTranscriptionTask, Task, TASK_LABEL_TRANSLATIONS
from buzz.widgets.model_download_progress_dialog import ModelDownloadProgressDialog
from buzz.widgets.record_delegate import RecordDelegate
from buzz.widgets.transcription_record import TranscriptionRecord


class Column(enum.Enum):
    ID = 0
    ERROR_MESSAGE = 1
    EXPORT_FORMATS = 2
    FILE = 3
    OUTPUT_FOLDER = 4
    PROGRESS = 5
    LANGUAGE = 6
    MODEL_TYPE = 7
    SOURCE = 8
    STATUS = 9
    TASK = 10
    TIME_ENDED = 11
    TIME_QUEUED = 12
    TIME_STARTED = 13
    URL = 14
    WHISPER_MODEL_SIZE = 15
    HUGGING_FACE_MODEL_ID = 16
    WORD_LEVEL_TIMINGS = 17
    EXTRACT_SPEECH = 18
    NAME = 19
    NOTES = 20


@dataclass
class ColDef:
    id: str
    header: str
    column: Column
    width: Optional[int] = None
    delegate: Optional[QStyledItemDelegate] = None
    hidden_toggleable: bool = True


def format_record_status_text(record: QSqlRecord) -> str:
    status = FileTranscriptionTask.Status(record.value("status"))
    match status:
        case FileTranscriptionTask.Status.IN_PROGRESS:
            in_progress_label = _("In Progress")
            progress = record.value("progress")
            started_at = record.value("time_started")
            if started_at and progress and progress > 0 and progress < 1:
                try:
                    started_dt = datetime.fromisoformat(started_at)
                    elapsed = datetime.now() - started_dt
                    elapsed_s = elapsed.total_seconds()
                    if elapsed_s > 2:
                        remaining_s = (1 - progress) * elapsed_s / progress
                        # format seconds into human-readable string
                        if remaining_s >= 60:
                            eta_str = f"{int(remaining_s // 60)}m {int(remaining_s % 60)}s"
                        else:
                            eta_str = f"{int(remaining_s)}s"
                        return f"{in_progress_label} ({progress:.0%}) — ETA: {eta_str}"
                except (ValueError, OSError):
                    pass
            return f"{in_progress_label} ({progress:.0%})"
        case FileTranscriptionTask.Status.COMPLETED:
            status = _("Completed")
            started_at = record.value("time_started")
            completed_at = record.value("time_ended")
            if started_at != "" and completed_at != "":
                status += f" ({TranscriptionTasksTableWidget.format_timedelta(datetime.fromisoformat(completed_at) - datetime.fromisoformat(started_at))})"
            return status
        case FileTranscriptionTask.Status.FAILED:
            failed_label = _("Failed")
            return f'{failed_label} ({record.value("error_message")})'
        case FileTranscriptionTask.Status.CANCELED:
            return _("Canceled")
        case FileTranscriptionTask.Status.QUEUED:
            return _("Queued")
        case FileTranscriptionTask.Status.SKIPPED:
            return _("Skipped")
        case _: # Case to handle UNKNOWN status
            return ""

column_definitions = [
    ColDef(
        id="file_name",
        header=_("File Name / URL"),
        column=Column.FILE,
        width=400,
        delegate=RecordDelegate(
            text_getter=lambda record: record.value("name") or (
                os.path.basename(record.value("file")) if record.value("file")
                else record.value("url") or ""
            )
        ),
        hidden_toggleable=False,
    ),
    ColDef(
        id="model",
        header=_("Model"),
        column=Column.MODEL_TYPE,
        width=180,
        delegate=RecordDelegate(
            text_getter=lambda record: str(TranscriptionRecord.model(record))
        ),
    ),
    ColDef(
        id="task",
        header=_("Task"),
        column=Column.TASK,
        width=120,
        delegate=RecordDelegate(
            text_getter=lambda record: TASK_LABEL_TRANSLATIONS[Task(record.value("task"))]
        ),
    ),
    ColDef(
        id="status",
        header=_("Status"),
        column=Column.STATUS,
        width=180,
        delegate=RecordDelegate(text_getter=format_record_status_text),
        hidden_toggleable=True,
    ),

    ColDef(
        id="date_completed",
        header=_("Date Completed"),
        column=Column.TIME_ENDED,
        width=180,
        delegate=RecordDelegate(
            text_getter=lambda record: datetime.fromisoformat(
                record.value("time_ended")
            ).strftime("%Y-%m-%d %H:%M:%S")
            if record.value("time_ended") != ""
            else ""
        ),
    ),    ColDef(
        id="date_added",
        header=_("Date Added"),
        column=Column.TIME_QUEUED,
        width=180,
        delegate=RecordDelegate(
            text_getter=lambda record: datetime.fromisoformat(
                record.value("time_queued")
            ).strftime("%Y-%m-%d %H:%M:%S")
        ),
    ),
    ColDef(
        id="notes",
        header=_("Notes"),
        column=Column.NOTES,
        width=300,
        delegate=RecordDelegate(
            text_getter=lambda record: record.value("notes") or ""
        ),
        hidden_toggleable=True,
    ),
]

class TranscriptionTasksTableHeaderView(QHeaderView):
    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        
        # Add reset column order option
        menu.addAction(_("Reset Column Order")).triggered.connect(self.parent().reset_column_order)
        menu.addSeparator()
        
        # Add column visibility toggles
        for definition in column_definitions:
            if definition.hidden_toggleable:
                action = menu.addAction(definition.header)
                action.setCheckable(True)
                action.setChecked(not self.parent().isColumnHidden(definition.column.value))
                action.toggled.connect(
                    lambda checked, column_index=definition.column.value: self.on_column_checked(
                        column_index, checked
                    )
                )
        menu.exec(event.globalPos())

    def on_column_checked(self, column_index: int, checked: bool):
        # Find the column definition for this index
        column_def = None
        for definition in column_definitions:
            if definition.column.value == column_index:
                column_def = definition
                break

        # If we're hiding the column, save its current width first
        if not checked and not self.parent().isColumnHidden(column_index):
            current_width = self.parent().columnWidth(column_index)
            if current_width > 0:  # Only save if there's a meaningful width
                self.parent().settings.begin_group(self.parent().settings.Key.TRANSCRIPTION_TASKS_TABLE_COLUMN_WIDTHS)
                self.parent().settings.settings.setValue(column_def.id, current_width)
                self.parent().settings.end_group()

        # Update the visibility state on the table view (not header view)
        self.parent().setColumnHidden(column_index, not checked)
        
        # Save current column order before any reloading
        self.parent().save_column_order()
        
        # Save both visibility and widths after the change
        self.parent().save_column_visibility()
        self.parent().save_column_widths()
        
        # Ensure settings are synchronized
        self.parent().settings.settings.sync()
        
        # Force a complete refresh of the table
        self.parent().viewport().update()
        self.parent().repaint()
        self.parent().horizontalHeader().update()
        self.parent().updateGeometry()
        self.parent().adjustSize()
        
        # Force a model refresh to ensure the view is updated
        self.parent().model().layoutChanged.emit()

        self.parent().reload_column_order_from_settings()

class TranscriptionTasksTableWidget(QTableView):
    return_clicked = pyqtSignal()
    delete_requested = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.transcription_service = None

        self.setHorizontalHeader(TranscriptionTasksTableHeaderView(Qt.Orientation.Horizontal, self))

        self._model = QSqlTableModel()
        self._model.setTable("transcription")
        self._model.setEditStrategy(QSqlTableModel.EditStrategy.OnManualSubmit)
        self._model.setSort(Column.TIME_QUEUED.value, Qt.SortOrder.DescendingOrder)

        self.setModel(self._model)

        for i in range(self.model().columnCount()):
            self.hideColumn(i)

        self.settings = Settings()

        # Set up column headers and delegates
        for definition in column_definitions:
            self.model().setHeaderData(
                definition.column.value,
                Qt.Orientation.Horizontal,
                definition.header,
            )
            if definition.delegate is not None:
                self.setItemDelegateForColumn(
                    definition.column.value, definition.delegate
                )

        # Load column visibility
        self.load_column_visibility()

        self.model().select()
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.verticalHeader().hide()
        self.setAlternatingRowColors(True)
        
        # Enable column sorting and moving
        self.setSortingEnabled(True)
        self.horizontalHeader().setSectionsMovable(True)
        self.horizontalHeader().setSectionsClickable(True)
        self.horizontalHeader().setSortIndicatorShown(True)

        # Connect signals for column resize and move
        self.horizontalHeader().sectionResized.connect(self.on_column_resized)
        self.horizontalHeader().sectionMoved.connect(self.on_column_moved)
        self.horizontalHeader().sortIndicatorChanged.connect(self.on_sort_indicator_changed)

        # Load saved column order, widths, and sort state
        self.load_column_order()
        self.load_column_widths()
        self.load_sort_state()


        # Reload column visibility after all reordering is complete
        self.load_column_visibility()

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        
        # Add transcription actions if a row is selected
        selected_rows = self.selectionModel().selectedRows()
        if selected_rows:
            # Add restart/continue action if any selected task failed, was canceled or skipped
            if any(
                self.transcription(row).status in ["failed", "canceled", "skipped"]
                for row in selected_rows
            ):
                restart_action = menu.addAction(_("Restart Transcription"))
                restart_action.triggered.connect(self.on_restart_transcription_action)
                menu.addSeparator()
            
            rename_action = menu.addAction(_("Rename"))
            rename_action.triggered.connect(self.on_rename_action)
            
            notes_action = menu.addAction(_("Add/Edit Notes"))
            notes_action.triggered.connect(self.on_notes_action)
        
        menu.exec(event.globalPos())

    def save_column_visibility(self):
        self.settings.begin_group(
            Settings.Key.TRANSCRIPTION_TASKS_TABLE_COLUMN_VISIBILITY
        )
        for definition in column_definitions:
            self.settings.settings.setValue(
                definition.id, not self.isColumnHidden(definition.column.value)
            )
        self.settings.end_group()

    def on_column_resized(self, logical_index: int, old_size: int, new_size: int):
        """Handle column resize events"""
        self.save_column_widths()

    def on_column_moved(self, logical_index: int, old_visual_index: int, new_visual_index: int):
        """Handle column move events"""
        self.save_column_order()
        # Refresh visibility after column move to ensure it's maintained
        self.load_column_visibility()

    def on_sort_indicator_changed(self, logical_index: int, order: Qt.SortOrder):
        """Handle sort indicator change events"""
        self.save_sort_state()

    def on_double_click(self, index: QModelIndex):
        """Handle double-click events - trigger notes edit for notes column"""
        if index.column() == Column.NOTES.value:
            self.on_notes_action()

    def save_column_widths(self):
        """Save current column widths to settings"""
        self.settings.begin_group(Settings.Key.TRANSCRIPTION_TASKS_TABLE_COLUMN_WIDTHS)
        for definition in column_definitions:
            # Only save width if column is visible and has a meaningful width
            if not self.isColumnHidden(definition.column.value):
                width = self.columnWidth(definition.column.value)
                if width > 0:  # Only save if there's a meaningful width
                    self.settings.settings.setValue(definition.id, width)
        self.settings.end_group()

    def save_column_order(self):
        """Save current column order to settings"""
        self.settings.begin_group(Settings.Key.TRANSCRIPTION_TASKS_TABLE_COLUMN_ORDER)
        header = self.horizontalHeader()
        for visual_index in range(header.count()):
            logical_index = header.logicalIndex(visual_index)
            # Find the column definition for this logical index
            for definition in column_definitions:
                if definition.column.value == logical_index:
                    self.settings.settings.setValue(definition.id, visual_index)
                    break
        self.settings.end_group()

    def load_column_widths(self):
        """Load saved column widths from settings"""
        self.settings.begin_group(Settings.Key.TRANSCRIPTION_TASKS_TABLE_COLUMN_WIDTHS)
        for definition in column_definitions:
            if definition.width is not None:  # Only load if column has a default width
                saved_width = self.settings.settings.value(definition.id, definition.width)
                if saved_width is not None:
                    self.setColumnWidth(definition.column.value, int(saved_width))
        self.settings.end_group()

    def save_sort_state(self):
        """Save current sort state to settings"""
        self.settings.begin_group(Settings.Key.TRANSCRIPTION_TASKS_TABLE_SORT_STATE)
        header = self.horizontalHeader()
        self.settings.settings.setValue("column", header.sortIndicatorSection())
        self.settings.settings.setValue("order", header.sortIndicatorOrder().value)
        self.settings.end_group()

    def load_sort_state(self):
        """Load saved sort state from settings"""
        self.settings.begin_group(Settings.Key.TRANSCRIPTION_TASKS_TABLE_SORT_STATE)
        column = self.settings.settings.value("column")
        order = self.settings.settings.value("order")
        self.settings.end_group()

        if column is not None and order is not None:
            sort_order = Qt.SortOrder(int(order))
            self.sortByColumn(int(column), sort_order)

    def load_column_visibility(self):
        """Load saved column visibility from settings"""
        self.settings.begin_group(Settings.Key.TRANSCRIPTION_TASKS_TABLE_COLUMN_VISIBILITY)
        for definition in column_definitions:
            visible = True
            if definition.hidden_toggleable:
                value = self.settings.settings.value(definition.id, "true")
                visible = value in {"true", "True", True}
            
            self.setColumnHidden(definition.column.value, not visible)
        self.settings.end_group()
        
        # Force a refresh of the table layout
        self.horizontalHeader().update()
        self.viewport().update()
        self.updateGeometry()

    def load_column_order(self):
        """Load saved column order from settings"""
        self.settings.begin_group(Settings.Key.TRANSCRIPTION_TASKS_TABLE_COLUMN_ORDER)
        
        # Create a mapping of column IDs to their saved visual positions
        column_positions = {}
        for definition in column_definitions:
            saved_position = self.settings.settings.value(definition.id)
            if saved_position is not None:
                column_positions[definition.column.value] = int(saved_position)
        
        self.settings.end_group()
        
        # Apply the saved order
        if column_positions:
            header = self.horizontalHeader()
            for logical_index, visual_position in column_positions.items():
                if 0 <= visual_position < header.count():
                    header.moveSection(header.visualIndex(logical_index), visual_position)
    
    def reset_column_order(self):
        """Reset column order to default"""

        # Reset column widths to defaults
        for definition in column_definitions:
            if definition.width is not None:
                self.setColumnWidth(definition.column.value, definition.width)

        # Show all columns
        for definition in column_definitions:
            self.setColumnHidden(definition.column.value, False)

        # Restore default column order
        header = self.horizontalHeader()
        # Move each section to its default position in order
        # To avoid index shifting, move from left to right
        for target_visual_index, definition in enumerate(column_definitions):
            logical_index = definition.column.value
            current_visual_index = header.visualIndex(logical_index)
            if current_visual_index != target_visual_index:
                header.moveSection(current_visual_index, target_visual_index)

        # Reset sort to default (TIME_QUEUED descending)
        self.sortByColumn(Column.TIME_QUEUED.value, Qt.SortOrder.DescendingOrder)

        # Clear saved settings
        self.settings.begin_group(Settings.Key.TRANSCRIPTION_TASKS_TABLE_COLUMN_ORDER)
        self.settings.settings.remove("")
        self.settings.end_group()

        self.settings.begin_group(Settings.Key.TRANSCRIPTION_TASKS_TABLE_COLUMN_WIDTHS)
        self.settings.settings.remove("")
        self.settings.end_group()

        self.settings.begin_group(Settings.Key.TRANSCRIPTION_TASKS_TABLE_SORT_STATE)
        self.settings.settings.remove("")
        self.settings.end_group()

        # Save the reset state for visibility, widths, and sort
        self.save_column_visibility()
        self.save_column_widths()
        self.save_sort_state()

        # Force a refresh of the table layout
        self.horizontalHeader().update()
        self.viewport().update()
        self.updateGeometry()

    def reload_column_order_from_settings(self):
        """Reload column order, width, and visibility from settings"""

        # --- Load column visibility ---
        self.settings.begin_group(Settings.Key.TRANSCRIPTION_TASKS_TABLE_COLUMN_VISIBILITY)
        visibility_settings = {}
        for definition in column_definitions:
            vis = self.settings.settings.value(definition.id)
            if vis is not None:
                visibility_settings[definition.id] = str(vis).lower() not in ("0", "false", "no")
        self.settings.end_group()

        # --- Load column widths ---
        self.settings.begin_group(Settings.Key.TRANSCRIPTION_TASKS_TABLE_COLUMN_WIDTHS)
        width_settings = {}
        for definition in column_definitions:
            width = self.settings.settings.value(definition.id)
            if width is not None:
                try:
                    width_settings[definition.id] = int(width)
                except Exception:
                    pass
        self.settings.end_group()

        # --- Load column order ---
        self.settings.begin_group(Settings.Key.TRANSCRIPTION_TASKS_TABLE_COLUMN_ORDER)
        order_settings = {}
        for definition in column_definitions:
            pos = self.settings.settings.value(definition.id)
            if pos is not None:
                try:
                    order_settings[definition.column.value] = int(pos)
                except Exception:
                    pass
        self.settings.end_group()

        # --- Apply visibility, widths, and order ---
        header = self.horizontalHeader()

        # First, set visibility and width for each column
        for definition in column_definitions:
            is_visible = visibility_settings.get(definition.id, True)
            width = width_settings.get(definition.id, definition.width)
            self.setColumnHidden(definition.column.value, not is_visible)
            if width is not None:
                self.setColumnWidth(definition.column.value, max(width, 100))

        # Then, apply column order
        # Build a list of (logical_index, visual_position) for ALL columns (including hidden ones)
        all_columns = [
            (definition.column.value, order_settings.get(definition.column.value, idx))
            for idx, definition in enumerate(column_definitions)
        ]
        # Sort by saved visual position
        all_columns.sort(key=lambda x: x[1])

        # Move sections to match the saved order
        for target_visual, (logical_index, _) in enumerate(all_columns):
            current_visual = header.visualIndex(logical_index)
            if current_visual != target_visual:
                header.moveSection(current_visual, target_visual)

    def copy_selected_fields(self):
        selected_text = ""
        for row in self.selectionModel().selectedRows():
            row_index = row.row()
            file_name = self.model().data(self.model().index(row_index, Column.FILE.value))
            url = self.model().data(self.model().index(row_index, Column.URL.value))

            selected_text += f"{file_name}{url}\n"

        selected_text = selected_text.rstrip("\n")
        QApplication.clipboard().setText(selected_text)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        """Override double-click to prevent default behavior when clicking on notes column"""
        index = self.indexAt(event.pos())
        if index.isValid() and index.column() == Column.NOTES.value:
            # Handle our custom double-click action without triggering default behavior
            self.on_double_click(index)
            event.accept()
        else:
            # For other columns, use default behavior
            super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Return:
            self.return_clicked.emit()

        if event.key() == Qt.Key.Key_Delete:
            if self.selectionModel().selectedRows():
                self.delete_requested.emit()
            return

        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy_selected_fields()
            return

        super().keyPressEvent(event)

    def selected_transcriptions(self) -> List[Transcription]:
        selected = self.selectionModel().selectedRows()
        return [self.transcription(row) for row in selected]

    def delete_transcriptions(self, ids: List[UUID]):
        remaining_ids = {str(id) for id in ids}
        removed_ids = []
        model = self.model()
        row = 0
        while remaining_ids:
            if row == model.rowCount():
                # The model loads rows lazily, so a row may not be fetched yet
                if not model.canFetchMore():
                    break
                model.fetchMore()
                continue
            row_id = model.record(row).value("id")
            if row_id in remaining_ids:
                remaining_ids.discard(row_id)
                removed_ids.append(row_id)
                # Removed rows stay in the model until submitAll()
                model.removeRow(row)
            row += 1
        if model.submitAll():
            for id in removed_ids:
                metadata_cache.delete_metadata(id)

    def transcription(self, index: QModelIndex) -> Transcription:
        return Transcription.from_record(self.model().record(index.row()))

    def refresh_all(self):
        self.model().select()

    def refresh_row(self, id: UUID):
        for i in range(self.model().rowCount()):
            record = self.model().record(i)
            if record.value("id") == str(id):
                self.model().selectRow(i)
                return

    @staticmethod
    def format_timedelta(delta: timedelta):
        mm, ss = divmod(delta.seconds, 60)
        result = f"{ss}s"
        if mm == 0:
            return result
        hh, mm = divmod(mm, 60)
        result = f"{mm}m {result}"
        if hh == 0:
            return result
        return f"{hh}h {result}"

    def on_rename_action(self):
        selected_rows = self.selectionModel().selectedRows()
        if not selected_rows:
            return
        
        # Get the first selected transcription
        transcription = self.transcription(selected_rows[0])
        
        # Get current name or fallback to file name
        current_name = transcription.name or (
            transcription.url if transcription.url 
            else os.path.basename(transcription.file) if transcription.file 
            else ""
        )
        
        # Show input dialog
        from PyQt6.QtWidgets import QInputDialog
        new_name, ok = QInputDialog.getText(
            self, 
            _("Rename Transcription"), 
            _("Enter new name:"), 
            text=current_name
        )
        
        if ok and new_name.strip():
            # Update the transcription name
            from uuid import UUID
            self.transcription_service.update_transcription_name(
                UUID(transcription.id), 
                new_name.strip()
            )
            self.refresh_all()

    def on_notes_action(self):
        selected_rows = self.selectionModel().selectedRows()
        if not selected_rows:
            return
        
        # Get the first selected transcription
        transcription = self.transcription(selected_rows[0])
        
        # Show input dialog for notes
        from PyQt6.QtWidgets import QInputDialog
        current_notes = transcription.notes or ""
        new_notes, ok = QInputDialog.getMultiLineText(
            self, 
            _("Notes"),
            _("Enter some relevant notes for this transcription:"),
            text=current_notes
        )
        
        if ok:
            # Update the transcription notes
            from uuid import UUID
            self.transcription_service.update_transcription_notes(
                UUID(transcription.id), 
                new_notes
            )
            self.refresh_all()

    def on_restart_transcription_action(self):
        """Restart the selected failed, canceled or skipped transcriptions"""
        selected = self.selected_transcriptions()
        if not selected:
            return

        # Rows that can't be restarted are left as they are
        restartable = [
            transcription
            for transcription in selected
            if transcription.status in ["failed", "canceled", "skipped"]
        ]
        if not restartable:
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.information(
                self,
                _("Cannot Restart"),
                _("Only failed, canceled, or skipped transcriptions can be restarted.")
            )
            return

        for transcription in restartable:
            try:
                if transcription.model_type != ModelType.GIGAAM.value:
                    self.transcription_service.reset_transcription_for_restart(UUID(transcription.id))
                self._restart_transcription_task(transcription)
            except Exception as e:
                from PyQt6.QtWidgets import QMessageBox
                QMessageBox.warning(
                    self,
                    _("Error"),
                    _("Failed to restart transcription: {}").format(str(e))
                )
        self.refresh_all()
    
    def _restart_transcription_task(self, transcription):
        """Create a new FileTranscriptionTask and add it to the queue worker"""
        from buzz.transcriber.transcriber import (
            FileTranscriptionTask, 
            TranscriptionOptions, 
            FileTranscriptionOptions,
            Task
        )
        from buzz.model_loader import TranscriptionModel
        from buzz.transcriber.transcriber import OutputFormat
        
        # Recreate the transcription options from the database record
        from buzz.model_loader import WhisperModelSize
        
        # Convert string whisper_model_size to enum if it exists
        whisper_model_size = None
        if transcription.whisper_model_size:
            try:
                whisper_model_size = WhisperModelSize(transcription.whisper_model_size)
            except ValueError:
                # If the stored value is invalid, use a default
                whisper_model_size = WhisperModelSize.TINY
        
        transcription_options = TranscriptionOptions(
            language=transcription.language if transcription.language else None,
            task=Task(transcription.task) if transcription.task else Task.TRANSCRIBE,
            model=TranscriptionModel(
                model_type=ModelType(transcription.model_type) if transcription.model_type else ModelType.WHISPER,
                whisper_model_size=whisper_model_size,
                hugging_face_model_id=transcription.hugging_face_model_id
            ),
            # SQLite returns these BOOLEAN columns as 1 or 0
            word_level_timings=transcription.word_level_timings == 1,
            gigaam_short_segments=transcription.gigaam_short_segments == 1,
            extract_speech=transcription.extract_speech == 1,
            initial_prompt="",  # Not stored in database, use default
            openai_access_token="",  # Not stored in database, use default
            enable_llm_translation=False,  # Not stored in database, use default
            llm_prompt="",  # Not stored in database, use default
            llm_model=""  # Not stored in database, use default
        )
        
        # Recreate the file transcription options
        output_formats = set()
        if transcription.export_formats:
            for format_str in transcription.export_formats.split(','):
                try:
                    output_formats.add(OutputFormat(format_str.strip()))
                except ValueError:
                    pass  # Skip invalid formats
        
        file_transcription_options = FileTranscriptionOptions(
            url=transcription.url if transcription.url else None,
            output_formats=output_formats
        )
        
        model_path = self._resolve_restart_model_path(transcription_options.model)
        if model_path is None:
            return

        # Create the new task
        task = FileTranscriptionTask(
            transcription_options=transcription_options,
            file_transcription_options=file_transcription_options,
            model_path=model_path,
            file_path=transcription.file if transcription.file else None,
            url=transcription.url if transcription.url else None,
            output_directory=transcription.output_folder if transcription.output_folder else None,
            source=FileTranscriptionTask.Source(transcription.source) if transcription.source else FileTranscriptionTask.Source.FILE_IMPORT,
            uid=UUID(transcription.id)
        )
        
        # Add the task to the queue worker
        # We need to access the main window's transcriber worker
        # This is a bit of a hack, but it's the cleanest way given the current architecture
        main_window = self.parent()
        while main_window and not hasattr(main_window, 'transcriber_worker'):
            main_window = main_window.parent()
        
        if main_window and hasattr(main_window, 'transcriber_worker'):
            if transcription_options.model.model_type == ModelType.GIGAAM:
                self.transcription_service.reset_transcription_for_restart(task.uid)
            main_window.transcriber_worker.add_task(task)
        else:
            # Fallback: show error if we can't find the transcriber worker
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.warning(
                self, 
                _("Error"), 
                _("Could not restart transcription: transcriber worker not found.")
            )

    def _resolve_restart_model_path(self, model) -> Optional[str]:
        path = model.get_local_model_path()
        if path is not None:
            return path
        if model.model_type == ModelType.GIGAAM:
            return self._download_model_for_restart(model)

        from buzz.model_loader import ModelDownloader
        from PyQt6.QtWidgets import QMessageBox

        ModelDownloader(model=model).run()
        path = model.get_local_model_path()
        if path is None:
            QMessageBox.warning(
                self,
                _("Error"),
                _("Could not restart transcription: model not available and could not be downloaded.")
            )
        return path

    def _download_model_for_restart(self, model) -> Optional[str]:
        from buzz.model_loader import ModelDownloader

        downloader = ModelDownloader(model=model)
        progress = ModelDownloadProgressDialog(model_type=model.model_type, parent=self)
        result = None
        error = None
        active = True

        def on_finished(path: str):
            nonlocal result
            if active:
                result = path
                progress.accept()

        def on_error(message: str):
            nonlocal error
            if active:
                error = message
                progress.reject()

        downloader.signals.finished.connect(on_finished)
        downloader.signals.error.connect(on_error)
        progress.canceled.connect(downloader.cancel)
        QThreadPool.globalInstance().start(downloader)
        try:
            progress.exec()
            if error is not None:
                raise RuntimeError(error)
            return None if progress.wasCanceled() else result
        finally:
            active = False
            downloader.cancel()
            progress.deleteLater()
