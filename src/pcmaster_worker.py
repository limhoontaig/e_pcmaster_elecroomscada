# pcmaster_worker.py
import time
import os
import sys
import platform
import struct
import configparser

from datetime import datetime
from PyQt5.QtCore import QObject, pyqtSignal

from pymodbus.client import ModbusSerialClient 

from shared import db_manager
from src import event_manager
from shared.db_manager import DATA_LABELS, get_db_raw_connection
from src.ac_controller import ac_manager 

COMMAND_MAP = {
    100: "TR 냉각 자동(ON)/수동(OFF) 모드 전환",
    101: "TR 냉각 전체 수동 기동",
    102: "TR1 수동 기동 스위치",
    103: "TR2 수동 기동 스위치",
    104: "TR3 수동 기동 스위치",
    116: "배기휀(EF) 수동 기동 스위치",
    117: "급기휀(SF) 수동 기동 스위치"
}

# 온도 7개 항목 연속 동일 감지 기준 횟수(약 1분 간격 저장 기준 10회 = 약 10분)
TEMP_STUCK_THRESHOLD = 20
TEMP_INDICES = [0, 1, 2, 3, 26, 37, 48]


def safe_modbus_call(func, address, count=None, value=None, values=None, slave_id=1):
    for key in ["slave", "unit", "slave_id", "device_id"]:
        kwargs = {key: slave_id}
        if count is not None: kwargs['count'] = count
        if value is not None: kwargs['value'] = value
        if values is not None: kwargs['values'] = values 
        
        try:
            return func(address=address, **kwargs)
        except TypeError as e:
            if "unexpected keyword argument" in str(e):
                continue
            raise e
    return None


def to_32bit(regs, idx):
    packed = struct.pack('>HH', regs[idx+1], regs[idx])
    return struct.unpack('>f', packed)[0]


def to_64bit(regs, idx):
    packed = struct.pack('>HHHH', regs[idx+3], regs[idx+2], regs[idx+1], regs[idx])
    return struct.unpack('>d', packed)[0]


def to_int16(val):
    """16비트 unsigned 정수를 부호 있는 signed int16(-32768 ~ 32767)으로 변환"""
    val = int(val) & 0xFFFF
    return val - 0x10000 if val >= 0x8000 else val


def log_worker_warn(msg):
    """콘솔 및 이벤트 로그에 경고 기록"""
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    line = f"[{ts}] ⚠️ {msg}"
    print(line, flush=True)
    try:
        ev_id = db_manager.log_event_start("WARN", "PLC_COMM", msg, operator="SYSTEM")
        if ev_id:
            db_manager.log_event_end(ev_id, "WARN")
    except Exception:
        pass


def extract_temp_tuple(values):
    """수집데이터에서 7개 온도 값을 반올림 튜플로 추출"""
    return tuple(round(float(values[i]), 1) for i in TEMP_INDICES if i < len(values))


appdata_dir = os.path.join(os.environ.get('APPDATA', os.path.expanduser('~')), 'ElecRoomSCADA')
if not os.path.exists(appdata_dir):
    try:
        os.makedirs(appdata_dir, exist_ok=True)
    except Exception:
        pass
config_path = os.path.join(appdata_dir, 'config.ini')


def get_com_ports():
    config = configparser.ConfigParser()
    port_relay = 'COM3'
    port_plc = 'COM4'

    if os.path.exists(config_path):
        config.read(config_path, encoding='utf-8')
        if config.has_section('SETTINGS'):
            port_relay = config.get('SETTINGS', 'COM_PORT_RELAY', fallback=port_relay)
            port_plc = config.get('SETTINGS', 'COM_PORT_PLC', fallback=port_plc)

    if platform.system() == 'Darwin':
        port_relay = '/tmp/vcom1'
        port_plc = '/tmp/vcom1'
        
    return port_relay, port_plc


COM_PORT_RELAY, COM_PORT_PLC = get_com_ports()
BAUD_RATE = 19200         


class CommSignal(QObject):
    status_changed = pyqtSignal(bool)
    plc_status_update = pyqtSignal(list)
    plc_data_update = pyqtSignal(dict)
    plc_control_sync = pyqtSignal(list)
    plc_warning_alert = pyqtSignal(str)


comm_signal = CommSignal()
last_db_save_time = 0
pending_ac_fan_values = None
pending_tr_fan_values = None
vent_settings = None
last_sent_vent_targets = None
is_running = True
last_plc_heartbeat_val = None
last_plc_heartbeat_time = 0

tr1_buffer = []
tr2_buffer = []
tr3_buffer = []
last_max_calc_time = 0
is_first_tr_send = True
last_hb_send_time = 0

saved_max_tr1 = 0
saved_max_tr2 = 0
saved_max_tr3 = 0

client_relay = ModbusSerialClient(port=COM_PORT_RELAY, baudrate=BAUD_RATE, timeout=0.3, stopbits=1, bytesize=8, parity='N')

if COM_PORT_RELAY == COM_PORT_PLC:
    client_plc = client_relay
else:
    client_plc = ModbusSerialClient(port=COM_PORT_PLC, baudrate=BAUD_RATE, timeout=0.4, stopbits=1, bytesize=8, parity='N')


def write_plc_bit(address, state):
    if client_plc and client_plc.is_socket_open():
        word = address // 10
        bit = address % 10
        real_modbus_address = (word * 16) + bit
        
        safe_modbus_call(client_plc.write_coil, address=real_modbus_address, value=state, slave_id=5)
        
        if address in COMMAND_MAP:
            action_str = "ON(동작/켜짐)" if state else "OFF(정지/꺼짐)"
            msg = f"화면 수동 제어: {COMMAND_MAP[address]} -> {action_str}"
            event_id = db_manager.log_event_start("COMMAND", f"M{address:04d}", msg, operator="SCADA_PC")
            if event_id:
                db_manager.log_event_end(event_id, "COMMAND")


def write_plc_register(address, value):
    if client_plc and client_plc.is_socket_open():
        safe_modbus_call(client_plc.write_register, address=address, value=int(value * 10), slave_id=5)


def serial_receive_thread():
    global last_db_save_time, pending_ac_fan_values, pending_tr_fan_values, last_sent_vent_targets
    global tr1_buffer, tr2_buffer, tr3_buffer, last_max_calc_time, is_first_tr_send, is_running
    global last_plc_heartbeat_val, last_plc_heartbeat_time, last_hb_send_time
    global saved_max_tr1, saved_max_tr2, saved_max_tr3

    plc_heartbeat_ok = True
    prev_hb_ok_logged = None

    last_logged_temps = None
    same_temp_count = 0
    temp_stuck_alerted = False

    try:
        while is_running:
            current_step = "통신 루프 시작 대기"
            try:
                current_step = "릴레이(계전기) 통신 포트 연결"
                if not client_relay.is_socket_open():
                    client_relay.connect()
                
                current_step = "PLC 통신 포트 연결"
                if client_plc is not client_relay and not client_plc.is_socket_open():
                    client_plc.connect()

                if not (client_relay.is_socket_open() or client_plc.is_socket_open()):
                    time.sleep(1)
                    continue
                
                통신성공_여부 = False
                plc_reg_ok = False
                수집데이터 = [0] * len(DATA_LABELS) 
                
                if client_relay.is_socket_open():
                    current_step = "계전기(국번 6) 데이터 읽기"
                    res_kep = safe_modbus_call(client_relay.read_input_registers, address=0, count=36, slave_id=6)
                    if res_kep and not res_kep.isError():
                        통신성공_여부 = True
                        event_manager.process_relay_events(6, res_kep.registers[0:4])
                        
                        수집데이터[4] = to_32bit(res_kep.registers, 4) / 1000.0; 수집데이터[5] = to_32bit(res_kep.registers, 6) / 1000.0   
                        수집데이터[6] = to_32bit(res_kep.registers, 8) / 1000.0; 수집데이터[7] = to_32bit(res_kep.registers, 10) / 1000.0   
                        수집데이터[8] = to_32bit(res_kep.registers, 12) / 1000.0; 수집데이터[9] = to_32bit(res_kep.registers, 14) / 1000.0  
                        수집데이터[10] = to_32bit(res_kep.registers, 18);      수집데이터[11] = to_32bit(res_kep.registers, 20)           
                        수집데이터[12] = to_32bit(res_kep.registers, 22);      수집데이터[13] = to_32bit(res_kep.registers, 24)           
                        수집데이터[14] = to_32bit(res_kep.registers, 28) / 1000.0  
                        수집데이터[15] = to_32bit(res_kep.registers, 34) / 1000.0 
                        
                    current_step = "계전기 TR-1(국번 1) 데이터 읽기"
                    res_tr1 = safe_modbus_call(client_relay.read_input_registers, address=0, count=42, slave_id=1)
                    if res_tr1 and not res_tr1.isError():
                        통신성공_여부 = True
                        event_manager.process_relay_events(1, res_tr1.registers[0:4])
                        
                        수집데이터[16] = to_32bit(res_tr1.registers, 4);  수집데이터[17] = to_32bit(res_tr1.registers, 6);  수집데이터[18] = to_32bit(res_tr1.registers, 8)
                        수집데이터[19] = to_32bit(res_tr1.registers, 10); 수집데이터[20] = to_32bit(res_tr1.registers, 12); 수집데이터[21] = to_32bit(res_tr1.registers, 14)
                        수집데이터[22] = to_32bit(res_tr1.registers, 16); 수집데이터[23] = to_32bit(res_tr1.registers, 18); 수집데이터[24] = to_32bit(res_tr1.registers, 20)
                        수집데이터[25] = to_32bit(res_tr1.registers, 24) / 1000.0  

                    current_step = "계전기 TR-2(국번 2) 데이터 읽기"
                    res_tr2 = safe_modbus_call(client_relay.read_input_registers, address=0, count=42, slave_id=2)
                    if res_tr2 and not res_tr2.isError():
                        통신성공_여부 = True
                        event_manager.process_relay_events(2, res_tr2.registers[0:4])
                        
                        수집데이터[27] = to_32bit(res_tr2.registers, 4);  수집데이터[28] = to_32bit(res_tr2.registers, 6);  수집데이터[29] = to_32bit(res_tr2.registers, 8)
                        수집데이터[30] = to_32bit(res_tr2.registers, 10); 수집데이터[31] = to_32bit(res_tr2.registers, 12); 수집데이터[32] = to_32bit(res_tr2.registers, 14)
                        수집데이터[33] = to_32bit(res_tr2.registers, 16); 수집데이터[34] = to_32bit(res_tr2.registers, 18); 수집데이터[35] = to_32bit(res_tr2.registers, 20)
                        수집데이터[36] = to_32bit(res_tr2.registers, 24) / 1000.0  

                    current_step = "계전기 TR-3(국번 3) 데이터 읽기"
                    res_tr3 = safe_modbus_call(client_relay.read_input_registers, address=0, count=42, slave_id=3)
                    if res_tr3 and not res_tr3.isError():
                        통신성공_여부 = True
                        event_manager.process_relay_events(3, res_tr3.registers[0:4])
                        
                        수집데이터[38] = to_32bit(res_tr3.registers, 4);  수집데이터[39] = to_32bit(res_tr3.registers, 6);  수집데이터[40] = to_32bit(res_tr3.registers, 8)
                        수집데이터[41] = to_32bit(res_tr3.registers, 10); 수집데이터[42] = to_32bit(res_tr3.registers, 12); 수집데이터[43] = to_32bit(res_tr3.registers, 14)
                        수집데이터[44] = to_32bit(res_tr3.registers, 16); 수집데이터[45] = to_32bit(res_tr3.registers, 18); 수집데이터[46] = to_32bit(res_tr3.registers, 20)
                        수집데이터[47] = to_32bit(res_tr3.registers, 24) / 1000.0
                
                if client_plc.is_socket_open():
                    now_t = time.time()
                    if now_t - last_hb_send_time >= 2.0:
                        safe_modbus_call(client_plc.write_register, address=6531, value=1, slave_id=5)
                        last_hb_send_time = now_t

                    current_step = "PLC 제어 상태 영역(M0100~) 읽기 및 16진수 비트 정제"
                    res_control = safe_modbus_call(client_plc.read_coils, address=160, count=32, slave_id=5)
                    if res_control and not res_control.isError():
                        clean_control_bits = []
                        for i, state in enumerate(res_control.bits[:32]):
                            modbus_addr = 160 + i
                            bit = modbus_addr % 16
                            if bit <= 9:
                                clean_control_bits.append(state)
                        comm_signal.plc_control_sync.emit(clean_control_bits)
                    
                    if pending_tr_fan_values is not None:
                        current_step = "PLC(국번 5) 온도 설정값 쓰기 (D0900)"
                        safe_modbus_call(client_plc.write_registers, address=900, values=pending_tr_fan_values, slave_id=5)
                        pending_tr_fan_values = None                
                    
                    current_step = "PLC(국번 5) 상태 비트 읽기 (M0200~M0220)"
                    res_coils = safe_modbus_call(client_plc.read_coils, address=320, count=40, slave_id=5)
                    clean_bits = []
                    if res_coils and not res_coils.isError():
                        for i, state in enumerate(res_coils.bits[:40]):
                            modbus_addr = 320 + i
                            bit = modbus_addr % 16
                            if bit <= 9:
                                clean_bits.append(state)
                        
                        event_manager.process_plc_events(clean_bits)
                        comm_signal.plc_status_update.emit(clean_bits)

                    current_step = "PLC(국번 5) 하트비트(생존) 검사"
                    if len(clean_bits) > 25:
                        current_hb = clean_bits[25]
                        now_t = time.time()
                        if last_plc_heartbeat_val is None:
                            last_plc_heartbeat_val = current_hb
                            last_plc_heartbeat_time = now_t
                            plc_heartbeat_ok = True
                        elif current_hb != last_plc_heartbeat_val:
                            last_plc_heartbeat_val = current_hb
                            last_plc_heartbeat_time = now_t
                            plc_heartbeat_ok = True
                        elif (now_t - last_plc_heartbeat_time) > 5.0:
                            plc_heartbeat_ok = False

                    if plc_heartbeat_ok != prev_hb_ok_logged:
                        if not plc_heartbeat_ok:
                            msg = "PLC 하트비트 미변동 - PLC 상태를 점검하세요."
                            log_worker_warn(msg)
                            try:
                                comm_signal.plc_warning_alert.emit(msg)
                            except RuntimeError:
                                pass
                        elif prev_hb_ok_logged is False:
                            msg = "PLC 하트비트 정상 복귀"
                            log_worker_warn(msg)
                            try:
                                comm_signal.plc_warning_alert.emit(msg)
                            except RuntimeError:
                                pass
                        prev_hb_ok_logged = plc_heartbeat_ok

                    current_step = "PLC(국번 5) 센서 워드 읽기 (D0950)"
                    res_plc = safe_modbus_call(client_plc.read_holding_registers, address=950, count=7, slave_id=5)
                    if res_plc and not res_plc.isError():
                        plc_reg_ok = True
                        통신성공_여부 = True
                                                
                        수집데이터[0] = to_int16(res_plc.registers[0]) / 10.0
                        수집데이터[1] = to_int16(res_plc.registers[1]) / 10.0
                        수집데이터[2] = to_int16(res_plc.registers[2]) / 10.0
                        수집데이터[3] = to_int16(res_plc.registers[3]) / 10.0

                        current_tr1 = to_int16(res_plc.registers[4])
                        current_tr2 = to_int16(res_plc.registers[5])
                        current_tr3 = to_int16(res_plc.registers[6])

                        current_step = "PLC(국번 5) 스마트 환기 제어 판별 및 쓰기"
                        if vent_settings is not None:
                            out_temp = 수집데이터[1]
                            if out_temp < 16.0:
                                target_on = vent_settings['w_on']
                                target_off = vent_settings['w_off']
                            elif out_temp < 25.0:
                                target_on = vent_settings['sp_on']
                                target_off = vent_settings['sp_off']
                            else:
                                target_on = vent_settings['su_on']
                                target_off = vent_settings['su_off']
                                
                            target_supply_stop = vent_settings['supply_stop']
                            target_supply_start = vent_settings['supply_start']

                            plc_vent_targets = [
                                int(target_on * 10),           
                                int(target_off * 10),          
                                int(target_supply_stop * 10),  
                                int(target_supply_start * 10)  
                            ]
                            if plc_vent_targets != last_sent_vent_targets:
                                safe_modbus_call(client_plc.write_registers, address=906, values=plc_vent_targets, slave_id=5)
                                last_sent_vent_targets = plc_vent_targets
                        
                        current_step = "PLC(국번 5) 변압기 최대 온도 연산 및 쓰기 (D0980~D0982)"
                        now_t = time.time()
                        tr1_buffer.append(current_tr1) 
                        tr2_buffer.append(current_tr2)
                        tr3_buffer.append(current_tr3)

                        if is_first_tr_send or (now_t - last_max_calc_time >= 120.0):
                            if is_first_tr_send:
                                saved_max_tr1 = current_tr1
                                saved_max_tr2 = current_tr2
                                saved_max_tr3 = current_tr3
                            elif tr1_buffer:
                                saved_max_tr1 = max(tr1_buffer)
                                saved_max_tr2 = max(tr2_buffer)
                                saved_max_tr3 = max(tr3_buffer)
                            safe_modbus_call(client_plc.write_registers, address=980, values=[saved_max_tr1, saved_max_tr2, saved_max_tr3], slave_id=5)
                            tr1_buffer.clear(); tr2_buffer.clear(); tr3_buffer.clear()
                            last_max_calc_time = now_t
                            is_first_tr_send = False

                        수집데이터[26] = saved_max_tr1 / 10.0
                        수집데이터[37] = saved_max_tr2 / 10.0
                        수집데이터[48] = saved_max_tr3 / 10.0

                        ui_data_dict = {
                            'indoor_temp': 수집데이터[0],
                            'outdoor_temp': 수집데이터[1],
                            'total_kw': 수집데이터[14],
                            'Tr1_Temp': current_tr1 / 10.0,
                            'Tr2_Temp': current_tr2 / 10.0,
                            'Tr3_Temp': current_tr3 / 10.0,
                            'Tr1_max_temp': saved_max_tr1 / 10.0,
                            'Tr2_max_temp': saved_max_tr2 / 10.0,
                            'Tr3_max_temp': saved_max_tr3 / 10.0,
                            'Tr1_V_R_S': 수집데이터[22],
                            'Tr1_A_R': 수집데이터[16],
                            'Tr1_P_kW': 수집데이터[25],
                            'Tr2_V_R_S': 수집데이터[33],
                            'Tr2_A_R': 수집데이터[27],
                            'Tr2_P_kW': 수집데이터[36],
                            'Tr3_V_R_S': 수집데이터[44],
                            'Tr3_A_R': 수집데이터[38],
                            'Tr3_P_kW': 수집데이터[47],
                        }
                        comm_signal.plc_data_update.emit(ui_data_dict)
                    
                    current_step = "PLC(국번 5) 에어컨 컨트롤러 로직 쓰기 (D957,D958)"
                    if plc_reg_ok and plc_heartbeat_ok:
                        ac_manager.check_and_control(
                            indoor_temp=수집데이터[0],      
                            outdoor_temp=수집데이터[1], 
                            dis_temp1=수집데이터[2], 
                            dis_temp2=수집데이터[3], 
                            total_load=수집데이터[14]       
                        )
                        safe_modbus_call(client_plc.write_registers, address=957, values=[ac_manager.ac1_cmd, ac_manager.ac2_cmd], slave_id=5)

                try:
                    comm_signal.status_changed.emit(bool(통신성공_여부))
                except RuntimeError:
                    pass
                
                now_time = time.time()
                if 통신성공_여부 and (now_time - last_db_save_time >= 59.5):
                    cur_temps = extract_temp_tuple(수집데이터)
                    if cur_temps == last_logged_temps:
                        same_temp_count += 1
                    else:
                        same_temp_count = 0
                        last_logged_temps = cur_temps
                        if temp_stuck_alerted:
                            temp_stuck_alerted = False
                            msg = f"온도 값 변동 재개: {cur_temps}"
                            log_worker_warn(msg)
                            try:
                                comm_signal.plc_warning_alert.emit(msg)
                            except RuntimeError:
                                pass

                    if same_temp_count >= TEMP_STUCK_THRESHOLD and not temp_stuck_alerted:
                        temp_stuck_alerted = True
                        msg = (
                            f"온도 7개 항목 {same_temp_count + 1}회 연속 동일({cur_temps}) "
                            f"- PLC 온도 갱신 상태를 확인하세요."
                        )
                        log_worker_warn(msg)
                        try:
                            comm_signal.plc_warning_alert.emit(msg)
                        except RuntimeError:
                            pass

                    # 온도 고정 여부와 무관하게 전기 계측 포함 전체 raw_data는 계속 로깅
                    insert_raw_data(수집데이터)
                    last_db_save_time = now_time

                time.sleep(0.1)

            except Exception as e:
                log_worker_warn(f"통신 루프 예외 [{current_step}]: {e}")
                if client_relay: client_relay.close()
                if client_plc: client_plc.close()
                comm_signal.status_changed.emit(False)
                time.sleep(1)
    finally:
        if client_relay: client_relay.close()
        if client_plc: client_plc.close()


def insert_raw_data(values):
    if len(values) < len(DATA_LABELS): return
    try:
        conn = get_db_raw_connection()
        c = conn.cursor()
        now = datetime.now()
        l_date, l_time = now.strftime('%Y-%m-%d'), now.strftime('%H:%M:%S')
        
        adjusted_values = [round(float(val), 1) for val in values]
        placeholders = ", ".join(["%s"] * len(adjusted_values))
        col_names = ", ".join([f"`{name}`" for name in DATA_LABELS])
        
        c.execute(f"INSERT INTO raw_data (log_date, log_time, {col_names}) VALUES (%s, %s, {placeholders})", [l_date, l_time] + adjusted_values)
        conn.commit(); conn.close()
    except Exception as e:
        print(f"DB 저장 오류: {e}", flush=True)