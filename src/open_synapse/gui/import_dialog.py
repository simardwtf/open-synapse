"""Dialog queueing read-only Synapse sources for a future import review."""

from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QDialog, QFileDialog, QListWidget, QListWidgetItem, QWidget

from . import theme
from .state import _ImportSourcesState
from .widgets import button, hbox, panel, vbox


class ImportSourcesDialog(QDialog):
    """Queue read-only sources for a future import dry-run review."""

    def __init__(self, parent: QWidget | None) -> None:
        super().__init__(parent)
        self._state = _ImportSourcesState()
        self.setWindowTitle("Import Synapse settings")
        self.setModal(True)
        self.setMinimumWidth(600)
        self.setAccessibleName("Import sources")
        self.setAccessibleDescription("Queue read-only sources for a future dry-run review.")
        layout = vbox(self, margins=(28, 24, 28, 24), spacing=12)
        layout.addWidget(theme.label("Import Synapse settings", "title", self))
        explanation = theme.label(
            "Sources are read-only; no configuration is changed until a future dry-run review. "
            "Choose Synapse export files or a local-data folder to queue for review.",
            "muted",
            self,
            upper=False,
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        layout.addWidget(theme.label("Queued sources", "section", self))
        frame = panel(self)
        frame_layout = vbox(frame, margins=(4, 4, 4, 4))
        self._source_list = QListWidget(frame)
        self._source_list.setObjectName("importSources")
        self._source_list.setAccessibleName("Queued import sources")
        self._source_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._source_list.setMinimumHeight(150)
        self._source_list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self._source_list.itemSelectionChanged.connect(self._update_remove_button)
        frame_layout.addWidget(self._source_list)
        layout.addWidget(frame)
        self._selection_status = theme.label("", "muted", self, upper=False)
        self._selection_status.setWordWrap(True)
        layout.addWidget(self._selection_status)
        actions = hbox(spacing=8)
        actions.addWidget(button("Choose files…", self, name="chooseImportFiles", on_click=self._choose_files))
        actions.addWidget(button("Choose folder…", self, name="chooseImportFolder", on_click=self._choose_folder))
        actions.addStretch()
        self._remove_button = button("Remove selected", self, danger=True, name="removeImportSources", on_click=self._remove_selected_sources)
        actions.addWidget(self._remove_button)
        actions.addWidget(button("Close", self, accent=True, on_click=self.reject))
        layout.addLayout(actions)
        self._render_sources()

    def _choose_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Choose settings files", "", "All files (*)")
        self._add_sources(paths)

    def _choose_folder(self) -> None:
        self._add_sources((QFileDialog.getExistingDirectory(self, "Choose settings folder"),))

    def _add_sources(self, paths: Iterable[object]) -> None:
        self._state = self._state.add(paths)
        self._render_sources()

    def _remove_selected_sources(self) -> None:
        self._state = self._state.remove(item.text() for item in self._source_list.selectedItems())
        self._render_sources()

    def _render_sources(self) -> None:
        self._source_list.clear()
        for source in self._state.sources:
            self._source_list.addItem(QListWidgetItem(source))
        count = len(self._state.sources)
        self._selection_status.setText(
            "No sources queued. Nothing has been imported."
            if count == 0
            else f"{count} source{'s' if count != 1 else ''} queued for a future dry-run review. "
            "Nothing has been imported."
        )
        self._update_remove_button()

    def _update_remove_button(self) -> None:
        self._remove_button.setEnabled(bool(self._source_list.selectedItems()))


__all__ = ["ImportSourcesDialog"]
