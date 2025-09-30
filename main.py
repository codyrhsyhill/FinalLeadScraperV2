# main.py
import sys
import threading
from typing import Dict, Any

from PyQt5.QtCore import Qt, QThread, QTimer, QObject, pyqtSlot, pyqtSignal
from PyQt5.QtWidgets import QApplication

from ui.main_window import MainWindow
from controllers.scraper_main import ScraperController
from controllers.chat_controller import ChatController
from utils.config import load_config, save_config


class _UiInvoker(QObject):
    callRequested = pyqtSignal(object, object, object)

    def __init__(self):
        super().__init__()
        self.callRequested.connect(self._invoke, Qt.QueuedConnection)

    @pyqtSlot(object, object, object)
    def _invoke(self, fn, args, kwargs):
        try:
            fn(*args, **kwargs)
        except Exception as exc:
            print(f"[UI INVOKE ERROR] {exc}")


class LeadScraperApp:
    def __init__(self):
        # ---- App + config ----
        self.cfg = load_config()
        self.cfg.setdefault("prefs", {})
        if "dark_mode" not in self.cfg["prefs"]:
            # Default to the black + purple theme unless a preference exists
            self.cfg["prefs"]["dark_mode"] = True
        self.app = QApplication(sys.argv)

        # Marshal worker thread callbacks safely onto the Qt event loop
        self._invoker = _UiInvoker()
        try:
            self._invoker.moveToThread(self.app.thread())
        except Exception:
            pass

        # Internal state
        self._ui_ready = False

        # Unified status -> console + UI (when ready)
        def status(msg: str):
            print(f"[STATUS] {msg}")
            if self._ui_ready:
                self._invoke_on_ui(self.window.scraper_tab.set_status, msg)

        self.status = status

        # ---- Controllers ----
        self.chat = ChatController(status_cb=self.status)
        self.scraper = ScraperController(
            status_cb=self.status,
            on_lead=self._on_lead_ready,
            on_done=self._on_done,
            progress_cb=self._on_progress,
            asset_cb=self.chat.generate_assets,
        )

        # ---- Main Window / Tabs ----
        self.window = MainWindow(
            start_cb=self._start_scraping,
            stop_cb=self._stop_scraping,
            review_cb=self._review_selected,
            ignore_cb=self._ignore_selected,
            export_cb=self._export,
            mark_seen_cb=self._mark_seen,
            rate_cb=self._rate_selected,
            train_cb=self._train_ai,
            summarize_cb=self._summarize_ai,
            chat_cb=self.chat.ask,
            load_notes_cb=self.chat.get_notes,
            status_cb=self.status,
            prefs=self.cfg.get("prefs", {}),
        )
        self._ui_ready = True

    # ----------------- utilities -----------------
    def _invoke_on_ui(self, fn, *args, **kwargs):
        """Ensure UI changes happen on the Qt main thread."""

        def caller():
            try:
                fn(*args, **kwargs)
            except Exception as exc:
                print(f"[UI INVOKE ERROR] {exc}")

        if not self._ui_ready:
            caller()
            return

        current = QThread.currentThread()
        target_thread = getattr(self.app, "thread", lambda: None)()
        if target_thread is None or current == target_thread:
            caller()
            return

        try:
            self._invoker.callRequested.emit(fn, args, kwargs)
        except Exception as exc:
            print(f"[UI INVOKE ERROR] {exc}")
            try:
                QTimer.singleShot(0, lambda: caller())
            except Exception:
                caller()

    # ----------------- UI callbacks -----------------
    def _start_scraping(self, query: str, location: str, radius_m: int, use_osm: bool, use_google: bool):
        # reset table + map for a fresh run
        try:
            self.window.results_tab.clear_rows()
        except Exception:
            pass
        try:
            self.window.scraper_tab._markers = []
            self.window.scraper_tab._schedule_map_refresh()
        except Exception:
            pass

        # reflect state immediately
        self._on_progress(0, "Starting...")
        self.status(f"[SOURCES] OSM={'ON' if use_osm else 'OFF'} | GOOGLE={'ON' if use_google else 'OFF'}")

        # worker thread
        t = threading.Thread(
            target=self.scraper.start,
            args=(query, location, radius_m, use_osm, use_google),
            daemon=True,
        )
        t.start()

    def _stop_scraping(self):
        self.scraper.stop()
        self._on_progress(100, "Stopped")

    def _on_progress(self, percent: int, stage: str):
        def _apply():
            try:
                self.window.scraper_tab.set_progress(int(percent), stage or "")
                self.window.scraper_tab.set_status(stage or "")
            except Exception as e:
                print(f"[UI PROGRESS ERROR] {e}")
        self._invoke_on_ui(_apply)

    def _on_lead_ready(self, L: Dict[str, Any]):
        """Stream each lead/update into the table and onto the map."""
        def _apply():
            # Results table (supports both new & legacy APIs)
            try:
                if hasattr(self.window.results_tab, "add_or_update_lead"):
                    self.window.results_tab.add_or_update_lead(L)
                elif hasattr(self.window.results_tab, "add_lead"):
                    self.window.results_tab.add_lead(L)
            except Exception as e:
                print(f"[RESULTS TAB ERROR] {e}")

            # Map marker
            try:
                self.window.scraper_tab.add_marker(L)
            except Exception:
                pass

            # Show Results the moment we have something visible
            try:
                tbl = getattr(self.window.results_tab, "table", None)
                if tbl and tbl.rowCount() == 1:
                    self.window.show_results_tab()
                else:
                    # still try to switch if table is named differently
                    self.window.show_results_tab()
            except Exception:
                pass

        self._invoke_on_ui(_apply)

    def _on_done(self):
        def _apply():
            try:
                self.window.scraper_tab.set_progress(100, "Done")
                self.window.scraper_tab.set_status("Done")
                self.window.show_results_tab()
            except Exception as e:
                print(f"[UI DONE ERROR] {e}")
        self._invoke_on_ui(_apply)

    def _review_selected(self, L: Dict[str, Any]):
        L["status"] = "Reviewed"
        self._invoke_on_ui(self.window.results_tab._refresh_table)

    def _ignore_selected(self, L: Dict[str, Any]):
        L["status"] = "Ignored"
        self._invoke_on_ui(self.window.results_tab._refresh_table)

    def _mark_seen(self, L: Dict[str, Any]):
        L["seen"] = True
        self._invoke_on_ui(self.window.results_tab._refresh_table)

    def _rate_selected(self, L: Dict[str, Any], rating: int):
        if not L:
            return
        try:
            self.scraper.record_feedback(L, rating)
        except Exception as exc:
            print(f"[TRAINING FEEDBACK ERROR] {exc}")
        L["user_rating"] = rating
        self._invoke_on_ui(self.window.results_tab._refresh_table)

    def _export(self):
        pass

    # ----------------- AI passthroughs -----------------
    def _train_ai(self, notes: str) -> str:
        return self.chat.train(notes)

    def _summarize_ai(self) -> str:
        return self.chat.summary()

    # ----------------- app run -----------------
    def run(self):
        try:
            self.window.show()
            sys.exit(self.app.exec_())
        finally:
            try:
                save_config(self.cfg)
            except Exception:
                pass


if __name__ == "__main__":
    LeadScraperApp().run()
