# ui/scraper_tab.py
import os
import math
import threading
import requests
from typing import Callable, List, Dict, Any, Optional
from geopy.geocoders import Nominatim

from PyQt5.QtCore import QUrl, QTimer
from PyQt5.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit,
    QDoubleSpinBox, QPushButton, QCheckBox, QLineEdit as QLE,
    QProgressBar
)
from PyQt5.QtWebEngineWidgets import QWebEngineView

import folium
from folium.plugins import MeasureControl

OVERPASS_PLACES = "https://overpass-api.de/api/interpreter"
_MILE_TO_M = 1609.344


class ScraperTab(QWidget):
    def __init__(
        self,
        start_cb: Callable[[str, str, int, bool, bool], None],
        stop_cb: Callable[[], None],
        status_cb: Callable[[str], None]
    ):
        super().__init__()
        self._start_cb = start_cb
        self._stop_cb = stop_cb
        self._status = status_cb

        self._lat: Optional[float] = None
        self._lon: Optional[float] = None
        self._radius_m: int = 0
        self._markers: List[Dict[str, Any]] = []        # lead markers
        self._place_markers: List[Dict[str, Any]] = []  # town/city markers

        # Debounce geocoding while typing
        self._geo_timer = QTimer(self)
        self._geo_timer.setInterval(600)
        self._geo_timer.setSingleShot(True)
        self._geo_timer.timeout.connect(self._on_geo_timeout)

        # Throttle map redraws to avoid recursive repaint errors
        self._map_timer = QTimer(self)
        self._map_timer.setInterval(300)  # redraw at most ~3/sec
        self._map_timer.setSingleShot(True)
        self._map_timer.timeout.connect(self._redraw_now)

        self._build_ui()
        self.apply_palette_styles()

    def _build_ui(self):
        lay = QVBoxLayout(self)
        row = QHBoxLayout()

        row.addWidget(QLabel("Query:"))
        self.txt_query = QLineEdit("roofing businesses")
        row.addWidget(self.txt_query, 1)

        row.addWidget(QLabel("Location:"))
        self.txt_location = QLineEdit("LE65 1HQ")
        self.txt_location.textChanged.connect(lambda _=None: self._geo_timer.start())
        row.addWidget(self.txt_location, 1)

        row.addWidget(QLabel("Radius (miles):"))
        self.sp_radius = QDoubleSpinBox()
        self.sp_radius.setRange(1.0, 200.0)
        self.sp_radius.setDecimals(1)
        self.sp_radius.setValue(10.0)
        self.sp_radius.valueChanged.connect(self._on_radius_changed)
        row.addWidget(self.sp_radius)

        # Default: Google ON, OSM OFF (Overpass is rate-limited)
        self.chk_osm = QCheckBox("OSM")
        self.chk_osm.setChecked(False)
        row.addWidget(self.chk_osm)

        self.chk_google = QCheckBox("Google")
        self.chk_google.setChecked(True)
        row.addWidget(self.chk_google)

        self.btn_start = QPushButton("Start")
        self.btn_start.clicked.connect(self._on_start)
        row.addWidget(self.btn_start)

        self.btn_stop = QPushButton("Stop")
        self.btn_stop.clicked.connect(self._stop_cb)
        row.addWidget(self.btn_stop)

        lay.addLayout(row)

        # Progress + status
        stats = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)

        self.lbl_status = QLE()
        self.lbl_status.setReadOnly(True)

        stats.addWidget(QLabel("Progress:"))
        stats.addWidget(self.progress, 1)
        stats.addWidget(self.lbl_status, 2)
        lay.addLayout(stats)

        # Coverage label (nearby towns within circle)
        self.lbl_coverage = QLabel("")
        lay.addWidget(self.lbl_coverage)

        # Map view
        self.map_view = QWebEngineView()
        lay.addWidget(self.map_view, 1)

        # Initial map render
        self._render_map(None, None, 0, [], [])

    def apply_palette_styles(self, dark_mode: Optional[bool] = None):
        try:
            pal = self.palette()
            bg = pal.color(self.backgroundRole())
            if dark_mode is None:
                dark_mode = bg.lightness() < 140
        except Exception:
            dark_mode = False if dark_mode is None else dark_mode

        if dark_mode:
            style = "\n".join([
                "QWidget { color: #f5f8ff; background-color: #05060c; }",
                "QLabel { color: #f5f8ff; font-weight: 600; }",
                "QLineEdit, QDoubleSpinBox {",
                "  color: #fdfcff;",
                "  background-color: #141c2b;",
                "  border: 1px solid #3759ff;",
                "  padding: 8px;",
                "  border-radius: 6px;",
                "  font-weight: 600;",
                "  selection-background-color: #6ea2ff;",
                "  selection-color: #0b101a;",
                "}",
                "QLineEdit::placeholder { color: #9fb4d9; }",
                "QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {",
                "  background-color: #1f2740; border: 1px solid #4b6bff;",
                "}",
                "QPushButton {",
                "  color: #0e1520;",
                "  background-color: #9fc4ff;",
                "  border: 1px solid #b7d4ff;",
                "  padding: 7px 18px;",
                "  border-radius: 8px;",
                "  font-weight: 700;",
                "}",
                "QPushButton:hover { background-color: #b3d2ff; }",
                "QPushButton:pressed { background-color: #82adf5; color: #041224; }",
                "QPushButton:disabled { color: #7f8aa4; background-color: #1a2233; border-color: #2a3a55; }",
                "QCheckBox { color: #f5f8ff; font-weight: 600; }",
                "QProgressBar { color: #0e1520; background-color: #121a2a; border: 1px solid #2c4370; }",
                "QProgressBar::chunk { background-color: #9fc4ff; }",
                "QLineEdit[readOnly=\"true\"] { color: #fdfcff; background-color: #162032; border-color: #4162ff; font-weight: 600; }",
            ])
        else:
            style = "\n".join([
                "QWidget { color: #101010; }",
                "QLabel { color: #111111; }",
                "QLineEdit, QDoubleSpinBox {",
                "  color: #000000;",
                "  background-color: #ffffff;",
                "  border: 1px solid #b5b5b5;",
                "  padding: 6px;",
                "  border-radius: 4px;",
                "  selection-background-color: #4a8ad4;",
                "  selection-color: #ffffff;",
                "}",
                "QLineEdit::placeholder { color: #555555; }",
                "QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {",
                "  background-color: #f1f1f1; border: 1px solid #cfcfcf;",
                "}",
                "QPushButton {",
                "  color: #000000;",
                "  background-color: #f3f3f3;",
                "  border: 1px solid #b0b0b0;",
                "  padding: 6px 14px;",
                "  border-radius: 4px;",
                "}",
                "QPushButton:hover { background-color: #e3e3e3; }",
                "QPushButton:pressed { background-color: #d5d5d5; }",
                "QPushButton:disabled { color: #7a7a7a; background-color: #f7f7f7; border-color: #d7d7d7; }",
                "QCheckBox { color: #111111; }",
            ])

        self.setStyleSheet(style)

    # ===== public hooks from app (called on UI thread) =====
    def add_marker(self, L: Dict[str, Any]):
        lat = L.get("lat")
        lon = L.get("lon")
        if lat is None or lon is None:
            return
        try:
            self._markers.append({
                "lat": float(lat),
                "lon": float(lon),
                "name": L.get("name", "Lead")
            })
        except Exception:
            return
        # Throttled redraw to prevent recursive repaint
        self._schedule_map_refresh()

    def set_progress(self, percent: int, stage: str):
        self.progress.setValue(int(max(0, min(100, percent))))
        if stage:
            self.set_status(stage)

    def set_status(self, msg: str):
        self.lbl_status.setText(msg or "")

    # ===== UI events =====
    def _on_start(self):
        q = self.txt_query.text().strip()
        loc = self.txt_location.text().strip()
        radius_m = int(float(self.sp_radius.value()) * _MILE_TO_M)

        # Render circle immediately (snappy UX)
        self.render_circle_by_location(loc, radius_m)

        self._status(f"Requesting scrape for '{q}' around '{loc}' at {radius_m}m")
        self._start_cb(q, loc, radius_m, self.chk_osm.isChecked(), self.chk_google.isChecked())

    def _on_radius_changed(self, _=None):
        loc = self.txt_location.text().strip()
        radius_m = int(float(self.sp_radius.value()) * _MILE_TO_M)
        self.render_circle_by_location(loc, radius_m)

    def _on_geo_timeout(self):
        loc = self.txt_location.text().strip()
        radius_m = int(float(self.sp_radius.value()) * _MILE_TO_M)
        self.render_circle_by_location(loc, radius_m)

    # ===== Map helpers =====
    def render_circle_by_location(self, location: str, radius_m: int):
        self._radius_m = radius_m
        lat, lon = self._geocode(location)
        if lat is None or lon is None:
            self._status("Geocoding failed; showing default map.")
        self._lat, self._lon = lat, lon

        # Reset coverage, keep existing lead markers
        self._place_markers = []

        # Immediate render for circle change
        self._render_map(self._lat, self._lon, self._radius_m, self._markers, self._place_markers)

        # Load towns/cities asynchronously, then schedule a redraw
        t = threading.Thread(
            target=self._load_nearby_places,
            args=(self._lat, self._lon, self._radius_m),
            daemon=True
        )
        t.start()

    def _schedule_map_refresh(self):
        if self._map_timer.isActive():
            self._map_timer.stop()
        self._map_timer.start()

    def _redraw_now(self):
        self._render_map(self._lat, self._lon, self._radius_m, self._markers, self._place_markers)

    def _fit_bounds_for_circle(self, m: folium.Map, lat: float, lon: float, radius_m: int):
        if lat is None or lon is None or radius_m <= 0:
            return
        # Compute a bounding box that fully contains the circle
        dlat = radius_m / 111_320.0
        clon = math.cos(math.radians(lat)) or 1e-6
        dlon = radius_m / (111_320.0 * clon)
        south, west = lat - dlat, lon - dlon
        north, east = lat + dlat, lon + dlon
        try:
            m.fit_bounds([[south, west], [north, east]])
        except Exception:
            pass

    def _render_map(
        self,
        lat: Optional[float],
        lon: Optional[float],
        radius_m: int,
        lead_markers: List[Dict[str, Any]],
        place_markers: List[Dict[str, Any]]
    ):
        if lat is None or lon is None:
            m = folium.Map(location=[52.9, -1.4], zoom_start=7, control_scale=True)
        else:
            m = folium.Map(location=[lat, lon], zoom_start=12, control_scale=True)
            # Draw the miles circle
            folium.Circle(
                location=[lat, lon],
                radius=radius_m,
                color="#d32f2f",
                weight=3,
                fill=True,
                fill_opacity=0.12,
                fill_color="#ef5350"
            ).add_to(m)
            # Auto-fit to circle bounds
            self._fit_bounds_for_circle(m, lat, lon, radius_m)

        # Measure tool with miles
        try:
            m.add_child(MeasureControl(primary_length_unit='miles', secondary_length_unit='feet'))
        except Exception:
            pass

        # Town/city markers (blue pins)
        for mk in (place_markers or []):
            if mk.get("lat") and mk.get("lon"):
                folium.Marker(
                    [mk["lat"], mk["lon"]],
                    tooltip=mk.get("name", "Town"),
                    icon=folium.Icon(color="blue", icon="info-sign")
                ).add_to(m)

        # Lead markers (default pins)
        for mk in (lead_markers or []):
            if mk.get("lat") and mk.get("lon"):
                folium.Marker(
                    [mk["lat"], mk["lon"]],
                    tooltip=mk.get("name", "Lead")
                ).add_to(m)

        out = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "map.html"))
        m.save(out)
        self.map_view.load(QUrl.fromLocalFile(out))

    def _geocode(self, location: str):
        # Allow "lat,lon" direct entry
        try:
            if "," in location:
                parts = location.split(",", 1)
                return float(parts[0].strip()), float(parts[1].strip())
        except Exception:
            pass
        try:
            geolocator = Nominatim(user_agent="lead-scraper-v2-ui")
            loc = geolocator.geocode(location, timeout=10)
            if loc:
                return loc.latitude, loc.longitude
        except Exception:
            pass
        return None, None

    def _load_nearby_places(self, lat: Optional[float], lon: Optional[float], radius_m: int):
        if lat is None or lon is None or radius_m <= 0:
            return
        q = f"""
        [out:json][timeout:20];
        (
          node["place"~"city|town|village"](around:{radius_m},{lat},{lon});
        );
        out tags center;
        """
        names = []
        markers = []
        try:
            r = requests.post(OVERPASS_PLACES, data={"data": q}, timeout=25)
            r.raise_for_status()
            data = r.json()
            for el in data.get("elements", []):
                tags = el.get("tags") or {}
                nm = tags.get("name")
                lat2 = el.get("lat") or (el.get("center") or {}).get("lat")
                lon2 = el.get("lon") or (el.get("center") or {}).get("lon")
                if nm and lat2 and lon2:
                    names.append(nm)
                    markers.append({"name": nm, "lat": lat2, "lon": lon2})
        except Exception:
            pass

        names = sorted(set(names))
        text = (
            "Coverage: " + (", ".join(names[:20]) + (" ..." if len(names) > 20 else ""))
            if names else "Coverage: (no towns detected)"
        )

        def _apply():
            self._place_markers = markers
            self.lbl_coverage.setText(text)
            self._schedule_map_refresh()

        # Ensure we update on the UI thread
        QTimer.singleShot(0, _apply)
