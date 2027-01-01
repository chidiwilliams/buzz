import os
import logging
from typing import Tuple, List, Optional, Set
from uuid import UUID

from PyQt6 import QtGui, sip
from PyQt6.QtCore import (
    Qt,
    QThread,
    QThreadPool,
    QModelIndex,
    QTimer,
    pyqtSignal,
    pyqtSlot,
)

from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QMainWindow,
    QMessageBox,
    QFileDialog,
)

from buzz.db.entity.transcription import Transcription
from buzz.db.service.transcription_service import TranscriptionService
from buzz.file_transcriber_queue_worker import FileTranscriberQueueWorker
from buzz.locale import _
from buzz.paths import resolve_document_portal_path
from buzz.plugins.manager import PluginManager
from buzz.plugins.post_processing import FnRunnable
from buzz.settings.settings import APP_NAME, Settings
from buzz.sleep_inhibitor import SleepInhibitor
from buzz.update_checker import UpdateChecker, UpdateInfo
from buzz.widgets.update_dialog import UpdateDialog
from buzz.settings.shortcuts import Shortcuts
from buzz.store.keyring_store import set_password, Key
from buzz.transcriber.transcriber import (
    FileTranscriptionTask,
    TranscriptionOptions,
    FileTranscriptionOptions,
    SUPPORTED_AUDIO_FORMATS,
    SUPPORTED_EXTENSIONS,
    Segment,
)
from buzz.widgets.icon import BUZZ_ICON_PATH
from buzz.widgets.import_url_dialog import ImportURLDialog
from buzz.widgets.main_window_toolbar import MainWindowToolbar
from buzz.widgets.menu_bar import MenuBar
from buzz.widgets.system_tray import SystemTray
from buzz.widgets.preferences_dialog.models.preferences import Preferences
from buzz.widgets.transcriber.file_transcriber_widget import FileTranscriberWidget
from buzz.widgets.transcriber.speaker_identification_options_widget import (
    SpeakerIdentificationOptions,
)
from buzz.widgets.transcription_task_folder_watcher import (
    TranscriptionTaskFolderWatcher,
)
from buzz.widgets.transcription_tasks_table_widget import (
    TranscriptionTasksTableWidget,
)
from buzz.widgets.transcription_viewer.transcription_resizer_widget import (
    TranscriptionResizerWidget,
)
from buzz.widgets.transcription_viewer.transcription_viewer_widget import (
    TranscriptionViewerWidget,
)


def find_media_files_in_folder(folder: str) -> List[str]:
    file_paths = []
    for dirpath, _dirs, filenames in os.walk(folder):
        for filename in sorted(filenames):
            if os.path.splitext(filename)[1].lower() in SUPPORTED_EXTENSIONS:
                file_paths.append(os.path.join(dirpath, filename))
    return file_paths


class MainWindow(QMainWindow):
    table_widget: TranscriptionTasksTableWidget
    transcriptions_updated = pyqtSignal(UUID)

    def __init__(self, transcription_service: TranscriptionService):
        super().__init__(flags=Qt.WindowType.Window)

        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(BUZZ_ICON_PATH))

        self.setAcceptDrops(True)

        self.settings = Settings()
        self.sleep_inhibitor = SleepInhibitor(
            enabled=self.settings.value(
                Settings.Key.PREVENT_SLEEP_WHILE_TRANSCRIBING,
                True,
            )
        )

        self.shortcuts = Shortcuts(settings=self.settings)

        self.quit_on_complete = False
        # Set when the window closes, plugin hooks then run synchronously
        self._quitting = False
        self.pending_quit_task_uids: Set[UUID] = set()
        # Exit status of the app, 1 when a task from the command line was not done
        self.exit_code = 0
        self.transcription_service = transcription_service

        self.plugin_manager = PluginManager(self.transcription_service, self.settings)
        try:
            self.plugin_manager.initialize()
        except Exception as exc:
            logging.error(f"Failed to initialize plugins: {exc}", exc_info=True)

        #update checker
        self._update_info: Optional[UpdateInfo] = None

        self.toolbar = MainWindowToolbar(shortcuts=self.shortcuts, parent=self)
        self.toolbar.new_transcription_action_triggered.connect(
            self.on_new_transcription_action_triggered
        )
        self.toolbar.new_url_transcription_action_triggered.connect(
            self.on_new_url_transcription_action_triggered
        )
        self.toolbar.open_transcript_action_triggered.connect(
            self.open_transcript_viewer
        )
        self.toolbar.clear_history_action_triggered.connect(
            self.on_clear_history_action_triggered
        )
        self.toolbar.stop_transcription_action_triggered.connect(
            self.on_stop_transcription_action_triggered
        )
        self.addToolBar(self.toolbar)
        self.toolbar.update_action_triggered.connect(self.on_update_action_triggered)
        self.setUnifiedTitleAndToolBarOnMac(True)

        self.preferences = self.load_preferences(settings=self.settings)
        self.menu_bar = MenuBar(
            shortcuts=self.shortcuts,
            preferences=self.preferences,
            plugin_manager=self.plugin_manager,
            parent=self,
        )
        self.menu_bar.import_action_triggered.connect(
            self.on_new_transcription_action_triggered
        )
        self.menu_bar.import_url_action_triggered.connect(
            self.on_new_url_transcription_action_triggered
        )
        self.menu_bar.import_folder_action_triggered.connect(
            self.on_import_folder_action_triggered
        )
        self.menu_bar.shortcuts_changed.connect(self.on_shortcuts_changed)
        self.menu_bar.openai_api_key_changed.connect(
            self.on_openai_access_token_changed
        )
        self.menu_bar.preferences_changed.connect(self.on_preferences_changed)
        self.setMenuBar(self.menu_bar)

        self.table_widget = TranscriptionTasksTableWidget(self)
        self.table_widget.transcription_service = self.transcription_service
        self.table_widget.doubleClicked.connect(self.on_table_double_clicked)
        self.table_widget.return_clicked.connect(self.open_transcript_viewer)
        self.table_widget.delete_requested.connect(self.on_clear_history_action_triggered)
        self.table_widget.selectionModel().selectionChanged.connect(
            self.on_table_selection_changed
        )
        self.transcriptions_updated.connect(
            self.on_transcriptions_updated
        )

        self.setCentralWidget(self.table_widget)

        # Start transcriber thread
        self.transcriber_thread = QThread()

        self.transcriber_worker = FileTranscriberQueueWorker()
        self.transcriber_worker.plugin_manager = self.plugin_manager
        self.transcriber_worker.moveToThread(self.transcriber_thread)

        self.transcriber_worker.task_started.connect(self.on_task_started)
        self.transcriber_worker.task_progress.connect(self.on_task_progress)
        self.transcriber_worker.task_download_progress.connect(
            self.on_task_download_progress
        )
        self.transcriber_worker.task_error.connect(self.on_task_error)
        self.transcriber_worker.task_completed.connect(self.on_task_completed)
        self.transcriber_worker.queue_busy_changed.connect(
            self.on_queue_busy_changed,
            Qt.ConnectionType.QueuedConnection,
        )

        self.transcriber_worker.completed.connect(self.transcriber_thread.quit)

        self.transcriber_thread.started.connect(self.transcriber_worker.run)

        self.transcriber_thread.start()

        self.load_geometry()

        self.folder_watcher = TranscriptionTaskFolderWatcher(
            tasks={},
            preferences=self.preferences.folder_watch,
        )
        self.folder_watcher.task_found.connect(self.on_folder_watch_task_found)
        self.folder_watcher.task_settled.connect(self.on_folder_watch_task_settled)
        self.folder_watcher.task_discarded.connect(
            self.on_folder_watch_task_discarded
        )
        # Checked before find_tasks(), which may create the output folder
        self._warn_about_missing_watch_folders(delay_ms=500)
        self.folder_watcher.find_tasks()

        self.transcription_viewer_widget = None

        #Initialize and run update checker
        self._init_update_checker()

        #Offer CUDA installation on Windows if not done before
        self._maybe_show_cuda_prompt()

        self.system_tray = SystemTray(self, self.settings)
        # Quit through the tray controller so close-to-tray does not just hide the window.
        self.menu_bar.quit_action_triggered.connect(lambda: self.system_tray.quit())

    def on_preferences_changed(self, preferences: Preferences):
        self.preferences = preferences
        self.save_preferences(preferences)
        self.system_tray.update_preferences()
        self.sleep_inhibitor.set_enabled(
            self.settings.value(
                Settings.Key.PREVENT_SLEEP_WHILE_TRANSCRIBING,
                True,
            )
        )
        self._warn_about_missing_watch_folders()
        self.folder_watcher.set_preferences(preferences.folder_watch)
        self.folder_watcher.find_tasks()

    @pyqtSlot(bool)
    def on_queue_busy_changed(self, busy: bool):
        self.sleep_inhibitor.set_busy(busy)

    def save_preferences(self, preferences: Preferences):
        self.settings.settings.beginGroup("preferences")
        preferences.save(self.settings.settings)
        self.settings.settings.endGroup()

    def load_preferences(self, settings: Settings):
        settings.settings.beginGroup("preferences")
        preferences = Preferences.load(settings.settings)
        settings.settings.endGroup()
        return preferences

    def dragEnterEvent(self, event):
        # Accept file drag events
        if event.mimeData().hasUrls():
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event):
        file_paths = []
        for url in event.mimeData().urls():
            path = resolve_document_portal_path(url.toLocalFile())
            if os.path.isdir(path):
                file_paths.extend(find_media_files_in_folder(path))
            elif path:
                file_paths.append(path)

        if len(file_paths) == 0:
            event.ignore()
            return

        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
        self.open_file_transcriber_widget(file_paths=file_paths)

    def on_file_transcriber_triggered(
        self,
        options: Tuple[
            TranscriptionOptions,
            FileTranscriptionOptions,
            str,
            SpeakerIdentificationOptions,
        ],
    ):
        (
            transcription_options,
            file_transcription_options,
            model_path,
            speaker_options,
        ) = options
        speaker_task_options = dict(
            identify_speakers=speaker_options.identify_speakers,
            speaker_diarizer=speaker_options.speaker_diarizer,
            speaker_count=speaker_options.speaker_count,
            merge_speaker_sentences=speaker_options.merge_speaker_sentences,
        )

        if file_transcription_options.file_paths is not None:
            for file_path in file_transcription_options.file_paths:
                task = FileTranscriptionTask(
                    transcription_options=transcription_options,
                    file_transcription_options=file_transcription_options,
                    model_path=model_path,
                    file_path=file_path,
                    source=FileTranscriptionTask.Source.FILE_IMPORT,
                    **speaker_task_options,
                )
                self.add_task(task)
        else:
            task = FileTranscriptionTask(
                transcription_options=transcription_options,
                file_transcription_options=file_transcription_options,
                model_path=model_path,
                url=file_transcription_options.url,
                source=FileTranscriptionTask.Source.URL_IMPORT,
                **speaker_task_options,
            )
            self.add_task(task)

    def on_clear_history_action_triggered(self):
        selected_rows = self.table_widget.selectionModel().selectedRows()
        if len(selected_rows) == 0:
            return

        # Queued and running transcriptions can be deleted too. Cancel them
        # along with deleting their rows, or the queue worker still transcribes
        # them and can't save the result.
        selected_transcriptions = [
            self.table_widget.transcription(row) for row in selected_rows
        ]
        selected_transcription_ids = [
            transcription.id_as_uuid for transcription in selected_transcriptions
        ]
        active_transcription_ids = [
            transcription.id_as_uuid
            for transcription in selected_transcriptions
            if transcription.status_as_status
            in (
                FileTranscriptionTask.Status.QUEUED,
                FileTranscriptionTask.Status.IN_PROGRESS,
            )
        ]

        question_box = QMessageBox()
        question_box.setWindowTitle(_("Clear History"))
        question_box.setIcon(QMessageBox.Icon.Question)
        question_box.setText(
            _(
                "Are you sure you want to delete the selected transcription(s)? "
                "This action cannot be undone."
            ),
        )
        question_box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        question_box.button(QMessageBox.StandardButton.Yes).setText(_("Ok"))
        question_box.button(QMessageBox.StandardButton.No).setText(_("Cancel"))

        reply = question_box.exec()

        if reply == QMessageBox.StandardButton.Yes:
            for transcription_id in active_transcription_ids:
                self.transcriber_worker.cancel_task(transcription_id)
            # By id, as the table can refresh while the dialog is open and
            # then the selected row numbers point at other transcriptions
            self.table_widget.delete_transcriptions(selected_transcription_ids)

    def on_stop_transcription_action_triggered(self):
        selected_transcriptions = self.table_widget.selected_transcriptions()
        for transcription in selected_transcriptions:
            transcription_id = transcription.id_as_uuid
            self.transcriber_worker.cancel_task(transcription_id)
            self.transcription_service.update_transcription_as_canceled(
                transcription_id
            )
            self.table_widget.refresh_row(transcription_id)
            self.on_table_selection_changed()

    def on_new_transcription_action_triggered(self):
        last_folder = self.settings.value(Settings.Key.LAST_IMPORT_FOLDER, "")

        (file_paths, __) = QFileDialog.getOpenFileNames(
            self, _("Select audio file"), last_folder, SUPPORTED_AUDIO_FORMATS
        )
        if len(file_paths) == 0:
            return
        file_paths = [resolve_document_portal_path(path) for path in file_paths]

        self.settings.set_value(
            Settings.Key.LAST_IMPORT_FOLDER, os.path.dirname(file_paths[0])
        )

        self.open_file_transcriber_widget(file_paths)

    def on_new_url_transcription_action_triggered(self):
        url = ImportURLDialog.prompt(parent=self)
        if url is not None:
            self.open_file_transcriber_widget(url=url)

    def on_import_folder_action_triggered(self):
        last_folder = self.settings.value(Settings.Key.LAST_IMPORT_FOLDER, "")
        folder = QFileDialog.getExistingDirectory(
            self, _("Select folder"), last_folder
        )
        if not folder:
            return
        folder = resolve_document_portal_path(folder)
        self.settings.set_value(Settings.Key.LAST_IMPORT_FOLDER, folder)
        file_paths = find_media_files_in_folder(folder)
        if not file_paths:
            return
        self.open_file_transcriber_widget(file_paths)

    def open_file_transcriber_widget(
        self, file_paths: Optional[List[str]] = None, url: Optional[str] = None
    ):
        file_transcriber_window = FileTranscriberWidget(
            file_paths=file_paths,
            url=url,
            parent=self,
            flags=Qt.WindowType.Window,
        )
        file_transcriber_window.triggered.connect(self.on_file_transcriber_triggered)
        file_transcriber_window.openai_access_token_changed.connect(
            self.on_openai_access_token_changed
        )
        file_transcriber_window.show()
        file_transcriber_window.raise_()
        file_transcriber_window.activateWindow()

    @staticmethod
    def on_openai_access_token_changed(access_token: str):
        try:
            set_password(Key.OPENAI_API_KEY, access_token)
        except Exception as exc:
            logging.error("Unable to write to keyring: %s", exc)
            QMessageBox.critical(
                None, _("Error"), _("Unable to save OpenAI API key to keyring")
            )

    def open_transcript_viewer(self):
        selected_rows = self.table_widget.selectionModel().selectedRows()
        for selected_row in selected_rows:
            transcription = self.table_widget.transcription(selected_row)
            self.open_transcription_viewer(transcription)

    def on_table_selection_changed(self):
        self.toolbar.set_open_transcript_action_enabled(
            self.should_enable_open_transcript_action()
        )
        self.toolbar.set_stop_transcription_action_enabled(
            self.should_enable_stop_transcription_action()
        )
        self.toolbar.set_clear_history_action_enabled(
            self.should_enable_clear_history_action()
        )

    def should_enable_open_transcript_action(self):
        selected_transcriptions = self.table_widget.selected_transcriptions()
        if len(selected_transcriptions) == 0:
            return False
        return all(
            MainWindow.can_open_transcript(transcription)
            for transcription in selected_transcriptions
        )

    @staticmethod
    def can_open_transcript(transcription: Transcription) -> bool:
        return FileTranscriptionTask.Status(transcription.status) in (
            FileTranscriptionTask.Status.COMPLETED,
            FileTranscriptionTask.Status.SKIPPED,
        )

    def should_enable_stop_transcription_action(self):
        return self.selected_tasks_have_status(
            [
                FileTranscriptionTask.Status.IN_PROGRESS,
                FileTranscriptionTask.Status.QUEUED,
            ]
        )

    def should_enable_clear_history_action(self):
        # Queued and running transcriptions are canceled when deleted
        return len(self.table_widget.selected_transcriptions()) > 0

    def selected_tasks_have_status(self, statuses: List[FileTranscriptionTask.Status]):
        transcriptions = self.table_widget.selected_transcriptions()
        if len(transcriptions) == 0:
            return False

        return all(
            [
                transcription.status_as_status in statuses
                for transcription in transcriptions
            ]
        )

    def on_table_double_clicked(self, index: QModelIndex):
        transcription = self.table_widget.transcription(index)
        if not MainWindow.can_open_transcript(transcription):
            return
        self.open_transcription_viewer(transcription)

    def open_transcription_viewer(self, transcription: Transcription):
        self.transcription_viewer_widget = TranscriptionViewerWidget(
            transcription=transcription,
            transcription_service=self.transcription_service,
            shortcuts=self.shortcuts,
            parent=self,
            flags=Qt.WindowType.Window,
            transcriptions_updated_signal=self.transcriptions_updated,
        )
        # Free the viewer and its media player once closed. Otherwise every
        # closed viewer lingers until exit, holding its decoded audio, and
        # PyQt's cleanup at interpreter exit segfaults on its media player.
        self.transcription_viewer_widget.setAttribute(
            Qt.WidgetAttribute.WA_DeleteOnClose
        )
        self.transcription_viewer_widget.viewer_closed.connect(
            self.on_transcription_viewer_closed
        )
        self.transcription_viewer_widget.show()

    def on_transcription_viewer_closed(self, transcription_id: UUID, modified: bool):
        """Run the plugins' on_viewer_closed hook for the closed transcript."""
        if not self.plugin_manager.has_enabled_post_hooks():
            return
        # Read after the viewer saved its last edit, with the current name and notes
        transcription = self.transcription_service.get_transcription(transcription_id)
        if transcription is None:  # Deleted while the viewer was open
            return

        # While quitting, run synchronously so the work isn't cut short
        if self._quitting:
            self.plugin_manager.run_on_viewer_closed(transcription, modified)
            return
        runnable = FnRunnable(
            lambda: self.plugin_manager.run_on_viewer_closed(transcription, modified)
        )
        # Plugin notes or segments may have changed
        runnable.signals.finished.connect(
            lambda: self.table_widget.refresh_row(transcription_id)
        )
        QThreadPool.globalInstance().start(runnable)

    def add_task(self, task: FileTranscriptionTask):
        self.transcription_service.create_transcription(task)
        self.table_widget.refresh_all()
        self.transcriber_worker.add_task(task)

    def on_folder_watch_task_found(self, task: FileTranscriptionTask):
        # Listed as queued right away; the watcher hands the task to the
        # transcriber only once the file has finished copying.
        self.transcription_service.create_transcription(task)
        self.table_widget.refresh_all()

    def on_folder_watch_task_settled(self, task: FileTranscriptionTask):
        # Skip it if it was stopped or deleted while its file was copying
        if self.transcription_service.is_transcription_queued(task.uid):
            self.transcriber_worker.add_task(task)

    def on_folder_watch_task_discarded(self, task: FileTranscriptionTask):
        self.transcription_service.update_transcription_as_canceled(task.uid)
        self.table_widget.refresh_row(task.uid)

    def on_transcriptions_updated(self):
        self.table_widget.refresh_all()

    def on_task_started(self, task: FileTranscriptionTask):
        self.transcription_service.update_transcription_as_started(task.uid)
        self.table_widget.refresh_row(task.uid)

    def on_task_progress(self, task: FileTranscriptionTask, progress: float):
        self.transcription_service.update_transcription_progress(task.uid, progress)
        self.table_widget.refresh_row(task.uid)

    def on_task_download_progress(
        self, task: FileTranscriptionTask, fraction_downloaded: float
    ):
        # TODO: Save download progress in the database
        pass

    def on_task_completed(self, task: FileTranscriptionTask, segments: List[Segment]):
        # A result already on its way when the transcription was deleted or
        # canceled. Saving it would fail the segments' foreign key of a deleted
        # row, or turn a canceled one into completed.
        if self.transcription_service.is_transcription_deleted_or_canceled(task.uid):
            logging.debug(f"Ignoring result of deleted or canceled task {task.uid}")
            self.delete_metadata_if_transcription_deleted(task)
            self.quit_if_all_tasks_done(task)
            return

        failed = False
        try:
            self.save_completed_task(task, segments)
        except Exception as e:
            self.on_task_save_failed(task, str(e))
            failed = True

        self.quit_if_all_tasks_done(task, failed)

    def save_completed_task(self, task: FileTranscriptionTask, segments: List[Segment]):
        # Handle skipped tasks (e.g. plugin detected file already transcribed)
        if task.status == FileTranscriptionTask.Status.SKIPPED:
            self.transcription_service.update_transcription_as_skipped(task.uid, segments)
            self.table_widget.refresh_row(task.uid)
            return

        # Update file path in database only for URL imports where file is downloaded
        if task.source == FileTranscriptionTask.Source.URL_IMPORT and task.file_path:
            # With speech extraction, file_path is the temporary speech file,
            # which is deleted once the task completes. Keep the downloaded audio.
            audio_path = task.original_file_path or task.file_path
            logging.debug(f"Updating transcription file path: {audio_path}")
            # URL titles are UI metadata and must not be used as working paths.
            basename = os.path.basename(audio_path)
            name = task.display_name or os.path.splitext(basename)[0]
            self.transcription_service.update_transcription_file_and_name(task.uid, audio_path, name)

        # Folder watch moves the source file into the output directory, so the
        # stored path has to follow it for the audio to stay playable.
        if task.source == FileTranscriptionTask.Source.FOLDER_WATCH and task.file_path:
            file_path = task.file_path
            # If the source was deleted, file_path is still the temporary speech file
            if task.transcription_options.extract_speech and task.original_file_path:
                file_path = task.original_file_path
            logging.debug(f"Updating transcription file path: {file_path}")
            self.transcription_service.update_transcription_file_and_name(task.uid, file_path)

        # When plugins are enabled, run the after_transcription / save / on_complete
        # pipeline on a background thread so slow plugin work (e.g. network calls)
        # doesn't freeze the UI. DB writes are marshaled back to the main thread by
        # the plugin manager. When quitting on complete we run synchronously so the
        # work isn't cut short.
        run_async = (
            self.plugin_manager.has_enabled_post_hooks() and not self.quit_on_complete
        )
        if run_async:
            runnable = FnRunnable(
                lambda: self.plugin_manager.process_completed(task, segments)
            )
            runnable.signals.finished.connect(
                lambda: self.table_widget.refresh_row(task.uid)
            )
            # Plugin hook errors are caught inside the plugin manager, so an
            # error here means the result could not be saved
            runnable.signals.error.connect(
                lambda e: self.on_task_save_failed(task, e)
            )
            QThreadPool.globalInstance().start(runnable)
        elif self.plugin_manager.has_enabled_post_hooks():
            self.plugin_manager.process_completed(task, segments)
            self.table_widget.refresh_row(task.uid)
        else:
            self.transcription_service.update_transcription_as_completed(task.uid, segments)
            self.table_widget.refresh_row(task.uid)

    def on_task_save_failed(self, task: FileTranscriptionTask, error: str):
        # The save rolled back, so mark the task failed instead of leaving it
        # in progress forever
        logging.error(f"Failed to save result of task {task.uid}: {error}")
        # Plugins run in the background, the task may have been canceled meanwhile
        if self.transcription_service.is_transcription_deleted_or_canceled(task.uid):
            return
        self.transcription_service.update_transcription_as_failed(task.uid, error)
        self.table_widget.refresh_row(task.uid)

    def quit_if_all_tasks_done(self, task: FileTranscriptionTask, failed: bool = False):
        if not self.quit_on_complete:
            return

        # Not read from the database, as another Buzz marks the unfinished
        # transcriptions of this one as canceled when it starts
        if failed and task.uid in self.pending_quit_task_uids:
            self.exit_code = 1

        self.pending_quit_task_uids.discard(task.uid)
        if len(self.pending_quit_task_uids) > 0:
            return

        self.system_tray.quit()

    def delete_metadata_if_transcription_deleted(self, task: FileTranscriptionTask):
        # The transcriber may save metadata after the transcription was deleted
        if self.transcription_service.is_transcription_deleted(task.uid):
            self.transcription_service.delete_transcription_metadata(task.uid)

    def on_task_error(self, task: FileTranscriptionTask, error: str):
        if not self.transcription_service.is_transcription_deleted_or_canceled(task.uid):
            self.transcription_service.update_transcription_as_failed(task.uid, error)
            self.table_widget.refresh_row(task.uid)
        else:
            self.delete_metadata_if_transcription_deleted(task)

        self.quit_if_all_tasks_done(task, failed=True)

    def on_shortcuts_changed(self):
        self.menu_bar.reset_shortcuts()
        self.toolbar.reset_shortcuts()

    def resizeEvent(self, event):
        self.save_geometry()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self._quitting = True
        if self.pending_quit_task_uids:
            self.exit_code = 1
        self.system_tray.shutdown()
        self.save_geometry()
        self.settings.settings.sync()
        self.sleep_inhibitor.close()

        if self.folder_watcher:
            try:
                self.folder_watcher.task_found.disconnect()
                self.folder_watcher.task_settled.disconnect()
                self.folder_watcher.task_discarded.disconnect()
                if len(self.folder_watcher.directories()) > 0:
                    self.folder_watcher.removePaths(self.folder_watcher.directories())
            except Exception as e:
                logging.warning(f"Error cleaning up folder watcher: {e}")

        try:
            self.transcriber_worker.task_started.disconnect()
            self.transcriber_worker.task_progress.disconnect()
            self.transcriber_worker.task_download_progress.disconnect()
            self.transcriber_worker.task_error.disconnect()
            self.transcriber_worker.task_completed.disconnect()
        except Exception as e:
            logging.warning(f"Error disconnecting signals: {e}")

        self.transcriber_worker.stop()
        self.transcriber_thread.quit()

        if self.transcriber_thread.isRunning():
            if not self.transcriber_thread.wait(10000):
                logging.warning("Transcriber thread did not finish within 10s timeout, terminating")
                self.transcriber_thread.terminate()
                if not self.transcriber_thread.wait(2000):
                    logging.error("Transcriber thread could not be terminated")

        # Several viewers can be open at once, close them all. Delete them right
        # away as the app may exit before their deferred deletion runs, and
        # PyQt's cleanup at interpreter exit segfaults on their media players.
        for viewer in self.findChildren(TranscriptionViewerWidget):
            viewer.close()
            sip.delete(viewer)
        self.transcription_viewer_widget = None

        TranscriptionResizerWidget.stop_running_merges()

        try:
            from buzz.widgets.application import Application
            app = Application.instance()
            if app and hasattr(app, 'close_database'):
                app.close_database()
        except Exception as e:
            logging.warning(f"Error closing database: {e}")

        logging.debug("MainWindow closeEvent completed")

        super().closeEvent(event)

    def save_geometry(self):
        self.settings.begin_group(Settings.Key.MAIN_WINDOW)
        self.settings.settings.setValue("geometry", self.saveGeometry())
        self.settings.end_group()

    def load_geometry(self):
        self.settings.begin_group(Settings.Key.MAIN_WINDOW)
        geometry = self.settings.settings.value("geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        else:
            self.setBaseSize(1240, 600)
            self.resize(1240, 600)
        self.settings.end_group()

    def _init_update_checker(self):
        """Initializes and runs the update checker."""
        self.update_checker = UpdateChecker(settings=self.settings, parent=self)
        self.update_checker.update_available.connect(self._on_update_available)

        # Allow disabling the automatic startup update check (e.g. in tests).
        # An in-flight QNetworkAccessManager request interferes with
        # ``multiprocessing`` spawn on Windows and crashes child transcription
        # processes; tests should also never depend on network availability.
        if os.getenv("BUZZ_DISABLE_UPDATE_CHECK"):
            logging.debug("Startup update check disabled via BUZZ_DISABLE_UPDATE_CHECK")
            return

        # Check for updates on startup
        self.update_checker.check_for_updates()

    def _on_update_available(self, update_info: UpdateInfo):
        """Called when an update is available."""
        self._update_info = update_info
        self.toolbar.set_update_available(True)

    def _maybe_show_cuda_prompt(self):
        """On first launch (Windows/Linux), offer CUDA installation if an NVIDIA GPU is present."""
        from buzz import cuda_manager
        is_nvidia_gpu_present = cuda_manager.is_nvidia_gpu_present()

        logging.debug(f"Nvidia GPU detected: {is_nvidia_gpu_present}")

        if not is_nvidia_gpu_present:
            return
        if not cuda_manager.should_offer_cuda_prompt():
            return
        # Checked before is_cuda_torch_installed(), which imports torch and would
        # otherwise add about a second to every launch after the first.
        if self.settings.value(Settings.Key.CUDA_PROMPT_SHOWN, False):
            return
        # The packaged builds all ship CPU-only torch, so this only ever fires
        # for a pip or source install where the user set up CUDA themselves.
        # Offering them a second, shadowing torch would be worse than useless.
        if cuda_manager.is_cuda_torch_installed():
            logging.debug("CUDA torch already available; not offering the install")
            return
        self.settings.set_value(Settings.Key.CUDA_PROMPT_SHOWN, True)

        from buzz.widgets.cuda_installer_widget import CudaInstallerDialog

        def _show():
            dialog = CudaInstallerDialog(self)
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()

        # Owned by the window, so the timer is destroyed with it. A bare
        # QTimer.singleShot would still fire after the window was deleted,
        # e.g. when it closes within 500 ms.
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(_show)
        timer.start(500)

    def _warn_about_missing_watch_folders(self, delay_ms: int = 0):
        """Show an error if folder watch is enabled but a folder it needs is not
        chosen or doesn't exist."""
        folder_watch = self.preferences.folder_watch
        if not folder_watch.enabled:
            return

        missing_folders = [
            f"{label}: {folder or _('not selected')}"
            for label, folder in (
                (_("Input folder"), folder_watch.input_directory),
                (_("Output folder"), folder_watch.output_directory),
            )
            if not folder or not os.path.isdir(folder)
        ]
        if not missing_folders:
            return

        message = "\n".join(
            [
                _("Folder watch is enabled, but these folders are missing:"),
                "",
                *missing_folders,
            ]
        )
        logging.warning(message)

        def _show():
            message_box = QMessageBox(self)
            message_box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            message_box.setIcon(QMessageBox.Icon.Critical)
            message_box.setWindowTitle(_("Error"))
            # Folder names must not be interpreted as HTML
            message_box.setTextFormat(Qt.TextFormat.PlainText)
            message_box.setText(message)
            message_box.addButton(_("Ok"), QMessageBox.ButtonRole.AcceptRole)
            # Doesn't block, so watching and queued transcriptions go on
            message_box.open()

        # Owned by the window, so it can't fire after the window was deleted
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(_show)
        timer.timeout.connect(timer.deleteLater)
        timer.start(delay_ms)

    def on_update_action_triggered(self):
        """Called when user clicks the update action in toolbar."""
        if self._update_info is None:
            return

        dialog = UpdateDialog(
            update_info=self._update_info,
            parent=self
        )
        dialog.exec()
