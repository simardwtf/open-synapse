"""PROFILES page: profile cards with create/duplicate/rename/delete/activate/export/import."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QInputDialog, QWidget

from ..client import BACKEND_PROFILES, ProfileState, ProfileSummary
from . import theme
from .context import AppContext
from .macros_page import ConfirmButton
from .widgets import Chip, FlowLayout, UnavailableState, button, hbox, panel, transparent, vbox

PROFILE_FILTER = "open-synapse profile (*.osprofile);;All files (*)"


class ProfileCard(QWidget):
    def __init__(self, page: ProfilesPage, profile: ProfileSummary, state: ProfileState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        active = profile.id == state.active_profile_id
        self.setObjectName(f"profileCard:{profile.id}")
        self.setFixedSize(300, 196)
        frame = panel(self)
        if active:
            frame.setStyleSheet(f"QFrame#panel {{ border: 1px solid {theme.GREEN}; background: #161d14; }}")
        outer = vbox(self)
        outer.addWidget(frame)
        layout = vbox(frame, margins=(20, 16, 20, 16), spacing=8)
        top = hbox(spacing=8)
        name = theme.label(profile.name, "title", frame, upper=True)
        name.setObjectName("profileName")
        top.addWidget(name, 1)
        if active:
            top.addWidget(Chip("Active", frame))
        layout.addLayout(top)
        if active:
            layers = ", ".join("Standard" if layer.is_base else layer.name for layer in state.layers)
            details = f"{len(state.bindings)} assignments  ·  layers: {layers}"
        else:
            details = "Activate to view and edit assignments"
        info = theme.label(details, "muted", frame, upper=False)
        info.setWordWrap(True)
        layout.addWidget(info)
        layout.addWidget(theme.label(f"ID  {profile.id}", "small", frame, upper=False))
        layout.addStretch()
        row = hbox(spacing=6)
        if not active:
            row.addWidget(button("Activate", frame, accent=True, name=f"activate:{profile.id}", on_click=lambda: page.activate(profile)))
        row.addWidget(button("Rename", frame, name=f"rename:{profile.id}", on_click=lambda: page.rename(profile)))
        row.addWidget(button("Copy", frame, name=f"duplicate:{profile.id}", on_click=lambda: page.duplicate(profile)))
        layout.addLayout(row)
        row2 = hbox(spacing=6)
        row2.addWidget(button("Export", frame, name=f"export:{profile.id}", on_click=lambda: page.export(profile)))
        delete = ConfirmButton("Delete", lambda: page.delete(profile), frame)
        delete.setObjectName(f"delete:{profile.id}")
        delete.setEnabled(len(state.profiles) > 1)
        row2.addWidget(delete)
        row2.addStretch()
        layout.addLayout(row2)


class ProfilesPage(QWidget):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ctx = ctx
        # Dialog hooks (tests replace these to avoid native dialogs).
        self.ask_text: Callable[[str, str, str], str | None] = self._ask_text
        self.ask_save_path: Callable[[str], str | None] = self._ask_save_path
        self.ask_open_path: Callable[[], str | None] = self._ask_open_path
        self._root = vbox(self, margins=(32, 24, 32, 24), spacing=16)
        self._built: str | None = None
        ctx.profileStateChanged.connect(self._refresh)
        ctx.backendsChanged.connect(self._refresh)
        self._refresh()

    def _clear(self) -> None:
        while self._root.count():
            item = self._root.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()

    def _refresh(self) -> None:
        if not self._ctx.has(BACKEND_PROFILES):
            if self._built != "unavailable":
                self._clear()
                self._root.addWidget(
                    UnavailableState(
                        "Profiles backend not available",
                        "The running open-synapse daemon does not provide profiles yet. "
                        "Update and restart open-synapse.service to manage profiles.",
                        self,
                    )
                )
                self._built = "unavailable"
            return
        if self._built != "ready":
            self._clear()
            header = hbox(spacing=12)
            header.addWidget(theme.label("Profiles", "title", self))
            header.addStretch()
            header.addWidget(button("Import", self, name="importProfile", on_click=self.import_profile))
            header.addWidget(button("New profile", self, accent=True, name="newProfile", on_click=self.create))
            self._root.addLayout(header)
            hint = theme.label(
                "A profile holds every key assignment and layer. Lighting and assignments follow the active profile.",
                "muted",
                self,
                upper=False,
            )
            self._root.addWidget(hint)
            self._cards_host = transparent(self)
            self._cards = FlowLayout(self._cards_host, spacing=16)
            self._root.addWidget(self._cards_host)
            self._root.addStretch()
            self._built = "ready"
        while self._cards.count():
            item = self._cards.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        state = self._ctx.profile_state
        if state is None:
            return
        for profile in state.profiles:
            self._cards.addWidget(ProfileCard(self, profile, state, self._cards_host))
        self._cards_host.updateGeometry()

    # -- dialogs -------------------------------------------------------------

    def _ask_text(self, title: str, label: str, text: str) -> str | None:
        value, accepted = QInputDialog.getText(self, title, label, text=text)
        return value.strip() if accepted and value.strip() else None

    def _ask_save_path(self, suggested: str) -> str | None:
        path, _ = QFileDialog.getSaveFileName(self, "Export profile", str(Path.home() / suggested), PROFILE_FILTER)
        return path or None

    def _ask_open_path(self) -> str | None:
        path, _ = QFileDialog.getOpenFileName(self, "Import profile", str(Path.home()), PROFILE_FILTER)
        return path or None

    # -- actions -------------------------------------------------------------

    def create(self) -> None:
        name = self.ask_text("New profile", "Profile name", "New profile")
        if name:
            self._ctx.call(self._ctx.client.create_profile(name, ""), owner=self, success=f"Created profile '{name}'.")  # type: ignore[attr-defined]

    def duplicate(self, profile: ProfileSummary) -> None:
        name = f"{profile.name} copy"
        self._ctx.call(self._ctx.client.create_profile(name, profile.id), owner=self, success=f"Created '{name}'.")  # type: ignore[attr-defined]

    def rename(self, profile: ProfileSummary) -> None:
        name = self.ask_text("Rename profile", "Profile name", profile.name)
        if name and name != profile.name:
            self._ctx.call(self._ctx.client.rename_profile(profile.id, name), owner=self, success=f"Renamed to '{name}'.")  # type: ignore[attr-defined]

    def delete(self, profile: ProfileSummary) -> None:
        self._ctx.call(self._ctx.client.delete_profile(profile.id), owner=self, success=f"Deleted '{profile.name}'.")  # type: ignore[attr-defined]

    def activate(self, profile: ProfileSummary) -> None:
        self._ctx.call(self._ctx.client.activate_profile(profile.id), owner=self, success=f"'{profile.name}' is now active.")  # type: ignore[attr-defined]

    def export(self, profile: ProfileSummary) -> None:
        def write(document: object) -> None:
            path = self.ask_save_path(f"{profile.name}.osprofile")
            if not path:
                return
            if not path.endswith(".osprofile"):
                path += ".osprofile"
            try:
                Path(path).write_text(str(document), encoding="utf-8")
            except OSError as error:
                self._ctx.toast(f"Could not write {path}: {error.strerror}", "error")
                return
            self._ctx.toast(f"Exported '{profile.name}' to {path}.", "success")

        self._ctx.call(self._ctx.client.export_profile(profile.id), write, owner=self)  # type: ignore[attr-defined]

    def import_profile(self) -> None:
        path = self.ask_open_path()
        if not path:
            return
        try:
            document = Path(path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            self._ctx.toast(f"Could not read {path}: {error}", "error")
            return
        self._ctx.call(self._ctx.client.import_profile(document), owner=self, success=f"Imported {Path(path).name}.")  # type: ignore[attr-defined]


__all__ = ["ProfileCard", "ProfilesPage"]
