# -*- coding: utf-8 -*-
"""
Десктопное окно «Агенты-новостройки».

Боковое меню: Задачи · Навыки · Клиенты · Дневник · Память · Журнал · Статус.
Запуск: python3 jarvis_ui.py (или двойной клик по Агенты.app).
"""

import os
import sys
import json
from datetime import datetime
from typing import Dict, Any, Optional

# PyQt6 — приоритет (работает на Apple Silicon и новых Python);
# PyQt5 — запасной вариант для старых машин.
try:
    from PyQt6.QtCore import Qt, pyqtSignal, QThread, QTimer
    from PyQt6.QtGui import QFont, QColor, QTextCharFormat, QTextCursor
    from PyQt6.QtWidgets import (
        QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
        QLabel, QLineEdit, QPushButton, QTextEdit, QPlainTextEdit,
        QListWidget, QListWidgetItem, QStackedWidget, QFrame,
        QTableWidget, QTableWidgetItem, QHeaderView, QMessageBox, QSplitter,
    )
except ImportError:
    try:
        from PyQt5.QtCore import Qt, pyqtSignal, QThread, QTimer
        from PyQt5.QtGui import QFont, QColor, QTextCharFormat, QTextCursor
        from PyQt5.QtWidgets import (
            QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
            QLabel, QLineEdit, QPushButton, QTextEdit, QPlainTextEdit,
            QListWidget, QListWidgetItem, QStackedWidget, QFrame,
            QTableWidget, QTableWidgetItem, QHeaderView, QMessageBox, QSplitter,
        )
    except ImportError as e:
        print(f"❌ Qt не установлен ({e}). Установи: pip3 install --user PyQt6")
        sys.exit(1)

import config
import logger
import agents
import memory
import skills as skills_module
import diary
import progress


# ===== Палитра =====

BG = "#12141a"          # фон окна
PANEL = "#1a1d26"       # панели/карточки
PANEL_2 = "#20242f"     # поля ввода
ACCENT = "#5b9cf6"      # основной акцент (синий)
ACCENT_OK = "#3ecf8e"   # успех (зелёный)
ACCENT_WARN = "#f6c945" # процесс (жёлтый)
ACCENT_ERR = "#f66d6d"  # ошибка (красный)
TEXT = "#e8eaf0"        # основной текст
TEXT_DIM = "#8b93a7"    # вторичный текст

GLOBAL_QSS = f"""
QMainWindow, QWidget {{ background-color: {BG}; color: {TEXT};
    font-family: -apple-system, 'Segoe UI', Arial; font-size: 13px; }}
QLabel {{ color: {TEXT}; background: transparent; }}
QLabel#pageTitle {{ font-size: 20px; font-weight: bold; padding: 4px 0; }}
QLabel#dim {{ color: {TEXT_DIM}; }}
QLineEdit, QTextEdit, QPlainTextEdit {{
    background-color: {PANEL_2}; color: {TEXT};
    border: 1px solid #2c3140; border-radius: 8px; padding: 8px; }}
QLineEdit:focus, QTextEdit:focus {{ border: 1px solid {ACCENT}; }}
QPushButton {{
    background-color: {PANEL_2}; color: {TEXT};
    border: 1px solid #2c3140; border-radius: 8px; padding: 8px 14px; }}
QPushButton:hover {{ border: 1px solid {ACCENT}; }}
QPushButton#primary {{
    background-color: {ACCENT}; color: #0c0e13; font-weight: bold; border: none; }}
QPushButton#primary:hover {{ background-color: #74adff; }}
QPushButton#primary:disabled {{ background-color: #33415c; color: {TEXT_DIM}; }}
QListWidget {{
    background-color: {PANEL}; border: 1px solid #2c3140;
    border-radius: 10px; padding: 6px; outline: none; }}
QListWidget::item {{ padding: 9px 10px; border-radius: 7px; color: {TEXT}; }}
QListWidget::item:selected {{ background-color: {ACCENT}; color: #0c0e13; }}
QListWidget#sidebar {{ background-color: transparent; border: none; font-size: 14px; }}
QListWidget#sidebar::item {{ padding: 11px 14px; margin: 2px 6px; }}
QTableWidget {{
    background-color: {PANEL}; border: 1px solid #2c3140; border-radius: 10px;
    gridline-color: #2c3140; }}
QTableWidget::item {{ padding: 6px; }}
QHeaderView::section {{
    background-color: {PANEL_2}; color: {TEXT_DIM}; border: none;
    padding: 8px; font-weight: bold; }}
QFrame#card {{ background-color: {PANEL}; border: 1px solid #2c3140; border-radius: 12px; }}
QStatusBar {{ background: {PANEL}; color: {TEXT_DIM}; }}
QSplitter::handle {{ background: #2c3140; }}
"""


# ===== Фоновые воркеры =====

class AgentWorker(QThread):
    finished = pyqtSignal(dict)
    error = pyqtSignal(str)

    def __init__(self, task: str, skill_id: Optional[str] = None):
        super().__init__()
        self.task = task
        self.skill_id = skill_id

    def run(self) -> None:
        try:
            result = agents.orchestrate_command(self.task, skill_id=self.skill_id)
            self.finished.emit(result)
        except Exception as e:
            logger.log_error(f"Agent execution failed: {e}")
            self.error.emit(str(e))


class DiaryWorker(QThread):
    finished = pyqtSignal(list)
    error = pyqtSignal(str)

    def run(self) -> None:
        try:
            self.finished.emit(diary.process_new_recordings())
        except Exception as e:
            self.error.emit(str(e))


# ===== Терминал =====

class Terminal(QPlainTextEdit):
    def __init__(self):
        super().__init__()
        self.setReadOnly(True)
        self.setFont(QFont("Menlo", 12))

    def say(self, message: str, color: str = TEXT) -> None:
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(color))
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.setTextCursor(cursor)
        self.setCurrentCharFormat(fmt)
        self.appendPlainText(f"[{datetime.now().strftime('%H:%M:%S')}] {message}")


# ===== Главное окно =====

SECTIONS = [
    ("🚀", "Задачи"),
    ("🛠", "Навыки"),
    ("👥", "Клиенты"),
    ("🎙", "Дневник"),
    ("🧠", "Память"),
    ("📜", "Журнал"),
    ("⚙️", "Статус"),
]


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Агенты-новостройки")
        self.setGeometry(80, 80, 1360, 860)
        self.worker: Optional[AgentWorker] = None
        self.diary_worker: Optional[DiaryWorker] = None
        self._build_ui()
        self.statusBar().showMessage(f"Режим: {config.MODE} · модель: "
                                     f"{config.MODEL_LOCAL if config.MODE == 'offline' else 'Claude/GPT'}")

    # ----- каркас -----

    def _build_ui(self) -> None:
        root = QWidget(); layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0); layout.setSpacing(0)

        # Сайдбар
        side = QFrame(); side.setFixedWidth(210)
        side.setStyleSheet(f"background-color: {PANEL};")
        sv = QVBoxLayout(side); sv.setContentsMargins(8, 14, 8, 14)
        logo = QLabel("🤖  Агенты"); logo.setStyleSheet("font-size: 19px; font-weight: bold; padding: 6px 12px;")
        sv.addWidget(logo)
        self.nav = QListWidget(); self.nav.setObjectName("sidebar")
        for icon, name in SECTIONS:
            QListWidgetItem(f"{icon}  {name}", self.nav)
        self.nav.currentRowChanged.connect(self._switch_page)
        sv.addWidget(self.nav)
        mode_label = QLabel(("📴 офлайн (LM Studio)" if config.MODE == "offline" else "☁️ облако"))
        mode_label.setObjectName("dim"); mode_label.setStyleSheet(f"color: {TEXT_DIM}; padding: 8px 14px;")
        sv.addWidget(mode_label)
        layout.addWidget(side)

        # Страницы
        self.pages = QStackedWidget()
        self.pages.addWidget(self._page_tasks())
        self.pages.addWidget(self._page_skills())
        self.pages.addWidget(self._page_clients())
        self.pages.addWidget(self._page_diary())
        self.pages.addWidget(self._page_memory())
        self.pages.addWidget(self._page_log())
        self.pages.addWidget(self._page_status())
        layout.addWidget(self.pages, 1)

        self.setCentralWidget(root)
        self.setStyleSheet(GLOBAL_QSS)
        self.nav.setCurrentRow(0)

    def _page(self, title: str) -> (QWidget, QVBoxLayout):
        page = QWidget(); v = QVBoxLayout(page)
        v.setContentsMargins(22, 18, 22, 18); v.setSpacing(12)
        t = QLabel(title); t.setObjectName("pageTitle"); v.addWidget(t)
        return page, v

    def _switch_page(self, row: int) -> None:
        self.pages.setCurrentIndex(row)
        refreshers = {1: self._load_skills, 2: self._load_clients,
                      3: self._load_diary, 4: self._load_memory,
                      5: self._load_log, 6: self._load_status}
        if row in refreshers:
            refreshers[row]()

    # ----- 1. Задачи -----

    def _page_tasks(self) -> QWidget:
        page, v = self._page("🚀 Задачи")

        row = QHBoxLayout()
        self.task_input = QLineEdit()
        self.task_input.setPlaceholderText("Например: подборка двушек до 6 млн рядом со школой…")
        self.task_input.returnPressed.connect(self.run_task)
        self.run_btn = QPushButton("▶  Запустить агентов"); self.run_btn.setObjectName("primary")
        self.run_btn.clicked.connect(self.run_task)
        new_dialog_btn = QPushButton("🆕 Новый диалог")
        new_dialog_btn.setToolTip("Забыть историю разговора и начать с чистого листа")
        new_dialog_btn.clicked.connect(self._new_dialog)
        row.addWidget(self.task_input, 1); row.addWidget(self.run_btn); row.addWidget(new_dialog_btn)
        v.addLayout(row)

        # Оценка последнего ответа (сигнал для самообучения)
        fb_row = QHBoxLayout()
        self.fb_up = QPushButton("👍 Хорошо"); self.fb_up.setEnabled(False)
        self.fb_down = QPushButton("👎 Плохо"); self.fb_down.setEnabled(False)
        self.fb_up.clicked.connect(lambda: self._send_feedback("up"))
        self.fb_down.clicked.connect(lambda: self._send_feedback("down"))
        self.pdf_btn = QPushButton("📄 PDF для клиента"); self.pdf_btn.setEnabled(False)
        self.pdf_btn.clicked.connect(self._make_pdf)
        fb_row.addWidget(QLabel("Оценка ответа:"))
        fb_row.addWidget(self.fb_up); fb_row.addWidget(self.fb_down)
        fb_row.addWidget(self.pdf_btn); fb_row.addStretch()
        v.addLayout(fb_row)

        # Быстрые кнопки по навыкам
        quick = QHBoxLayout()
        quick.addWidget(QLabel("Быстро:"))
        for s in skills_module.load_skills()[:4]:
            btn = QPushButton(s["name"])
            btn.clicked.connect(lambda _, sid=s["id"], name=s["name"]:
                                self.run_task_with_skill(sid, name))
            quick.addWidget(btn)
        quick.addStretch()
        v.addLayout(quick)

        self.agents_bar = QLabel("Агенты: " + " · ".join(a["label"] for a in agents.AGENTS))
        self.agents_bar.setObjectName("dim")
        v.addWidget(self.agents_bar)

        self.terminal = Terminal()
        self.terminal.say("Готов к работе. Введи задачу и нажми «Запустить агентов».", TEXT_DIM)
        v.addWidget(self.terminal, 1)
        return page

    def _send_feedback(self, vote: str) -> None:
        import self_learning
        comment = ""
        if vote == "down":
            try:
                try:
                    from PyQt6.QtWidgets import QInputDialog
                except ImportError:
                    from PyQt5.QtWidgets import QInputDialog
                comment, _ = QInputDialog.getText(
                    self, "Что не так?", "Комментарий (поможет самообучению):")
            except Exception:
                comment = ""
        if self_learning.log_feedback(vote, comment or ""):
            self.terminal.say(
                f"{'👍' if vote == 'up' else '👎'} Оценка записана — самообучение учтёт.",
                TEXT_DIM)
        self.fb_up.setEnabled(False)
        self.fb_down.setEnabled(False)

    def _make_pdf(self) -> None:
        """Собрать PDF-карточку из последнего финального ответа."""
        text = getattr(self, "_last_final_text", "")
        if not text:
            QMessageBox.information(self, "PDF", "Сначала выполни задачу.")
            return
        try:
            try:
                from PyQt6.QtWidgets import QInputDialog
            except ImportError:
                from PyQt5.QtWidgets import QInputDialog
            client, _ = QInputDialog.getText(
                self, "PDF для клиента", "Имя клиента для шапки (можно пусто):")
        except Exception:
            client = ""
        try:
            import pdf_export
            path = pdf_export.make_pdf(text, client=client or "")
            self.terminal.say(f"📄 PDF готов: {path}", ACCENT_OK)
            os.system(f'open "{path}"')
        except ImportError:
            QMessageBox.warning(self, "PDF", "Не установлен reportlab.\n"
                                "Терминал: python3 -m pip install --user reportlab")
        except Exception as e:
            QMessageBox.warning(self, "PDF", f"Ошибка: {e}")

    def _new_dialog(self) -> None:
        memory.clear_dialog()
        self.terminal.clear()
        self.terminal.say("🆕 Новый диалог. История разговора очищена.", TEXT_DIM)
        self.task_input.clear()

    def run_task_with_skill(self, skill_id: str, name: str) -> None:
        task = self.task_input.text().strip() or f"Выполни навык: {name}"
        self._start_run(task, skill_id)

    def run_task(self) -> None:
        task = self.task_input.text().strip()
        if not task:
            QMessageBox.warning(self, "Пустая задача", "Введи задачу.")
            return
        self._start_run(task, None)

    def _start_run(self, task: str, skill_id: Optional[str]) -> None:
        if self.worker and self.worker.isRunning():
            QMessageBox.warning(self, "Подожди", "Агенты уже работают.")
            return
        errors = config.validate_startup()
        if errors:
            QMessageBox.critical(self, "Настройки", "\n".join(errors))
            return
        self.terminal.say(f"📋 Задача: {task}", ACCENT)
        self.run_btn.setEnabled(False)
        self.statusBar().showMessage("Агенты работают…")
        # Живой поток мыслей: опрашиваем progress и печатаем новые события
        progress.start()
        self._progress_seen = 0
        if not hasattr(self, "_progress_timer"):
            self._progress_timer = QTimer(self)
            self._progress_timer.timeout.connect(self._poll_progress)
        self._progress_timer.start(1000)
        self.worker = AgentWorker(task, skill_id)
        self.worker.finished.connect(self._run_done)
        self.worker.error.connect(self._run_error)
        self.worker.start()

    def _poll_progress(self) -> None:
        try:
            snap = progress.snapshot()
            for ev in snap["events"][self._progress_seen:]:
                self.terminal.say(f"  · {ev['text']}", TEXT_DIM)
            self._progress_seen = len(snap["events"])
        except Exception:
            pass

    def _stop_progress(self) -> None:
        try:
            progress.finish()
            self._poll_progress()  # добрать последние события (включая 🏁)
            if hasattr(self, "_progress_timer"):
                self._progress_timer.stop()
        except Exception:
            pass

    def _run_done(self, result: Dict[str, Any]) -> None:
        self._stop_progress()
        if result.get("skill"):
            self.terminal.say(f"🛠 Навык: {result['skill']}", ACCENT_WARN)
        steps = result.get("steps", [])
        final_idx = max((i for i, s in enumerate(steps)
                         if s.get("status") == "success"), default=-1)
        for i, step in enumerate(steps):
            label = step.get("agent_label", "?")
            if step.get("status") != "success":
                self.terminal.say(f"⚠ {label}: {step.get('error_msg', 'ошибка')}", ACCENT_ERR)
            elif i == final_idx:
                self.terminal.say("— ✅ ИТОГ —", ACCENT_OK)
                self.terminal.say(step.get("output", ""))
                self._last_final_text = step.get("output", "")
            else:
                out = step.get("output", "")
                self.terminal.say(f"▸ {label}: черновая работа готова "
                                  f"({len(out)} символов)", TEXT_DIM)
        self.terminal.say("✓ Готово. Оцени ответ: кнопки 👍/👎 под полем задачи.", ACCENT_OK)
        self.fb_up.setEnabled(True); self.fb_down.setEnabled(True)
        self.pdf_btn.setEnabled(bool(getattr(self, "_last_final_text", "")))
        self.run_btn.setEnabled(True)
        self.statusBar().showMessage("Готово")

    def _run_error(self, msg: str) -> None:
        self._stop_progress()
        self.terminal.say(f"❌ {msg}", ACCENT_ERR)
        self.run_btn.setEnabled(True)
        self.statusBar().showMessage("Ошибка")

    # ----- 2. Навыки -----

    def _page_skills(self) -> QWidget:
        page, v = self._page("🛠 Навыки")
        hint = QLabel("Навык — инструкция «как делать задачу». Срабатывает по триггерам "
                      "или по расписанию. Добавить: положи .md файл в папку навыков.")
        hint.setObjectName("dim"); hint.setWordWrap(True); v.addWidget(hint)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.skills_list = QListWidget()
        self.skills_list.currentRowChanged.connect(self._show_skill)
        split.addWidget(self.skills_list)
        right = QWidget(); rv = QVBoxLayout(right); rv.setContentsMargins(10, 0, 0, 0)
        self.skill_view = QTextEdit(); self.skill_view.setReadOnly(True)
        run_skill_btn = QPushButton("▶  Запустить этот навык"); run_skill_btn.setObjectName("primary")
        run_skill_btn.clicked.connect(self._run_selected_skill)
        learn_btn = QPushButton("🧠 Цикл самообучения (создать навыки из опыта)")
        learn_btn.clicked.connect(self._run_learning)
        rv.addWidget(self.skill_view, 1); rv.addWidget(run_skill_btn); rv.addWidget(learn_btn)
        split.addWidget(right); split.setSizes([340, 700])
        v.addWidget(split, 1)
        return page

    def _load_skills(self) -> None:
        self._skills = skills_module.load_skills()
        self.skills_list.clear()
        for s in self._skills:
            sched = f"  ⏰ {s['schedule_raw']}" if s["schedule_raw"] else ""
            QListWidgetItem(f"{s['name']}{sched}", self.skills_list)
        if self._skills:
            self.skills_list.setCurrentRow(0)

    def _show_skill(self, row: int) -> None:
        if 0 <= row < len(getattr(self, "_skills", [])):
            s = self._skills[row]
            self.skill_view.setPlainText(
                f"Триггеры: {', '.join(s['triggers']) or '—'}\n"
                f"Расписание: {s['schedule_raw'] or '—'}\n\n{s['body']}"
            )

    def _run_learning(self) -> None:
        try:
            import self_learning
            result = self_learning.learn_cycle(force=True)
            if result.get("skipped"):
                msg = f"Пропущено: {result['skipped']}"
            else:
                msg = (f"Создано навыков: {len(result['created'])} {result['created']}\n"
                       f"Дополнено: {len(result['updated'])} {result['updated']}")
            QMessageBox.information(self, "Самообучение", msg)
            self._load_skills()
        except Exception as e:
            QMessageBox.warning(self, "Самообучение", str(e))

    def _run_selected_skill(self) -> None:
        row = self.skills_list.currentRow()
        if 0 <= row < len(getattr(self, "_skills", [])):
            s = self._skills[row]
            self.nav.setCurrentRow(0)
            self.run_task_with_skill(s["id"], s["name"])

    # ----- 3. Клиенты -----

    def _page_clients(self) -> QWidget:
        page, v = self._page("👥 Клиенты")
        self.clients_hint = QLabel(); self.clients_hint.setObjectName("dim")
        v.addWidget(self.clients_hint)
        self.clients_table = QTableWidget(0, 6)
        self.clients_table.setHorizontalHeaderLabels(
            ["Имя", "Телефон", "Что ищет", "Стадия", "След. контакт", "Заметка"])
        self.clients_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        v.addWidget(self.clients_table, 1)
        refresh = QPushButton("Обновить"); refresh.clicked.connect(self._load_clients)
        v.addWidget(refresh, alignment=Qt.AlignmentFlag.AlignLeft)
        return page

    def _load_clients(self) -> None:
        import bitrix
        import repo_clients
        self.clients_hint.setText(
            "Источник: Bitrix24 (вебхук подключён)" if bitrix.configured()
            else "Источник: локальная мини-CRM (SQLite). Подключение Bitrix24 — УНИВЕРСАЛЬНЫЙ-АГЕНТ.md"
        )
        clients = repo_clients.list_clients()
        self.clients_table.setRowCount(len(clients))
        for i, c in enumerate(clients):
            for j, key in enumerate(["name", "phone", "wants", "stage", "nextcall", "note"]):
                self.clients_table.setItem(i, j, QTableWidgetItem(str(c.get(key, ""))))

    # ----- 4. Дневник -----

    def _page_diary(self) -> QWidget:
        page, v = self._page("🎙 Дневник")
        hint = QLabel("Кидай аудиозаметки в папку data/diary — они расшифруются и лягут "
                      "в дневник, важное попадёт в память.")
        hint.setObjectName("dim"); hint.setWordWrap(True); v.addWidget(hint)

        row = QHBoxLayout()
        self.diary_btn = QPushButton("🎙 Расшифровать новые записи"); self.diary_btn.setObjectName("primary")
        self.diary_btn.clicked.connect(self._process_diary)
        open_btn = QPushButton("Открыть папку записей")
        open_btn.clicked.connect(lambda: os.system(f'open "{__import__("agent_core").DIARY_DIR}"'))
        row.addWidget(self.diary_btn); row.addWidget(open_btn); row.addStretch()
        v.addLayout(row)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.notes_list = QListWidget()
        self.notes_list.currentTextChanged.connect(self._show_note)
        split.addWidget(self.notes_list)
        self.note_view = QTextEdit(); self.note_view.setReadOnly(True)
        split.addWidget(self.note_view); split.setSizes([280, 760])
        v.addWidget(split, 1)
        return page

    def _load_diary(self) -> None:
        self.notes_list.clear()
        d = config.DIARY_NOTES_DIR
        if os.path.isdir(d):
            for name in sorted(os.listdir(d), reverse=True):
                if name.endswith(".md"):
                    QListWidgetItem(name, self.notes_list)

    def _show_note(self, name: str) -> None:
        if not name:
            return
        path = os.path.join(config.DIARY_NOTES_DIR, name)
        try:
            with open(path, "r", encoding="utf-8") as f:
                self.note_view.setPlainText(f.read())
        except OSError:
            self.note_view.setPlainText("Не удалось открыть заметку.")

    def _process_diary(self) -> None:
        if self.diary_worker and self.diary_worker.isRunning():
            return
        self.diary_btn.setEnabled(False); self.diary_btn.setText("Расшифровываю…")
        self.diary_worker = DiaryWorker()
        self.diary_worker.finished.connect(self._diary_done)
        self.diary_worker.error.connect(self._diary_error)
        self.diary_worker.start()

    def _diary_done(self, results: list) -> None:
        self.diary_btn.setEnabled(True); self.diary_btn.setText("🎙 Расшифровать новые записи")
        QMessageBox.information(self, "Дневник",
                                f"Обработано записей: {len(results)}" if results
                                else "Новых записей нет.")
        self._load_diary()

    def _diary_error(self, msg: str) -> None:
        self.diary_btn.setEnabled(True); self.diary_btn.setText("🎙 Расшифровать новые записи")
        QMessageBox.warning(self, "Дневник", msg)

    # ----- 5. Память -----

    def _page_memory(self) -> QWidget:
        page, v = self._page("🧠 Память")
        hint = QLabel("Важное из дневника — агенты видят это в каждой задаче. Файл можно править руками.")
        hint.setObjectName("dim"); hint.setWordWrap(True); v.addWidget(hint)
        self.memory_view = QTextEdit(); self.memory_view.setReadOnly(True)
        v.addWidget(self.memory_view, 1)
        row = QHBoxLayout()
        refresh = QPushButton("Обновить"); refresh.clicked.connect(self._load_memory)
        open_btn = QPushButton("Открыть файл памяти")
        open_btn.clicked.connect(lambda: os.system(f'open "{config.PERSONAL_MEMORY_FILE}"'))
        row.addWidget(refresh); row.addWidget(open_btn); row.addStretch()
        v.addLayout(row)
        return page

    def _load_memory(self) -> None:
        text = diary.get_personal_memory(max_chars=100000)
        try:
            import knowledge_graph
            s = knowledge_graph.stats()
            graph_info = (f"🕸 Граф знаний: {s['nodes']} сущностей, {s['edges']} связей\n"
                          + "─" * 40 + "\n")
            sample = knowledge_graph.query("клиент показ жк квартира сделка", hops=0)
            if sample:
                graph_info += sample + "\n" + "─" * 40 + "\n\n"
        except Exception:
            graph_info = ""
        self.memory_view.setPlainText(
            graph_info + (text or "Память пока пуста — наговори первую заметку в дневник."))

    # ----- 6. Журнал -----

    def _page_log(self) -> QWidget:
        page, v = self._page("📜 Журнал")
        self.log_view = QPlainTextEdit(); self.log_view.setReadOnly(True)
        self.log_view.setFont(QFont("Menlo", 11))
        v.addWidget(self.log_view, 1)
        refresh = QPushButton("Обновить"); refresh.clicked.connect(self._load_log)
        v.addWidget(refresh, alignment=Qt.AlignmentFlag.AlignLeft)
        return page

    def _load_log(self) -> None:
        try:
            with open(config.ERRORS_LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[-200:]
            self.log_view.setPlainText("".join(lines))
            self.log_view.verticalScrollBar().setValue(
                self.log_view.verticalScrollBar().maximum())
        except OSError:
            self.log_view.setPlainText("Журнал пуст.")

    # ----- 7. Статус -----

    def _page_status(self) -> QWidget:
        page, v = self._page("⚙️ Статус")
        self.status_view = QTextEdit(); self.status_view.setReadOnly(True)
        v.addWidget(self.status_view, 1)
        return page

    def _load_status(self) -> None:
        def has(mod):
            try:
                __import__(mod); return "✅"
            except ImportError:
                return "❌ (pip3 install …)"

        import bitrix
        scheduled = skills_module.get_scheduled_skills()
        lines = [
            f"Режим: {config.MODE}",
            f"Локальная модель: {config.MODEL_LOCAL} @ {config.LOCAL_BASE_URL}",
            f"Таймаут локальной модели: {config.LOCAL_TIMEOUT:.0f} c",
            "",
            f"Навыков: {len(skills_module.load_skills())} (по расписанию: {len(scheduled)})",
            f"Папка навыков: {config.SKILLS_DIR}",
            f"Дневник: {config.DIARY_NOTES_DIR}",
            f"Память: {config.PERSONAL_MEMORY_FILE}",
            "",
            "Компоненты:",
            f"  Распознавание речи (faster-whisper): {has('faster_whisper')}",
            f"  Поиск в интернете (ddgs): {has('ddgs')}",
            f"  Чтение страниц (bs4): {has('bs4')}",
            f"  Браузер агента (playwright): {has('playwright')}",
            f"  Bitrix24: {'✅ подключён' if bitrix.configured() else '❌ вебхук не настроен'}",
        ]
        self.status_view.setPlainText("\n".join(lines))


# ===== Планировщик навыков (как в app.py) =====

def start_skill_scheduler():
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
    except ImportError:
        logger.log_warning("apscheduler не установлен — автозапуск навыков выключен")
        return None

    def _run_skill(skill_id: str) -> None:
        skill = skills_module.get_skill(skill_id)
        if not skill:
            return
        logger.log_info(f"Автозапуск навыка по расписанию: {skill['name']}")
        try:
            agents.orchestrate_command(
                f"Автоматический запуск по расписанию. Выполни навык: {skill['name']}",
                skill_id=skill["id"],
            )
        except Exception as e:
            logger.log_error(f"Ошибка автозапуска навыка {skill_id}: {e}")

    def _diary_job() -> None:
        try:
            diary.process_new_recordings()
        except Exception as e:
            logger.log_error(f"Ошибка обработки дневника: {e}")

    sched = BackgroundScheduler()
    scheduled = skills_module.get_scheduled_skills()
    for s in scheduled:
        params = dict(s["schedule"])
        trigger = params.pop("trigger")
        sched.add_job(_run_skill, trigger, args=[s["id"]],
                      id=f"skill-{s['id']}", replace_existing=True, **params)
    # раз в час — расшифровка новых записей дневника
    sched.add_job(_diary_job, "cron", minute=15, id="diary", replace_existing=True)

    def _learn_job() -> None:
        try:
            import self_learning
            result = self_learning.learn_cycle()
            if result.get("created") or result.get("updated"):
                logger.log_info(f"Самообучение: {result}")
        except Exception as e:
            logger.log_error(f"Ошибка самообучения: {e}")

    # раз в день в 21:30 — цикл самообучения (автосоздание навыков)
    sched.add_job(_learn_job, "cron", hour=21, minute=30, id="learn", replace_existing=True)
    sched.start()
    logger.log_info(f"Планировщик запущен: {len(scheduled)} навыков + дневник")
    return sched


def main() -> None:
    app = QApplication(sys.argv)
    scheduler = start_skill_scheduler()
    window = MainWindow()
    window.show()
    exit_code = app.exec()
    if scheduler:
        scheduler.shutdown(wait=False)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
