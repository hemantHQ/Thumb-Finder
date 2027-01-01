from collections import OrderedDict
from dataclasses import replace
from functools import partial
from pathlib import Path
from threading import Event
import os
import re
import shutil

import requests

from PIL import Image
from PySide6.QtCore import (QEasingCurve, QObject, QPoint, QRect, QRunnable, QSettings,
                            QSize, QStandardPaths, Qt, QThreadPool, QTimer, QUrl, QVariantAnimation, Signal)
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QFormLayout, QFrame, QGraphicsOpacityEffect,
                               QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMainWindow,
                               QListWidget, QListWidgetItem, QMessageBox, QProgressBar, QPushButton,
                               QScrollArea, QSizePolicy, QSlider, QStackedWidget, QTextEdit,
                               QVBoxLayout, QWidget)

from . import BUILD, VERSION
from . import comfy, offline, services, studio, updater
from .youtube import (Channel, LANGUAGES, REGIONS, REPOSITORY, YouTube, distance, signature,
                      thumbnail, thumbnail_from_link, translate_query, video_id)

PATHS = {
    "search": '<circle cx="10.5" cy="10.5" r="5.5"/><path d="m15 15 4 4"/>',
    "create": '<path d="M12 2l2.5 7.5L22 12l-7.5 2.5L12 22l-2.5-7.5L2 12l7.5-2.5z"/>',
    "edit": '<path d="m4 16-1 5 5-1L20 8l-4-4zM13 7l4 4"/>',
    "image": '<rect x="3" y="4" width="18" height="16" rx="3"/><circle cx="9" cy="9" r="1"/><path d="m4 17 5-4 4 3 4-5 4 4"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/>',
    "moon": '<path d="M20.5 14.7A8.7 8.7 0 0 1 9.3 3.5 8.8 8.8 0 1 0 20.5 14.7Z"/>',
    "settings": '<path d="M4 6h16M4 12h16M4 18h16"/><path stroke-width="4" d="M9 6h.1m6 6h.1M8 18h.1"/>',
    "integration": '<path d="M9 3v6m6-6v6M5 9h14v2a7 7 0 0 1-7 7v3m-5-12h10"/>',
    "update": '<path d="M20 8A8.5 8.5 0 0 0 5 6L3 9m0-5v5h5m-4 7a8.5 8.5 0 0 0 15 2l2-3m0 5v-5h-5"/>',
    "save": '<path d="M12 3v12m-4-4 4 4 4-4M4 16v4h16v-4"/>',
    "watch": '<path d="m8 5 11 7-11 7z"/>',
}


def icon(name, color="#9ca3b6", size=24):
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
           f'stroke="{color}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">'
           f'{PATHS[name]}</svg>')
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    return QIcon(pixmap)


def label(text, style=""):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(style)
    return widget


def button(text, callback, style="", glyph=None):
    widget = QPushButton(text)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    widget.setObjectName(style)
    widget.clicked.connect(callback)
    if glyph:
        widget.setProperty("glyph", glyph)
    return widget


def panel(style="surface"):
    widget = QFrame()
    widget.setObjectName(style)
    return widget


def row(*widgets):
    layout = QHBoxLayout()
    layout.setSpacing(8)
    for widget in widgets:
        layout.addWidget(widget)
    return layout


def model_size(megabytes):
    return f"{megabytes / 1000:.2f} GB" if megabytes >= 1000 else f"{megabytes} MB"


def busy_bar():
    bar = QProgressBar()
    bar.setTextVisible(False)
    bar.setFixedHeight(5)
    bar.setRange(0, 0)
    bar.hide()
    return bar


class TaskSignals(QObject):
    done = Signal(object, object)


class Task(QRunnable):
    def __init__(self, action):
        super().__init__()
        self.action = action
        self.signals = TaskSignals()

    def run(self):
        try:
            result = self.action()
        except Exception as error:
            self.signals.done.emit(None, str(error) or type(error).__name__)
        else:
            self.signals.done.emit(result, None)


class Picture(QWidget):
    selected = Signal(object)
    file_dropped = Signal(str)

    def __init__(self, height=130):
        super().__init__()
        self.setMinimumHeight(height)
        self.pixmap = QPixmap()
        self.mask_preview = QImage()
        self.placeholder = "No image"
        self.selectable = False
        self.canvas_color = QColor("#ebe8f3")
        self.text_color = QColor("#625d78")
        self.start = self.end = None
        self.dragging_file = False
        self.loading = panel("surface")
        self.loading.setParent(self)
        self.loading.setMinimumWidth(220)
        self.loading.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        progress = QVBoxLayout(self.loading)
        progress.setContentsMargins(16, 12, 16, 12)
        self.loading_title = label("", "strong")
        self.loading_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        progress.addWidget(self.loading_title)
        self.loading_bar = busy_bar()
        progress.addWidget(self.loading_bar)
        self.loading.hide()

    def show_loading(self, title, percent=None):
        if not title:
            self.loading.hide()
            return
        self.loading_title.setText(title)
        self.loading_bar.setRange(0, 0 if percent is None else 100)
        if percent is not None:
            self.loading_bar.setValue(percent)
        self.loading_bar.show()
        self.loading.adjustSize()
        self.position_loading()
        self.loading.show()
        self.loading.raise_()

    def position_loading(self):
        self.loading.move((self.width() - self.loading.width()) // 2,
                          (self.height() - self.loading.height()) // 2)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.position_loading()

    def set_data(self, data, placeholder=None):
        self.pixmap = QPixmap.fromImage(data) if isinstance(data, QImage) else QPixmap()
        if placeholder is not None:
            self.placeholder = placeholder
        self.update()

    def image_rect(self):
        if self.pixmap.isNull():
            return QRect()
        size = self.pixmap.size().scaled(self.size() - QSize(8, 8), Qt.AspectRatioMode.KeepAspectRatio)
        return QRect(QPoint((self.width() - size.width()) // 2, (self.height() - size.height()) // 2), size)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self.canvas_color)
        painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 9, 9)
        if self.pixmap.isNull():
            painter.setPen(self.text_color)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.placeholder)
        else:
            bounds = self.image_rect()
            painter.drawPixmap(bounds, self.pixmap)
            painter.setClipRect(bounds)
            if not self.mask_preview.isNull():
                painter.drawImage(bounds, self.mask_preview)
        if self.start is not None and self.end is not None:
            painter.setPen(QPen(QColor("#a89cff"), 2, Qt.PenStyle.DashLine))
            painter.setBrush(QColor(145, 122, 255, 48))
            painter.drawRect(QRect(self.start, self.end).normalized())
        if self.dragging_file:
            painter.setPen(QPen(QColor("#a89cff"), 3, Qt.PenStyle.DashLine))
            painter.setBrush(QColor(145, 122, 255, 30))
            painter.drawRoundedRect(self.rect().adjusted(3, 3, -4, -4), 10, 10)

    def dragEnterEvent(self, event):
        paths = self.dropped_image_paths(event.mimeData())
        if paths:
            self.dragging_file = True
            self.update()
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if self.dropped_image_paths(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.dragging_file = False
        self.update()
        event.accept()

    def dropEvent(self, event):
        paths = self.dropped_image_paths(event.mimeData())
        self.dragging_file = False
        self.update()
        if paths:
            self.file_dropped.emit(paths[0])
            event.acceptProposedAction()
        else:
            event.ignore()

    @staticmethod
    def dropped_image_paths(mime):
        supported = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
        return [url.toLocalFile() for url in mime.urls()
                if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in supported]

    def mousePressEvent(self, event):
        point = event.position().toPoint()
        if self.selectable and event.button() == Qt.MouseButton.LeftButton and self.image_rect().contains(point):
            self.start = self.end = point
            self.update()

    def mouseMoveEvent(self, event):
        if self.start is not None:
            bounds = self.image_rect()
            point = event.position().toPoint()
            self.end = QPoint(max(bounds.left(), min(bounds.right(), point.x())),
                              max(bounds.top(), min(bounds.bottom(), point.y())))
            self.update()

    def mouseReleaseEvent(self, event):
        if self.start is None:
            return
        self.mouseMoveEvent(event)
        selection = QRect(self.start, self.end).normalized()
        bounds = self.image_rect()
        self.start = self.end = None
        self.update()
        if selection.width() > 5 and selection.height() > 5:
            points = (selection.topLeft(), selection.bottomRight())
            self.selected.emit(("box", [(float(point.x() - bounds.left()) / bounds.width(),
                                           float(point.y() - bounds.top()) / bounds.height())
                                          for point in points], 0.04))


class ThemeSwitch(QPushButton):
    def __init__(self, dark, callback):
        super().__init__()
        self.setFixedSize(64, 34)
        self.setAccessibleName("Toggle light and dark theme")
        self.setToolTip("Toggle light and dark theme")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.position = float(dark)
        self.animation = QVariantAnimation(self, duration=180)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.valueChanged.connect(self.move_thumb)
        self.clicked.connect(callback)

    def move_thumb(self, value):
        self.position = value
        self.update()

    def animate(self, dark):
        self.animation.stop()
        self.animation.setStartValue(self.position)
        self.animation.setEndValue(float(dark))
        self.animation.start()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dark = self.position >= 0.5
        painter.setPen(QPen(QColor("#41415a" if dark else "#ccc7e2")))
        painter.setBrush(QColor("#252537" if dark else "#e8e4f6"))
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 16, 16)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#6753cf" if dark else "#ffffff"))
        painter.drawEllipse(5 + round(29 * self.position), 5, 24, 24)
        icon("sun", "#b4adcf" if dark else "#5645ad").paint(painter, 10, 10, 14, 14)
        icon("moon", "#ffffff" if dark else "#665d82").paint(painter, 39, 10, 14, 14)


class RequiredUpdateDialog(QDialog):
    def reject(self):
        # Escape and window-manager close requests must not bypass the launch gate.
        return

    def closeEvent(self, event):
        if self.result() == QDialog.DialogCode.Accepted:
            event.accept()
        else:
            event.ignore()


class Window(QMainWindow):
    offline_progress = Signal(str)
    create_progress = Signal(str)

    def __init__(self):
        super().__init__()
        self.settings = QSettings()
        self.dark = self.settings.value("dark", QApplication.styleHints().colorScheme() ==
                                        Qt.ColorScheme.Dark, type=bool)
        self.offline_busy = False
        self.shutting_down = False
        self.restart_request = None
        self.shutdown_dialog = None
        self.auto_busy = False
        self.downloading = False
        self.remove_selections = []
        self.offline_stop = Event()
        self.create_stop = Event()
        data_root = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation))
        self.model_root = data_root / "Models"
        self.create_draft_root = data_root / "Drafts"
        saved_comfy_root = self.settings.value("create/comfy_root", "", type=str)
        self.comfy_root = Path(saved_comfy_root) if saved_comfy_root else None
        self.create_reference_path = ""
        self.create_busy = False
        self.youtube = self.make_youtube()
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(4)
        self.search_pool = QThreadPool(self)
        self.search_pool.setMaxThreadCount(1)
        self.image_pool = QThreadPool(self)
        self.image_pool.setMaxThreadCount(5)
        self.tasks = set()
        self.results = {}
        self.cards = {}
        self.cache = OrderedDict()
        self.cache_bytes = 0
        self.search_generation = 0
        self.searching = False
        self.next_token = None
        self.empty_pages = 0
        self.reference = None
        self.rank = {}
        self.rank_timer = QTimer(self, interval=90, singleShot=True)
        self.rank_timer.timeout.connect(self.arrange_cards)
        self.columns = None
        self.candidates = [studio.Candidate() for _ in "ABC"]
        self.active = 0
        self.preview_revision = [0, 0, 0]
        self.preview_busy = False
        self.preview_dirty = set()
        self.preview_timer = QTimer(self, interval=55, singleShot=True)
        self.preview_timer.timeout.connect(self.update_previews)
        self.setWindowTitle(f"Thumb Finder v{VERSION}")
        app_icon = QIcon(str(Path(__file__).with_name("app_icon.svg")))
        QApplication.instance().setWindowIcon(app_icon)
        self.setWindowIcon(app_icon)
        self.resize(1240, 865)
        self.setMinimumSize(875, 680)

        body = QWidget()
        body.setObjectName("body")
        layout = QHBoxLayout(body)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(16)

        sidebar = panel("sidebar")
        sidebar.setFixedWidth(204)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(14, 16, 14, 14)
        side_layout.setSpacing(12)
        logo = label("")
        logo.setPixmap(app_icon.pixmap(42, 42))
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo.setFixedSize(42, 42)
        name = label("Thumb Finder", "brand")
        brand = row(logo, name)
        brand.setSpacing(8)
        side_layout.addLayout(brand)
        side_layout.addWidget(label(f"VERSION {VERSION}", "sideVersion"))
        side_layout.addSpacing(14)
        self.nav = []
        for index, (title, glyph, action) in enumerate((
            ("Search", "search", partial(self.show_page, 0)),
            ("Create", "create", partial(self.show_page, 1)),
            ("Edit", "edit", partial(self.show_page, 2)),
        )):
            item = button(title, action, "sideTab", glyph)
            item.setCheckable(True)
            item.setMinimumHeight(42)
            side_layout.addWidget(item)
            self.nav.append(item)
        side_layout.addStretch(1)
        self.theme = ThemeSwitch(self.dark, self.toggle_theme)
        theme_row = row(label("Appearance", "muted"), self.theme)
        side_layout.addLayout(theme_row)
        self.update_button = button("Check for updates", self.check_updates, "", "update")
        self.update_button.setToolTip(f"Check GitHub for updates: {REPOSITORY}")
        side_layout.addWidget(label("Thumb Finder by Hemant", "credit"))
        layout.addWidget(sidebar)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(12)
        toolbar = row(label("Movie thumbnail workspace", "muted"))
        toolbar.addStretch()
        self.update_button.setParent(None)
        toolbar.addWidget(self.update_button)
        toolbar.addWidget(button("Integrations", self.open_integrations, "", "integration"))
        toolbar.addWidget(button("Settings", self.open_settings, "", "settings"))
        content_layout.addLayout(toolbar)

        self.pages = QStackedWidget()
        content_layout.addWidget(self.pages, 1)
        self.pages.addWidget(self.build_search())
        self.pages.addWidget(self.build_create())
        self.pages.addWidget(self.build_editor())
        self.footer = label("Ready", "muted")
        footer = row(self.footer)
        self.footer.setMinimumWidth(0)
        self.footer.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        footer.setStretch(0, 1)
        content_layout.addLayout(footer)
        layout.addWidget(content, 1)
        self.setCentralWidget(body)
        self.toast_label = label("", "toast")
        self.toast_label.setParent(body)
        self.toast_label.hide()
        self.offline_progress.connect(self.show_edit_progress, Qt.ConnectionType.QueuedConnection)
        self.create_progress.connect(self.show_create_progress, Qt.ConnectionType.QueuedConnection)
        self.apply_theme()
        self.show_page(0)
        self.sync_editor()

    def make_youtube(self):
        try:
            from ._build_keys import KEYS
        except ImportError:
            KEYS = ("", "")
        saved = self.settings.value("youtube/key1", "", type=str).strip()
        if saved:
            return YouTube((saved,))
        return YouTube(os.environ.get(f"YOUTUBE_API_KEY_{index}", "").strip() or KEYS[index - 1]
                       for index in (1, 2))

    def task(self, action, callback, pool=None):
        if self.shutting_down:
            return
        task = Task(action)
        task.is_search = pool in (self.image_pool, self.search_pool)
        self.tasks.add(task)

        def finished(result, error):
            self.tasks.discard(task)
            if not self.shutting_down:
                callback(result, error)

        task.signals.done.connect(finished, Qt.ConnectionType.QueuedConnection)
        (pool or self.pool).start(task)

    def notice(self, text):
        self.footer.setText(text)

    def toast(self, text):
        self.toast_label.setText(text)
        self.toast_label.adjustSize()
        self.toast_label.resize(max(300, self.toast_label.width() + 32), self.toast_label.height() + 18)
        parent = self.centralWidget()
        self.toast_label.move((parent.width() - self.toast_label.width()) // 2,
                              parent.height() - self.toast_label.height() - 24)
        self.toast_label.show()
        self.toast_label.raise_()
        QTimer.singleShot(2600, self.toast_label.hide)

    def show_page(self, index):
        old = self.pages.currentWidget()
        if old and old.graphicsEffect():
            old.setGraphicsEffect(None)
        self.pages.setCurrentIndex(index)
        for position, item in enumerate(self.nav):
            item.setChecked(position == index)
        widget = self.pages.currentWidget()
        effect = QGraphicsOpacityEffect(widget, opacity=0.82)
        widget.setGraphicsEffect(effect)
        self.fade = QVariantAnimation(effect, duration=145)
        self.fade.setStartValue(0.82)
        self.fade.setEndValue(1.0)
        self.fade.valueChanged.connect(effect.setOpacity)
        self.fade.finished.connect(lambda: widget.setGraphicsEffect(None))
        self.fade.start()

    def toggle_theme(self):
        self.dark = not self.dark
        self.settings.setValue("dark", self.dark)
        self.theme.animate(self.dark)
        self.apply_theme()

    def apply_theme(self):
        bg, surface, sub, border, ink, muted, accent, hover = (
            ("#101723", "#182333", "#111c2b", "#2b394d", "#edf5fc", "#9aabc0", "#55ced5", "#243447")
            if self.dark else
            ("#f3f6fa", "#ffffff", "#f7f9fc", "#dce4ee", "#17233a", "#64758b", "#1685a6", "#e5f2f6")
        )
        self.ink = ink
        self.canvas_color, self.muted = sub, muted
        chevron = Path(__file__).with_name("chevron.svg").as_posix()
        self.setStyleSheet(f"""
            QWidget {{font-size: 13px; color: {ink};}}
            QMainWindow, QWidget#body, QScrollArea, QWidget#scrollBody, QStackedWidget {{ background: {bg}; }}
            QFrame#surface, QFrame#nav, QFrame#sidebar {{background: {surface}; border: 1px solid {border}; border-radius: 16px;}}
            QFrame#toolCard {{background: {sub}; border: 1px solid {border}; border-radius: 12px;}}
            QFrame#picked {{background: {surface}; border: 2px solid {accent}; border-radius: 14px;}}
            QLabel#brand {{font-size: 18px; font-weight: 750;}}
            QLabel#sideVersion {{font-size: 10px; font-weight: 700; letter-spacing: 1px; color: {muted}; margin-left: 50px;}}
            QLabel#hero {{font-size: 31px; font-weight: 750;}}
            QLabel#heading {{font-size: 22px; font-weight: 700;}}
            QLabel#strong {{font-size: 14px; font-weight: 700;}}
            QLabel#muted {{color: {muted};}}
            QLabel#credit {{color: {muted}; font-size: 11px;}}
            QLabel#accent {{color: {accent}; font-weight: 700;}}
            QLabel#toast {{background: {accent}; color: white; font-weight: 700; border-radius: 11px; padding: 8px 16px;}}
            QPushButton, QLineEdit, QComboBox, QTextEdit, QListWidget {{
                background: {sub}; border: 1px solid {border}; border-radius: 8px; padding: 7px 10px;
            }}
            QPushButton:hover, QComboBox:hover {{background: {hover}; }}
            QPushButton:pressed {{border-color: {accent};}}
            QPushButton:disabled {{color: {muted}; background: {sub};}}
            QPushButton#tab {{border-color: transparent; background: transparent; padding: 8px 14px;}}
            QPushButton#tab:hover, QPushButton#tab:checked {{background: {hover}; color: {accent};}}
            QPushButton#sideTab {{text-align: left; border: 0; background: transparent; padding: 10px 12px; font-weight: 650;}}
            QPushButton#sideTab:hover, QPushButton#sideTab:checked {{background: {hover}; color: {accent};}}
            QPushButton:checked {{border-color: {accent}; background: {hover}; color: {accent};}}
            QPushButton#primary {{background: {accent}; color: white; font-weight: 700; border-color: {accent};}}
            QPushButton#primary:hover {{background: {hover}; color: {ink};}}
            QPushButton#primary:disabled {{background: {sub}; color: {muted}; border-color: {border};}}
            QLineEdit:focus, QComboBox:focus, QTextEdit:focus {{border-color: {accent};}}
            QComboBox QAbstractItemView {{background: {surface}; selection-background-color: {accent}; selection-color: white;}}
            QComboBox {{padding-right: 22px;}}
            QComboBox::drop-down {{subcontrol-origin: border; subcontrol-position: center right; width: 24px; border: 0; background: transparent;}}
            QComboBox::down-arrow {{image: url("{chevron}"); width: 16px; height: 16px;}}
            QScrollArea {{border: 0;}}
            QScrollBar:vertical {{background: {sub}; width: 9px; margin: 0;}}
            QScrollBar::handle:vertical {{background: {muted}; border-radius: 4px; min-height: 32px;}}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{height: 0;}}
            QSlider::groove:horizontal {{height: 4px; background: {border}; border-radius: 2px;}}
            QSlider::handle:horizontal {{background: {accent}; width: 13px; margin: -5px 0; border-radius: 6px;}}
            QProgressBar {{background: {border}; border: 0; border-radius: 2px;}}
            QProgressBar::chunk {{background: {accent}; border-radius: 2px;}}
            QToolTip, QDialog, QMessageBox {{background: {surface}; color: {ink};}}
        """)
        for widget in self.findChildren(QPushButton):
            self.decorate(widget)
        for widget in self.findChildren(Picture):
            self.decorate_picture(widget)

    def decorate_picture(self, picture):
        picture.canvas_color = QColor(self.canvas_color)
        picture.text_color = QColor(self.muted)
        picture.update()

    def decorate(self, widget):
        glyph = widget.property("glyph")
        if glyph:
            widget.setIcon(icon(glyph, "#ffffff" if widget.objectName() == "primary" else self.ink))
            widget.setIconSize(QSize(17, 17))

    def build_search(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        hero = panel()
        contents = QVBoxLayout(hero)
        contents.setContentsMargins(22, 16, 22, 16)
        contents.addWidget(label("Find a thumbnail", "hero"))
        intro = label("Search movie videos and open any thumbnail in the editor.", "muted")
        contents.addWidget(intro)
        self.query = QLineEdit()
        self.query.setPlaceholderText("Movie title, actor name or YouTube URL")
        self.query.setClearButtonEnabled(True)
        self.query.returnPressed.connect(self.start_search)
        self.search_button = button("Search", self.start_search, "primary", "search")
        self.genre = QComboBox()
        self.genre.addItems(["Category", "Action", "Comedy", "Drama", "Horror", "Romance", "Thriller", "Western"])
        self.genre.setAccessibleName("Category")
        self.genre.setMinimumWidth(135)
        self.search_market = QComboBox()
        for name, code in REGIONS:
            self.search_market.addItem(name, code)
        self.search_market.setAccessibleName("Search region")
        self.search_market.setToolTip("Filters YouTube results by country availability.")
        self.search_language = QComboBox()
        self.search_source = QComboBox()
        self.search_language.setAccessibleName("Result language")
        self.search_source.setAccessibleName("Translate search query from")
        self.search_source.addItem("As typed", "")
        for name, code in LANGUAGES:
            self.search_language.addItem(name, code)
            self.search_source.addItem(f"From {name}", code)
        self.search_source.setToolTip("Translates the query into the result language using MyMemory.")
        self.search_mode = QComboBox()
        self.search_mode.addItems(["Videos", "Channels"])
        self.search_mode.setAccessibleName("Result type")
        old_argentina = self.settings.value("search/market", 0, type=int) == 1
        prior_source = self.settings.value("search/language", 1, type=int)
        self.search_mode.setCurrentIndex(min(1, max(0, self.settings.value("search/mode", int(old_argentina), type=int))))
        self.search_mode.currentIndexChanged.connect(lambda index: self.settings.setValue("search/mode", index))
        for field, key, fallback in (
            (self.search_market, "region", "AR" if old_argentina else ""),
            (self.search_language, "target", "pt-BR" if old_argentina else "en"),
            (self.search_source, "source", ("", "en", "es")[min(2, max(0, prior_source))] if old_argentina else ""),
        ):
            field.setCurrentIndex(max(0, field.findData(self.settings.value(f"search/{key}", fallback, type=str))))
            field.currentIndexChanged.connect(lambda _, widget=field, setting=key:
                                              self.settings.setValue(f"search/{setting}", widget.currentData()))
        self.reference_button = button("Reference image", self.pick_reference, "", "image")
        self.clear_reference = button("Clear", self.remove_reference)
        self.clear_reference.hide()
        search = row(self.query, self.search_button)
        search.setStretch(0, 1)
        contents.addLayout(search)
        filters = QHBoxLayout()
        filters.setSpacing(8)
        filters.addWidget(self.genre, 1)
        filters.addWidget(self.search_market, 1)
        filters.addWidget(self.search_language, 1)
        filters.addWidget(self.search_source, 1)
        filters.addWidget(self.search_mode, 1)
        filters.addWidget(self.reference_button)
        filters.addWidget(self.clear_reference)
        contents.addLayout(filters)
        layout.addWidget(hero)
        self.results_label = label("Results", "heading")
        self.sort_label = label("By views", "muted")
        self.sort_label.setToolTip("Sorts the fetched results only.")
        self.sort_label.hide()
        heading = row(self.results_label)
        heading.addStretch()
        heading.addWidget(self.sort_label)
        self.back_to_channels = button("Back to channels", self.start_search)
        self.back_to_channels.hide()
        heading.addWidget(self.back_to_channels)
        layout.addLayout(heading)
        self.search_loading = busy_bar()
        layout.addWidget(self.search_loading)
        self.result_scroll = QScrollArea()
        self.result_scroll.setWidgetResizable(True)
        self.result_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.result_scroll.verticalScrollBar().valueChanged.connect(self.check_scroll)
        self.result_body = QWidget(objectName="scrollBody")
        self.result_layout = QVBoxLayout(self.result_body)
        self.result_layout.setContentsMargins(0, 0, 8, 0)
        self.results_grid = QGridLayout()
        self.results_grid.setSpacing(12)
        self.result_layout.addLayout(self.results_grid)
        self.empty = label("Search YouTube for movie thumbnails", "muted")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.result_layout.addWidget(self.empty, 1)
        self.more = button("Load more", self.load_more)
        self.more.hide()
        self.result_layout.addWidget(self.more)
        self.result_layout.addStretch()
        self.result_scroll.setWidget(self.result_body)
        layout.addWidget(self.result_scroll, 1)
        return page

    def build_create(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(label("Create thumbnails", "heading"))
        content = QHBoxLayout()
        content.setSpacing(12)

        controls = panel()
        controls.setMinimumWidth(320)
        left = QVBoxLayout(controls)
        left.setContentsMargins(14, 14, 14, 14)
        left.setSpacing(9)
        left.addWidget(label("Prompt", "strong"))
        self.create_prompt = QTextEdit()
        self.create_prompt.setPlaceholderText(
            "Describe the movie moment, actor expression, lighting, colors, and composition…")
        self.create_prompt.setMinimumHeight(118)
        left.addWidget(self.create_prompt)

        left.addWidget(label("Local model", "strong"))
        self.create_model = QComboBox()
        for title, key, description in comfy.MODELS:
            self.create_model.addItem(title, key)
        self.create_model.currentIndexChanged.connect(self.refresh_create_model)
        left.addWidget(self.create_model)
        self.create_model_note = label("", "muted")
        self.create_model_note.setWordWrap(True)
        left.addWidget(self.create_model_note)
        self.comfy_folder_button = button("Choose ComfyUI folder", self.choose_comfy_folder)
        self.comfy_folder_button.setToolTip("Select a local ComfyUI install. Model downloads stay in its models folder.")
        left.addWidget(self.comfy_folder_button)
        left.addWidget(button("ComfyUI setup guide", lambda: QDesktopServices.openUrl(QUrl(comfy.SETUP_URL))))
        self.create_model_status = label("Choose a ComfyUI folder to set up local models.", "muted")
        self.create_model_status.setWordWrap(True)
        left.addWidget(self.create_model_status)
        model_actions = row()
        self.create_download_button = button("Download model", self.download_create_model, "primary")
        self.create_delete_button = button("Delete model", self.delete_create_model)
        model_actions.addWidget(self.create_download_button, 1)
        model_actions.addWidget(self.create_delete_button)
        left.addLayout(model_actions)

        left.addWidget(label("Reference image", "strong"))
        reference_row = row()
        self.create_reference_button = button("Attach image", self.choose_create_reference, "", "image")
        self.create_reference_clear = button("Remove", self.clear_create_reference)
        self.create_reference_clear.setEnabled(False)
        self.create_reference_name = label("Optional", "muted")
        self.create_reference_name.setWordWrap(True)
        reference_row.addWidget(self.create_reference_button)
        reference_row.addWidget(self.create_reference_clear)
        reference_row.addWidget(self.create_reference_name, 1)
        left.addLayout(reference_row)
        left.addWidget(label("FLUX.2 supports reference guidance. Z Image and SDXL use the reference as an image-to-image starting point.", "muted"))

        settings_row = row(label("Variations", "muted"))
        settings_row.addStretch()
        self.create_count = QComboBox()
        self.create_count.addItem("1 image", 1)
        self.create_count.addItem("3 images", 3)
        settings_row.addWidget(self.create_count)
        left.addLayout(settings_row)
        self.create_generate_button = button("Generate locally", self.generate_create_images, "primary", "create")
        self.create_generate_button.setMinimumHeight(42)
        left.addWidget(self.create_generate_button)
        self.create_status = label("Generation runs on your local ComfyUI install.", "muted")
        self.create_status.setWordWrap(True)
        left.addWidget(self.create_status)
        self.create_busy_bar = busy_bar()
        self.create_busy_bar.hide()
        left.addWidget(self.create_busy_bar)
        left.addStretch(1)
        content.addWidget(controls, 1)

        output = panel()
        right = QVBoxLayout(output)
        right.setContentsMargins(14, 14, 14, 14)
        right.setSpacing(9)
        right.addWidget(label("Preview", "strong"))
        self.create_preview = Picture(290)
        self.create_preview.set_data(None, "Your generated 16:9 thumbnail will appear here")
        right.addWidget(self.create_preview, 1)
        self.create_edit_button = button("Open in Edit", self.edit_create_result, "primary", "edit")
        self.create_edit_button.setEnabled(False)
        right.addWidget(self.create_edit_button)
        right.addWidget(label("Saved queue", "strong"))
        self.create_queue = QListWidget()
        self.create_queue.setMinimumHeight(115)
        self.create_queue.itemClicked.connect(self.preview_queued_draft)
        self.create_queue.itemDoubleClicked.connect(lambda _: self.edit_create_result())
        right.addWidget(self.create_queue)
        content.addWidget(output, 1)
        layout.addLayout(content, 1)
        self.refresh_create_queue()
        self.refresh_create_model()
        return page

    def choose_comfy_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Choose ComfyUI folder",
                                                  str(self.comfy_root) if self.comfy_root else "")
        if not folder:
            return
        root = Path(folder)
        if not (root / "main.py").is_file():
            self.notice("Choose the ComfyUI folder that contains main.py.")
            return
        self.comfy_root = root
        self.settings.setValue("create/comfy_root", str(root))
        self.refresh_create_model()
        self.notice("ComfyUI folder saved. Choose and download a model to continue.")

    def create_model_key(self):
        return str(self.create_model.currentData())

    def refresh_create_model(self, *_):
        if not hasattr(self, "create_model"):
            return
        key = self.create_model_key()
        description = next((detail for _, model_key, detail in comfy.MODELS if model_key == key), "")
        self.create_model_note.setText(description)
        for widget in (self.create_model, self.create_prompt, self.create_count,
                       self.comfy_folder_button, self.create_reference_button):
            widget.setEnabled(not self.create_busy)
        self.create_reference_clear.setEnabled(bool(self.create_reference_path) and not self.create_busy)
        if not self.comfy_root or not self.comfy_root.is_dir():
            self.create_model_status.setText("Choose your local ComfyUI folder. Model downloads will be placed inside it.")
            self.create_download_button.setEnabled(False)
            self.create_delete_button.setEnabled(False)
            self.create_generate_button.setEnabled(not self.create_busy)
            return
        ready = comfy.model_ready(self.comfy_root, key)
        self.create_model_status.setText("Downloaded and ready locally." if ready else "Not downloaded yet.")
        self.create_download_button.setText("Download model" if not ready else "Model downloaded")
        self.create_download_button.setEnabled(not ready and not self.create_busy)
        self.create_delete_button.setEnabled(ready and not self.create_busy)
        self.create_generate_button.setEnabled(not self.create_busy)
        self.comfy_folder_button.setToolTip(str(self.comfy_root))

    def download_create_model(self):
        if not self.comfy_root or not self.comfy_root.is_dir():
            self.choose_comfy_folder()
            return
        key = self.create_model_key()
        self.create_busy = True
        self.create_stop.clear()
        self.create_status.setText("Preparing local model download…")
        self.create_busy_bar.show()
        self.refresh_create_model()
        self.task(lambda: comfy.install_model(self.comfy_root, key, self.create_progress.emit,
                                              self.create_stop), self.create_model_ready)

    def delete_create_model(self):
        key = self.create_model_key()
        title = next((name for name, model_key, _ in comfy.MODELS if model_key == key), "model")
        answer = QMessageBox.question(self, f"Delete {title}?",
                                      "This removes this model's private weight file from the ComfyUI folder. Shared files stay installed.",
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                      QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            comfy.delete_model(self.comfy_root, key)
        except OSError as error:
            self.notice(f"Could not delete the model: {error}")
        else:
            self.refresh_create_model()
            self.notice(f"Deleted {title}.")

    def create_model_ready(self, result, error):
        self.create_busy = False
        self.create_busy_bar.hide()
        self.refresh_create_model()
        if error:
            self.create_status.setText(error)
            self.notice(error)
        else:
            self.create_status.setText("Model downloaded. It is ready for local generation.")
            self.notice("Local model ready.")

    def choose_create_reference(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choose a reference image", "",
                                              "Images (*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff)")
        if not path:
            return
        try:
            studio.open_image(Path(path).read_bytes())
        except (OSError, ValueError):
            self.notice("That file could not be opened as an image.")
            return
        self.create_reference_path = path
        self.create_reference_name.setText(Path(path).name)
        self.create_reference_clear.setEnabled(True)

    def clear_create_reference(self):
        self.create_reference_path = ""
        self.create_reference_name.setText("Optional")
        self.create_reference_clear.setEnabled(False)

    def generate_create_images(self):
        if self.create_busy:
            return
        prompt = self.create_prompt.toPlainText().strip()
        if not prompt:
            self.create_status.setText("Write a prompt first.")
            return
        if len(prompt) > 4000:
            self.create_status.setText("Keep the prompt under 4,000 characters.")
            return
        if not self.comfy_root or not self.comfy_root.is_dir():
            self.choose_comfy_folder()
            if not self.comfy_root or not self.comfy_root.is_dir():
                return
        key = self.create_model_key()
        if not comfy.model_ready(self.comfy_root, key):
            title = next((name for name, model_key, _ in comfy.MODELS if model_key == key), "model")
            answer = QMessageBox.question(
                self, f"Download {title}?",
                f"This local model needs a large download. Continue?\n\n{self.create_model_note.text()}",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Yes)
            if answer != QMessageBox.StandardButton.Yes:
                return
        root = self.comfy_root
        reference = self.create_reference_path
        count = int(self.create_count.currentData())
        server = comfy.DEFAULT_SERVER
        self.create_busy = True
        self.create_stop.clear()
        self.create_status.setText("Starting the local image engine…")
        self.create_busy_bar.show()
        self.refresh_create_model()

        def generate():
            comfy.install_model(root, key, self.create_progress.emit, self.create_stop)
            client = comfy.ComfyUI(server, self.create_stop, requests.Session(), root)
            references = [("visual reference", reference)] if reference else []
            images = client.generate(prompt, references, count, key, self.create_progress.emit)
            if not images:
                raise ValueError("No image was generated. Retry the local job.")
            paths = []
            for data in images:
                folder = services.save_draft(self.create_draft_root, prompt, None, 0, data)
                paths.append(folder / "1.png")
            return paths

        self.task(generate, self.create_generation_ready)

    def show_create_progress(self, text):
        if self.create_busy:
            self.create_status.setText(text)

    def create_generation_ready(self, paths, error):
        self.create_busy = False
        self.create_busy_bar.hide()
        self.refresh_create_model()
        if error:
            self.create_status.setText(error)
            self.notice(error)
            return
        self.create_status.setText(f"Generated {len(paths)} local image{'s' if len(paths) != 1 else ''}. Saved in your queue.")
        for path in paths:
            self.add_create_queue_item(path)
        if paths:
            self.set_create_preview(paths[0])
        self.notice("Local image generation complete.")

    def refresh_create_queue(self):
        if not hasattr(self, "create_queue"):
            return
        self.create_queue.clear()
        for folder, prompt, count in services.batches(self.create_draft_root):
            for index in range(count):
                self.add_create_queue_item(folder / f"{index + 1}.png", prompt)

    def add_create_queue_item(self, path, prompt=""):
        if not hasattr(self, "create_queue"):
            return
        name = f"{Path(path).parent.name} · {prompt[:48]}" if prompt else Path(path).parent.name
        item = QListWidgetItem(name)
        item.setData(Qt.ItemDataRole.UserRole, str(path))
        item.setToolTip(prompt or str(path))
        self.create_queue.insertItem(0, item)

    def preview_queued_draft(self, item):
        path = Path(item.data(Qt.ItemDataRole.UserRole))
        try:
            data = path.read_bytes()
            studio.open_image(data)
        except (OSError, ValueError):
            self.create_status.setText("This saved draft could not be opened.")
            return
        self.create_active_path = str(path)
        self.create_preview.set_data(QImage.fromData(data))
        self.create_edit_button.setEnabled(True)

    def set_create_preview(self, path):
        path = Path(path)
        try:
            data = path.read_bytes()
            studio.open_image(data)
        except (OSError, ValueError):
            self.create_status.setText("The generated draft was saved but its preview could not be opened.")
            return
        self.create_active_path = str(path)
        self.create_preview.set_data(QImage.fromData(data))
        self.create_edit_button.setEnabled(True)
        for index in range(self.create_queue.count()):
            item = self.create_queue.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == str(path):
                self.create_queue.setCurrentItem(item)
                break

    def edit_create_result(self):
        path = getattr(self, "create_active_path", "")
        if not path or not Path(path).is_file():
            self.create_status.setText("Choose a saved draft first.")
            return
        data = Path(path).read_bytes()
        self.install_source(0, data, Path(path).name)
        self.show_page(2)
    def start_search(self):
        query = self.query.text().strip()
        direct = video_id(query)
        if ("://" in query or query.lower().startswith(("youtu.be/", "youtube.com/", "www.youtube.com/"))) and not direct:
            self.notice("Enter a valid YouTube video URL.")
            return
        if not self.youtube.keys:
            self.notice("Add a YouTube Data API key in Settings to search.")
            return
        genre = self.genre.currentText() if self.genre.currentIndex() else ""
        if not query and self.reference is None and not genre:
            self.notice("Enter a movie or actor name, paste a YouTube URL, or add a reference image.")
            return
        region = self.search_market.currentData()
        target = self.search_language.currentData()
        source = self.search_source.currentData() if not direct else ""
        channels = self.search_mode.currentIndex() == 1 and not direct
        self.begin_search(query, genre, region, target, source, channels)

    def start_popular(self, channel):
        self.begin_search("", "", self.search_region, self.search_target, "", False, channel)

    def begin_search(self, query, genre, region, target, source, channels, channel=None):
        self.search_generation += 1
        self.search_pool.clear()
        self.image_pool.clear()
        self.tasks = {task for task in self.tasks if not task.is_search}
        for card in self.cards.values():
            self.results_grid.removeWidget(card)
            card.hide()
            card.deleteLater()
        self.cards.clear()
        self.results.clear()
        self.rank.clear()
        self.next_token = None
        self.empty_pages = 0
        self.search_args = (query, genre, source)
        if channel is None:
            self.query.setToolTip("")
        self.search_region, self.search_target = region, target
        self.channel_results = channels
        self.active_channel = channel
        self.active_reference = self.reference if not (channels or channel) else None
        self.sort_label.setText("By total channel views" if channels else
                                "By visual similarity" if self.active_reference else "By views")
        self.sort_label.hide()
        self.back_to_channels.setVisible(channel is not None)
        self.results_label.setText(self.search_title())
        self.fetch_page(None)

    def search_title(self):
        if self.active_channel:
            return f"Popular · {self.active_channel.title[:36]}"
        return "Channels" if self.channel_results else "Results"

    def fetch_page(self, token):
        self.searching = True
        self.search_loading.show()
        self.more.hide()
        self.empty.setVisible(not self.results)
        self.empty.setText("Searching YouTube…")
        generation = self.search_generation
        client = self.youtube
        query, genre, source = self.search_args
        region, target, channels = self.search_region, self.search_target, self.channel_results
        channel_id = self.active_channel.id if self.active_channel else ""

        def fetch():
            resolved = translate_query(query, source, target) if source else query
            videos, next_token = client.page(resolved, 40, genre, token=token, region=region, language=target,
                                            channel_id=channel_id, popular=channels)
            return client.channels(videos) if channels else videos, next_token, resolved

        self.task(fetch, partial(self.page_ready, generation, token), self.search_pool)

    def page_ready(self, generation, token, result, error):
        if generation != self.search_generation:
            return
        self.search_loading.hide()
        self.searching = False
        if error:
            if "configured YouTube keys have exhausted their quota" in error:
                replacement, accepted = QInputDialog.getText(
                    self, "YouTube API quota reached",
                    "Your current key has reached its daily limit. Enter another YouTube API key to continue.",
                    QLineEdit.EchoMode.Password,
                )
                replacement = replacement.strip()
                if accepted and replacement:
                    self.settings.setValue("youtube/key1", replacement)
                    self.settings.remove("youtube/key2")
                    self.youtube = YouTube((replacement,))
                    self.notice("Retrying with the replacement YouTube key…")
                    self.fetch_page(token)
                    return
            self.next_token = token
            self.more.setVisible(bool(token))
            self.empty.setText(error)
            self.notice(error)
            return
        videos, next_token, resolved = result
        _, genre, source = self.search_args
        if source:
            self.search_args = (resolved, genre, "")
            self.query.setToolTip(f"Search query: {resolved}" if resolved else "")
        self.next_token = next_token if next_token != token else None
        previous = len(self.results)
        for video in videos:
            if video.id in self.results:
                continue
            self.results[video.id] = video
            self.add_card(video, generation)
        self.arrange_cards()
        count = len(self.results)
        self.sort_label.setVisible(bool(count))
        self.results_label.setText(f"{self.search_title()}  ·  {count:,}")
        self.empty.setVisible(not count)
        self.empty.setText("No matching channels in the fetched results" if self.channel_results else
                           "No matching videos in the fetched results")
        self.more.setVisible(bool(self.next_token))
        self.notice(f"Search query: {resolved}" if source and resolved else
                    f"{count:,} fetched result{'s' if count != 1 else ''}")
        if count == previous and self.next_token and self.empty_pages < 2:
            self.empty_pages += 1
            QTimer.singleShot(0, self.load_more)

    def check_scroll(self, value):
        limit = self.result_scroll.verticalScrollBar().maximum()
        if limit > 0 and value >= limit - 120:
            self.load_more()

    def load_more(self):
        if not self.searching and self.next_token:
            self.fetch_page(self.next_token)

    def pick_reference(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choose reference image", "", "Images (*.jpg *.jpeg *.png *.webp *.bmp)")
        if path:
            self.reference_button.setEnabled(False)
            self.task(lambda: signature(Path(path).read_bytes()), partial(self.reference_ready, path))

    def reference_ready(self, path, data, error):
        self.reference_button.setEnabled(True)
        if error:
            self.notice(error)
            return
        self.reference = data
        self.reference_button.setText(Path(path).name[:24])
        self.clear_reference.show()
        self.notice("Reference ready. Search to rank fetched thumbnails by visual similarity.")

    def remove_reference(self):
        self.reference = None
        self.reference_button.setText("Reference image")
        self.clear_reference.hide()
        self.notice("Reference cleared for the next search.")

    def add_card(self, video, generation):
        card = panel()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(10, 10, 10, 10)
        image = Picture(136)
        self.decorate_picture(image)
        image.setFixedHeight(136)
        image.set_data(None, "Loading thumbnail…")
        layout.addWidget(image)
        title = label(video.title, "strong")
        title.setWordWrap(True)
        title.setMinimumHeight(35)
        title.setToolTip(video.title)
        layout.addWidget(title)
        if not isinstance(video, Channel):
            caption = label(f"{video.channel}  ·  {video.date}", "muted")
            caption.setWordWrap(True)
            layout.addWidget(caption)
        layout.addWidget(label(f"{video.views:,} total views" if isinstance(video, Channel) else
                               f"{video.views:,} views", "muted"))
        layout.addStretch()
        if isinstance(video, Channel):
            actions = row(button("Popular videos", partial(self.start_popular, video), "primary", "watch"),
                          button("Open channel", lambda: QDesktopServices.openUrl(QUrl(video.url))))
        else:
            actions = row(button("Download", partial(self.video_action, video, False), "", "save"),
                          button("Edit", partial(self.video_action, video, True), "primary", "edit"))
        for index in range(actions.count()):
            self.decorate(actions.itemAt(index).widget())
        layout.addLayout(actions)
        self.cards[video.id] = card
        reference = self.active_reference

        def load():
            data = thumbnail(video, preview=True)
            return QImage.fromData(data), distance(reference, signature(data)) if reference else 0

        self.task(load, partial(self.card_ready, generation, video.id, image), self.image_pool)

    def card_ready(self, generation, key, image, result, error):
        if generation != self.search_generation:
            return
        if error:
            image.set_data(None, "Thumbnail unavailable")
            return
        pixmap, rank = result
        image.set_data(pixmap)
        if self.active_reference:
            self.rank[key] = rank
            if not self.rank_timer.isActive():
                self.rank_timer.start()

    def arrange_cards(self):
        columns = 3 if self.width() >= 1050 else 2
        self.columns = columns
        ordered = sorted(self.results.values(), key=lambda video: (self.rank.get(video.id, 2), -video.views))
        for card in self.cards.values():
            self.results_grid.removeWidget(card)
        for index, video in enumerate(ordered):
            self.results_grid.addWidget(self.cards[video.id], index // columns, index % columns)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "results_grid") and self.results and self.columns != (3 if self.width() >= 1050 else 2):
            self.arrange_cards()

    def video_action(self, video, to_editor):
        slot = 0
        expected = self.candidates[slot]
        self.notice("Downloading best available source…")
        cached = self.cache.get(video.id)
        if cached:
            self.cache.move_to_end(video.id)
            self.video_ready(video, to_editor, slot, expected, cached, None)
        else:
            self.task(partial(thumbnail, video), partial(self.video_ready, video, to_editor, slot, expected))

    def video_ready(self, video, to_editor, slot, expected, data, error):
        if error:
            self.notice(error)
            return
        if video.id not in self.cache:
            self.cache[video.id] = data
            self.cache_bytes += len(data)
            while self.cache_bytes > 32 * 1024 * 1024:
                _, discarded = self.cache.popitem(last=False)
                self.cache_bytes -= len(discarded)
        if to_editor:
            if self.candidates[slot] is not expected:
                self.notice("The thumbnail changed during download. Open it again to edit it.")
                return
            self.install_source(slot, data, video.title)
            self.show_page(2)
            return
        image = QImage.fromData(data)
        extension = ".png" if data.startswith(b"\x89PNG") else ".webp" if data.startswith(b"RIFF") else ".jpg"
        path, _ = QFileDialog.getSaveFileName(self, "Save original thumbnail", video.id + extension,
                                              f"Original thumbnail (*{extension})")
        if path:
            self.task(lambda: Path(path).write_bytes(data), lambda _, err: self.notice(
                err or f"Saved source · {image.width()} × {image.height()}"))

    def build_editor(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        heading = row(label("Edit thumbnail", "heading"))
        heading.addStretch()
        heading.addWidget(button("Open image", partial(self.load_source, 0), "", "image"))
        heading.addWidget(button("Import link", self.import_link, "", "watch"))
        self.download_button = button("Download thumbnail", self.download_candidate, "primary", "save")
        self.download_button.setToolTip("Save this edited thumbnail as a JPG.")
        heading.addWidget(self.download_button)
        layout.addLayout(heading)

        content = QHBoxLayout()
        content.setSpacing(14)
        left = panel()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(16, 14, 16, 14)
        left_layout.setSpacing(10)
        self.active_label = label("Choose an image from Search or open a file.", "strong")
        self.active_label.setWordWrap(True)
        left_layout.addWidget(self.active_label)
        self.preview = Picture(300)
        self.preview.setAcceptDrops(True)
        self.preview.set_data(None, "Drop an image here or use Open image")
        self.preview.selected.connect(self.remove_region)
        self.preview.file_dropped.connect(self.load_dropped_image)
        left_layout.addWidget(self.preview, 1)
        self.before = QCheckBox("Show original")
        self.before.toggled.connect(self.before_toggled)
        left_layout.addWidget(self.before)
        content.addWidget(left, 3)

        right = panel()
        right.setMinimumWidth(330)
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(12, 12, 12, 12)
        right_layout.setSpacing(8)
        tools_heading = label("Edit tools", "heading")
        tools_heading.setFixedHeight(32)
        right_layout.addWidget(tools_heading)

        correction_card = panel("toolCard")
        correction_layout = QVBoxLayout(correction_card)
        correction_layout.setContentsMargins(11, 10, 11, 10)
        correction_layout.setSpacing(7)
        correction_layout.addWidget(label("Image Correction", "strong"))
        self.auto_button = button("Auto Adjust", self.auto_adjust, "", "sun")
        self.auto_button.setMinimumHeight(37)
        correction_layout.addWidget(self.auto_button)
        self.manual_adjust_button = button("Manual Adjust", self.toggle_manual_adjust)
        self.manual_adjust_button.setCheckable(True)
        self.manual_adjust_button.setMinimumHeight(34)
        correction_layout.addWidget(self.manual_adjust_button)

        self.manual_scroll = QScrollArea()
        self.manual_scroll.setWidgetResizable(True)
        self.manual_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.manual_scroll.setMaximumHeight(245)
        controls = QWidget(objectName="scrollBody")
        self.form = QFormLayout(controls)
        self.form.setContentsMargins(8, 8, 8, 8)
        self.control_fields = {}
        for name, low, high in (("Crop horizontal", 0, 100), ("Crop vertical", 0, 100),
                                ("Crop zoom", 100, 220), *((name, -100, 100) for name in studio.ADJUSTMENTS),
                                ("JPEG quality", 70, 100)):
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(low, high)
            value = label("", "muted")
            value.setFixedWidth(30)
            slider.valueChanged.connect(partial(self.slider_change, name))
            slider.sliderReleased.connect(self.commit)
            self.control_fields[name] = (slider, value)
            track = row(slider, value)
            track.setStretch(0, 1)
            self.form.addRow(name, track)
        self.overlay = QLineEdit(placeholderText="Optional title")
        self.overlay.setMaxLength(70)
        self.overlay.textChanged.connect(self.overlay_change)
        self.overlay.editingFinished.connect(self.commit)
        self.form.addRow("Text overlay", self.overlay)
        self.manual_scroll.setWidget(controls)
        self.manual_scroll.hide()
        correction_layout.addWidget(self.manual_scroll)
        right_layout.addWidget(correction_card)

        enhancer_card = panel("toolCard")
        enhancer_layout = QVBoxLayout(enhancer_card)
        enhancer_layout.setContentsMargins(11, 10, 11, 10)
        enhancer_layout.setSpacing(7)
        enhancer_layout.addWidget(label("Image Enhancer", "strong"))
        resolution_row = QHBoxLayout()
        resolution_row.setSpacing(7)
        self.enhance_size = "4k"
        self.enhance_4k = button("4K", partial(self.choose_enhance_size, "4k"))
        self.enhance_8k = button("8K", partial(self.choose_enhance_size, "8k"))
        for choice in (self.enhance_4k, self.enhance_8k):
            choice.setCheckable(True)
            choice.setMinimumHeight(34)
            choice.setMinimumWidth(64)
            resolution_row.addWidget(choice, 1)
        self.enhance_4k.setChecked(True)
        enhancer_layout.addLayout(resolution_row)
        intensity_title = row(label("AI intensity", "muted"))
        intensity_title.addStretch()
        self.intensity_value = label("80%", "muted")
        intensity_title.addWidget(self.intensity_value)
        enhancer_layout.addLayout(intensity_title)
        intensity_row = row(label("Subtle", "muted"))
        self.enhance_intensity = QSlider(Qt.Orientation.Horizontal)
        self.enhance_intensity.setRange(0, 100)
        self.enhance_intensity.setValue(80)
        self.enhance_intensity.setAccessibleName("Image enhancer AI intensity")
        self.enhance_intensity.valueChanged.connect(self.update_intensity_label)
        intensity_row.addWidget(self.enhance_intensity, 1)
        intensity_row.addWidget(label("Strong", "muted"))
        enhancer_layout.addLayout(intensity_row)
        self.enhance_button = button("Enhance image", self.enhance, "primary", "image")
        self.enhance_button.setMinimumHeight(39)
        self.enhance_button.setToolTip(
            "Find faces and add detail with SwinIR x4, then export at 4K or 8K. "
            "Face detection does not identify people.")
        enhancer_layout.addWidget(self.enhance_button)
        self.border_button = button("Remove black borders", self.extend_borders, "", "image")
        self.border_button.setToolTip("Detect solid black edge bars and rebuild those areas with the inpainting model.")
        enhancer_layout.addWidget(self.border_button)
        right_layout.addWidget(enhancer_card)

        remover_card = panel("toolCard")
        remover_layout = QVBoxLayout(remover_card)
        remover_layout.setContentsMargins(11, 10, 11, 10)
        remover_layout.setSpacing(7)
        remover_layout.addWidget(label("Text Remover", "strong"))
        self.remove_button = button("Select text area", self.toggle_remove, "", "edit")
        self.remove_button.setCheckable(True)
        self.remove_button.setMinimumHeight(37)
        remover_layout.addWidget(self.remove_button)
        self.remove_hint = label("Drag a rectangle around the text.", "muted")
        self.remove_hint.setWordWrap(True)
        self.remove_hint.hide()
        remover_layout.addWidget(self.remove_hint)
        self.remove_actions = QWidget()
        selection_buttons = QHBoxLayout(self.remove_actions)
        selection_buttons.setContentsMargins(0, 0, 0, 0)
        self.apply_remove = button("Remove", self.apply_selection, "primary")
        self.undo_mark = button("Undo mark", self.undo_selection)
        self.clear_marks = button("Clear", self.clear_selection)
        for widget in (self.apply_remove, self.undo_mark, self.clear_marks):
            selection_buttons.addWidget(widget)
        self.remove_actions.hide()
        remover_layout.addWidget(self.remove_actions)
        right_layout.addWidget(remover_card)

        history = row(button("Undo", partial(self.history, True)),
                      button("Redo", partial(self.history, False)),
                      button("Reset", self.reset))
        self.undo_button, self.redo_button, self.reset_button = (
            history.itemAt(index).widget() for index in range(3)
        )
        right_layout.addLayout(history)
        content.addWidget(right, 2)
        layout.addLayout(content, 1)
        return page
    def load_source(self, slot):
        path, _ = QFileDialog.getOpenFileName(self, "Open thumbnail image", "",
                                              "Images (*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff)")
        if path:
            self.load_path(slot, path)

    def load_dropped_image(self, path):
        self.load_path(self.active, path)

    def load_path(self, slot, path):
        path = Path(path)
        if not path.is_file():
            self.notice("That image file could not be found.")
            return
        expected = self.candidates[slot]

        def load():
            data = path.read_bytes()
            studio.open_image(data)
            return data

        self.notice("Loading image…")
        self.task(load, partial(self.local_ready, slot, expected, path.name))

    def import_link(self):
        value, accepted = QInputDialog.getText(self, "Import YouTube thumbnail", "YouTube video link")
        if not accepted:
            return
        value = value.strip()
        if not video_id(value):
            self.notice("Paste a valid YouTube video link.")
            return
        slot = self.active
        expected = self.candidates[slot]
        self.notice("Importing the highest available YouTube thumbnail…")
        self.task(lambda: thumbnail_from_link(value),
                  partial(self.local_ready, slot, expected, f"YouTube {video_id(value)}"))

    def local_ready(self, slot, expected, filename, data, error):
        if error:
            self.notice(error)
        elif self.candidates[slot] is expected:
            self.install_source(slot, data, filename)
        else:
            self.notice("The thumbnail changed while loading. Choose the image again.")

    def install_source(self, slot, data, filename):
        self.commit()
        self.candidates[slot] = studio.Candidate(data, filename)
        self.select_slot(slot, commit=False)
        self.notice(f"Thumbnail loaded · {filename}")

    def select_slot(self, slot, commit=True):
        if commit:
            self.commit()
        self.active = slot
        self.clear_selection()
        self.before.setChecked(False)
        self.close_remove()
        self.preview.set_data(None, "Rendering…" if self.candidates[slot].source else "Load an image to start editing")
        self.sync_editor()

    def sync_editor(self):
        candidate = self.candidates[self.active]
        self.draft = candidate.edit
        self.active_label.setText(Path(candidate.filename).name if candidate.source else
                                  "Choose an image from Search or open a file.")
        special = {"Crop horizontal": self.draft.crop, "Crop vertical": self.draft.vertical,
                   "Crop zoom": self.draft.zoom, "JPEG quality": self.draft.quality}
        for name, (widget, value) in self.control_fields.items():
            number = special.get(name, self.draft.values.get(name, 0))
            widget.blockSignals(True)
            widget.setValue(number)
            widget.blockSignals(False)
            locked = bool(self.draft.enhanced or self.draft.repair_layers) and name.startswith("Crop ")
            widget.setEnabled(bool(candidate.source) and not locked)
            widget.setToolTip("Undo or reset the AI edit to adjust the crop." if locked else "")
            value.setText(str(number))
        self.overlay.blockSignals(True)
        self.overlay.setText(self.draft.text)
        self.overlay.blockSignals(False)
        for widget in (self.overlay, self.before, self.auto_button, self.reset_button,
                       self.manual_adjust_button, self.enhance_4k, self.enhance_8k,
                       self.enhance_intensity, self.border_button):
            widget.setEnabled(bool(candidate.source))
        self.update_actions()
        self.queue_preview()

    def update_actions(self):
        candidate = self.candidates[self.active]
        self.undo_button.setEnabled(bool(candidate.undo) or candidate.edit != self.draft)
        self.redo_button.setEnabled(bool(candidate.redo) and candidate.edit == self.draft)
        busy = self.offline_busy or self.auto_busy or self.downloading
        self.auto_button.setEnabled(bool(candidate.source) and not busy)
        self.remove_button.setEnabled(bool(candidate.source) and not busy)
        self.enhance_button.setEnabled(bool(candidate.source) and not busy and not self.draft.enhanced)
        self.border_button.setEnabled(bool(candidate.source) and not busy)
        for widget in (self.enhance_4k, self.enhance_8k, self.enhance_intensity):
            widget.setEnabled(bool(candidate.source) and not busy and not self.draft.enhanced)
        self.enhance_button.setText("Enhanced" if self.draft.enhanced else "Enhance image")
        self.download_button.setText("Download thumbnail")
        self.download_button.setEnabled(bool(candidate.source) and not busy)
        for widget in (self.apply_remove, self.undo_mark, self.clear_marks):
            widget.setEnabled(bool(self.remove_selections) and not busy)

    def slider_change(self, name, value):
        self.control_fields[name][1].setText(str(value))
        attribute = {"Crop horizontal": "crop", "Crop vertical": "vertical", "Crop zoom": "zoom",
                     "JPEG quality": "quality"}.get(name)
        if attribute:
            if attribute != "quality" and self.remove_selections:
                self.clear_selection()
            self.draft = replace(self.draft, **{attribute: value})
        else:
            self.draft = replace(self.draft, values={**self.draft.values, name: value})
        self.update_actions()
        self.queue_preview()
        if not self.control_fields[name][0].isSliderDown():
            self.commit()

    def overlay_change(self, value):
        self.draft = replace(self.draft, text=value)
        self.update_actions()
        self.queue_preview()

    def commit(self):
        if hasattr(self, "draft"):
            self.candidates[self.active].change(self.draft)
            self.update_actions()

    def history(self, backwards):
        self.commit()
        self.clear_selection()
        self.candidates[self.active].step(backwards)
        self.sync_editor()

    def reset(self):
        self.commit()
        self.clear_selection()
        self.candidates[self.active].change(studio.Edit())
        self.sync_editor()

    def auto_adjust(self):
        self.commit()
        slot = self.active
        candidate = self.candidates[slot]
        self.auto_busy = True
        self.preview.selectable = False
        self.update_actions()
        self.preview.show_loading("Adjusting colors…")
        edit = candidate.edit
        def adjust():
            if edit.enhanced or edit.repair_layers:
                image = studio.edit_pixels(candidate.source, edit)
                image.thumbnail((320, 180))
            else:
                image = studio.crop_source(candidate.source, edit, (320, 180))
            cropped = studio.image_bytes(image)
            return studio.auto_adjust(cropped)
        self.task(adjust, partial(self.auto_ready, slot, candidate, edit))

    def auto_ready(self, slot, candidate, edit, values, error):
        self.auto_busy = False
        self.preview.show_loading("")
        self.update_remove_mode()
        self.update_actions()
        if error:
            self.notice(error)
        else:
            self.commit()
            if self.candidates[slot] is not candidate or candidate.edit != edit:
                return
            candidate.change(replace(candidate.edit, values=values))
            if slot == self.active:
                self.sync_editor()
            else:
                self.queue_preview(slot)
            self.notice("Auto Adjust applied.")

    def before_toggled(self, enabled):
        if enabled:
            self.close_remove()
        self.queue_preview()

    def toggle_manual_adjust(self, enabled):
        self.manual_scroll.setVisible(enabled)
        self.manual_adjust_button.setText("Hide manual options" if enabled else "Manual Adjust")

    def choose_enhance_size(self, size, *_):
        self.enhance_size = size
        self.enhance_4k.setChecked(size == "4k")
        self.enhance_8k.setChecked(size == "8k")

    def update_intensity_label(self, value):
        self.intensity_value.setText(f"{value}%")

    def toggle_remove(self, enabled):
        if enabled and not offline.ready(self.model_root, "remove"):
            self.remove_button.setChecked(False)
            slot = self.active
            candidate = self.candidates[slot]
            self.prepare_tool("remove", lambda: self.toggle_remove(True)
                              if self.active == slot and self.candidates[slot] is candidate else None)
            return
        self.remove_button.setChecked(enabled)
        self.remove_button.setText("Cancel selection" if enabled else "Select text area")
        if enabled:
            self.before.setChecked(False)
        else:
            self.clear_selection()
        self.update_remove_mode()

    def close_remove(self):
        if self.remove_button.isChecked():
            self.toggle_remove(False)

    def update_remove_mode(self):
        enabled = self.remove_button.isChecked()
        self.preview.selectable = enabled and not self.offline_busy and not self.auto_busy
        has_selection = bool(self.remove_selections)
        self.remove_actions.setVisible(enabled and has_selection)
        self.remove_hint.setText("Review the highlighted area, then choose Remove." if has_selection else
                                 "Drag a rectangle around the text.")
        self.remove_hint.setVisible(enabled)
        self.preview.setCursor(Qt.CursorShape.CrossCursor if enabled else Qt.CursorShape.ArrowCursor)

    def enhance(self):
        slot = self.active
        candidate = self.candidates[slot]
        resolution = self.enhance_size
        strength = self.enhance_intensity.value()
        self.prepare_tool("enhance", lambda: self.run_offline_edit(None, resolution, strength)
                          if self.active == slot and self.candidates[slot] is candidate else None)

    def extend_borders(self):
        slot = self.active
        candidate = self.candidates[slot]
        if not candidate.source or self.offline_busy:
            return
        try:
            image = studio.edit_pixels(candidate.source, candidate.edit)
            selections = studio.black_border_selections(image)
        except (OSError, ValueError):
            self.notice("Could not inspect the image edges.")
            return
        if not selections:
            self.notice("No solid black edge borders were detected.")
            return
        self.remove_selections = list(selections)
        self.refresh_selection()
        self.prepare_tool("remove", lambda: self.run_offline_edit(
            tuple(selections), result_label="Black borders rebuilt.")
            if self.active == slot and self.candidates[slot] is candidate else None)

    def prepare_tool(self, tool, resume):
        if self.offline_busy:
            return
        if offline.ready(self.model_root, tool):
            resume()
            return
        model = offline.MODELS[tool]
        message = QMessageBox(QMessageBox.Icon.Information, f"Download {model.label}?",
                              f"Download {model.label} (about {model_size(model.megabytes)}) for offline use?",
                              parent=self)
        if tool == "remove":
            message.setInformativeText("Moebius uses a high-quality 20-step inpainting model. It downloads about 1.24 GB and can take several minutes on CPU.")
        if offline.needs_runtime_setup(self.model_root):
            message.setInformativeText((message.informativeText() + "\n" if message.informativeText() else "") +
                                       "The first setup also downloads a shared AI engine for both tools.")
        accept = message.addButton("Download", QMessageBox.ButtonRole.AcceptRole)
        cancel = message.addButton(QMessageBox.StandardButton.Cancel)
        message.setDefaultButton(cancel)
        message.exec()
        if message.clickedButton() is not accept:
            return
        self.offline_busy = True
        self.close_remove()
        self.update_actions()
        self.preview.show_loading("Preparing offline AI…")

        def finished(_, error):
            self.offline_busy = False
            self.preview.show_loading("")
            self.update_actions()
            self.notice(error or f"{model.label} is ready.")
            if not error:
                resume()

        self.task(lambda: offline.install(self.model_root, tool, self.offline_progress.emit, self.offline_stop),
                  finished)

    def remove_region(self, selection):
        self.remove_selections.append(selection)
        self.refresh_selection()

    def undo_selection(self):
        if self.remove_selections:
            self.remove_selections.pop()
            self.refresh_selection()

    def clear_selection(self):
        self.remove_selections.clear()
        self.refresh_selection()

    def refresh_selection(self):
        if self.remove_selections:
            size = (640, 360)
            mask = services.combined_mask(size, self.remove_selections)
            alpha = mask.point(lambda level: level * 120 // 255)
            overlay = Image.new("RGBA", size, (161, 120, 255))
            overlay.putalpha(alpha)
            self.preview.mask_preview = QImage(overlay.tobytes(), *size, size[0] * 4,
                                               QImage.Format.Format_RGBA8888).copy()
        else:
            self.preview.mask_preview = QImage()
        self.preview.update()
        self.update_actions()
        self.update_remove_mode()

    def apply_selection(self):
        if self.remove_selections:
            self.run_offline_edit(tuple(self.remove_selections))

    def run_offline_edit(self, selection, resolution="4k", strength=80, result_label="Text removed."):
        if self.offline_busy:
            return
        self.commit()
        slot = self.active
        candidate = self.candidates[slot]
        if not candidate.source:
            return
        edit = candidate.edit
        self.offline_busy = True
        if not selection:
            self.close_remove()
        self.preview.selectable = False
        self.update_actions()
        resolution = None if selection else (resolution or self.enhance_size)
        strength = self.enhance_intensity.value() if strength is None else strength
        self.preview.show_loading("Rebuilding selected area with quality AI…" if selection else
                                  f"Enhancing to {resolution.upper()}…")

        def process():
            image = (studio.edit_pixels(candidate.source, edit) if selection
                     else studio.enhancement_input(candidate.source, edit, offline.enhancement_width()))
            return offline.process(self.model_root, image, selection, self.offline_progress.emit,
                                   self.offline_stop, resolution or "4k", strength)

        self.task(process, partial(self.offline_ready, slot, candidate, edit, bool(selection), resolution, result_label))

    def offline_ready(self, slot, candidate, edit, removal, resolution, result_label, data, error):
        self.offline_busy = False
        self.preview.show_loading("")
        self.commit()
        self.update_remove_mode()
        if error:
            self.notice(error)
        elif self.candidates[slot] is candidate and (
                candidate.edit.crop, candidate.edit.vertical, candidate.edit.zoom,
                candidate.edit.enhanced_image, candidate.edit.repair_layers
        ) == (edit.crop, edit.vertical, edit.zoom, edit.enhanced_image, edit.repair_layers):
            if removal:
                candidate.change(replace(candidate.edit, repair_layers=edit.repair_layers + (data,)))
            else:
                candidate.change(replace(candidate.edit, enhanced_image=data, repair_layers=()))
            if slot == self.active:
                if removal:
                    self.clear_selection()
                self.sync_editor()
            else:
                self.queue_preview(slot)
            self.notice(result_label if removal else f"Enhanced to {'4K' if resolution == '4k' else '8K'}.")
        else:
            self.notice("The thumbnail changed while the AI job was running. Run the tool again.")

    def show_edit_progress(self, text):
        if not self.offline_busy:
            return
        match = re.search(r" (\d+)%$", text)
        if text.startswith("Downloading"):
            self.preview.show_loading("Downloading model…", int(match[1]) if match else None)
        elif text.startswith("Installing"):
            self.preview.show_loading("Preparing offline AI…")

    def download_candidate(self):
        self.commit()
        candidate = self.candidates[self.active]
        if self.downloading or not candidate.source:
            return
        folder = self.settings.value("exports", "", type=str)
        filename = Path(candidate.filename).stem or "thumbnail"
        suggested = str(Path(folder) / f"{filename}-edited.jpg")
        dialog = QFileDialog(self, "Download edited thumbnail", suggested, "JPEG image (*.jpg *.jpeg)")
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dialog.setFileMode(QFileDialog.FileMode.AnyFile)
        dialog.setDefaultSuffix("jpg")
        if not dialog.exec():
            return
        path = Path(dialog.selectedFiles()[0])
        snapshot = studio.Candidate(candidate.source, candidate.filename, candidate.edit)
        self.settings.setValue("exports", str(path.parent))
        self.downloading = True
        self.update_actions()
        self.preview.show_loading("Saving thumbnail…")

        def finished(size, error):
            self.downloading = False
            self.preview.show_loading("")
            self.update_actions()
            self.notice(error or f"Saved {path.name} · {size[0]} × {size[1]}")

        self.task(lambda: studio.download(snapshot, path), finished)

    def queue_preview(self, slot=None):
        slot = self.active if slot is None else slot
        self.preview_revision[slot] += 1
        if self.candidates[slot].source:
            self.preview_dirty.add(slot)
            if not self.preview_busy:
                self.preview_timer.start()

    def update_previews(self):
        if not self.preview_dirty:
            return
        active = self.active
        slot = active if active in self.preview_dirty else min(self.preview_dirty)
        self.preview_dirty.remove(slot)
        candidate = self.candidates[slot]
        edit = self.draft if slot == active else candidate.edit
        before = slot == active and self.before.isChecked()
        revision = self.preview_revision[slot]
        self.preview_busy = True

        def render():
            picture = studio.render(candidate.source, edit, (640, 360))
            edited = self.preview_image(picture)
            original = self.preview_image(studio.render(candidate.source, edit, (640, 360),
                                                        original=True)) if before else edited
            return edited, original

        self.task(render, partial(self.preview_ready, slot, revision))

    @staticmethod
    def preview_image(image):
        return QImage(image.tobytes(), image.width, image.height, image.width * 3,
                      QImage.Format.Format_RGB888).copy()

    def preview_ready(self, slot, revision, pictures, error):
        self.preview_busy = False
        if revision == self.preview_revision[slot]:
            if error:
                self.notice(error)
            else:
                edited, current = pictures
                if slot == self.active:
                    self.preview.set_data(current)
        if self.preview_dirty:
            self.preview_timer.start(0)

    def open_settings(self):
        dialog = QDialog(self, windowTitle="Settings")
        dialog.setMinimumWidth(480)
        form = QFormLayout(dialog)
        key = QLineEdit(self.settings.value("youtube/key1", ""))
        key.setEchoMode(QLineEdit.EchoMode.Password)
        key.setPlaceholderText("Blank uses the key bundled with this build")
        get_key = button("How to get one", self.open_integrations, "", "integration")
        form.addRow("YouTube API key", row(key, get_key))
        appearance = QComboBox()
        appearance.addItems(["System", "Light", "Dark"])
        appearance.setCurrentIndex((2 if self.dark else 1) if self.settings.contains("dark") else 0)
        form.addRow("Appearance", appearance)
        models = button("Manage downloads", partial(self.open_model_downloads, dialog))
        form.addRow("Offline AI models", models)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        form.addRow(actions)
        if dialog.exec():
            if key.text().strip():
                self.settings.setValue("youtube/key1", key.text().strip())
            else:
                self.settings.remove("youtube/key1")
            self.settings.remove("youtube/key2")
            new = self.make_youtube()
            if new.keys != self.youtube.keys:
                self.youtube = new
            if appearance.currentIndex():
                self.dark = appearance.currentIndex() == 2
                self.settings.setValue("dark", self.dark)
            else:
                self.settings.remove("dark")
                self.dark = QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
            self.theme.animate(self.dark)
            self.apply_theme()
            self.notice("Settings saved")

    def open_integrations(self):
        dialog = QDialog(self, windowTitle="Integrations")
        dialog.setMinimumWidth(510)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)
        layout.addWidget(label("Connect YouTube", "heading"))
        status = "Connected" if self.youtube.keys else "Needs an API key"
        layout.addWidget(label(f"YouTube Data API v3 · {status}", "accent"))
        explanation = label(
            "Add a YouTube Data API key to search for videos, channels, and thumbnails. "
            "Create the key in Google Cloud, then paste it into Settings.", "muted")
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        steps = label(
            "1. Open Google Cloud Console and create or choose a project.\n"
            "2. Enable YouTube Data API v3 for that project.\n"
            "3. Open Credentials and create an API key.\n"
            "4. Restrict the key to YouTube Data API v3, then copy it.\n"
            "5. Open Settings and paste the key into YouTube API key.")
        steps.setWordWrap(True)
        layout.addWidget(steps)
        links = row(
            button("Enable YouTube Data API", lambda: QDesktopServices.openUrl(QUrl(
                "https://console.cloud.google.com/apis/library/youtube.googleapis.com"))),
            button("Open API credentials", lambda: QDesktopServices.openUrl(QUrl(
                "https://console.cloud.google.com/apis/credentials"))))
        layout.addLayout(links)
        actions = row()
        actions.addStretch()
        close = button("Close", dialog.reject)
        actions.addWidget(close)
        layout.addLayout(actions)
        dialog.exec()

    def open_model_downloads(self, parent):
        dialog = QDialog(parent, windowTitle="Offline AI models")
        dialog.setMinimumWidth(435)
        layout = QFormLayout(dialog)
        status = label("", "muted")
        status.setWordWrap(True)

        def refresh():
            for tool, (state, delete) in fields.items():
                if offline.ready(self.model_root, tool):
                    state.setText(f"{model_size(offline.MODELS[tool].megabytes)} downloaded")
                    delete.setEnabled(not self.offline_busy)
                else:
                    state.setText("Not downloaded")
                    delete.setEnabled(False)

        def delete_model(tool):
            if self.offline_busy:
                return
            model = offline.MODELS[tool]
            answer = QMessageBox.question(dialog, f"Delete {model.label}?",
                                          "Thumb Finder will offer to download it again when needed.",
                                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                          QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Yes:
                return
            try:
                offline.delete_model(self.model_root, tool)
            except OSError:
                status.setText(f"Could not delete {model.label}.")
            else:
                if tool == "remove":
                    self.close_remove()
                status.setText(f"Deleted {model.label}.")
            refresh()

        fields = {}
        for tool, model in offline.MODELS.items():
            state = label("", "muted")
            delete = button("Delete", partial(delete_model, tool))
            delete.setAccessibleName(f"Delete {model.label}")
            fields[tool] = (state, delete)
            layout.addRow(model.label, row(state, delete))
        layout.addRow(status)
        if self.offline_busy:
            status.setText("Finish the current AI job before deleting a model.")
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(dialog.reject)
        layout.addRow(close)
        refresh()
        dialog.exec()

    def check_updates(self):
        repository = REPOSITORY.removeprefix("https://github.com/")
        self.update_button.setEnabled(False)
        self.update_button.setText("Checking…")
        self.notice(f"Checking GitHub repository {repository} for a newer release…")
        self.task(lambda: updater.check(REPOSITORY, BUILD), self.updates_ready)

    def require_current_build(self):
        """Gate installed Mac builds on a successful check of the published manifest."""
        installed = updater.installed_bundle()
        if not installed:
            return
        self.required_installed = installed
        dialog = RequiredUpdateDialog(self, windowTitle="Thumb Finder update required")
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        dialog.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        dialog.setMinimumWidth(430)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(13)
        self.required_title = label("Checking for an update…", "heading")
        self.required_title.setWordWrap(True)
        layout.addWidget(self.required_title)
        self.required_detail = label(f"Checking {REPOSITORY} before Thumb Finder opens.", "muted")
        self.required_detail.setWordWrap(True)
        layout.addWidget(self.required_detail)
        self.required_progress = busy_bar()
        layout.addWidget(self.required_progress)
        actions = row()
        actions.addStretch()
        self.required_retry = button("Retry", self.check_required_update, "primary")
        self.required_retry.hide()
        self.required_restart = button("Restart and install update", self.restart_required_update, "primary")
        self.required_restart.hide()
        self.required_exit = button("Exit", self.exit_required_update)
        actions.addWidget(self.required_retry)
        actions.addWidget(self.required_restart)
        actions.addWidget(self.required_exit)
        layout.addLayout(actions)
        self.required_dialog = dialog
        dialog.show()
        self.check_required_update()

    def check_required_update(self):
        repository = REPOSITORY.removeprefix("https://github.com/")
        self.required_title.setText("Checking for an update…")
        self.required_detail.setText(f"Checking GitHub repository {repository} before you can continue.")
        self.required_progress.show()
        self.required_retry.hide()
        self.required_restart.hide()
        self.required_exit.show()
        self.task(lambda: updater.check(REPOSITORY, BUILD), self.required_update_ready)

    def required_update_ready(self, release, error):
        if error:
            self.required_title.setText("Could not check GitHub")
            self.required_detail.setText("Connect to the internet and retry. Thumb Finder stays locked until its version is confirmed current.")
            self.required_progress.hide()
            self.required_retry.show()
            return
        if release is None:
            self.required_dialog.accept()
            self.notice(f"Thumb Finder v{VERSION} is up to date.")
            return
        if not release.url:
            self.required_title.setText("A required update is not ready")
            self.required_detail.setText(
                f"{REPOSITORY} lists a newer build, but its verified Mac download is missing. Retry in a moment.")
            self.required_progress.hide()
            self.required_retry.show()
            return
        self.required_release = release
        self.required_title.setText("Update found on GitHub")
        self.required_detail.setText(
            f"Downloading build {release.tag.rsplit('-', 1)[-1]} from {REPOSITORY}. "
            f"The verified download is about {release.size / (1024 * 1024):.0f} MB.")
        self.install_required_update()

    def install_required_update(self):
        self.required_title.setText("Downloading update from GitHub…")
        self.required_detail.setText(f"Downloading and verifying the release from {REPOSITORY}.")
        self.required_progress.show()
        self.required_restart.hide()
        self.required_retry.hide()
        self.task(lambda: updater.prepare(
            self.required_release, self.required_installed), self.required_update_prepared)

    def required_update_prepared(self, stage, error):
        if error:
            self.required_title.setText("Update could not be installed")
            self.required_detail.setText(f"{error}\n\nRetry the download or exit Thumb Finder.")
            self.required_progress.hide()
            self.required_retry.show()
            return
        self.required_stage = stage
        self.required_title.setText("Update downloaded and verified")
        self.required_detail.setText(
            f"GitHub build {self.required_release.tag.rsplit('-', 1)[-1]} is ready. "
            "Restart Thumb Finder to install it.")
        self.required_progress.hide()
        self.required_restart.show()

    def restart_required_update(self):
        stage = getattr(self, "required_stage", None)
        if not stage:
            self.check_required_update()
            return
        self.begin_update_shutdown(stage, self.required_installed, required=True)

    def exit_required_update(self):
        self.begin_update_shutdown(None, None, required=True)

    def begin_update_shutdown(self, stage, installed, required=False):
        if self.shutting_down:
            return
        self.shutting_down = True
        self.restart_request = (stage, installed, required)
        self.preview_timer.stop()
        self.rank_timer.stop()
        self.offline_stop.set()
        self.create_stop.set()
        self.search_generation += 1
        for pool in (self.image_pool, self.search_pool, self.pool):
            pool.clear()
        if required:
            self.required_title.setText("Restarting Thumb Finder…" if stage else "Closing Thumb Finder…")
            self.required_detail.setText("Finishing background work before closing the app.")
            self.required_progress.show()
            for widget in (self.required_restart, self.required_retry, self.required_exit):
                widget.hide()
        else:
            dialog = QDialog(self, windowTitle="Restarting Thumb Finder")
            dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
            dialog.setMinimumWidth(360)
            layout = QVBoxLayout(dialog)
            layout.addWidget(label("Finishing background work before restarting…", "strong"))
            progress = busy_bar()
            progress.show()
            layout.addWidget(progress)
            self.shutdown_dialog = dialog
            dialog.show()
        QTimer.singleShot(100, self.finish_update_shutdown)

    def finish_update_shutdown(self):
        if any(pool.activeThreadCount() for pool in (self.image_pool, self.search_pool, self.pool)):
            QTimer.singleShot(150, self.finish_update_shutdown)
            return
        stage, installed, required = self.restart_request
        try:
            self.settings.sync()
            if stage:
                updater.restart(stage, installed)
        except OSError as error:
            self.shutting_down = False
            self.restart_request = None
            self.offline_stop.clear()
            self.create_stop.clear()
            if self.shutdown_dialog:
                self.shutdown_dialog.close()
                self.shutdown_dialog = None
            if required:
                self.required_title.setText("Could not restart with the update")
                self.required_detail.setText(f"{error}\n\nRetry restarting or exit Thumb Finder.")
                self.required_progress.hide()
                self.required_restart.show()
                self.required_exit.show()
            else:
                self.notice(f"Could not start the updater: {error}")
                shutil.rmtree(stage, ignore_errors=True)
            return
        if required:
            self.required_dialog.accept()
        if self.shutdown_dialog:
            self.shutdown_dialog.accept()
        # quit() attempts to close every window and can be vetoed by the launch
        # gate. All workers are now idle, so exit the event loop directly.
        QApplication.instance().exit(0)

    def updates_ready(self, release, error):
        self.update_button.setEnabled(True)
        self.update_button.setText("Check for updates")
        installed = updater.installed_bundle()
        repository = REPOSITORY.removeprefix("https://github.com/")
        if error:
            text = f"Could not check GitHub repository {repository}. Check your connection and try again."
            self.notice(text)
            QMessageBox.warning(self, "GitHub update check failed", text)
            return
        elif release is None:
            text = f"Checked GitHub repository {repository}. Thumb Finder v{VERSION} is up to date."
            self.notice(text)
            QMessageBox.information(self, "GitHub update check", text)
            return
        elif not release.url:
            text = f"{repository} has a newer build, but its verified Mac download is not available yet."
        elif not installed:
            text = (f"A new Mac build is available on {repository}. Automatic installation works when Thumb Finder "
                    "is installed in the Mac Applications folder.")
        else:
            self.update_button.setEnabled(False)
            self.update_button.setText("Downloading…")
            self.notice(f"New GitHub build found. Downloading and verifying it from {repository}…")
            self.task(lambda: updater.prepare(release, installed), partial(self.update_prepared, installed))
            return
        self.notice(text)
        message = QMessageBox(QMessageBox.Icon.Information, "Check for updates", text, parent=self)
        releases = message.addButton("Open GitHub Releases", QMessageBox.ButtonRole.ActionRole)
        message.addButton(QMessageBox.StandardButton.Close)
        message.exec()
        if message.clickedButton() is releases:
            QDesktopServices.openUrl(QUrl(REPOSITORY + "/releases"))

    def update_prepared(self, installed, stage, error):
        self.update_button.setEnabled(True)
        self.update_button.setText("Check for updates")
        if error:
            self.notice(error)
            QMessageBox.warning(self, "Update could not be prepared",
                                f"{error}\n\nGitHub repository: {REPOSITORY}")
            return
        if self.offline_busy or self.create_busy or self.downloading:
            shutil.rmtree(stage)
            self.notice("Finish the current edit, generation, or export before installing the update.")
            return
        answer = QMessageBox.question(self, "Update ready",
                                      "GitHub downloaded and verified the update. Restart Thumb Finder now "
                                      "to install it? Save any edits first.",
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                      QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            shutil.rmtree(stage)
            self.notice("Update canceled. Click Check for updates when you are ready to download it again.")
            return
        self.begin_update_shutdown(stage, installed)

    def closeEvent(self, event):
        self.offline_stop.set()
        self.create_stop.set()
        self.search_generation += 1
        self.preview_timer.stop()
        for pool in (self.image_pool, self.search_pool, self.pool):
            pool.clear()
        super().closeEvent(event)



