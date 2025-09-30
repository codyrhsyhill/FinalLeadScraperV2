# ui/train_ai_tab.py
from typing import Callable
from PyQt5.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QTextEdit, QLineEdit, QPushButton, QLabel


class TrainAITab(QWidget):
    def __init__(
        self,
        train_cb: Callable[[str], str],
        summarize_cb: Callable[[], str],
        chat_cb: Callable[[str], str],
        status_cb: Callable[[str], None] = lambda s: None,
        load_notes_cb: Callable[[], str] = lambda: "",
    ):
        super().__init__()
        self._train = train_cb
        self._summ = summarize_cb
        self._chat = chat_cb
        self._status = status_cb
        self._load_notes = load_notes_cb
        self._build_ui()
        self._hydrate_notes()

    def _build_ui(self):
        lay = QVBoxLayout(self)

        lay.addWidget(QLabel("Training Notes"))
        self.txt_notes = QTextEdit()
        lay.addWidget(self.txt_notes, 2)

        row = QHBoxLayout()
        self.btn_train = QPushButton("Train"); self.btn_train.clicked.connect(self._do_train)
        self.btn_summary = QPushButton("Show Summary"); self.btn_summary.clicked.connect(self._do_summary)
        row.addWidget(self.btn_train); row.addWidget(self.btn_summary)
        lay.addLayout(row)

        lay.addWidget(QLabel("Ask the AI"))
        self.txt_prompt = QLineEdit()
        self.btn_ask = QPushButton("Ask")
        self.btn_ask.clicked.connect(self._do_ask)
        row2 = QHBoxLayout(); row2.addWidget(self.txt_prompt, 1); row2.addWidget(self.btn_ask)
        lay.addLayout(row2)

        lay.addWidget(QLabel("Output"))
        self.txt_out = QTextEdit(); self.txt_out.setReadOnly(True)
        lay.addWidget(self.txt_out, 3)

    def _hydrate_notes(self):
        try:
            existing = self._load_notes() or ""
        except Exception as exc:
            existing = ""
            self._status(f"[TRAIN TAB] Load notes failed: {exc}")
        if existing:
            self.txt_notes.setPlainText(existing)

    def _do_train(self):
        notes = self.txt_notes.toPlainText().strip()
        if not notes:
            self._status("Nothing to train.")
            return
        try:
            ack = self._train(notes)
            self.txt_out.append(f"[Trained] {ack}")
        except Exception as e:
            self.txt_out.append(f"[Train error] {e}")

    def _do_summary(self):
        try:
            s = self._summ()
            self.txt_out.append(f"[Summary]\n{s}")
        except Exception as e:
            self.txt_out.append(f"[Summary error] {e}")

    def _do_ask(self):
        prompt = self.txt_prompt.text().strip()
        if not prompt:
            return
        try:
            resp = self._chat(prompt)
            if resp:
                self.txt_out.append(f"> {prompt}\n{resp}\n")
            else:
                self.txt_out.append(f"> {prompt}\n(no response from provider)\n")
            self.txt_prompt.clear()
        except Exception as e:
            self.txt_out.append(f"[Chat error] {e}")
