# ai/training_store.py
import json
import os
import time
import threading
from typing import List, Dict, Any


def _root() -> str:
    return os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def _path() -> str:
    data_dir = os.path.join(_root(), "data")
    os.makedirs(data_dir, exist_ok=True)
    return os.path.join(data_dir, "training.json")


_DEFAULT_STATE: Dict[str, Any] = {
    "notes": "",
    "summary": "",
    "profile": {},
    "interactions": [],
    "feedback": [],
}


_STATE_LOCK = threading.Lock()


class TrainingStore:
    """Tiny JSON persistence layer shared by the chat + ranking engines."""

    def __init__(self) -> None:
        self._path = _path()
        self._data = self._load()

    # ------------------------------------------------------------------
    def _load(self) -> Dict[str, Any]:
        state = dict(_DEFAULT_STATE)
        if os.path.exists(self._path):
            try:
                with open(self._path, "r", encoding="utf-8") as fh:
                    loaded = json.load(fh) or {}
                for key, default_value in _DEFAULT_STATE.items():
                    if key in loaded:
                        state[key] = loaded[key]
            except Exception:
                pass
        # normalise types
        state.setdefault("interactions", [])
        state.setdefault("feedback", [])
        return state

    def _save(self) -> None:
        with _STATE_LOCK:
            try:
                with open(self._path, "w", encoding="utf-8") as fh:
                    json.dump(self._data, fh, indent=2, ensure_ascii=False)
            except Exception:
                pass

    # ---- notes / summary / profile -----------------------------------
    def set_notes(self, notes: str) -> None:
        self._data["notes"] = notes or ""
        self._save()

    def get_notes(self) -> str:
        return self._data.get("notes", "") or ""

    def set_summary(self, summary: str) -> None:
        self._data["summary"] = summary or ""
        self._save()

    def get_summary(self) -> str:
        return self._data.get("summary", "") or ""

    def set_profile(self, profile: Dict[str, Any]) -> None:
        self._data["profile"] = profile or {}
        self._save()

    def get_profile(self) -> Dict[str, Any]:
        value = self._data.get("profile", {}) or {}
        return dict(value)

    # ---- chat history -------------------------------------------------
    def log_interaction(self, prompt: str, reply: str) -> None:
        history = self._data.setdefault("interactions", [])
        history.append({"ts": int(time.time()), "prompt": prompt, "reply": reply})
        if len(history) > 50:
            self._data["interactions"] = history[-50:]
        self._save()

    def get_interactions(self, n: int = 5) -> List[Dict[str, Any]]:
        history = self._data.get("interactions", []) or []
        return list(history[-n:]) if history else []

    # ---- lead feedback ------------------------------------------------
    def add_feedback(self, lead_id: str, rating: int, tokens: List[str], meta: Dict[str, Any]) -> None:
        """Persist lightweight feedback used to adapt the ranker."""
        entry = {
            "ts": int(time.time()),
            "id": lead_id,
            "rating": int(rating),
            "tokens": list(tokens or []),
            "meta": meta or {},
        }
        feedback = list(self._data.setdefault("feedback", []))
        # Keep the latest signal per lead so the model doesn't double-count.
        feedback = [row for row in feedback if row.get("id") != lead_id]
        feedback.append(entry)
        if len(feedback) > 200:
            feedback = feedback[-200:]
        self._data["feedback"] = feedback
        self._save()

    def get_feedback(self) -> List[Dict[str, Any]]:
        feedback = self._data.get("feedback", []) or []
        return list(feedback)
