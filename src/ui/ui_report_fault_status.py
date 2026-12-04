# src/ui/ui_report_fault_status.py
import datetime
from PyQt5.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QWidget, QLabel,
                             QPushButton, QTableWidget, QTableWidgetItem, QHeaderView,
                             QComboBox, QMessageBox, QRadioButton, QFileDialog, QCheckBox)
from PyQt5.QtCore import Qt
from PyQt5 import QtGui

from shared import db_manager

try:
    import openpyxl
    from openpyxl.styles import Font, Alignment, Border, Side, PatternFill
except ImportError:
    openpyxl = None


def build_filter_sql(use_warn: bool, use_alarm: bool, use_trip: bool) -> str:
    """체크박스 선택 상태에 맞는 WHERE 조건절 생성"""
    clauses = []
    if use_warn:
        clauses.append("event_type = 'WARN'")
    if use_alarm and use_trip:
        clauses.append("event_type IN ('ALARM', 'TRIP')")
    elif use_alarm:
        clauses.append("(event_type = 'ALARM' AND event_msg NOT LIKE '%%트립%%')")
    elif use_trip:
        clauses.append("(event_type = 'TRIP' OR (event_type = 'ALARM' AND event_msg LIKE '%%트립%%'))")

    if not clauses:
        return "1 = 0"
    return "(" + " OR ".join(clauses) + ")"


# =====================================================================
# 🔍 1. 원자료 상세 보기 팝업창 (특정 기기/항목 행 더블클릭 시 실행)
# =====================================================================
class FaultDataDetailDialog(QDialog):
    def __init__(self, target_period, event_type, equipment_name, event_msg, parent=None):
        super().__init__(parent)
        self.target_period = target_period
        self.event_type = event_type
        self.equipment_name = equipment_name
        self.event_msg = event_msg

        self.setWindowTitle(f"🔍 [{self.target_period}] 상세 발생 이력 ({self.event_type}) - {self.event_msg}")
        self.resize(1050, 600)
        self.init_ui()
        self.load_detail_data()

    def init_ui(self):
        layout = QVBoxLayout(self)

        color = "#d35400" if self.event_type == "WARN" else "#c0392b"
        lbl_title = QLabel(f"[{self.target_period}] [{self.event_type}] '{self.event_msg}' 상세 발생 내역")
        lbl_title.setStyleSheet(f"font-size: 16px; font-weight: bold; color: {color};")
        layout.addWidget(lbl_title)

        self.table = QTableWidget()
        headers = ["발생 시간", "분류", "설비/태그명", "발생 내용", "조치 내역", "해제 시간", "소요(분)", "조치자"]
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        self.table.setColumnWidth(0, 150)
        self.table.setColumnWidth(1, 75)
        self.table.setColumnWidth(2, 120)
        self.table.setColumnWidth(3, 240)
        self.table.setColumnWidth(4, 180)
        self.table.setColumnWidth(5, 150)
        self.table.setColumnWidth(6, 75)
        self.table.setColumnWidth(7, 80)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)

        btn_close = QPushButton("닫기")
        btn_close.clicked.connect(self.accept)
        layout.addWidget(btn_close)

    def load_detail_data(self):
        try:
            conn = db_manager.get_db_raw_connection()
            c = conn.cursor()

            like_pattern = f"{self.target_period}%"
            query = """
                SELECT 
                    DATE_FORMAT(occurred_at, '%%Y-%%m-%%d %%H:%%i:%%s'),
                    event_type,
                    equipment_name,
                    event_msg,
                    IFNULL(action_taken, '미조치'),
                    IFNULL(DATE_FORMAT(cleared_at, '%%Y-%%m-%%d %%H:%%i:%%s'), '진행중'),
                    IFNULL(ROUND(duration_seconds / 60.0, 1), 0.0),
                    operator_name
                FROM alarm_event_logs 
                WHERE DATE_FORMAT(occurred_at, '%%Y-%%m-%%d') LIKE %s
                  AND event_type = %s
                  AND equipment_name = %s
                  AND event_msg = %s
                ORDER BY occurred_at DESC
            """
            c.execute(query, (like_pattern, self.event_type, self.equipment_name, self.event_msg))
            rows = c.fetchall()

            self.table.setRowCount(len(rows))
            for r_idx, row in enumerate(rows):
                for c_idx, val in enumerate(row):
                    txt = str(val) if val is not None else "-"
                    item = QTableWidgetItem(txt)
                    item.setTextAlignment(Qt.AlignCenter)

                    if c_idx == 1:
                        if txt == "WARN":
                            item.setForeground(QtGui.QColor("#d35400"))
                        elif txt in ("ALARM", "TRIP"):
                            item.setForeground(Qt.red)
                        item.setFont(QtGui.QFont("Arial", 10, QtGui.QFont.Bold))
                    elif c_idx == 4 and txt == "미조치" and row[1] != "WARN":
                        item.setForeground(Qt.red)
                        item.setFont(QtGui.QFont("Arial", 10, QtGui.QFont.Bold))

                    self.table.setItem(r_idx, c_idx, item)

            c.close()
            conn.close()
        except Exception as e:
            print(f"상세 데이터 로딩 에러: {e}")


# =====================================================================
# 📋 2. 선택 분류(WARN/ALARM/TRIP) 기간 전체 발생 리스트 팝업창
# =====================================================================
class AllEventsListDialog(QDialog):
    def __init__(self, target_period, use_warn, use_alarm, use_trip, parent=None):
        super().__init__(parent)
        self.target_period = target_period
        self.use_warn = use_warn
        self.use_alarm = use_alarm
        self.use_trip = use_trip

        selected_names = []
        if use_warn:
            selected_names.append("WARN")
        if use_alarm:
            selected_names.append("ALARM")
        if use_trip:
            selected_names.append("TRIP")
        self.filter_label = ", ".join(selected_names) if selected_names else "선택 없음"

        self.setWindowTitle(f"📋 [{self.target_period}] 전체 발생 리스트 ({self.filter_label})")
        self.resize(1150, 650)
        self.setWindowFlags(self.windowFlags() | Qt.WindowMaximizeButtonHint | Qt.WindowMinimizeButtonHint)
        self.init_ui()
        self.load_all_list()

    def init_ui(self):
        layout = QVBoxLayout(self)

        self.lbl_title = QLabel(f"[{self.target_period}] 선택 분류({self.filter_label}) 전체 발생 내역")
        self.lbl_title.setStyleSheet("font-size: 17px; font-weight: bold; color: #2c3e50;")
        layout.addWidget(self.lbl_title)

        self.table = QTableWidget()
        headers = ["발생 시간", "분류", "설비/태그명", "이벤트/경고 내용", "조치 내역", "해제/종료 시간", "소요(초)", "조치자"]
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        self.table.setColumnWidth(0, 150)
        self.table.setColumnWidth(1, 75)
        self.table.setColumnWidth(2, 120)
        self.table.setColumnWidth(3, 330)
        self.table.setColumnWidth(4, 160)
        self.table.setColumnWidth(5, 150)
        self.table.setColumnWidth(6, 70)
        self.table.setColumnWidth(7, 80)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setAlternatingRowColors(True)
        layout.addWidget(self.table)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        btn_export = QPushButton("📊 리스트 엑셀 저장")
        btn_export.setStyleSheet("background-color: #27ae60; color: white; font-weight: bold; padding: 7px 15px;")
        btn_export.clicked.connect(self.export_list_to_excel)
        btn_layout.addWidget(btn_export)

        btn_close = QPushButton("닫기")
        btn_close.setStyleSheet("background-color: #7f8c8d; color: white; font-weight: bold; padding: 7px 25px;")
        btn_close.clicked.connect(self.accept)
        btn_layout.addWidget(btn_close)

        layout.addLayout(btn_layout)

    def load_all_list(self):
        try:
            conn = db_manager.get_db_raw_connection()
            c = conn.cursor()

            like_pattern = f"{self.target_period}%"
            filter_sql = build_filter_sql(self.use_warn, self.use_alarm, self.use_trip)

            query = f"""
                SELECT 
                    DATE_FORMAT(occurred_at, '%%Y-%%m-%%d %%H:%%i:%%s'),
                    CASE 
                        WHEN event_type = 'ALARM' AND event_msg LIKE '%%트립%%' THEN 'TRIP'
                        ELSE event_type
                    END AS display_type,
                    equipment_name,
                    event_msg,
                    IFNULL(action_taken, '미조치'),
                    IFNULL(DATE_FORMAT(cleared_at, '%%Y-%%m-%%d %%H:%%i:%%s'), '진행중'),
                    IFNULL(duration_seconds, 0),
                    operator_name
                FROM alarm_event_logs
                WHERE DATE_FORMAT(occurred_at, '%%Y-%%m-%%d') LIKE %s
                  AND {filter_sql}
                ORDER BY occurred_at DESC
            """
            c.execute(query, (like_pattern,))
            rows = c.fetchall()

            self.lbl_title.setText(
                f"[{self.target_period}] 선택 분류({self.filter_label}) 전체 발생 내역 - 총 {len(rows)}건"
            )
            self.table.setRowCount(len(rows))

            for r_idx, row in enumerate(rows):
                disp_type = row[1]
                for c_idx, val in enumerate(row):
                    txt = str(val) if val is not None else "-"
                    item = QTableWidgetItem(txt)
                    if c_idx != 3:
                        item.setTextAlignment(Qt.AlignCenter)

                    if c_idx == 1:
                        if disp_type == "WARN":
                            item.setForeground(QtGui.QColor("#d35400"))
                        elif disp_type == "TRIP":
                            item.setForeground(Qt.red)
                        elif disp_type == "ALARM":
                            item.setForeground(QtGui.QColor("#c0392b"))
                        item.setFont(QtGui.QFont("Arial", 10, QtGui.QFont.Bold))
                    elif c_idx == 4 and txt == "미조치" and disp_type != "WARN":
                        item.setForeground(Qt.red)
                        item.setFont(QtGui.QFont("Arial", 10, QtGui.QFont.Bold))

                    self.table.setItem(r_idx, c_idx, item)

            c.close()
            conn.close()
        except Exception as e:
            QMessageBox.warning(self, "리스트 조회 오류", f"발생 리스트를 불러오는 중 오류가 발생했습니다.\n{e}")

    def export_list_to_excel(self):
        if openpyxl is None:
            QMessageBox.critical(self, "라이브러리 누락", "openpyxl 라이브러리가 설치되어 있지 않습니다.")
            return

        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M")
        default_filename = f"이상경고_발생리스트_{self.target_period}_{timestamp}.xlsx"
        save_path, _ = QFileDialog.getSaveFileName(self, "엑셀 파일 저장 위치 선택", default_filename, "Excel Files (*.xlsx)")
        if not save_path:
            return

        try:
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "발생 리스트"

            col_count = self.table.columnCount()
            headers = [self.table.horizontalHeaderItem(c).text() for c in range(col_count)]
            ws.append(headers)

            header_fill = PatternFill(start_color="D6EAF8", end_color="D6EAF8", fill_type="solid")
            thin_border = Border(left=Side(style='thin'), right=Side(style='thin'),
                                 top=Side(style='thin'), bottom=Side(style='thin'))

            for c in range(1, col_count + 1):
                cell = ws.cell(row=1, column=c)
                cell.fill = header_fill
                cell.font = Font(bold=True)
                cell.alignment = Alignment(horizontal="center", vertical="center")
                cell.border = thin_border
                ws.column_dimensions[openpyxl.utils.get_column_letter(c)].width = 18
            ws.column_dimensions['D'].width = 48

            for r in range(self.table.rowCount()):
                row_vals = [self.table.item(r, c).text() if self.table.item(r, c) else "" for c in range(col_count)]
                ws.append(row_vals)
                for c in range(1, col_count + 1):
                    cell = ws.cell(row=r + 2, column=c)
                    cell.border = thin_border
                    if c != 4:
                        cell.alignment = Alignment(horizontal="center", vertical="center")

            wb.save(save_path)
            QMessageBox.information(self, "저장 완료", f"전체 발생 리스트가 엑셀로 저장되었습니다.\n\n위치: {save_path}")
        except Exception as e:
            QMessageBox.critical(self, "저장 실패", f"엑셀 생성 중 오류가 발생했습니다.\n{e}")


# =====================================================================
# 🚨 3. 미조치 알람 전용 팝업창
# =====================================================================
class PendingFaultsDialog(QDialog):
    def __init__(self, target_period, parent=None):
        super().__init__(parent)
        self.target_period = target_period

        self.setWindowTitle(f"🚨 [{self.target_period}] 현재 미조치 장애 상세 내역")
        self.resize(900, 500)
        self.init_ui()
        self.load_pending_data()

    def init_ui(self):
        layout = QVBoxLayout(self)

        lbl_title = QLabel(f"[{self.target_period}] 조치 대기 중인(미조치) 장애 전체 목록")
        lbl_title.setStyleSheet("font-size: 16px; font-weight: bold; color: #e74c3c;")
        layout.addWidget(lbl_title)

        self.table = QTableWidget()
        headers = ["발생 시간", "설비 태그명", "장애 내용", "조치 상태"]
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        layout.addWidget(self.table)

        btn_close = QPushButton("닫기")
        btn_close.clicked.connect(self.accept)
        layout.addWidget(btn_close)

    def load_pending_data(self):
        try:
            conn = db_manager.get_db_raw_connection()
            c = conn.cursor()

            like_pattern = f"{self.target_period}%"
            query = """
                SELECT 
                    DATE_FORMAT(occurred_at, '%%Y-%%m-%%d %%H:%%i:%%s'),
                    equipment_name,
                    event_msg,
                    IFNULL(action_taken, '미조치')
                FROM alarm_event_logs 
                WHERE DATE_FORMAT(occurred_at, '%%Y-%%m-%%d') LIKE %s
                  AND event_type IN ('ALARM', 'TRIP')
                  AND (cleared_at IS NULL OR action_taken = '미조치')
                ORDER BY occurred_at DESC
            """
            c.execute(query, (like_pattern,))
            rows = c.fetchall()

            self.table.setRowCount(len(rows))
            for r_idx, row in enumerate(rows):
                for c_idx, val in enumerate(row):
                    txt = str(val) if val is not None else "-"
                    item = QTableWidgetItem(txt)
                    item.setTextAlignment(Qt.AlignCenter)

                    if c_idx == 3:
                        item.setForeground(Qt.red)
                        item.setFont(QtGui.QFont("Arial", 10, QtGui.QFont.Bold))

                    self.table.setItem(r_idx, c_idx, item)

            c.close()
            conn.close()
        except Exception as e:
            print(f"미조치 데이터 로딩 에러: {e}")


# =====================================================================
# 📊 4. 메인 장애/알람/경고 통계 보고서 창
# =====================================================================
class FaultStatusReportDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("🚨 설비 장애·알람 및 경고(WARN) 발생/조치 통계 보고서")
        self.resize(1250, 720)
        self.setWindowFlags(self.windowFlags() | Qt.WindowMaximizeButtonHint | Qt.WindowMinimizeButtonHint)
        self.init_ui()

    def init_ui(self):
        main_layout = QVBoxLayout(self)

        # 1. 타이틀
        title = QLabel("설비 장애(ALARM/TRIP) 및 경고(WARN) 발생 빈도 · 평균 조치 시간(MTTR) 분석")
        title.setStyleSheet("font-size: 20px; font-weight: bold; color: #c0392b;")
        title.setAlignment(Qt.AlignCenter)
        main_layout.addWidget(title)

        # 2. 조회 컨트롤 영역
        ctrl_layout = QHBoxLayout()

        self.radio_monthly = QRadioButton("월간 통계")
        self.radio_yearly = QRadioButton("연간 통계")
        self.radio_monthly.setChecked(True)

        self.radio_monthly.toggled.connect(self.toggle_ui)
        self.radio_yearly.toggled.connect(self.toggle_ui)

        ctrl_layout.addWidget(self.radio_monthly)
        ctrl_layout.addWidget(self.radio_yearly)
        ctrl_layout.addSpacing(15)

        self.combo_month = QComboBox()
        self.combo_year = QComboBox()

        now = datetime.datetime.now()
        for i in range(12):
            self.combo_month.addItem((now - datetime.timedelta(days=30 * i)).strftime("%Y-%m"))
        for i in range(5):
            self.combo_year.addItem(str(now.year - i))

        self.combo_year.setVisible(False)

        ctrl_layout.addWidget(self.combo_month)
        ctrl_layout.addWidget(self.combo_year)
        ctrl_layout.addSpacing(20)

        # 🌟 분류 다중 선택 체크박스 (WARN / ALARM / TRIP)
        lbl_filter = QLabel("<b>조회 분류:</b>")
        ctrl_layout.addWidget(lbl_filter)

        self.chk_warn = QCheckBox("⚠️ 경고(WARN)")
        self.chk_alarm = QCheckBox("🚨 알람(ALARM)")
        self.chk_trip = QCheckBox("⚡ 트립(TRIP)")

        self.chk_warn.setChecked(True)
        self.chk_alarm.setChecked(True)
        self.chk_trip.setChecked(True)

        self.chk_warn.setStyleSheet("font-weight: bold; color: #d35400;")
        self.chk_alarm.setStyleSheet("font-weight: bold; color: #c0392b;")
        self.chk_trip.setStyleSheet("font-weight: bold; color: #8e44ad;")

        self.chk_warn.stateChanged.connect(self.load_statistics_data)
        self.chk_alarm.stateChanged.connect(self.load_statistics_data)
        self.chk_trip.stateChanged.connect(self.load_statistics_data)

        ctrl_layout.addWidget(self.chk_warn)
        ctrl_layout.addWidget(self.chk_alarm)
        ctrl_layout.addWidget(self.chk_trip)
        ctrl_layout.addSpacing(15)

        btn_search = QPushButton("통계 조회")
        btn_search.setStyleSheet("background-color: #34495e; color: white; font-weight: bold; padding: 5px 15px;")
        btn_search.clicked.connect(self.load_statistics_data)
        ctrl_layout.addWidget(btn_search)

        ctrl_layout.addStretch()
        main_layout.addLayout(ctrl_layout)

        # 3. 요약 대시보드 영역 (경고 발생 카드 추가)
        summary_layout = QHBoxLayout()

        self.lbl_total_alarms = self.create_summary_card("장애/트립 발생", "0 건", "#34495e")
        self.lbl_total_warns = self.create_summary_card("경고(WARN) 발생", "0 건", "#d35400")
        self.lbl_pending_alarms = self.create_summary_card("현재 미조치(장애)", "0 건", "#e74c3c")
        self.lbl_avg_repair_time = self.create_summary_card("평균 조치 시간(장애)", "0.0 분", "#27ae60")

        summary_layout.addWidget(self.lbl_total_alarms)
        summary_layout.addWidget(self.lbl_total_warns)
        summary_layout.addWidget(self.lbl_pending_alarms)
        summary_layout.addWidget(self.lbl_avg_repair_time)
        main_layout.addLayout(summary_layout)

        # 4. 통계 테이블 (분류 열 및 원본 event_type 히든 열 포함)
        self.table = QTableWidget()
        self.headers = [
            "설비/태그명(Hidden)", "원본분류(Hidden)",
            "발생 순위", "분류", "발생 내용", "설비 태그명",
            "발생 횟수", "미조치 건수", "평균 조치 소요시간(분)"
        ]
        self.table.setColumnCount(len(self.headers))
        self.table.setHorizontalHeaderLabels(self.headers)

        self.table.setColumnHidden(0, True)
        self.table.setColumnHidden(1, True)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(6, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(7, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(8, QHeaderView.ResizeToContents)

        self.table.setAlternatingRowColors(True)
        self.table.cellDoubleClicked.connect(self.on_row_double_clicked)

        main_layout.addWidget(QLabel("※ 통계표 항목을 더블클릭하면 해당 항목의 상세 발생 일시와 내역 원본을 확인할 수 있습니다."))
        main_layout.addWidget(self.table)

        # 5. 하단 버튼 영역
        bottom_layout = QHBoxLayout()

        self.btn_all_list = QPushButton("📋 선택 분류 전체 발생 리스트")
        self.btn_all_list.setStyleSheet("background-color: #2980b9; color: white; font-weight: bold; padding: 8px 15px;")
        self.btn_all_list.clicked.connect(self.open_all_list_dialog)
        bottom_layout.addWidget(self.btn_all_list)

        bottom_layout.addStretch()

        self.btn_show_pending = QPushButton("🚨 미조치 상세내역")
        self.btn_show_pending.setStyleSheet("background-color: #e74c3c; color: white; font-weight: bold; padding: 8px 15px;")
        self.btn_show_pending.clicked.connect(self.open_pending_dialog)
        bottom_layout.addWidget(self.btn_show_pending)

        self.btn_export = QPushButton("📊 엑셀 내보내기")
        self.btn_export.setStyleSheet("background-color: #27ae60; color: white; font-weight: bold; padding: 8px 15px;")
        self.btn_export.clicked.connect(self.export_to_excel)
        bottom_layout.addWidget(self.btn_export)

        btn_close = QPushButton("닫기")
        btn_close.setStyleSheet("background-color: #7f8c8d; color: white; font-weight: bold; padding: 8px 30px;")
        btn_close.clicked.connect(self.accept)
        bottom_layout.addWidget(btn_close)

        main_layout.addLayout(bottom_layout)

        self.load_statistics_data()

    def create_summary_card(self, title, value, color):
        lbl = QLabel(f"{title}\n{value}")
        lbl.setAlignment(Qt.AlignCenter)
        lbl.setStyleSheet(f"""
            background-color: {color}; color: white; 
            font-size: 16px; font-weight: bold; 
            padding: 15px; border-radius: 8px;
        """)
        return lbl

    def update_summary_card(self, lbl_widget, title, value):
        lbl_widget.setText(f"{title}\n{value}")

    def toggle_ui(self):
        if self.radio_monthly.isChecked():
            self.combo_month.setVisible(True)
            self.combo_year.setVisible(False)
        else:
            self.combo_month.setVisible(False)
            self.combo_year.setVisible(True)
        self.load_statistics_data()

    def load_statistics_data(self):
        target_period = self.combo_month.currentText() if self.radio_monthly.isChecked() else self.combo_year.currentText()
        like_pattern = f"{target_period}%"

        use_warn = self.chk_warn.isChecked()
        use_alarm = self.chk_alarm.isChecked()
        use_trip = self.chk_trip.isChecked()

        if not (use_warn or use_alarm or use_trip):
            self.table.setRowCount(0)
            self.update_summary_card(self.lbl_total_alarms, "장애/트립 발생", "0 건")
            self.update_summary_card(self.lbl_total_warns, "경고(WARN) 발생", "0 건")
            self.update_summary_card(self.lbl_pending_alarms, "현재 미조치(장애)", "0 건")
            self.update_summary_card(self.lbl_avg_repair_time, "평균 조치 시간(장애)", "0.0 분")
            return

        filter_sql = build_filter_sql(use_warn, use_alarm, use_trip)

        try:
            conn = db_manager.get_db_raw_connection()
            c = conn.cursor()

            query = f"""
                SELECT 
                    equipment_name,
                    event_type,
                    CASE 
                        WHEN event_type = 'ALARM' AND event_msg LIKE '%%트립%%' THEN 'TRIP'
                        ELSE event_type
                    END AS display_type,
                    event_msg,
                    COUNT(event_id) as freq_count,
                    SUM(CASE 
                        WHEN event_type IN ('ALARM', 'TRIP') AND (cleared_at IS NULL OR action_taken = '미조치') 
                        THEN 1 ELSE 0 
                    END) as pending_count,
                    IFNULL(AVG(CASE WHEN event_type IN ('ALARM', 'TRIP') THEN duration_seconds ELSE NULL END), 0) as avg_duration
                FROM alarm_event_logs
                WHERE DATE_FORMAT(occurred_at, '%%Y-%%m-%%d') LIKE %s
                  AND {filter_sql}
                GROUP BY equipment_name, event_type, display_type, event_msg
                ORDER BY freq_count DESC
            """
            c.execute(query, (like_pattern,))
            rows = c.fetchall()

            total_faults = 0
            total_warns = 0
            total_pending = 0
            sum_fault_duration = 0.0

            self.table.setRowCount(len(rows))

            for r_idx, row in enumerate(rows):
                equip_name, raw_type, disp_type, event_msg, freq_count, pending_count, avg_duration_sec = row

                if raw_type == "WARN":
                    total_warns += freq_count
                else:
                    total_faults += freq_count
                    total_pending += int(pending_count)
                    sum_fault_duration += (float(avg_duration_sec) * freq_count)

                self.set_table_item(r_idx, 0, equip_name)
                self.set_table_item(r_idx, 1, raw_type)
                self.set_table_item(r_idx, 2, f"{r_idx + 1}위")

                # 분류 열 스타일링
                item_type = QTableWidgetItem(disp_type)
                item_type.setTextAlignment(Qt.AlignCenter)
                item_type.setFont(QtGui.QFont("Arial", 10, QtGui.QFont.Bold))
                if disp_type == "WARN":
                    item_type.setForeground(QtGui.QColor("#d35400"))
                elif disp_type == "TRIP":
                    item_type.setForeground(Qt.red)
                else:
                    item_type.setForeground(QtGui.QColor("#c0392b"))
                self.table.setItem(r_idx, 3, item_type)

                self.set_table_item(r_idx, 4, event_msg)
                self.set_table_item(r_idx, 5, equip_name)
                self.set_table_item(r_idx, 6, f"{freq_count}회")

                if raw_type == "WARN":
                    self.set_table_item(r_idx, 7, "해당없음")
                    self.set_table_item(r_idx, 8, "해당없음")
                else:
                    item_pending = QTableWidgetItem(f"{pending_count}건")
                    item_pending.setTextAlignment(Qt.AlignCenter)
                    if int(pending_count) > 0:
                        item_pending.setForeground(Qt.red)
                        item_pending.setFont(QtGui.QFont("Arial", 10, QtGui.QFont.Bold))
                    self.table.setItem(r_idx, 7, item_pending)

                    avg_min = round(float(avg_duration_sec) / 60.0, 1)
                    self.set_table_item(r_idx, 8, f"{avg_min}분")

            c.close()
            conn.close()

            # 요약 대시보드 갱신
            self.update_summary_card(self.lbl_total_alarms, "장애/트립 발생", f"{total_faults} 건")
            self.update_summary_card(self.lbl_total_warns, "경고(WARN) 발생", f"{total_warns} 건")
            self.update_summary_card(self.lbl_pending_alarms, "현재 미조치(장애)", f"{total_pending} 건")

            overall_avg_min = round((sum_fault_duration / total_faults) / 60.0, 1) if total_faults > 0 else 0.0
            self.update_summary_card(self.lbl_avg_repair_time, "평균 조치 시간(장애)", f"{overall_avg_min} 분")

        except Exception as e:
            print(f"장애/경고 통계 로딩 에러: {e}")
            QMessageBox.warning(self, "데이터 조회 오류", f"통계 데이터를 불러오는 중 오류가 발생했습니다.\n{e}")

    def set_table_item(self, row, col, text):
        item = QTableWidgetItem(text)
        item.setTextAlignment(Qt.AlignCenter)
        self.table.setItem(row, col, item)

    def on_row_double_clicked(self, row, column):
        target_period = self.combo_month.currentText() if self.radio_monthly.isChecked() else self.combo_year.currentText()
        equip_name = self.table.item(row, 0).text()
        raw_type = self.table.item(row, 1).text()
        event_msg = self.table.item(row, 4).text()

        dialog = FaultDataDetailDialog(target_period, raw_type, equip_name, event_msg, self)
        dialog.exec_()

    def open_all_list_dialog(self):
        """선택된 분류(WARN/ALARM/TRIP)의 기간 전체 발생 리스트 팝업 실행"""
        if not (self.chk_warn.isChecked() or self.chk_alarm.isChecked() or self.chk_trip.isChecked()):
            QMessageBox.information(self, "선택 안내", "조회할 분류(WARN, ALARM, TRIP)를 하나 이상 선택해 주세요.")
            return

        target_period = self.combo_month.currentText() if self.radio_monthly.isChecked() else self.combo_year.currentText()
        dialog = AllEventsListDialog(
            target_period,
            self.chk_warn.isChecked(),
            self.chk_alarm.isChecked(),
            self.chk_trip.isChecked(),
            self
        )
        dialog.exec_()

    def open_pending_dialog(self):
        """하단 버튼 클릭 시 미조치 알람 팝업 실행"""
        target_period = self.combo_month.currentText() if self.radio_monthly.isChecked() else self.combo_year.currentText()
        dialog = PendingFaultsDialog(target_period, self)
        dialog.exec_()

    def export_to_excel(self):
        if openpyxl is None:
            QMessageBox.critical(self, "라이브러리 누락", "openpyxl 라이브러리가 설치되어 있지 않습니다.")
            return

        target_str = self.combo_month.currentText() if self.radio_monthly.isChecked() else self.combo_year.currentText()
        period = "월간" if self.radio_monthly.isChecked() else "연간"

        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M")
        default_filename = f"장애경고발생_{period}통계_{target_str}_{timestamp}.xlsx"

        save_path, _ = QFileDialog.getSaveFileName(self, "엑셀 파일 저장 위치 선택", default_filename, "Excel Files (*.xlsx)")
        if not save_path:
            return

        try:
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = f"{period} 이상경고 통계"

            col_count = self.table.columnCount()
            # 숨김 열(0, 1번) 제외하고 2번 열부터 내보내기
            headers = [self.table.horizontalHeaderItem(c).text() for c in range(2, col_count)]
            ws.append(headers)

            header_fill = PatternFill(start_color="FADBD8", end_color="FADBD8", fill_type="solid")
            thin_border = Border(left=Side(style='thin'), right=Side(style='thin'),
                                 top=Side(style='thin'), bottom=Side(style='thin'))

            for idx in range(1, len(headers) + 1):
                cell = ws.cell(row=1, column=idx)
                cell.fill = header_fill
                cell.font = Font(bold=True)
                cell.alignment = Alignment(horizontal="center", vertical="center")
                cell.border = thin_border
                ws.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = 20

            ws.column_dimensions['C'].width = 42  # 발생 내용 열 너비 확대

            row_count = self.table.rowCount()
            for r in range(row_count):
                row_data = []
                for c in range(2, col_count):
                    item = self.table.item(r, c)
                    raw_text = item.text() if item else ""
                    cleaned = raw_text.replace('회', '').replace('건', '').replace('위', '').replace('분', '').strip()

                    try:
                        val = float(cleaned)
                        if val.is_integer():
                            val = int(val)
                        row_data.append(val)
                    except ValueError:
                        row_data.append(raw_text)

                ws.append(row_data)

                current_row = r + 2
                for idx in range(1, len(headers) + 1):
                    cell = ws.cell(row=current_row, column=idx)
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                    cell.border = thin_border

            wb.save(save_path)
            QMessageBox.information(self, "출력 완료", f"통계 데이터가 엑셀로 저장되었습니다.\n\n위치: {save_path}")

        except Exception as e:
            QMessageBox.critical(self, "출력 실패", f"엑셀 파일 생성 중 오류가 발생했습니다.\n{e}")