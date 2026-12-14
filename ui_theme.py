"""Темы оформления: корпоративный стиль в духе ERP/WMS. Один акцентный цвет, спокойные серо-синие тона."""

PALETTES = {
    "light": dict(bg="#F3F5F9", card="#FFFFFF", border="#D9DFEA", text="#1D2433", muted="#667085", accent="#2457C5",
                  accent_hover="#1B46A0", accent_soft="#E6EEFC", on_accent="#FFFFFF", header="#EEF2F8", alt="#F8FAFD",
                  select="#DCE7FB", select_text="#1D2433", danger="#B42318", danger_soft="#FDECEA", input="#FFFFFF",
                  disabled="#98A2B3",
                  marks={"low": ("#FDECEA", "#8A1C12"), "danger": ("#FDECEA", "#8A1C12"), "warn": ("#FEF4E0", "#8A4B08"),
                         "ok": ("#E7F6EC", "#05603A"), "info": ("#E6EEFC", "#1B46A0"), "muted": (None, "#8A94A6")}),
    "dark": dict(bg="#12161D", card="#1B212B", border="#2E3744", text="#E6EAF2", muted="#9AA6B8", accent="#5B8DEF",
                 accent_hover="#7AA3F5", accent_soft="#22325A", on_accent="#0E1624", header="#222A36", alt="#1F2631",
                 select="#2B3F6B", select_text="#FFFFFF", danger="#F97066", danger_soft="#3B1D1B", input="#161B23",
                 disabled="#667085",
                 marks={"low": ("#3B1D1B", "#FDA29B"), "danger": ("#3B1D1B", "#FDA29B"), "warn": ("#3A2A12", "#FEC84B"),
                        "ok": ("#14301F", "#6CE9A6"), "info": ("#22325A", "#9DBBF8"), "muted": (None, "#7C8798")}),
}


def stylesheet(p: dict, base_pt: float = 11) -> str:
    return f"""
* {{ font-size: {base_pt}pt; }}
QWidget {{ background: {p['bg']}; color: {p['text']}; }}
QDialog, QMessageBox {{ background: {p['bg']}; }}
QLabel {{ background: transparent; }}
QLabel#Muted {{ color: {p['muted']}; }}
QLabel#PageTitle {{ font-size: {base_pt + 5}pt; font-weight: 600; }}
QLabel#BlockTitle {{ font-size: {base_pt + 1.5}pt; font-weight: 600; }}
QLabel#CardTitle {{ color: {p['muted']}; font-size: {base_pt - 0.5}pt; }}
QLabel#CardValue {{ font-size: {base_pt + 11}pt; font-weight: 700; }}
QLabel#CardValue[alert="true"] {{ color: {p['danger']}; }}
QLabel#CardSub {{ color: {p['muted']}; font-size: {base_pt - 1}pt; }}
QLabel#Banner {{ background: {p['danger_soft']}; color: {p['danger']}; border: 1px solid {p['danger']};
                 border-radius: 6px; padding: 8px 12px; }}
QLabel#Empty {{ color: {p['muted']}; font-size: {base_pt + 1}pt; padding: 30px; }}
QFrame#TopBar QLabel#Demo {{ background: #FEF4E0; color: #8A4B08; border-radius: 4px; padding: 2px 10px; font-weight: 600; }}
QFrame#TopBar {{ background: {p['card']}; border-bottom: 1px solid {p['border']}; }}
QFrame#TopBar QLabel {{ background: transparent; }}
QLabel#AppTitle {{ font-size: {base_pt + 3}pt; font-weight: 700; color: {p['accent']}; }}
QFrame#Card, QFrame#Block {{ background: {p['card']}; border: 1px solid {p['border']}; border-radius: 8px; }}
QFrame#Card QLabel, QFrame#Block QLabel {{ background: transparent; }}
QListWidget#Nav {{ background: {p['card']}; border: none; border-right: 1px solid {p['border']}; outline: 0; padding: 8px 6px; }}
QListWidget#Nav::item {{ padding: 10px 14px; margin: 1px 0; border-radius: 6px; color: {p['text']}; }}
QListWidget#Nav::item:hover {{ background: {p['header']}; }}
QListWidget#Nav::item:selected {{ background: {p['accent_soft']}; color: {p['accent']}; font-weight: 600; }}
QTableWidget {{ background: {p['card']}; alternate-background-color: {p['alt']}; gridline-color: transparent;
               border: 1px solid {p['border']}; border-radius: 6px; selection-background-color: {p['select']};
               selection-color: {p['select_text']}; font-size: {base_pt - 0.5}pt; }}
QTableWidget::item {{ padding: 5px 8px; border: none; }}
QHeaderView::section {{ background: {p['header']}; color: {p['text']}; font-weight: 600; border: none;
                       border-right: 1px solid {p['border']}; border-bottom: 1px solid {p['border']}; padding: 8px; }}
QTableCornerButton::section {{ background: {p['header']}; border: none; }}
QPushButton {{ background: {p['card']}; color: {p['text']}; border: 1px solid {p['border']}; border-radius: 6px;
              padding: 7px 16px; }}
QPushButton:hover {{ border-color: {p['accent']}; color: {p['accent']}; }}
QPushButton:pressed {{ background: {p['accent_soft']}; }}
QPushButton:disabled {{ color: {p['disabled']}; background: {p['header']}; border-color: {p['border']}; }}
QPushButton[kind="primary"] {{ background: {p['accent']}; color: {p['on_accent']}; border-color: {p['accent']}; font-weight: 600; }}
QPushButton[kind="primary"]:hover {{ background: {p['accent_hover']}; color: {p['on_accent']}; }}
QPushButton[kind="primary"]:disabled {{ background: {p['header']}; color: {p['disabled']}; border-color: {p['border']}; }}
QPushButton[kind="danger"] {{ color: {p['danger']}; border-color: {p['danger']}; }}
QPushButton[kind="danger"]:hover {{ background: {p['danger_soft']}; color: {p['danger']}; }}
QPushButton[kind="danger"]:disabled {{ color: {p['disabled']}; border-color: {p['border']}; }}
QPushButton[kind="flat"] {{ border: none; background: transparent; color: {p['accent']}; padding: 6px 10px; }}
QLineEdit, QComboBox, QDoubleSpinBox, QSpinBox, QDateEdit, QTextEdit, QTextBrowser {{
    background: {p['input']}; border: 1px solid {p['border']}; border-radius: 6px; padding: 5px 8px;
    selection-background-color: {p['select']}; selection-color: {p['select_text']}; }}
QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus, QSpinBox:focus, QDateEdit:focus, QTextEdit:focus {{
    border: 1px solid {p['accent']}; }}
QComboBox QAbstractItemView {{ background: {p['card']}; border: 1px solid {p['border']}; selection-background-color: {p['select']};
                               selection-color: {p['select_text']}; }}
QTabWidget::pane {{ border: none; top: -1px; }}
QTabBar::tab {{ background: transparent; padding: 9px 18px; margin-right: 2px; color: {p['muted']}; border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {p['accent']}; border-bottom: 2px solid {p['accent']}; font-weight: 600; }}
QTabBar::tab:hover {{ color: {p['text']}; }}
QToolTip {{ background: {p['card']}; color: {p['text']}; border: 1px solid {p['border']}; padding: 6px; }}
QScrollBar:vertical {{ background: transparent; width: 12px; }}
QScrollBar::handle:vertical {{ background: {p['border']}; border-radius: 5px; min-height: 30px; }}
QScrollBar:horizontal {{ background: transparent; height: 12px; }}
QScrollBar::handle:horizontal {{ background: {p['border']}; border-radius: 5px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QCheckBox {{ spacing: 8px; }}
QStatusBar {{ background: {p['card']}; border-top: 1px solid {p['border']}; color: {p['muted']}; }}
"""
