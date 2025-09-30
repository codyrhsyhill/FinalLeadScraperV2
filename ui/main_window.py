# ui/main_window.py
from typing import Callable, Dict, Any
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QTabWidget, QMessageBox
)

# Import your existing tabs
from ui.scraper_tab import ScraperTab
from ui.results_tab import ResultsTab

# Train/Chat tabs are imported defensively so we don't break your working AI tab
try:
    from ui.train_ai_tab import TrainAITab
except Exception:
    TrainAITab = None

try:
    from ui.chat_tab import ChatTab
except Exception:
    ChatTab = None


class MainWindow(QMainWindow):
    """
    Single source of truth for tabs:
      - self.scraper_tab
      - self.results_tab
      - self.train_tab (optional)
      - self.chat_tab (optional)
    """

    def __init__(
        self,
        start_cb: Callable[[str, str, int, bool, bool], None],
        stop_cb: Callable[[], None],
        review_cb: Callable[[Dict[str, Any]], None],
        ignore_cb: Callable[[Dict[str, Any]], None],
        export_cb: Callable[[], None],
        mark_seen_cb: Callable[[Dict[str, Any]], None],
        rate_cb: Callable[[Dict[str, Any], int], None],
        train_cb: Callable[[str], str],
        summarize_cb: Callable[[], str],
        chat_cb: Callable[[str], str],
        load_notes_cb: Callable[[], str],
        status_cb: Callable[[str], None],
        prefs: Dict[str, Any] = None,
    ):
        super().__init__()
        self.setWindowTitle("Lead Scraper V2")
        self.resize(1200, 800)

        self._prefs = prefs or {}
        self.status_cb = status_cb

        # ---- Central layout with QTabWidget ----
        cw = QWidget(self)
        root = QVBoxLayout(cw)
        self.tabs = QTabWidget()
        self.tabs.setTabPosition(QTabWidget.North)
        self.tabs.setDocumentMode(True)
        self.tabs.setStyleSheet(
            "QTabWidget::pane { border: 0; }"
            "QTabBar::tab { background-color: #e9ddff; color: #050505; padding: 8px 18px; margin: 1px; border-radius: 6px; font-weight: 600; }"
            "QTabBar::tab:selected { background-color: #cdbbff; color: #040404; }"
            "QTabBar::tab:hover { background-color: #dcd1ff; }"
        )
        root.addWidget(self.tabs)
        self.setCentralWidget(cw)

        # ---- Scraper Tab ----
        self.scraper_tab = ScraperTab(
            start_cb=start_cb,
            stop_cb=stop_cb,
            status_cb=self._emit_status
        )
        self.tabs.addTab(self.scraper_tab, "Scraper")

        # ---- Results Tab ----
        self.results_tab = ResultsTab(
            review_cb=review_cb,
            ignore_cb=ignore_cb,
            export_cb=export_cb,
            mark_seen_cb=mark_seen_cb,
            rate_cb=rate_cb,
        )
        self.tabs.addTab(self.results_tab, "Results")

        # ---- Train AI Tab ----
        self.train_tab = None
        if TrainAITab is not None:
            created = False
            try:
                self.train_tab = TrainAITab(
                    train_cb=train_cb,
                    summarize_cb=summarize_cb,
                    chat_cb=chat_cb,
                    status_cb=self._emit_status,
                    load_notes_cb=load_notes_cb,
                )
                created = True
            except TypeError:
                try:
                    self.train_tab = TrainAITab(train_cb=train_cb, summarize_cb=summarize_cb, chat_cb=chat_cb)
                    created = True
                except Exception:
                    created = False
            except Exception:
                created = False

            if created and self.train_tab is not None:
                self.tabs.addTab(self.train_tab, "Train AI")

        # ---- Chat Tab ----
        self.chat_tab = None
        if ChatTab is not None:
            try:
                self.chat_tab = ChatTab(chat_cb=chat_cb, status_cb=self._emit_status)
                self.tabs.addTab(self.chat_tab, "Chat")
            except Exception:
                pass

        # ---- Apply theme preference ----
        if isinstance(self._prefs.get("dark_mode"), bool):
            self.set_dark_mode(self._prefs["dark_mode"])

    # ---------------- Public helpers ----------------
    def show_results_tab(self):
        idx = self.tabs.indexOf(self.results_tab)
        if idx >= 0:
            self.tabs.setCurrentIndex(idx)

    def show_scraper_tab(self):
        idx = self.tabs.indexOf(self.scraper_tab)
        if idx >= 0:
            self.tabs.setCurrentIndex(idx)

    def _emit_status(self, msg: str):
        try:
            self.statusBar().showMessage(msg or "")
        except Exception:
            pass
        try:
            if callable(self.status_cb):
                self.status_cb(msg)
        except Exception:
            pass

    # ---------------- Theme toggle ----------------
    def set_dark_mode(self, enabled: bool):
        try:
            from PyQt5.QtGui import QPalette, QColor
            pal = self.palette()
            if enabled:
                pal.setColor(QPalette.Window, QColor(12, 13, 20))
                pal.setColor(QPalette.WindowText, QColor(245, 245, 245))
                pal.setColor(QPalette.Base, QColor(20, 22, 30))
                pal.setColor(QPalette.AlternateBase, QColor(28, 30, 40))
                pal.setColor(QPalette.ToolTipBase, QColor(255, 255, 235))
                pal.setColor(QPalette.ToolTipText, QColor(30, 30, 30))
                pal.setColor(QPalette.Text, QColor(248, 250, 255))
                if hasattr(QPalette, "PlaceholderText"):
                    pal.setColor(QPalette.PlaceholderText, QColor(185, 195, 210))
                pal.setColor(QPalette.Button, QColor(36, 40, 55))
                pal.setColor(QPalette.ButtonText, QColor(250, 250, 255))
                pal.setColor(QPalette.BrightText, QColor(255, 120, 120))
                pal.setColor(QPalette.Link, QColor(140, 190, 255))
                pal.setColor(QPalette.Highlight, QColor(90, 110, 200))
                pal.setColor(QPalette.HighlightedText, QColor(250, 250, 255))
                pal.setColor(QPalette.Disabled, QPalette.Text, QColor(130, 130, 130))
                pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(150, 150, 160))
                pal.setColor(QPalette.Disabled, QPalette.WindowText, QColor(120, 120, 130))
            else:
                pal = self.style().standardPalette()

            self.setPalette(pal)
            try:
                self.scraper_tab.apply_palette_styles(enabled)
            except Exception:
                pass
            try:
                self.results_tab.apply_palette_styles(enabled)
            except Exception:
                pass
            self._prefs["dark_mode"] = bool(enabled)
        except Exception as e:
            QMessageBox.warning(self, "Theme", f"Failed to apply theme: {e}")
