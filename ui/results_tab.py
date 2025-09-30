from typing import Callable, Dict, Any, List, Optional
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QBrush, QColor
from PyQt5.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QTableWidget, QTableWidgetItem,
    QAbstractItemView, QFileDialog, QMessageBox, QLabel
)

try:
    from exporters.csv_exporter import export_csv
except Exception:
    export_csv = None

try:
    from exporters.xlsx_exporter import export_xlsx
except Exception:
    export_xlsx = None


COLS = [
    "Name",
    "Address",
    "Owner",
    "Owner Confidence",
    "Emails",
    "Phones",
    "Score",
    "Status",
    "Website",
    "Priority",
    "Band",
    "Pain Points",
    "Openers (Top 3)",
    "Call Script",
    "Seen",
    "Rating",
]
KEY_COL = 0


def _key_for(L: Dict[str, Any]) -> str:
    name = (L.get("name") or "").strip().lower()
    lat = L.get("lat"); lon = L.get("lon")
    if lat is not None and lon is not None:
        try:
            return f"{name}|{round(float(lat),6)}|{round(float(lon),6)}"
        except Exception:
            pass
    addr = (L.get("address") or "").strip().lower()
    return f"{name}|{addr}"


class ResultsTab(QWidget):
    def __init__(
        self,
        review_cb: Callable[[Dict[str, Any]], None],
        ignore_cb: Callable[[Dict[str, Any]], None],
        export_cb: Callable[[], None],
        mark_seen_cb: Callable[[Dict[str, Any]], None],
        rate_cb: Callable[[Dict[str, Any], int], None],
    ):
        super().__init__()
        self.review_cb = review_cb
        self.ignore_cb = ignore_cb
        self.export_cb = export_cb
        self.mark_seen_cb = mark_seen_cb
        self.rate_cb = rate_cb

        self._rows: Dict[str, Dict[str, Any]] = {}
        self._build_ui()
        self.apply_palette_styles()

    def _build_ui(self):
        v = QVBoxLayout(self)

        # Actions
        bar = QHBoxLayout()
        self.btn_review = QPushButton("Review")
        self.btn_ignore = QPushButton("Ignore")
        self.btn_seen = QPushButton("Mark Seen")
        self.btn_rate_up = QPushButton("👍 Fit")
        self.btn_rate_down = QPushButton("👎 Poor")
        self.btn_export_csv = QPushButton("Export CSV")
        self.btn_export_xlsx = QPushButton("Export XLSX")
        bar.addWidget(self.btn_review)
        bar.addWidget(self.btn_ignore)
        bar.addWidget(self.btn_seen)
        bar.addWidget(self.btn_rate_up)
        bar.addWidget(self.btn_rate_down)
        bar.addStretch(1)
        bar.addWidget(self.btn_export_csv)
        bar.addWidget(self.btn_export_xlsx)
        v.addLayout(bar)

        self.table = QTableWidget(0, len(COLS))
        self.table.setHorizontalHeaderLabels(COLS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(True)
        v.addWidget(self.table, 1)

        legend = QLabel("Legend: HOT (green) • WARM (amber) • COLD (red) • Rating (👍/👎)")
        legend.setStyleSheet("color:#888; font-size:12px;")
        v.addWidget(legend)

        # wire actions
        self.btn_review.clicked.connect(self._on_review)
        self.btn_ignore.clicked.connect(self._on_ignore)
        self.btn_seen.clicked.connect(self._on_seen)
        self.btn_rate_up.clicked.connect(lambda: self._on_rate(1))
        self.btn_rate_down.clicked.connect(lambda: self._on_rate(-1))
        self.btn_export_csv.clicked.connect(self._on_export_csv)
        self.btn_export_xlsx.clicked.connect(self._on_export_xlsx)

    def add_lead(self, L: Dict[str, Any]):
        self.add_or_update_lead(L)

    def clear_rows(self):
        self.table.setRowCount(0)
        self._rows.clear()

    def add_or_update_lead(self, L: Dict[str, Any]):
        key = _key_for(L)
        if not key:
            key = f"row::{len(self._rows)}::{id(L)}"

        was_sorting = self.table.isSortingEnabled()
        if was_sorting:
            header = self.table.horizontalHeader()
            sort_section = header.sortIndicatorSection()
            sort_order = header.sortIndicatorOrder()
            self.table.setSortingEnabled(False)
        else:
            sort_section = sort_order = None

        row_idx = self._find_row_by_key(key)

        if row_idx == -1:
            row_idx = self.table.rowCount()
            self.table.insertRow(row_idx)
            for c in range(len(COLS)):
                self.table.setItem(row_idx, c, QTableWidgetItem(""))
            itm = self.table.item(row_idx, KEY_COL)
            if itm:
                itm.setData(Qt.UserRole, key)

        self._rows[key] = self._merge_lead(self._rows.get(key), L)

        row_idx = self._find_row_by_key(key)
        self._refresh_row(row_idx)

        if was_sorting:
            self.table.setSortingEnabled(True)
            if sort_section is not None:
                self.table.sortItems(sort_section, sort_order)

    def _refresh_table(self):
        for i in range(self.table.rowCount()):
            self._refresh_row(i)

    # ---------- Internals ----------
    def _find_row_by_key(self, key: str) -> int:
        for i in range(self.table.rowCount()):
            itm = self.table.item(i, KEY_COL)
            if itm and itm.data(Qt.UserRole) == key:
                return i
        return -1

    def _merge_lead(self, current: Optional[Dict[str, Any]], incoming: Dict[str, Any]) -> Dict[str, Any]:
        merged: Dict[str, Any] = dict(current or {})
        list_fields = {"emails", "phones", "openers", "pain_points"}

        for field, value in incoming.items():
            if field in list_fields:
                if value:
                    if isinstance(value, (list, tuple, set)):
                        fresh = [v for v in value if v]
                    else:
                        fresh = [value]
                    existing = merged.get(field) or []
                    merged[field] = list(dict.fromkeys(list(existing) + fresh))
                elif field not in merged:
                    merged[field] = []
            else:
                if value not in (None, "", []):
                    merged[field] = value

        for fld in list_fields:
            if isinstance(merged.get(fld), list):
                merged[fld] = list(merged[fld])
            elif fld not in merged:
                merged[fld] = []

        if incoming.get("owner_confidence") not in (None, ""):
            try:
                merged["owner_confidence"] = float(incoming.get("owner_confidence"))
            except Exception:
                merged["owner_confidence"] = 0.0
        elif "owner_confidence" not in merged:
            merged["owner_confidence"] = 0.0

        if incoming.get("user_rating") is not None:
            merged["user_rating"] = incoming.get("user_rating")
        return merged

    def _row_style(self, band: str):
        if band == "HOT":
            return QBrush(QColor(46, 204, 113, 60))
        if band == "WARM":
            return QBrush(QColor(241, 196, 15, 60))
        if band == "COLD":
            return QBrush(QColor(231, 76, 60, 60))
        return QBrush()

    def _refresh_row(self, i: int):
        if i < 0 or i >= self.table.rowCount():
            return
        key_item = self.table.item(i, KEY_COL)
        if key_item is None:
            return
        key = key_item.data(Qt.UserRole)
        if not key:
            return
        L = self._rows.get(key)
        if not L:
            return
        owner = L.get("owner", "")
        try:
            owner_conf = float(L.get("owner_confidence") or 0.0)
        except Exception:
            owner_conf = 0.0
        owner_display = owner + (" ✓" if L.get("owner_verified") else "")
        pain_points = L.get("pain_points", [])
        openers = L.get("openers", [])
        rating = L.get("user_rating")
        rating_display = "👍" if rating and rating > 0 else ("👎" if rating and rating < 0 else "")
        vals = [
            L.get("name", ""),
            L.get("address", ""),
            owner_display,
            f"{owner_conf:.0%}" if owner else "",
            ", ".join(L.get("emails", []) or []),
            ", ".join(L.get("phones", []) or []),
            str(L.get("score", "")),
            L.get("status", ""),
            L.get("website", ""),
            L.get("priority", ""),
            L.get("priority_band", ""),
            " • ".join(pain_points[:3]) if pain_points else "",
            " • ".join(openers[:3]) if openers else "",
            L.get("call_script", ""),
            "Yes" if L.get("seen") else "No",
            rating_display,
        ]
        for col, val in enumerate(vals):
            itm = self.table.item(i, col)
            if itm is None:
                itm = QTableWidgetItem("")
                self.table.setItem(i, col, itm)
            itm.setText(val)
            if col == 6:  # score numeric sort
                try:
                    itm.setData(Qt.UserRole, float(L.get("score") or 0))
                except Exception:
                    itm.setData(Qt.UserRole, 0.0)

        brush = self._row_style(L.get("priority_band", ""))
        for c in range(len(COLS)):
            itm = self.table.item(i, c)
            if itm:
                itm.setBackground(brush)

    # ---------- Palette helpers ----------
    def apply_palette_styles(self, dark_mode: Optional[bool] = None):
        try:
            pal = self.palette()
            bg = pal.color(self.backgroundRole())
            if dark_mode is None:
                dark_mode = bg.lightness() < 140
        except Exception:
            dark_mode = False if dark_mode is None else dark_mode

        if dark_mode:
            style = (
                "QWidget { background-color: #0c111b; color: #f8fbff; }"
                "QTableWidget { color: #f8fbff; background-color: #141c29; gridline-color: #27364c; }"
                "QHeaderView::section { background-color: #1c2534; color: #f2f6ff; border: 1px solid #2f3e55; font-weight: 600; }"
                "QTableWidget::item:selected { background-color: #355a84; color: #ffffff; }"
                "QPushButton { color: #0e1520; background-color: #a6d3ff; border: 1px solid #c0e0ff; padding: 7px 14px; border-radius: 5px; font-weight: 600; }"
                "QPushButton:hover { background-color: #b4dbff; }"
                "QPushButton:pressed { background-color: #8cbce8; }"
                "QPushButton:disabled { color: #8a98a9; background-color: #1d2838; border-color: #2d3a4f; }"
                "QLabel { color: #d8e2f2; }"
            )
        else:
            style = (
                "QTableWidget { color: #111111; background-color: #ffffff; }"
                "QHeaderView::section { background-color: #f2f2f2; color: #111111; border: 1px solid #c8c8c8; }"
                "QTableWidget::item:selected { background-color: #d6e9ff; color: #000000; }"
                "QPushButton { color: #000000; background-color: #f1f1f1; border: 1px solid #c0c0c0; padding: 6px 12px; border-radius: 4px; }"
                "QPushButton:hover { background-color: #e0e0e0; }"
                "QPushButton:pressed { background-color: #d0d0d0; }"
                "QPushButton:disabled { color: #777777; background-color: #f7f7f7; border-color: #dcdcdc; }"
                "QLabel { color: #333333; }"
            )

        self.setStyleSheet(style)

    # ---------- Row actions ----------
    def _selected_row_index(self) -> int:
        sel = self.table.selectedItems()
        if not sel:
            return -1
        return sel[0].row()

    def _selected_key(self) -> Optional[str]:
        row = self._selected_row_index()
        if row < 0:
            return None
        key_item = self.table.item(row, KEY_COL)
        if key_item is None:
            return None
        return key_item.data(Qt.UserRole)

    def _lead_for_key(self, key: Optional[str]) -> Optional[Dict[str, Any]]:
        if not key:
            return None
        return self._rows.get(key)

    def _on_review(self):
        key = self._selected_key()
        L = self._lead_for_key(key)
        if L is None:
            return
        try:
            self.review_cb(L)
        finally:
            self._refresh_row(self._find_row_by_key(key))

    def _on_ignore(self):
        key = self._selected_key()
        L = self._lead_for_key(key)
        if L is None:
            return
        try:
            self.ignore_cb(L)
        finally:
            self._refresh_row(self._find_row_by_key(key))

    def _on_seen(self):
        key = self._selected_key()
        L = self._lead_for_key(key)
        if L is None:
            return
        try:
            self.mark_seen_cb(L)
        finally:
            self._refresh_row(self._find_row_by_key(key))

    def _on_rate(self, value: int):
        key = self._selected_key()
        L = self._lead_for_key(key)
        if L is None:
            return
        try:
            self.rate_cb(L, value)
        finally:
            self._refresh_row(self._find_row_by_key(key))

    # ---------- Export ----------
    def _collect_rows_for_export(self) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        for i in range(self.table.rowCount()):
            key_item = self.table.item(i, KEY_COL)
            if key_item is None:
                continue
            key = key_item.data(Qt.UserRole)
            if key and key in self._rows:
                rows.append(dict(self._rows[key]))
        return rows

    def _on_export_csv(self):
        if export_csv is None:
            QMessageBox.warning(self, "Export CSV", "CSV exporter not available.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save CSV", "", "CSV Files (*.csv)")
        if not path:
            return
        data = self._collect_rows_for_export()
        try:
            export_csv(path, data)
            QMessageBox.information(self, "Export CSV", f"Saved {len(data)} rows.")
        except Exception as e:
            QMessageBox.critical(self, "Export CSV", f"Failed: {e}")

    def _on_export_xlsx(self):
        if export_xlsx is None:
            QMessageBox.warning(self, "Export Excel", "XLSX exporter not available.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save Excel", "", "Excel Files (*.xlsx)")
        if not path:
            return
        data = self._collect_rows_for_export()
        try:
            export_xlsx(path, data)
            QMessageBox.information(self, "Export Excel", f"Saved {len(data)} rows.")
        except Exception as e:
            QMessageBox.critical(self, "Export Excel", f"Failed: {e}")
