#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ЭКГ Монитор Polar H10 — v3.2

Исправления:
- корректный PMD ECG для Polar H10
- корректный разбор RR из BLE HR Measurement (1/1024 s -> ms)
- изменение развёртки в реальном времени
- просмотр ЭКГ при открытии сохранённых записей во вкладке «ЭКГ»
- fallback HRV/Report, если внешние модули отсутствуют
"""

import sys
import os
import json
import csv
import asyncio
import math
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from collections import deque
from typing import List, Dict, Optional, Tuple, Any

import numpy as np

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QComboBox, QTabWidget, QFileDialog,
    QMessageBox, QTableWidget, QTableWidgetItem, QStatusBar,
    QFrame, QSizePolicy, QGridLayout, QGroupBox,
    QCheckBox, QLineEdit, QTextEdit, QPlainTextEdit, QSlider, QToolBar, QInputDialog
)
from PyQt6.QtCore import Qt, QTimer, QThread, pyqtSignal
from PyQt6.QtGui import QFont, QColor, QPainter, QPen, QPainterPath
from PyQt6.QtPrintSupport import QPrinter, QPrintDialog, QPrintPreviewDialog


class ECGClinicalSpec:
    """Клинические и инженерные константы для отображения и пояснений."""
    POLAR_H10_SAMPLE_RATE = 130
    DIAGNOSTIC_TARGET_SAMPLE_RATE = 500
    DEFAULT_GAIN_MV_TO_MM = 10
    PAPER_SPEED_25_MM_S = 25
    PAPER_SPEED_50_MM_S = 50
    MM_TO_MS_AT_25 = 40
    MM_TO_MS_AT_50 = 20
    PQ_NORM_MS = (120, 200)
    QRS_NORM_MS = (0, 120)
    QTC_NORM_MS = (350, 450)

try:
    from bleak import BleakClient, BleakScanner
    BLEAK_OK = True
except ImportError:
    BLEAK_OK = False

try:
    from ecg_analysis import HRVCalculator, ArrhythmiaDetector, SignalQualityAnalyzer
    ANALYSIS_OK = True
except ImportError:
    ANALYSIS_OK = False

try:
    from polar_h10_parser import PolarH10Parser, ECGDataProcessor
    PARSER_OK = True
except ImportError:
    PARSER_OK = False

try:
    from ecg_widgets import ECGViewer, ECGReportFull, ReportTab, RPeakDetector
    WIDGETS_OK = True
except ImportError:
    WIDGETS_OK = False


# ─────────────────────────────────────────────────────────
#   FALLBACKS
# ─────────────────────────────────────────────────────────

if not ANALYSIS_OK:
    class HRVCalculator:
        def _clean_rr(self, rr_list: List[int]) -> np.ndarray:
            rr = np.asarray(rr_list, dtype=float)
            rr = rr[np.isfinite(rr)]
            rr = rr[(rr >= 250) & (rr <= 2500)]
            return rr

        def calculate_time_domain_hrv(self, rr_list: List[int]) -> Dict[str, float]:
            rr = self._clean_rr(rr_list)
            if len(rr) < 2:
                return {
                    "mean_nn": 0.0,
                    "sdnn": 0.0,
                    "rmssd": 0.0,
                    "pnn50": 0.0,
                    "pnn20": 0.0,
                }

            diffs = np.diff(rr)
            return {
                "mean_nn": float(np.mean(rr)),
                "sdnn": float(np.std(rr, ddof=1)) if len(rr) > 1 else 0.0,
                "rmssd": float(np.sqrt(np.mean(diffs ** 2))) if len(diffs) else 0.0,
                "pnn50": float(np.mean(np.abs(diffs) > 50) * 100.0) if len(diffs) else 0.0,
                "pnn20": float(np.mean(np.abs(diffs) > 20) * 100.0) if len(diffs) else 0.0,
            }

        def calculate_frequency_domain_hrv(self, rr_list: List[int]) -> Dict[str, float]:
            rr = self._clean_rr(rr_list)
            if len(rr) < 8:
                return {
                    "vlf": 0.0,
                    "lf": 0.0,
                    "hf": 0.0,
                    "lf_hf_ratio": 0.0,
                    "total_power": 0.0,
                }

            t = np.cumsum(rr) / 1000.0
            t = t - t[0]
            if len(t) < 4 or t[-1] <= 0:
                return {
                    "vlf": 0.0,
                    "lf": 0.0,
                    "hf": 0.0,
                    "lf_hf_ratio": 0.0,
                    "total_power": 0.0,
                }

            fs = 4.0
            t_uniform = np.arange(0.0, t[-1], 1.0 / fs)
            if len(t_uniform) < 8:
                return {
                    "vlf": 0.0,
                    "lf": 0.0,
                    "hf": 0.0,
                    "lf_hf_ratio": 0.0,
                    "total_power": 0.0,
                }

            rr_uniform = np.interp(t_uniform, t, rr)
            rr_uniform = rr_uniform - np.mean(rr_uniform)

            spec = np.fft.rfft(rr_uniform)
            freqs = np.fft.rfftfreq(len(rr_uniform), d=1.0 / fs)
            psd = (np.abs(spec) ** 2) / max(len(rr_uniform), 1)

            def bandpower(lo: float, hi: float) -> float:
                mask = (freqs >= lo) & (freqs < hi)
                if np.count_nonzero(mask) < 2:
                    return 0.0
                return float(np.trapz(psd[mask], freqs[mask]))

            vlf = bandpower(0.0033, 0.04)
            lf = bandpower(0.04, 0.15)
            hf = bandpower(0.15, 0.40)
            total_power = float(vlf + lf + hf)
            ratio = float(lf / hf) if hf > 0 else 0.0
            return {
                "vlf": vlf,
                "lf": lf,
                "hf": hf,
                "lf_hf_ratio": ratio,
                "total_power": total_power,
            }

        def calculate_nonlinear_hrv(self, rr_list: List[int]) -> Dict[str, float]:
            rr = self._clean_rr(rr_list)
            if len(rr) < 3:
                return {
                    "sd1": 0.0,
                    "sd2": 0.0,
                    "sd1_sd2_ratio": 0.0,
                }

            diffs = np.diff(rr)
            var_diffs = float(np.var(diffs, ddof=1)) if len(diffs) > 1 else 0.0
            sdnn = float(np.std(rr, ddof=1)) if len(rr) > 1 else 0.0
            sd1 = math.sqrt(max(var_diffs / 2.0, 0.0))
            sd2_sq = max(2.0 * (sdnn ** 2) - (var_diffs / 2.0), 0.0)
            sd2 = math.sqrt(sd2_sq)
            return {
                "sd1": float(sd1),
                "sd2": float(sd2),
                "sd1_sd2_ratio": float(sd1 / sd2) if sd2 > 0 else 0.0,
            }

    class ArrhythmiaDetector:
        pass

    class SignalQualityAnalyzer:
        pass

    ANALYSIS_OK = True


if not WIDGETS_OK:
    @dataclass
    class ECGReportFull:
        hr_vals: List[int]
        rr_vals: List[int]
        td: Dict[str, Any]
        fd: Dict[str, Any]
        nl: Dict[str, Any]
        si: float
        rhythm: Dict[str, Any]
        signal_q: float
        duration_min: float
        rec_start: datetime

    class ReportTab(QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)
            lay = QVBoxLayout(self)
            self._txt = QTextEdit()
            self._txt.setReadOnly(True)
            lay.addWidget(self._txt)
            self._txt.setPlainText("Отчёт будет показан здесь после анализа записи.")

        def update_reports(self, report: ECGReportFull):
            mean_hr = np.mean(report.hr_vals) if report.hr_vals else 0
            text = [
                "ОТЧЁТ ПО ЭКГ",
                "=" * 40,
                f"Начало: {report.rec_start}",
                f"Длительность: {report.duration_min:.1f} мин",
                f"Средний пульс: {mean_hr:.0f} уд/мин",
                f"Ритм: {report.rhythm.get('rhythm', '—')}",
                f"Описание: {report.rhythm.get('description', '')}",
                "",
                "HRV (Time Domain)",
                f"Mean NN: {report.td.get('mean_nn', 0):.0f} мс",
                f"SDNN: {report.td.get('sdnn', 0):.0f} мс",
                f"RMSSD: {report.td.get('rmssd', 0):.0f} мс",
                f"pNN50: {report.td.get('pnn50', 0):.1f} %",
                "",
                "HRV (Frequency Domain)",
                f"VLF: {report.fd.get('vlf', 0):.0f}",
                f"LF: {report.fd.get('lf', 0):.0f}",
                f"HF: {report.fd.get('hf', 0):.0f}",
                f"LF/HF: {report.fd.get('lf_hf_ratio', 0):.2f}",
                "",
                "HRV (Nonlinear)",
                f"SD1: {report.nl.get('sd1', 0):.0f}",
                f"SD2: {report.nl.get('sd2', 0):.0f}",
                f"SD1/SD2: {report.nl.get('sd1_sd2_ratio', 0):.2f}",
                "",
                f"Индекс Баевского: {report.si:.0f}",
                f"Качество сигнала: {report.signal_q:.0f}%",
            ]
            self._txt.setPlainText("\n".join(text))

    class ECGViewer(QWidget):
        pass

    class RPeakDetector:
        pass

    WIDGETS_OK = True


# ─────────────────────────────────────────────────────────
#   КОНФИГ — цвета вдохновлены Welltory + Polar
# ─────────────────────────────────────────────────────────

class C:
    BG0 = "#080E14"
    BG1 = "#0F1923"
    BG2 = "#162133"
    BG3 = "#1E2D45"
    BORDER = "#243450"

    GREEN = "#30EA5D"
    BLUE = "#1A87F5"
    CYAN = "#00D4FF"
    PURPLE = "#9B6BFF"
    ORANGE = "#FF9500"
    RED = "#FF3B5C"
    YELLOW = "#FFD60A"

    T1 = "#EBF2FF"
    T2 = "#7E9BBF"
    T3 = "#3A5470"

    Z1 = "#4A90E2"
    Z2 = "#30EA5D"
    Z3 = "#FFD60A"
    Z4 = "#FF9500"
    Z5 = "#FF3B5C"


# ─────────────────────────────────────────────────────────
#   ИНТЕРПРЕТАЦИЯ — ECG Buddy + Qaly + ECG Analysis Polar
# ─────────────────────────────────────────────────────────

class RhythmInterpreter:
    @staticmethod
    def classify_rhythm(hr: float, rr_list: List[int], sdnn: float, rmssd: float) -> Dict:
        if not rr_list or hr <= 0:
            return {
                "rhythm": "—",
                "severity": "none",
                "description": "Нет данных",
                "advice": "",
                "icon": "❔",
            }

        mean_rr = np.mean(rr_list)
        cv = np.std(rr_list) / mean_rr if mean_rr > 0 else 0
        diffs = np.diff(rr_list)
        irreg = np.sum(np.abs(diffs) > 50) / max(len(diffs), 1)

        if cv > 0.20 and irreg > 0.40 and 40 < hr < 200:
            return {
                "rhythm": "Фибрилляция предсердий",
                "severity": "critical",
                "icon": "⚠",
                "description": "Обнаружена нерегулярность, характерная для ФП. Требуется консультация кардиолога.",
                "advice": "Обратитесь к врачу для подтверждения диагноза.",
            }

        if hr < 50:
            sev = "critical" if hr < 40 else "moderate"
            return {
                "rhythm": "Брадикардия",
                "severity": sev,
                "icon": "🔵",
                "description": f"ЧСС {hr:.0f} уд/мин — замедленный ритм.",
                "advice": "У спортсменов — норма. При симптомах — к врачу.",
            }

        if 50 <= hr < 60:
            return {
                "rhythm": "Умеренная брадикардия",
                "severity": "mild",
                "icon": "🔵",
                "description": f"ЧСС {hr:.0f} уд/мин — нижняя граница нормы.",
                "advice": "Характерно для тренированных людей.",
            }

        if hr > 150:
            return {
                "rhythm": "Тахикардия",
                "severity": "critical",
                "icon": "🔴",
                "description": f"ЧСС {hr:.0f} уд/мин — значительно учащён.",
                "advice": "При сохранении > 15 мин — обратитесь к врачу.",
            }

        if hr > 100:
            return {
                "rhythm": "Синусовая тахикардия",
                "severity": "mild",
                "icon": "🟡",
                "description": f"ЧСС {hr:.0f} уд/мин — учащённый ритм.",
                "advice": "Типично при нагрузке, стрессе, кофеине.",
            }

        if irreg > 0.15 and cv < 0.20:
            return {
                "rhythm": "Экстрасистолия",
                "severity": "moderate",
                "icon": "🟠",
                "description": "Обнаружены преждевременные сокращения (PAC/PVC). Нерегулярность без признаков ФП.",
                "advice": "Единичные — доброкачественны. Частые — к кардиологу.",
            }

        return {
            "rhythm": "Синусовый ритм",
            "severity": "normal",
            "icon": "✅",
            "description": f"Нормальный регулярный ритм. ЧСС {hr:.0f} уд/мин.",
            "advice": "Сердечный ритм в норме.",
        }

    @staticmethod
    def baevsky_stress_index(rr_list: List[int]) -> Tuple[float, str, str]:
        if len(rr_list) < 20:
            return 0.0, "—", "Нет данных"

        rr = np.array(rr_list, dtype=float)
        mo = np.median(rr)
        mx = np.max(rr)
        mn = np.min(rr)
        mxdmn = mx - mn
        amo_count = np.sum((rr >= mo - 50) & (rr <= mo + 50))
        amo = amo_count / len(rr) * 100

        if mxdmn < 1:
            return 999.0, "Критический", "Ригидный ритм"

        si = amo / (2 * mo * mxdmn) * 1000

        if si < 50:
            return si, "Низкий", "Преобладание парасимпатики, возможен избыток нагрузки"
        if si < 150:
            return si, "Норма", "Оптимальный вегетативный баланс"
        if si < 300:
            return si, "Умеренный", "Умеренная симпатическая активация (стресс/нагрузка)"
        if si < 500:
            return si, "Высокий", "Выраженная симпатическая активация"
        return si, "Критический", "Резкое преобладание симпатики, ригидный ритм"

    @staticmethod
    def welltory_scores(hr: float, rmssd: float, sdnn: float, lf: float, hf: float) -> Dict:
        lf_hf = lf / hf if hf > 0 else 1.0

        stress_rmssd = max(0, 1 - rmssd / 80) * 60
        stress_lf = min(40, lf_hf / 4 * 40)
        stress = min(100, int(stress_rmssd + stress_lf))

        hr_penalty = max(0, (hr - 70) * 0.8) if hr > 70 else max(0, (70 - hr) * 0.4)
        hf_bonus = min(40, hf / 500 * 40) if hf > 0 else 0
        energy = max(0, min(100, int(80 - hr_penalty + hf_bonus)))

        hrv_score = int(min(100, max(0, 20 * math.log10(max(rmssd, 1)))))

        def label_stress(v):
            if v < 30:
                return "Низкий", C.GREEN
            if v < 60:
                return "Умеренный", C.YELLOW
            return "Высокий", C.RED

        def label_energy(v):
            if v > 70:
                return "Высокая", C.GREEN
            if v > 40:
                return "Средняя", C.ORANGE
            return "Низкая", C.RED

        def label_hrv(v):
            if v > 65:
                return "Отлично", C.GREEN
            if v > 45:
                return "Хорошо", C.CYAN
            if v > 25:
                return "Умеренно", C.YELLOW
            return "Низкий", C.RED

        s_lbl, s_col = label_stress(stress)
        e_lbl, e_col = label_energy(energy)
        h_lbl, h_col = label_hrv(hrv_score)

        return {
            "stress": {"value": stress, "label": s_lbl, "color": s_col},
            "energy": {"value": energy, "label": e_lbl, "color": e_col},
            "hrv_score": {"value": hrv_score, "label": h_lbl, "color": h_col},
        }

    @staticmethod
    def interpret_pqrst(mean_rr: float, sdnn: float, rmssd: float) -> List[Dict]:
        items = []

        pr_est = mean_rr * 0.15
        items.append({
            "name": "PR-интервал",
            "value": f"{pr_est:.0f} мс",
            "normal": "120–200 мс",
            "ok": 120 <= pr_est <= 200,
        })

        qrs_est = mean_rr * 0.07
        items.append({
            "name": "QRS-комплекс",
            "value": f"{qrs_est:.0f} мс",
            "normal": "60–110 мс",
            "ok": 60 <= qrs_est <= 110,
        })

        qt_est = mean_rr * 0.38
        qtc_est = qt_est / math.sqrt(max(mean_rr / 1000, 1e-6))
        items.append({
            "name": "QTc (Bazett)",
            "value": f"{qtc_est:.0f} мс",
            "normal": "350–450 мс",
            "ok": 350 <= qtc_est <= 450,
        })

        return items


# ─────────────────────────────────────────────────────────
#   MQTT WORKER
# ─────────────────────────────────────────────────────────

class MQTTWorker(QThread):
    status_changed = pyqtSignal(str, bool)

    def __init__(self, config: Dict):
        super().__init__()
        self.cfg = config
        self._client = None
        self._running = False

    def run(self):
        try:
            import paho.mqtt.client as mqtt_client
        except ImportError:
            self.status_changed.emit("paho-mqtt не установлен: pip install paho-mqtt", False)
            return

        def on_connect(client, userdata, flags, rc):
            ok = rc == 0
            self.status_changed.emit("MQTT подключён" if ok else f"MQTT ошибка: {rc}", ok)

        def on_disconnect(client, userdata, rc):
            self.status_changed.emit("MQTT отключён", False)

        client = mqtt_client.Client(self.cfg.get("client_id", "ecg_monitor_h10"))
        if self.cfg.get("username"):
            client.username_pw_set(self.cfg["username"], self.cfg.get("password", ""))

        client.on_connect = on_connect
        client.on_disconnect = on_disconnect
        self._client = client

        try:
            client.connect(self.cfg["broker"], int(self.cfg.get("port", 1883)), 60)
            self._running = True
            client.loop_start()
            while self._running:
                self.msleep(200)
            client.loop_stop()
            client.disconnect()
        except Exception as e:
            self.status_changed.emit(f"MQTT: {e}", False)

    def publish(self, topic: str, payload: str):
        if self._client:
            try:
                self._client.publish(topic, payload, qos=int(self.cfg.get("qos", 0)), retain=self.cfg.get("retain", False))
            except Exception:
                pass

    def stop(self):
        self._running = False


# ─────────────────────────────────────────────────────────
#   BLE WORKER
# ─────────────────────────────────────────────────────────

class BLESample:
    __slots__ = ("ts", "ecg", "hr", "rr", "acc_x", "acc_y", "acc_z", "ppg", "quality")

    def __init__(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)

    def to_dict(self):
        return {slot: getattr(self, slot, None) for slot in self.__slots__}


class BLEWorker(QThread):
    connected = pyqtSignal(bool, str)
    sample = pyqtSignal(object)
    error = pyqtSignal(str)
    scan_done = pyqtSignal(list)
    quality = pyqtSignal(float)
    battery = pyqtSignal(int)

    HR_UUID = "00002a37-0000-1000-8000-00805f9b34fb"
    BATTERY_UUID = "00002a19-0000-1000-8000-00805f9b34fb"
    PMD_SERVICE = "FB005C80-02E7-F387-1CAD-8ACD2D8DF0C8"
    PMD_CTRL = "FB005C81-02E7-F387-1CAD-8ACD2D8DF0C8"
    PMD_DATA = "FB005C82-02E7-F387-1CAD-8ACD2D8DF0C8"

    ECG_SAMPLE_RATE = 130
    ECG_STEP_BYTES = 3
    ECG_START_CMD = bytes([0x02, 0x00, 0x00, 0x01, 0x82, 0x00, 0x01, 0x01, 0x0E, 0x00])

    def __init__(self, channels: Dict):
        super().__init__()
        self.channels = channels
        self._addr = None
        self._action = None
        self._running = False
        self._last_hr = 70
        self._last_rr = 800
        self._raw_ecg = False
        self._last_sample_dt: Optional[datetime] = None

    def do_scan(self):
        self._action = "scan"
        self.start()

    def do_connect(self, addr):
        self._addr = addr
        self._action = "connect"
        self._running = True
        self.start()

    def do_stop(self):
        self._running = False

    def run(self):
        if sys.platform == "win32":
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            if self._action == "scan":
                loop.run_until_complete(self._scan())
            elif self._action == "connect":
                loop.run_until_complete(self._connect())
        finally:
            loop.close()

    async def _scan(self):
        try:
            found = []
            devices = await BleakScanner.discover(timeout=5.0)
            for d in devices:
                name = d.name or ""
                if any(x in name for x in ("Polar", "H10", "H9", "OH1")):
                    found.append((name, d.address, getattr(d, "rssi", -99) or -99))
            self.scan_done.emit(found)
        except Exception as e:
            self.error.emit(str(e))
            self.scan_done.emit([])

    async def _connect(self):
        try:
            async with BleakClient(self._addr, timeout=15.0) as client:
                if not client.is_connected:
                    self.connected.emit(False, "")
                    return

                self.connected.emit(True, self._addr)

                try:
                    battery_level = await client.read_gatt_char(self.BATTERY_UUID)
                    if battery_level:
                        self.battery.emit(int(battery_level[0]))
                except Exception:
                    self.battery.emit(-1)

                if self.channels.get("hr", True):
                    await client.start_notify(self.HR_UUID, self._on_hr)

                if self.channels.get("ecg", True):
                    await self._start_pmd(client)

                loop_time = asyncio.get_running_loop().time
                last_battery_poll = loop_time()

                lost_connection = False
                stream_started = False
                while self._running:
                    if not client.is_connected:
                        if stream_started:
                            lost_connection = True
                        break
                    stream_started = True
                    now_poll = loop_time()
                    if now_poll - last_battery_poll >= 60.0:
                        try:
                            battery_level = await client.read_gatt_char(self.BATTERY_UUID)
                            if battery_level:
                                self.battery.emit(int(battery_level[0]))
                        except Exception:
                            pass
                        last_battery_poll = now_poll
                    await asyncio.sleep(0.04)

                for uuid in (self.HR_UUID, self.PMD_DATA):
                    try:
                        await client.stop_notify(uuid)
                    except Exception:
                        pass

                if lost_connection:
                    self.connected.emit(False, "lost")
        except Exception as e:
            self.error.emit(str(e))
            self.connected.emit(False, "")

    async def _start_pmd(self, client):
        try:
            await client.start_notify(self.PMD_DATA, self._on_pmd)
            await client.write_gatt_char(self.PMD_CTRL, self.ECG_START_CMD, response=True)
            self._raw_ecg = True
        except Exception as e:
            self._raw_ecg = False
            self.error.emit(f"PMD ECG start failed: {e}")

    def _on_hr(self, _, data: bytes):
        try:
            flags = data[0]
            hr = int.from_bytes(data[1:3], "little") if (flags & 0x01) else data[1]
            offset = 3 if (flags & 0x01) else 2

            contact_supported = bool(flags & 0x04)
            contact_detected = (flags & 0x06) == 0x06

            if flags & 0x08:
                offset += 2

            rr_ms_list = []
            if flags & 0x10:
                while offset + 1 < len(data):
                    rr_raw = int.from_bytes(data[offset:offset + 2], "little")
                    rr_ms = int(round(rr_raw * 1000.0 / 1024.0))
                    rr_ms_list.append(rr_ms)
                    offset += 2

            self._last_hr = hr
            if rr_ms_list:
                self._last_rr = rr_ms_list[-1]

            quality = self._quality(hr, self._last_rr)
            if contact_supported and not contact_detected:
                quality = round(quality * 0.4, 2)

            now = datetime.now()

            # HR/RR события отправляем отдельно, чтобы не дублировать их на каждом ECG-сэмпле.
            if rr_ms_list:
                for rr_ms in rr_ms_list:
                    s = BLESample(
                        ts=now,
                        ecg=None,
                        hr=hr,
                        rr=rr_ms,
                        acc_x=None,
                        acc_y=None,
                        acc_z=None,
                        ppg=None,
                        quality=quality,
                    )
                    self.sample.emit(s)
            else:
                s = BLESample(
                    ts=now,
                    ecg=None,
                    hr=hr,
                    rr=0,
                    acc_x=None,
                    acc_y=None,
                    acc_z=None,
                    ppg=None,
                    quality=quality,
                )
                self.sample.emit(s)

            if not self._raw_ecg:
                ecg = self._synth_ecg(hr)
                s = BLESample(
                    ts=now,
                    ecg=ecg,
                    hr=None,
                    rr=0,
                    acc_x=None,
                    acc_y=None,
                    acc_z=None,
                    ppg=None,
                    quality=quality,
                )
                self.sample.emit(s)

            self.quality.emit(quality)
        except Exception:
            pass

    def _on_pmd(self, _, data: bytes):
        try:
            if len(data) < 10 or data[0] != 0x00:
                return

            frame_type = data[9]
            if frame_type != 0x00:
                return

            payload = data[10:]
            count = len(payload) // self.ECG_STEP_BYTES
            if count <= 0:
                return

            frame_end = datetime.now()
            sample_dt = 1.0 / self.ECG_SAMPLE_RATE
            frame_start = frame_end - timedelta(seconds=(count - 1) * sample_dt)

            for i in range(count):
                offset = i * self.ECG_STEP_BYTES
                raw_uv = int.from_bytes(payload[offset:offset + 3], "little", signed=True)
                ecg_mv = raw_uv / 1000.0
                ts = frame_start + timedelta(seconds=i * sample_dt)
                self._last_sample_dt = ts

                s = BLESample(
                    ts=ts,
                    ecg=ecg_mv,
                    hr=None,
                    rr=0,
                    acc_x=None,
                    acc_y=None,
                    acc_z=None,
                    ppg=None,
                    quality=1.0,
                )
                self.sample.emit(s)

            self.quality.emit(1.0)
        except Exception:
            pass

    @staticmethod
    def _synth_ecg(hr: int) -> float:
        bpm_p = 60.0 / max(hr, 30)
        t = (datetime.now().timestamp() % bpm_p) / bpm_p * 2 * math.pi
        p = 0.10 * math.exp(-((t - 0.30) ** 2) / 0.005)
        q = -0.06 * math.exp(-((t - 1.40) ** 2) / 0.002)
        r = 1.00 * math.exp(-((t - 1.57) ** 2) / 0.0008)
        s_ = -0.15 * math.exp(-((t - 1.75) ** 2) / 0.002)
        t_ = 0.20 * math.exp(-((t - 3.50) ** 2) / 0.040)
        return p + q + r + s_ + t_

    @staticmethod
    def _quality(hr: int, rr: int) -> float:
        q = 1.0
        if not (30 <= hr <= 200):
            q *= 0.4
        if rr and not (200 <= rr <= 2000):
            q *= 0.6
        return round(q, 2)


class LongSessionWriter:
    def __init__(self, data_dir: Path, start_time: datetime, channels: Dict[str, bool], sample_rate: int = 130):
        self.data_dir = data_dir
        self.start_time = start_time
        self.channels = dict(channels)
        self.sample_rate = int(sample_rate)

        stem = f"holter-{start_time.strftime('%Y%m%d-%H%M%S')}"
        self.meta_path = data_dir / f"{stem}.holter.json"
        self.ecg_path = data_dir / f"{stem}.ecg_f32.bin"
        self.hr_path = data_dir / f"{stem}.hr.csv"
        self.rr_path = data_dir / f"{stem}.rr.csv"

        self._ecg_fp = open(self.ecg_path, "wb")
        self._hr_fp = open(self.hr_path, "w", encoding="utf-8", newline="")
        self._rr_fp = open(self.rr_path, "w", encoding="utf-8", newline="")
        self._hr_fp.write("offset_s,hr\n")
        self._rr_fp.write("offset_s,rr\n")

        self.ecg_count = 0
        self.hr_count = 0
        self.rr_count = 0
        self.last_time = start_time

        self._ecg_buf: List[float] = []
        self._hr_buf: List[Tuple[float, int]] = []
        self._rr_buf: List[Tuple[float, int]] = []
        self._ecg_flush_size = 4096
        self._event_flush_size = 128

    def _offset_s(self, ts: Optional[datetime]) -> float:
        dt = ts or self.last_time or self.start_time
        self.last_time = dt
        return max(0.0, (dt - self.start_time).total_seconds())

    def append(self, sample: BLESample):
        offset_s = self._offset_s(getattr(sample, "ts", None))

        ecg = getattr(sample, "ecg", None)
        if ecg is not None:
            self._ecg_buf.append(float(ecg))
            if len(self._ecg_buf) >= self._ecg_flush_size:
                self._flush_ecg()

        hr = getattr(sample, "hr", None)
        if hr is not None and hr > 0:
            self._hr_buf.append((offset_s, int(hr)))
            if len(self._hr_buf) >= self._event_flush_size:
                self._flush_hr()

        rr = getattr(sample, "rr", None)
        if rr is not None and rr > 0:
            self._rr_buf.append((offset_s, int(rr)))
            if len(self._rr_buf) >= self._event_flush_size:
                self._flush_rr()

    def _flush_ecg(self):
        if not self._ecg_buf:
            return
        arr = np.asarray(self._ecg_buf, dtype=np.float32)
        self._ecg_fp.write(arr.tobytes())
        self.ecg_count += len(self._ecg_buf)
        self._ecg_buf.clear()

    def _flush_hr(self):
        if not self._hr_buf:
            return
        self._hr_fp.write("".join(f"{off:.3f},{val}\n" for off, val in self._hr_buf))
        self.hr_count += len(self._hr_buf)
        self._hr_buf.clear()

    def _flush_rr(self):
        if not self._rr_buf:
            return
        self._rr_fp.write("".join(f"{off:.3f},{val}\n" for off, val in self._rr_buf))
        self.rr_count += len(self._rr_buf)
        self._rr_buf.clear()

    def flush(self):
        self._flush_ecg()
        self._flush_hr()
        self._flush_rr()
        self._ecg_fp.flush()
        self._hr_fp.flush()
        self._rr_fp.flush()

    def finalize(self, end_time: Optional[datetime] = None) -> Path:
        self.flush()
        self._ecg_fp.close()
        self._hr_fp.close()
        self._rr_fp.close()

        meta = {
            "format": "holter_v1",
            "device": "Polar H10",
            "version": "3.2",
            "start_time": self.start_time.isoformat(),
            "end_time": (end_time or self.last_time or datetime.now()).isoformat(),
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "sample_counts": {
                "ecg": self.ecg_count,
                "hr": self.hr_count,
                "rr": self.rr_count,
            },
            "files": {
                "ecg": self.ecg_path.name,
                "hr": self.hr_path.name,
                "rr": self.rr_path.name,
            },
        }
        with open(self.meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        return self.meta_path


class SessionLoadWorker(QThread):
    loaded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, path: str):
        super().__init__()
        self.path = path

    @staticmethod
    def _parse_dt(value: Optional[str], fallback: Optional[datetime] = None) -> Optional[datetime]:
        if not value:
            return fallback
        try:
            return datetime.fromisoformat(value)
        except Exception:
            return fallback

    @staticmethod
    def _read_event_csv(path: Path, field_name: str) -> List[int]:
        values: List[int] = []
        if not path.exists():
            return values
        with open(path, "r", encoding="utf-8") as f:
            next(f, None)
            for line in f:
                try:
                    _, raw = line.strip().split(",", 1)
                    values.append(int(float(raw)))
                except Exception:
                    continue
        return values

    @staticmethod
    def _envelope_downsample_array(arr: np.ndarray, target_points: int) -> List[float]:
        n = len(arr)
        if n <= target_points:
            return np.asarray(arr, dtype=np.float32).astype(float).tolist()

        buckets = max(1, target_points // 2)
        step = max(1, int(math.ceil(n / buckets)))
        out: List[float] = []

        for start in range(0, n, step):
            segment = np.asarray(arr[start:start + step], dtype=np.float32)
            if len(segment) == 0:
                continue
            if len(segment) == 1:
                out.append(float(segment[0]))
                continue

            min_idx = int(np.argmin(segment))
            max_idx = int(np.argmax(segment))
            if min_idx <= max_idx:
                out.append(float(segment[min_idx]))
                out.append(float(segment[max_idx]))
            else:
                out.append(float(segment[max_idx]))
                out.append(float(segment[min_idx]))

            if len(out) >= target_points:
                break

        return out[:target_points]

    @staticmethod
    def _display_baseline_correct_array(values: List[float], sample_rate: float) -> List[float]:
        if not values:
            return values
        arr = np.asarray(values, dtype=np.float32)
        if len(arr) < 8 or sample_rate <= 0:
            return arr.astype(float).tolist()

        # Только для отображения: мягкое удаление дрейфа изолинии без изменения исходных данных.
        win = max(5, int(sample_rate * 1.2))
        if win % 2 == 0:
            win += 1
        if win >= len(arr):
            win = max(5, len(arr) // 2 * 2 + 1 if len(arr) > 5 else len(arr))
            if win >= len(arr):
                return (arr - np.median(arr)).astype(float).tolist()

        kernel = np.ones(win, dtype=np.float32) / win
        pad = win // 2
        padded = np.pad(arr, (pad, pad), mode="edge")
        baseline = np.convolve(padded, kernel, mode="valid")
        corrected = arr - baseline
        return corrected.astype(float).tolist()

    def _finalize_payload(
        self,
        *,
        start: datetime,
        sample_rate: int,
        hr_list: List[int],
        rr_list: List[int],
        ecg_preview: List[float],
        ecg_total_count: int,
        ecg_preview_stride: int,
        tail_samples: List[Dict[str, Any]],
        duration_min: float,
    ) -> Dict[str, Any]:
        td: Dict[str, Any] = {}
        fd: Dict[str, Any] = {}
        nl: Dict[str, Any] = {}
        if len(rr_list) >= 20:
            calc = HRVCalculator()
            td = calc.calculate_time_domain_hrv(rr_list)
            fd = calc.calculate_frequency_domain_hrv(rr_list)
            nl = calc.calculate_nonlinear_hrv(rr_list)

        rhythm = RhythmInterpreter.classify_rhythm(
            float(np.mean(hr_list)) if hr_list else 0.0,
            rr_list,
            td.get("sdnn", 0),
            td.get("rmssd", 0),
        )
        si, _, _ = RhythmInterpreter.baevsky_stress_index(rr_list) if rr_list else (0.0, "—", "Нет данных")

        return {
            "path": self.path,
            "start": start,
            "sample_rate": sample_rate,
            "hr_list": hr_list,
            "rr_list": rr_list,
            "ecg_preview": ecg_preview,
            "ecg_total_count": ecg_total_count,
            "ecg_preview_stride": ecg_preview_stride,
            "ecg_preview_sample_rate": sample_rate / max(ecg_preview_stride, 1),
            "tail_samples": tail_samples,
            "td": td,
            "fd": fd,
            "nl": nl,
            "rhythm": rhythm,
            "si": si,
            "duration_min": duration_min,
        }

    def _load_json_session(self, session: Dict[str, Any]) -> Dict[str, Any]:
        data = session.get("data", [])
        if not data:
            raise ValueError("Файл пуст")

        meta = session.get("metadata", {})
        sample_rate = int(meta.get("sample_rate", 130) or 130)
        start = self._parse_dt(meta.get("start_time"), datetime.now()) or datetime.now()

        hr_list: List[int] = []
        rr_list: List[int] = []
        hr_fallback: List[int] = []
        rr_fallback: List[int] = []
        prev_hr_attached = None
        prev_rr_attached = None

        preview_target = 12000
        ecg_preview: List[float] = []
        ecg_preview_stride = 1
        ecg_total_count = 0
        tail_max = 60
        tail_points: deque = deque(maxlen=tail_max)

        for d in data:
            hr = d.get("heart_rate") or d.get("hr", 0)
            rr = d.get("rr_interval") or d.get("rr", 0)
            ecg = d.get("ecg_value") if "ecg_value" in d else d.get("ecg", None)
            has_ecg = ecg is not None

            if hr:
                try:
                    hr_i = int(hr)
                    if has_ecg:
                        if prev_hr_attached != hr_i:
                            hr_fallback.append(hr_i)
                            prev_hr_attached = hr_i
                    else:
                        hr_list.append(hr_i)
                except Exception:
                    pass

            if rr:
                try:
                    rr_i = int(rr)
                    if rr_i > 0:
                        if has_ecg:
                            if prev_rr_attached != rr_i:
                                rr_fallback.append(rr_i)
                                prev_rr_attached = rr_i
                        else:
                            rr_list.append(rr_i)
                except Exception:
                    pass

            if has_ecg:
                try:
                    ecg_val = float(ecg)
                except Exception:
                    continue
                idx = ecg_total_count
                ecg_total_count += 1
                tail_points.append((idx, ecg_val))
                if idx % ecg_preview_stride == 0:
                    ecg_preview.append(ecg_val)
                if len(ecg_preview) > preview_target * 2:
                    ecg_preview = ecg_preview[::2]
                    ecg_preview_stride *= 2

        if not hr_list and hr_fallback:
            hr_list = hr_fallback
        if not rr_list and rr_fallback:
            rr_list = rr_fallback
        if not hr_list and not rr_list and ecg_total_count == 0:
            raise ValueError("Недостаточно данных")

        first_ts_raw = data[0].get("ts") or data[0].get("timestamp") if data else None
        last_ts_raw = data[-1].get("ts") or data[-1].get("timestamp") if data else None
        first_ts = self._parse_dt(first_ts_raw, start)
        last_ts = self._parse_dt(last_ts_raw, None)
        if first_ts and last_ts and last_ts >= first_ts:
            duration_min = (last_ts - first_ts).total_seconds() / 60.0
        elif ecg_total_count:
            duration_min = (ecg_total_count / max(sample_rate, 1)) / 60.0
        elif rr_list:
            duration_min = (sum(rr_list) / 1000.0) / 60.0
        else:
            duration_min = 0.0

        ecg_preview = self._display_baseline_correct_array(ecg_preview, sample_rate / max(ecg_preview_stride, 1))

        tail_samples: List[Dict[str, Any]] = []
        if tail_points:
            tail_values = [val for _, val in tail_points]
            tail_values = self._display_baseline_correct_array(tail_values, float(sample_rate))
            for (idx, _), val in zip(tail_points, tail_values):
                ts = start + timedelta(seconds=idx / max(sample_rate, 1))
                tail_samples.append({
                    "ts": ts,
                    "ecg": val,
                    "hr": hr_list[-1] if hr_list else 0,
                    "rr": rr_list[-1] if rr_list else 0,
                    "quality": 1.0,
                })

        return self._finalize_payload(
            start=start,
            sample_rate=sample_rate,
            hr_list=hr_list,
            rr_list=rr_list,
            ecg_preview=ecg_preview,
            ecg_total_count=ecg_total_count,
            ecg_preview_stride=ecg_preview_stride,
            tail_samples=tail_samples,
            duration_min=duration_min,
        )

    def _load_holter_session(self, meta: Dict[str, Any]) -> Dict[str, Any]:
        base_dir = Path(self.path).parent
        sample_rate = int(meta.get("sample_rate", 130) or 130)
        start = self._parse_dt(meta.get("start_time"), datetime.now()) or datetime.now()
        end = self._parse_dt(meta.get("end_time"), None)
        counts = meta.get("sample_counts", {})
        files = meta.get("files", {})

        ecg_total_count = int(counts.get("ecg", 0) or 0)
        hr_list = self._read_event_csv(base_dir / files.get("hr", ""), "hr")
        rr_list = self._read_event_csv(base_dir / files.get("rr", ""), "rr")

        ecg_preview: List[float] = []
        ecg_preview_stride = 1
        tail_samples: List[Dict[str, Any]] = []
        ecg_path = base_dir / files.get("ecg", "")
        if ecg_total_count > 0 and ecg_path.exists():
            preview_target = 12000
            arr = np.memmap(ecg_path, dtype=np.float32, mode="r", shape=(ecg_total_count,))
            if ecg_total_count <= preview_target:
                ecg_preview = np.asarray(arr, dtype=np.float32).astype(float).tolist()
                ecg_preview_stride = 1
            else:
                ecg_preview = self._envelope_downsample_array(arr, preview_target)
                ecg_preview_stride = max(1, int(math.ceil(ecg_total_count / max(len(ecg_preview), 1))))
            ecg_preview = self._display_baseline_correct_array(ecg_preview, sample_rate / max(ecg_preview_stride, 1))

            tail_start = max(0, ecg_total_count - 3000)
            tail = np.asarray(arr[tail_start:], dtype=np.float32).astype(float).tolist()
            tail = self._display_baseline_correct_array(tail, float(sample_rate))
            last_hr = hr_list[-1] if hr_list else 0
            last_rr = rr_list[-1] if rr_list else 0
            for i, val in enumerate(tail):
                idx = tail_start + i
                tail_samples.append({
                    "ts": start + timedelta(seconds=idx / max(sample_rate, 1)),
                    "ecg": val,
                    "hr": last_hr,
                    "rr": last_rr,
                    "quality": 1.0,
                })

        if end and end >= start:
            duration_min = (end - start).total_seconds() / 60.0
        elif ecg_total_count:
            duration_min = (ecg_total_count / max(sample_rate, 1)) / 60.0
        elif rr_list:
            duration_min = (sum(rr_list) / 1000.0) / 60.0
        else:
            duration_min = 0.0

        return self._finalize_payload(
            start=start,
            sample_rate=sample_rate,
            hr_list=hr_list,
            rr_list=rr_list,
            ecg_preview=ecg_preview,
            ecg_total_count=ecg_total_count,
            ecg_preview_stride=ecg_preview_stride,
            tail_samples=tail_samples,
            duration_min=duration_min,
        )

    def run(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                session = json.load(f)

            if session.get("format") == "holter_v1":
                result = self._load_holter_session(session)
            else:
                result = self._load_json_session(session)
            self.loaded.emit(result)
        except Exception as e:
            self.failed.emit(str(e))


# ─────────────────────────────────────────────────────────
#   КАСТОМНЫЕ ВИДЖЕТЫ
# ─────────────────────────────────────────────────────────

class ECGPlot(QWidget):
    SAMPLE_RATE = 130
    DEFAULT_TIME_WINDOW = 6.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self._scale = 0.30
        self._show_grid = True
        self._time_window = self.DEFAULT_TIME_WINDOW

        self._live_visible_samples = int(self.SAMPLE_RATE * self._time_window)
        self._record_sample_rate = float(self.SAMPLE_RATE)
        self._record_source_rate = float(self.SAMPLE_RATE)
        self._record_visible_samples = int(self._record_sample_rate * self._time_window)
        self._record_total_samples = 0

        self._live_buf = deque(maxlen=self.SAMPLE_RATE * 60)
        self._record_signal: List[float] = []
        self._record_offset = 0
        self._mode = "live"

    def _current_visible_samples(self) -> int:
        return self._record_visible_samples if self._mode == "record" else self._live_visible_samples

    def _current_sample_rate(self) -> float:
        return self._record_sample_rate if self._mode == "record" else float(self.SAMPLE_RATE)

    def push(self, v: float):
        self._live_buf.append(float(v))
        if self._mode == "live":
            self.update()

    def clear(self):
        self._live_buf.clear()
        self._record_signal = []
        self._record_offset = 0
        self._record_sample_rate = float(self.SAMPLE_RATE)
        self._record_source_rate = float(self.SAMPLE_RATE)
        self._record_visible_samples = int(self._record_sample_rate * self._time_window)
        self._record_total_samples = 0
        self._mode = "live"
        self.update()

    def set_scale(self, s: float):
        self._scale = max(0.05, float(s))
        self.update()

    def set_time_window(self, seconds: float):
        self._time_window = max(1.0, float(seconds))
        self._live_visible_samples = max(10, int(self.SAMPLE_RATE * self._time_window))
        self._record_visible_samples = max(10, int(self._record_sample_rate * self._time_window))
        if self._mode == "record":
            max_offset = max(0, len(self._record_signal) - self._record_visible_samples)
            self._record_offset = min(self._record_offset, max_offset)
        self.update()

    def set_live_mode(self):
        self._mode = "live"
        self.update()

    def load_record(self, samples: List[float], sample_rate: Optional[float] = None, total_samples: Optional[int] = None, source_rate: Optional[float] = None):
        self._record_signal = [float(x) for x in samples if x is not None]
        self._record_sample_rate = float(sample_rate or self.SAMPLE_RATE)
        self._record_source_rate = float(source_rate or self.SAMPLE_RATE)
        self._record_total_samples = int(total_samples or len(self._record_signal))
        self._record_visible_samples = max(10, int(self._record_sample_rate * self._time_window))
        self._mode = "record"
        self._record_offset = max(0, len(self._record_signal) - self._record_visible_samples)
        self.update()

    def set_record_position(self, pos: int):
        if self._mode != "record":
            return
        max_offset = max(0, len(self._record_signal) - self._record_visible_samples)
        self._record_offset = max(0, min(int(pos), max_offset))
        self.update()

    def record_max_offset(self) -> int:
        return max(0, len(self._record_signal) - self._record_visible_samples)

    def has_record(self) -> bool:
        return bool(self._record_signal)

    def visible_buffer(self) -> List[float]:
        if self._mode == "record":
            start = self._record_offset
            end = start + self._record_visible_samples
            return self._record_signal[start:end]
        return list(self._live_buf)[-self._live_visible_samples:]

    def record_position_seconds(self) -> Tuple[float, float, float]:
        if not self._record_signal or self._record_sample_rate <= 0:
            return 0.0, 0.0, 0.0
        start_sec = self._record_offset / self._record_sample_rate
        end_sec = min(len(self._record_signal), self._record_offset + self._record_visible_samples) / self._record_sample_rate
        total_sec = (self._record_total_samples / self._record_source_rate) if self._record_source_rate > 0 else 0.0
        return start_sec, end_sec, total_sec

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        cy = h / 2.0

        p.fillRect(0, 0, w, h, QColor(C.BG1))

        if self._show_grid:
            self._draw_grid(p, w, h)

        p.setPen(QPen(QColor(C.T3), 1.0))
        p.drawLine(0, int(cy), w, int(cy))

        buf = self.visible_buffer()
        n = len(buf)
        if n < 2:
            p.end()
            return

        baseline = float(np.median(buf))
        visible_samples = self._current_visible_samples()
        px_per_sample = w / max(1, visible_samples - 1)

        path = QPainterPath()
        skip = max(1, n // max(w, 1)) if n > w else 1
        first = True

        for i in range(0, n, skip):
            x = i * px_per_sample
            v = buf[i] - baseline
            y = max(3.0, min(h - 3.0, cy - v * h * self._scale))
            if first:
                path.moveTo(x, y)
                first = False
            else:
                path.lineTo(x, y)

        glow_pen = QPen(QColor(0, 212, 255, 35), 8.0)
        glow_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        glow_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(glow_pen)
        p.drawPath(path)

        main_pen = QPen(QColor(C.CYAN), 1.6)
        main_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        main_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(main_pen)
        p.drawPath(path)

        if self._mode == "live":
            p.setPen(QPen(QColor(255, 255, 255, 90), 1.0))
            p.drawLine(w - 1, 0, w - 1, h)

        p.setPen(QColor(C.T3))
        p.setFont(QFont("Consolas", 8))

        mv_y_top = max(10, int(cy - 1.0 * h * self._scale))
        mv_y_bot = min(h - 4, int(cy + 1.0 * h * self._scale))
        p.drawText(4, mv_y_top, "+1 мВ")
        p.drawText(4, mv_y_bot, "−1 мВ")

        cur_rate = self._current_sample_rate()
        dur = n / cur_rate if cur_rate > 0 else 0.0
        mode_txt = "LIVE" if self._mode == "live" else "RECORD"
        info = f"{mode_txt} | окно: {self._time_window:.1f}с | n={n} | видимая длит.: {dur:.1f}с"
        p.drawText(max(4, w - 320), 14, info)

        if self._mode == "record" and self._record_signal:
            start_sec, end_sec, total_sec = self.record_position_seconds()
            p.drawText(4, h - 8, f"Позиция: {start_sec:.1f}с – {end_sec:.1f}с из {total_sec:.1f}с")

        p.end()

    def _draw_grid(self, p: QPainter, w: int, h: int):
        p.setPen(QPen(QColor(C.BG3), 0.4))
        step_small = 4
        for x in range(0, w, step_small):
            p.drawLine(x, 0, x, h)
        for y in range(0, h, step_small):
            p.drawLine(0, y, w, y)

        p.setPen(QPen(QColor(C.BG2), 0.8))
        step_large = 20
        for x in range(0, w, step_large):
            p.drawLine(x, 0, x, h)
        for y in range(0, h, step_large):
            p.drawLine(0, y, w, y)


class GaugeDial(QWidget):
    def __init__(self, title: str, color: str, parent=None):
        super().__init__(parent)
        self.setFixedSize(130, 130)
        self._title = title
        self._color = QColor(color)
        self._value = 0
        self._label = "—"

    def set_value(self, v: int, label: str = "", color: str = ""):
        self._value = max(0, min(100, v))
        self._label = label
        if color:
            self._color = QColor(color)
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        cx, cy = w // 2, h // 2
        r = min(w, h) // 2 - 8

        p.setPen(QPen(QColor(C.BG3), 8))
        p.drawArc(cx - r, cy - r, 2 * r, 2 * r, 225 * 16, -270 * 16)

        if self._value > 0:
            span = int(-270 * self._value / 100 * 16)
            pen = QPen(self._color, 8)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawArc(cx - r, cy - r, 2 * r, 2 * r, 225 * 16, span)

        p.setPen(QColor(C.T1))
        p.setFont(QFont("Arial", 18, QFont.Weight.Bold))
        p.drawText(0, cy - 16, w, 22, Qt.AlignmentFlag.AlignHCenter, str(self._value))

        p.setPen(QColor(self._color))
        p.setFont(QFont("Arial", 8))
        p.drawText(0, cy + 6, w, 16, Qt.AlignmentFlag.AlignHCenter, self._label)

        p.setPen(QColor(C.T2))
        p.setFont(QFont("Arial", 9))
        p.drawText(0, h - 14, w, 14, Qt.AlignmentFlag.AlignHCenter, self._title)
        p.end()


class MetricPill(QWidget):
    def __init__(self, label: str, unit: str = "", color: str = C.T1, parent=None):
        super().__init__(parent)
        self.setFixedHeight(80)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(2)

        self._lbl_title = QLabel(label)
        self._lbl_title.setStyleSheet(f"color:{C.T2};font-size:10px;letter-spacing:1px;")
        lay.addWidget(self._lbl_title)

        row = QHBoxLayout()
        row.setSpacing(3)

        self._lbl_val = QLabel("--")
        self._lbl_val.setStyleSheet(f"color:{color};font-size:22px;font-weight:700;")
        row.addWidget(self._lbl_val)

        if unit:
            self._lbl_unit = QLabel(unit)
            self._lbl_unit.setStyleSheet(f"color:{C.T3};font-size:10px;")
            self._lbl_unit.setAlignment(Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft)
            row.addWidget(self._lbl_unit)

        row.addStretch()
        lay.addLayout(row)
        lay.addStretch()

        self.setStyleSheet(
            f"MetricPill{{background:{C.BG1};border:1px solid {C.BORDER};border-radius:10px;}}"
        )

    def set_value(self, v, color: str = ""):
        self._lbl_val.setText(str(v))
        if color:
            self._lbl_val.setStyleSheet(f"color:{color};font-size:22px;font-weight:700;")


class HRZoneBar(QWidget):
    ZONES = [
        ("Z1", 0, 60, C.Z1),
        ("Z2", 60, 100, C.Z2),
        ("Z3", 100, 140, C.Z3),
        ("Z4", 140, 170, C.Z4),
        ("Z5", 170, 220, C.Z5),
    ]

    def __init__(self):
        super().__init__()
        self.setFixedHeight(28)
        self._hr = 0

    def set_hr(self, hr):
        self._hr = hr
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        for name, lo, hi, col in self.ZONES:
            x0 = int(lo / 220 * w)
            bw = int((hi - lo) / 220 * w)
            active = lo <= self._hr < hi
            c = QColor(col)
            c.setAlpha(180 if active else 45)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawRoundedRect(x0 + 1, 0, max(bw - 2, 2), h, 3, 3)
            if bw > 30:
                p.setPen(QColor(col) if active else QColor(C.T3))
                p.setFont(QFont("Arial", 8))
                p.drawText(x0, 0, bw, h, Qt.AlignmentFlag.AlignCenter, name)

        if 0 < self._hr < 220:
            mx = int(self._hr / 220 * w)
            p.setPen(QPen(QColor("white"), 2))
            p.drawLine(mx, 0, mx, h)
        p.end()


class SignalBar(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(24)
        self._q = 0.0

    def set_q(self, q):
        self._q = max(0, min(1, q))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor(C.BG1))
        fw = int(w * self._q)
        if fw > 0:
            col = C.GREEN if self._q > 0.75 else C.YELLOW if self._q > 0.4 else C.RED
            p.fillRect(0, 0, fw, h, QColor(col))
        p.setPen(QColor(C.T1))
        p.setFont(QFont("Arial", 9))
        p.drawText(0, 0, w, h, Qt.AlignmentFlag.AlignCenter, f"Сигнал: {int(self._q * 100)}%")
        p.end()


class PoincarePlot(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(180, 180)
        self._rr = []

    def set_rr(self, rr):
        self._rr = list(rr[-300:])
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor(C.BG1))

        if len(self._rr) < 2:
            p.end()
            return

        rr = np.array(self._rr, float)
        mn, mx = rr.min(), rr.max()
        span = max(mx - mn, 100)
        pad = 30

        def tx(v):
            return int(pad + (v - mn) / span * (w - 2 * pad))

        def ty(v):
            return int(h - pad - (v - mn) / span * (h - 2 * pad))

        p.setPen(QPen(QColor(C.T3), 1, Qt.PenStyle.DashLine))
        p.drawLine(tx(mn), ty(mn), tx(mx), ty(mx))

        p.setPen(Qt.PenStyle.NoPen)
        for i in range(len(rr) - 1):
            dot = QColor(C.PURPLE)
            dot.setAlpha(120)
            p.setBrush(dot)
            p.drawEllipse(tx(rr[i]) - 3, ty(rr[i + 1]) - 3, 6, 6)

        p.setPen(QColor(C.T3))
        p.setFont(QFont("Arial", 8))
        p.drawText(2, h - 4, f"RR(n): {int(mn)}–{int(mx)} мс")
        p.end()


# ─────────────────────────────────────────────────────────
#   ГЛАВНОЕ ОКНО
# ─────────────────────────────────────────────────────────

class MainWindow(QMainWindow):
    DATA_DIR = Path.home() / "Documents" / "ECG_Monitor"

    def __init__(self):
        super().__init__()
        self.setWindowTitle("ЭКГ Монитор Polar H10  ·  v3.2")
        self.setMinimumSize(1340, 860)
        self.DATA_DIR.mkdir(parents=True, exist_ok=True)

        self._buf_ecg: deque = deque(maxlen=750)
        self._session: List[BLESample] = []
        self._rr_buf: List[int] = []
        self._hr_hist: List[int] = []
        self._recording = False
        self._record_mode = "live"
        self._device_connected = False
        self._allow_live_ecg_display = False
        self._live_wait_deadline: Optional[datetime] = None
        self._rec_start: Optional[datetime] = None
        self._session_file: Optional[Path] = None
        self._long_writer: Optional[LongSessionWriter] = None
        self._last_saved_path: Optional[Path] = None
        self._recorded_events_count = 0
        self._current_patient_name: Optional[str] = None
        self._current_patient_dir: Optional[Path] = None
        self._current_measurement_stamp: Optional[str] = None
        self._record_hr_all: List[int] = []
        self._record_rr_all: List[int] = []
        self._low_battery_stop_triggered = False

        self._td: Dict = {}
        self._fd: Dict = {}
        self._nl: Dict = {}
        self._rhythm_cache: Dict = {}

        self._channels = {"ecg": True, "hr": True, "acc": False, "ppg": False}

        self._ble: Optional[BLEWorker] = None
        self._mqtt: Optional[MQTTWorker] = None
        self._load_worker: Optional[SessionLoadWorker] = None
        self._loaded_report_payload: Optional[Dict[str, Any]] = None
        self._loaded_source_path: Optional[Path] = None
        self._loaded_session_active = False
        self._loaded_sample_rate: float = float(ECGClinicalSpec.POLAR_H10_SAMPLE_RATE)
        self._loaded_ecg_total_count: int = 0
        self._report_built = False
        self._last_diag_update_text = "—"
        self._last_hrv_update_text = "—"
        self._mqtt_connected = False

        self._build_ui()
        self._apply_theme()

        self._ui_timer = QTimer()
        self._ui_timer.timeout.connect(self._tick_ui)
        self._ui_timer.start(40)

        self._save_timer = QTimer()
        self._save_timer.timeout.connect(self._autosave)
        self._save_timer.start(10_000)

        self._analysis_timer = QTimer()
        self._analysis_timer.timeout.connect(self._run_hrv)
        self._analysis_timer.start(15_000)

    # ── UI-сборка ───────────────────────────────────────

    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)

        hl = QHBoxLayout(root)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(0)
        hl.addWidget(self._make_sidebar())
        hl.addWidget(self._make_content(), 1)

        self._sb = QStatusBar()
        self._sb.setStyleSheet(f"background:{C.BG2};color:{C.T2};font-size:11px;")
        self.setStatusBar(self._sb)
        self._build_toolbar()
        self._on_record_mode_changed(0)
        self._sync_record_controls()
        self._sb.showMessage("Готово — нажмите «Сканировать» для поиска Polar H10")

    def _build_toolbar(self):
        tb = QToolBar("Быстрые действия")
        tb.setMovable(False)
        tb.setStyleSheet(f"QToolBar{{background:{C.BG1};border-bottom:1px solid {C.BORDER};spacing:6px;padding:4px;}}")
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)

        lbl_mode = QLabel("Режим:")
        lbl_mode.setStyleSheet(f"color:{C.T2};font-size:12px;padding:0 6px;")
        tb.addWidget(lbl_mode)

        self._cmb_record_mode = QComboBox()
        self._cmb_record_mode.addItem("Онлайн ЭКГ · без записи", "live")
        self._cmb_record_mode.addItem("Короткая запись · JSON", "json")
        self._cmb_record_mode.addItem("Длительный мониторинг · HOLTER", "holter")
        self._cmb_record_mode.currentIndexChanged.connect(self._on_record_mode_changed)
        tb.addWidget(self._cmb_record_mode)

        self._tb_btn_start = self._btn("⏺ Запись", C.GREEN, dark=True)
        self._tb_btn_start.clicked.connect(self._do_record)
        tb.addWidget(self._tb_btn_start)

        self._tb_btn_stop = self._btn("⏹ Стоп", C.RED)
        self._tb_btn_stop.clicked.connect(self._do_stop)
        self._tb_btn_stop.setEnabled(False)
        tb.addWidget(self._tb_btn_stop)

        self._tb_live_toggle = self._btn("LIVE OFF", C.BG2)
        self._tb_live_toggle.clicked.connect(self._toggle_live_display)
        tb.addWidget(self._tb_live_toggle)

        self._tb_btn_load = self._btn("📂 Загрузить", C.BG2)
        self._tb_btn_load.clicked.connect(self._load_session_file)
        tb.addWidget(self._tb_btn_load)

        self._tb_btn_folder = self._btn("📁 Данные", C.BG2)
        self._tb_btn_folder.clicked.connect(self._open_folder)
        tb.addWidget(self._tb_btn_folder)

        self._tb_mode_hint = QLabel("JSON — для коротких записей")
        self._tb_mode_hint.setStyleSheet(f"color:{C.T3};font-size:11px;padding-left:8px;")
        tb.addWidget(self._tb_mode_hint)

    def _make_sidebar(self) -> QWidget:
        sb = QWidget()
        sb.setFixedWidth(272)
        sb.setStyleSheet(f"background:{C.BG2};border-right:1px solid {C.BORDER};")

        lay = QVBoxLayout(sb)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(8)

        logo = QLabel("❤ ЭКГ Монитор")
        logo.setStyleSheet(f"color:{C.GREEN};font-size:17px;font-weight:700;")
        lay.addWidget(logo)
        lay.addWidget(self._lbl("Polar H10  ·  BLE  ·  v3.2", C.T3, 10))
        lay.addWidget(self._div())

        lay.addWidget(self._sec("УСТРОЙСТВО"))
        self._dot = QLabel("● Отключено")
        self._dot.setStyleSheet(f"color:{C.RED};font-size:12px;font-weight:700;")
        lay.addWidget(self._dot)

        self._lbl_battery = QLabel("🔋 Заряд: —")
        self._lbl_battery.setStyleSheet(f"color:{C.T2};font-size:11px;font-weight:600;")
        lay.addWidget(self._lbl_battery)

        self._sig_bar = SignalBar()
        lay.addWidget(self._sig_bar)

        self._btn_scan = self._btn("🔍  Сканировать", C.GREEN, dark=True)
        self._btn_scan.clicked.connect(self._do_scan)
        lay.addWidget(self._btn_scan)

        self._cmb_dev = QComboBox()
        self._cmb_dev.setPlaceholderText("Выберите устройство…")
        lay.addWidget(self._cmb_dev)

        self._btn_conn = self._btn("⚡  Подключиться")
        self._btn_conn.clicked.connect(self._do_connect)
        self._btn_conn.setEnabled(False)
        lay.addWidget(self._btn_conn)
        lay.addWidget(self._div())

        lay.addWidget(self._sec("КАНАЛЫ ЗАПИСИ"))
        self._ch_ecg = QCheckBox("ECG  (130 Гц)")
        self._ch_ecg.setChecked(True)
        self._ch_hr = QCheckBox("ЧСС / RR")
        self._ch_hr.setChecked(True)
        self._ch_acc = QCheckBox("ACC  (акселерометр)")
        self._ch_ppg = QCheckBox("PPG  (оптика)")
        for chk in [self._ch_ecg, self._ch_hr, self._ch_acc, self._ch_ppg]:
            chk.setStyleSheet(f"color:{C.T1};font-size:12px;")
            chk.stateChanged.connect(self._update_channels)
            lay.addWidget(chk)
        lay.addWidget(self._div())

        lay.addWidget(self._sec("ЗАПИСЬ"))
        time_row = QHBoxLayout()
        self._lbl_time = QLabel("00:00:00")
        self._lbl_time.setStyleSheet(f"color:{C.T1};font-size:20px;font-family:Consolas;font-weight:700;")
        time_row.addWidget(self._lbl_time)
        self._lbl_rec_badge = QLabel("⏺ REC")
        self._lbl_rec_badge.setVisible(False)
        self._lbl_rec_badge.setStyleSheet(f"color:{C.RED};font-size:12px;font-weight:800;border:1px solid {C.RED};border-radius:6px;padding:2px 6px;")
        time_row.addWidget(self._lbl_rec_badge)
        time_row.addStretch()
        lay.addLayout(time_row)

        self._lbl_pts = QLabel("0 событий")
        self._lbl_pts.setStyleSheet(f"color:{C.T2};font-size:10px;")
        lay.addWidget(self._lbl_pts)

        self._btn_ai_export = self._btn("🤖 Экспорт для ИИ (.txt)")
        self._btn_ai_export.clicked.connect(self._export_ai_text)
        lay.addWidget(self._btn_ai_export)

        # Внутренние кнопки оставлены для совместимости логики,
        # но не показываются в боковой панели.
        self._btn_rec = self._btn("▶  Начать запись", C.GREEN, dark=True)
        self._btn_rec.clicked.connect(self._do_record)
        self._btn_rec.setEnabled(False)
        self._btn_stop = self._btn("⏹  Остановить", C.RED)
        self._btn_stop.clicked.connect(self._do_stop)
        self._btn_stop.setEnabled(False)

        lay.addWidget(self._div())

        lay.addWidget(self._sec("MQTT (Polar Sensor Logger)"))
        self._mqtt_dot = QLabel("⬤ Отключено")
        self._mqtt_dot.setStyleSheet(f"color:{C.T3};font-size:11px;")
        lay.addWidget(self._mqtt_dot)
        b_mqtt = self._btn("⚙  Настроить MQTT")
        b_mqtt.clicked.connect(self._open_mqtt_dialog)
        lay.addWidget(b_mqtt)

        lay.addStretch()
        lay.addWidget(self._lbl("v3.2 · 2026 · Polar H10", C.T3, 10))
        return sb

    def _make_content(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 16, 20, 12)
        lay.setSpacing(10)

        mr = QHBoxLayout()
        mr.setSpacing(8)
        self._pill_hr = MetricPill("ПУЛЬС", "уд/мин", C.GREEN)
        self._pill_min = MetricPill("МИН.", "уд/мин", C.CYAN)
        self._pill_max = MetricPill("МАКС.", "уд/мин", C.ORANGE)
        self._pill_avg = MetricPill("СРЕДНЕЕ", "уд/мин", C.BLUE)
        self._pill_rr = MetricPill("RR", "мс", C.PURPLE)
        for pill in [self._pill_hr, self._pill_min, self._pill_max, self._pill_avg, self._pill_rr]:
            mr.addWidget(pill)
        lay.addLayout(mr)

        zr = QHBoxLayout()
        zr.addWidget(self._lbl("Зоны ЧСС (Polar):", C.T2, 10))
        self._hr_zone = HRZoneBar()
        zr.addWidget(self._hr_zone, 1)
        lay.addLayout(zr)

        self._tabs = QTabWidget()
        self._tabs.setStyleSheet(f"""
            QTabWidget::pane{{border:1px solid {C.BORDER};border-radius:8px;background:{C.BG1};}}
            QTabBar::tab{{background:{C.BG2};color:{C.T2};padding:7px 18px;
                         border:1px solid {C.BORDER};border-bottom:none;
                         border-radius:6px 6px 0 0;margin-right:2px;font-size:12px;}}
            QTabBar::tab:selected{{background:{C.BG1};color:{C.GREEN};font-weight:700;}}
        """)
        self._tabs.addTab(self._tab_ecg(), "📈  ЭКГ")
        self._tabs.addTab(self._tab_dash(), "🩺  Диагностика")
        self._tabs.addTab(self._tab_hrv(), "📊  HRV")
        self._tabs.addTab(self._tab_pqrst(), "🔬  PQRST")
        self._tabs.addTab(self._tab_report(), "📄  Отчёт")
        self._tabs.addTab(self._tab_log(), "📋  Лог")
        self._tabs.addTab(self._tab_cfg(), "⚙  Настройки")
        self._tabs.currentChanged.connect(self._on_tab_changed)
        lay.addWidget(self._tabs, 1)
        return w

    def _tab_ecg(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 10, 12, 10)

        lay.addWidget(self._lbl("Электрокардиограмма — Polar H10 PMD ECG", C.T2, 11))
        clinical_note = QLabel(
            f"Калибровка отображения: ориентир 1 мВ = 10 мм, время 25 мм/с → 1 мм = 40 мс, 50 мм/с → 1 мм = 20 мс. "
            f"Важно: Polar H10 работает на {ECGClinicalSpec.POLAR_H10_SAMPLE_RATE} Гц и в 1 канале; для полной морфологической диагностики по стандартам Хэмптона обычно требуется 12 отведений и ≥ {ECGClinicalSpec.DIAGNOSTIC_TARGET_SAMPLE_RATE} Гц."
        )
        clinical_note.setWordWrap(True)
        clinical_note.setStyleSheet(f"color:{C.T3};font-size:10px;")
        lay.addWidget(clinical_note)

        self._lbl_ecg_notice = QLabel("")
        self._lbl_ecg_notice.setWordWrap(True)
        self._lbl_ecg_notice.setVisible(False)
        self._lbl_ecg_notice.setStyleSheet(
            f"color:{C.YELLOW};font-size:11px;background:{C.BG2};border:1px solid {C.BORDER};border-radius:6px;padding:8px;"
        )
        lay.addWidget(self._lbl_ecg_notice)

        self._ecg_plot = ECGPlot()
        lay.addWidget(self._ecg_plot, 1)

        ctl = QHBoxLayout()
        ctl.addWidget(self._lbl("Развёртка:", C.T2, 11))

        self._cmb_sweep = QComboBox()
        self._cmb_sweep.addItem("2.5 сек", 2.5)
        self._cmb_sweep.addItem("5 сек", 5.0)
        self._cmb_sweep.addItem("6 сек", 6.0)
        self._cmb_sweep.addItem("10 сек", 10.0)
        self._cmb_sweep.setCurrentIndex(2)
        self._cmb_sweep.currentIndexChanged.connect(lambda _: self._on_sweep_changed(self._cmb_sweep.currentData()))
        ctl.addWidget(self._cmb_sweep)

        ctl.addSpacing(14)
        ctl.addWidget(self._lbl("Масштаб Y:", C.T2, 11))
        self._scale_sl = QSlider(Qt.Orientation.Horizontal)
        self._scale_sl.setRange(5, 100)
        self._scale_sl.setValue(30)
        self._scale_sl.valueChanged.connect(lambda v: self._ecg_plot.set_scale(v / 100.0))
        ctl.addWidget(self._scale_sl, 1)

        self._lbl_scale = QLabel("0.30")
        self._lbl_scale.setStyleSheet(f"color:{C.T2};font-size:11px;min-width:40px;")
        self._scale_sl.valueChanged.connect(lambda v: self._lbl_scale.setText(f"{v / 100:.2f}"))
        ctl.addWidget(self._lbl_scale)

        self._btn_live_view = self._btn("🧹 Сброс", C.CYAN, dark=True)
        self._btn_live_view.clicked.connect(self._reset_ecg_screen)
        ctl.addWidget(self._btn_live_view)

        self._cmb_print_speed = QComboBox()
        self._cmb_print_speed.addItem("25 мм/с", 25.0)
        self._cmb_print_speed.addItem("50 мм/с", 50.0)
        self._cmb_print_speed.setCurrentIndex(0)
        ctl.addWidget(self._cmb_print_speed)

        self._btn_preview_ecg = self._btn("👁 Предпросмотр", C.BG2)
        self._btn_preview_ecg.clicked.connect(self._preview_ecg_with_range)
        ctl.addWidget(self._btn_preview_ecg)

        self._btn_print_ecg = self._btn("🖨 Печать", C.BG2)
        self._btn_print_ecg.clicked.connect(self._print_ecg_with_range)
        ctl.addWidget(self._btn_print_ecg)

        self._btn_pdf_ecg = self._btn("📄 PDF", C.BG2)
        self._btn_pdf_ecg.clicked.connect(self._export_ecg_pdf_with_range)
        ctl.addWidget(self._btn_pdf_ecg)
        lay.addLayout(ctl)

        rec_row = QHBoxLayout()
        rec_row.addWidget(self._lbl("Позиция записи:", C.T2, 11))
        self._ecg_pos_sl = QSlider(Qt.Orientation.Horizontal)
        self._ecg_pos_sl.setEnabled(False)
        self._ecg_pos_sl.setRange(0, 0)
        self._ecg_pos_sl.valueChanged.connect(self._on_loaded_ecg_position_changed)
        rec_row.addWidget(self._ecg_pos_sl, 1)

        self._lbl_ecg_pos = QLabel("LIVE")
        self._lbl_ecg_pos.setStyleSheet(f"color:{C.T2};font-size:11px;min-width:100px;")
        rec_row.addWidget(self._lbl_ecg_pos)
        lay.addLayout(rec_row)
        return w

    def _tab_dash(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(16, 12, 16, 12)

        gauges_row = QHBoxLayout()
        gauges_row.setSpacing(24)
        self._g_stress = GaugeDial("СТРЕСС", C.RED)
        self._g_energy = GaugeDial("ЭНЕРГИЯ", C.GREEN)
        self._g_hrv = GaugeDial("HRV SCORE", C.CYAN)
        for g in [self._g_stress, self._g_energy, self._g_hrv]:
            gauges_row.addWidget(g)
        gauges_row.addStretch()
        lay.addLayout(gauges_row)

        baev_frame = QFrame()
        baev_frame.setStyleSheet(
            f"QFrame{{background:{C.BG2};border:1px solid {C.BORDER};border-radius:10px;padding:4px;}}"
        )
        bf = QHBoxLayout(baev_frame)
        bf.addWidget(self._lbl("Индекс стресса Баевского (SI):", C.T2, 12))
        self._lbl_si = QLabel("—")
        self._lbl_si.setStyleSheet(f"color:{C.ORANGE};font-size:20px;font-weight:700;")
        self._lbl_si_level = QLabel("—")
        self._lbl_si_level.setStyleSheet(f"color:{C.T2};font-size:12px;")
        self._lbl_si_desc = QLabel("")
        self._lbl_si_desc.setStyleSheet(f"color:{C.T3};font-size:11px;")
        self._lbl_si_desc.setWordWrap(True)
        bf.addWidget(self._lbl_si)
        bf.addWidget(self._lbl_si_level)
        bf.addWidget(self._lbl_si_desc, 1)
        lay.addWidget(baev_frame)

        rhythm_frame = QFrame()
        rhythm_frame.setStyleSheet(
            f"QFrame{{background:{C.BG1};border:1px solid {C.BORDER};border-radius:10px;padding:6px;}}"
        )
        rf = QVBoxLayout(rhythm_frame)
        rf.setSpacing(4)

        rh = QHBoxLayout()
        self._lbl_rhythm_icon = QLabel("❔")
        self._lbl_rhythm_icon.setStyleSheet("font-size:22px;")
        self._lbl_rhythm_name = QLabel("Нет данных")
        self._lbl_rhythm_name.setStyleSheet(f"color:{C.T1};font-size:16px;font-weight:700;")
        self._lbl_rhythm_sev = QLabel("")
        self._lbl_rhythm_sev.setStyleSheet(f"color:{C.T2};font-size:11px;")
        rh.addWidget(self._lbl_rhythm_icon)
        rh.addWidget(self._lbl_rhythm_name)
        rh.addStretch()
        rh.addWidget(self._lbl_rhythm_sev)
        rf.addLayout(rh)

        self._lbl_rhythm_desc = QLabel("")
        self._lbl_rhythm_desc.setStyleSheet(f"color:{C.T2};font-size:12px;")
        self._lbl_rhythm_desc.setWordWrap(True)
        self._lbl_rhythm_advice = QLabel("")
        self._lbl_rhythm_advice.setStyleSheet(f"color:{C.T3};font-size:11px;font-style:italic;")
        self._lbl_rhythm_advice.setWordWrap(True)
        rf.addWidget(self._lbl_rhythm_desc)
        rf.addWidget(self._lbl_rhythm_advice)
        lay.addWidget(rhythm_frame)

        self._btn_dash_refresh = self._btn("🔄  Обновить диагностику (только онлайн ЭКГ) · —", C.GREEN, dark=True)
        self._btn_dash_refresh.clicked.connect(self._update_diagnostics)
        lay.addWidget(self._btn_dash_refresh)
        lay.addStretch()
        return w

    def _tab_hrv(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 10, 12, 10)

        td = QGroupBox("Временные показатели (Time Domain)")
        td.setStyleSheet(self._grp_style())
        tl = QGridLayout(td)
        self._hrv_cells = {}

        rows = [
            ("Mean NN", "мс", "Зависит от ЧСС", "Средний RR-интервал"),
            ("SDNN", "мс", "≈ 30–100+ (5 мин), >100 — очень хорошо", "Общая вариабельность"),
            ("RMSSD", "мс", "≈ 20–75+, >30 обычно норма покоя", "Парасимпатическая активность"),
            ("pNN50", "%", "> 3–5% обычно приемлемо, выше — лучше", "% пар NN > 50 мс"),
            ("pNN20", "%", "> 10% ориентировочно норма покоя", "% пар NN > 20 мс"),
        ]
        for i, (name, unit, refv, tip) in enumerate(rows):
            lbl_n = QLabel(name)
            lbl_n.setStyleSheet(f"color:{C.CYAN};font-size:12px;font-weight:700;")
            lbl_v = QLabel("—")
            lbl_v.setStyleSheet(f"color:{C.T1};font-size:14px;font-weight:700;")
            lbl_u = QLabel(unit)
            lbl_u.setStyleSheet(f"color:{C.T3};font-size:10px;")
            lbl_r = QLabel(refv)
            lbl_r.setStyleSheet(f"color:{C.GREEN};font-size:10px;")
            lbl_t = QLabel(tip)
            lbl_t.setStyleSheet(f"color:{C.T2};font-size:10px;")
            self._hrv_cells[name] = lbl_v
            tl.addWidget(lbl_n, i, 0)
            tl.addWidget(lbl_v, i, 1)
            tl.addWidget(lbl_u, i, 2)
            tl.addWidget(lbl_r, i, 3)
            tl.addWidget(lbl_t, i, 4)

        fd = QGroupBox("Частотные показатели (Frequency Domain)")
        fd.setStyleSheet(self._grp_style())
        fl = QGridLayout(fd)
        fd_rows = [
            ("VLF", "мс²", "Ориентир: без жёсткой нормы", "0.0033–0.04 Гц — очень низкие частоты"),
            ("LF", "мс²", "Ориентир: зависит от протокола", "0.04–0.15 Гц — симпатика/барорефлекс"),
            ("HF", "мс²", "Ориентир: выше при хорошем вагусе", "0.15–0.40 Гц — парасимпатика"),
            ("LF/HF", "", "≈ 0.5–2.0 чаще считается сбалансированным", "Вегетативный баланс"),
            ("Total Power", "мс²", "Чем выше при покое, тем лучше резерв", "Общая мощность спектра"),
        ]
        for i, (name, unit, refv, tip) in enumerate(fd_rows):
            lbl_n = QLabel(name)
            lbl_n.setStyleSheet(f"color:{C.PURPLE};font-size:12px;font-weight:700;")
            lbl_v = QLabel("—")
            lbl_v.setStyleSheet(f"color:{C.T1};font-size:14px;font-weight:700;")
            lbl_u = QLabel(unit)
            lbl_u.setStyleSheet(f"color:{C.T3};font-size:10px;")
            lbl_r = QLabel(refv)
            lbl_r.setStyleSheet(f"color:{C.GREEN};font-size:10px;")
            lbl_t = QLabel(tip)
            lbl_t.setStyleSheet(f"color:{C.T2};font-size:10px;")
            self._hrv_cells[name] = lbl_v
            fl.addWidget(lbl_n, i, 0)
            fl.addWidget(lbl_v, i, 1)
            fl.addWidget(lbl_u, i, 2)
            fl.addWidget(lbl_r, i, 3)
            fl.addWidget(lbl_t, i, 4)

        nl = QGroupBox("Нелинейные показатели + Пуанкаре")
        nl.setStyleSheet(self._grp_style())
        nl_lay = QHBoxLayout(nl)
        nl_left = QGridLayout()
        nl_rows = [
            ("SD1", "мс", "Обычно растёт вместе с RMSSD", "Ширина облака (RMSSD/√2)"),
            ("SD2", "мс", "Обычно > SD1", "Длина облака (долгосрочная)"),
            ("SD1/SD2", "", "≈ 0.2–0.8 чаще встречается в покое", "Баланс вегетативной регуляции"),
        ]
        for i, (name, unit, refv, tip) in enumerate(nl_rows):
            lbl_n = QLabel(name)
            lbl_n.setStyleSheet(f"color:{C.ORANGE};font-size:12px;font-weight:700;")
            lbl_v = QLabel("—")
            lbl_v.setStyleSheet(f"color:{C.T1};font-size:14px;font-weight:700;")
            lbl_u = QLabel(unit)
            lbl_u.setStyleSheet(f"color:{C.T3};font-size:10px;")
            lbl_r = QLabel(refv)
            lbl_r.setStyleSheet(f"color:{C.GREEN};font-size:10px;")
            lbl_t = QLabel(tip)
            lbl_t.setStyleSheet(f"color:{C.T2};font-size:10px;")
            self._hrv_cells[name] = lbl_v
            nl_left.addWidget(lbl_n, i, 0)
            nl_left.addWidget(lbl_v, i, 1)
            nl_left.addWidget(lbl_u, i, 2)
            nl_left.addWidget(lbl_r, i, 3)
            nl_left.addWidget(lbl_t, i, 4)
        nl_lay.addLayout(nl_left, 1)

        self._poincare = PoincarePlot()
        nl_lay.addWidget(self._poincare)

        refs_note = QLabel(
            "Референсы ориентировочные и зависят от возраста, длительности окна анализа, положения тела и протокола. "
            "Для Polar H10 (1 канал, 130 Гц) HRV подходит для скрининга и динамики, но не заменяет 12-канальную ЭКГ-диагностику."
        )
        refs_note.setWordWrap(True)
        refs_note.setStyleSheet(
            f"color:{C.T2};font-size:10px;background:{C.BG1};border:1px solid {C.BORDER};border-radius:6px;padding:8px;"
        )

        lay.addWidget(td)
        lay.addWidget(fd)
        lay.addWidget(nl)
        lay.addWidget(refs_note)
        self._btn_hrv_refresh = self._btn("🔄  Пересчитать HRV (только онлайн ЭКГ) · —", C.CYAN, dark=True)
        self._btn_hrv_refresh.clicked.connect(self._run_hrv)
        lay.addWidget(self._btn_hrv_refresh)
        return w

    def _tab_pqrst(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.addWidget(self._lbl("Интерпретация интервалов ЭКГ (эвристика по RR-ритму, вдохновлено Qaly)", C.T2, 11))

        self._pqrst_tbl = QTableWidget(4, 4)
        self._pqrst_tbl.setHorizontalHeaderLabels(["Интервал", "Значение", "Норма", "Статус"])
        self._pqrst_tbl.horizontalHeader().setStretchLastSection(True)
        self._pqrst_tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        lay.addWidget(self._pqrst_tbl)

        self._lbl_pqrst_note = QLabel(
            "⚠  Данные носят справочный характер. Точная интерпретация PQRST требует 12-канального ЭКГ и консультации кардиолога."
        )
        self._lbl_pqrst_note.setWordWrap(True)
        self._lbl_pqrst_note.setStyleSheet(
            f"color:{C.YELLOW};font-size:11px;background:{C.BG2};border:1px solid {C.BORDER};border-radius:6px;padding:8px;"
        )
        lay.addWidget(self._lbl_pqrst_note)
        lay.addStretch()
        return w

    def _tab_report(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 8, 10, 8)
        self._report_tab = ReportTab()
        lay.addWidget(self._report_tab)
        QTimer.singleShot(0, self._wire_report_buttons)
        return w

    def _tab_log(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(8, 8, 8, 8)
        self._log_tbl = QTableWidget()
        self._log_tbl.setColumnCount(6)
        self._log_tbl.setHorizontalHeaderLabels(["Время", "ЧСС", "RR (мс)", "ЭКГ (мВ)", "Качество", "Канал"])
        self._log_tbl.horizontalHeader().setStretchLastSection(True)
        self._log_tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._log_tbl.setAlternatingRowColors(True)
        lay.addWidget(self._log_tbl)
        return w

    def _tab_cfg(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(10)

        eg = QGroupBox("Автосохранение")
        eg.setStyleSheet(self._grp_style())
        el = QVBoxLayout(eg)
        self._cb_autosave = QCheckBox("Автосохранение каждые 10 сек")
        self._cb_autosave.setChecked(True)
        self._cb_autosave.setStyleSheet(f"color:{C.T1};font-size:12px;")
        el.addWidget(self._cb_autosave)
        self._cb_csv = QCheckBox("Сохранять CSV параллельно с JSON")
        self._cb_csv.setStyleSheet(f"color:{C.T1};font-size:12px;")
        el.addWidget(self._cb_csv)
        self._cb_autosave_low_batt = QCheckBox("Аварийно сохранять и останавливать запись при заряде датчика < 10%")
        self._cb_autosave_low_batt.setChecked(True)
        self._cb_autosave_low_batt.setStyleSheet(f"color:{C.T1};font-size:12px;")
        el.addWidget(self._cb_autosave_low_batt)
        self._cb_autosave_on_disconnect = QCheckBox("Аварийно сохранять запись при неожиданном отключении датчика")
        self._cb_autosave_on_disconnect.setChecked(True)
        self._cb_autosave_on_disconnect.setStyleSheet(f"color:{C.T1};font-size:12px;")
        el.addWidget(self._cb_autosave_on_disconnect)
        lay.addWidget(eg)

        dg = QGroupBox("Инструменты")
        dg.setStyleSheet(self._grp_style())
        dl = QVBoxLayout(dg)
        expl = QLabel(
            "Здесь оставлены только рабочие системные инструменты. Откройте папку данных, чтобы перейти к пациентам, "
            "записям ЭКГ, файлам HOLTER и автоматически сохранённым отчётам."
        )
        expl.setWordWrap(True)
        expl.setStyleSheet(f"color:{C.T2};font-size:11px;")
        dl.addWidget(expl)

        b2 = self._btn("📂  Открыть папку данных")
        b2.clicked.connect(self._open_folder)
        d2 = QLabel(
            "Открыть папку данных — быстрый доступ к папкам пациентов, сохранённым JSON/HOLTER-записям и отчётам."
        )
        d2.setWordWrap(True)
        d2.setStyleSheet(f"color:{C.T2};font-size:10px;")

        dl.addWidget(b2)
        dl.addWidget(d2)
        lay.addWidget(dg)
        lay.addStretch()
        return w

    # ── MQTT ────────────────────────────────────────────

    def _open_mqtt_dialog(self):
        dlg = QWidget(self, Qt.WindowType.Dialog)
        dlg.setWindowTitle("Настройки MQTT")
        dlg.setFixedSize(400, 320)
        dlg.setStyleSheet(f"background:{C.BG1};color:{C.T1};font-size:12px;")
        lay = QVBoxLayout(dlg)

        fields = [
            ("Broker/Host:", "localhost"),
            ("Port:", "1883"),
            ("Client ID:", "ecg_monitor_h10"),
            ("Username:", ""),
            ("Password:", ""),
            ("Topic ECG:", "polar/ecg"),
            ("Topic HR:", "polar/hr"),
        ]
        self._mqtt_fields = {}
        for label, default in fields:
            row = QHBoxLayout()
            row.addWidget(QLabel(label))
            le = QLineEdit(default)
            le.setStyleSheet(f"background:{C.BG2};border:1px solid {C.BORDER};border-radius:4px;padding:4px;")
            row.addWidget(le, 1)
            self._mqtt_fields[label] = le
            lay.addLayout(row)

        row_btns = QHBoxLayout()
        b_conn = self._btn("🔌  Подключить MQTT", C.GREEN, dark=True)
        b_conn.clicked.connect(lambda: self._start_mqtt(dlg))
        b_disc = self._btn("✕  Отключить")
        b_disc.clicked.connect(self._stop_mqtt)
        row_btns.addWidget(b_conn)
        row_btns.addWidget(b_disc)
        lay.addLayout(row_btns)
        dlg.show()

    def _start_mqtt(self, dlg):
        if self._mqtt:
            self._mqtt.stop()
            self._mqtt.wait(1000)

        cfg = {
            "broker": self._mqtt_fields["Broker/Host:"].text(),
            "port": self._mqtt_fields["Port:"].text(),
            "client_id": self._mqtt_fields["Client ID:"].text(),
            "username": self._mqtt_fields["Username:"].text(),
            "password": self._mqtt_fields["Password:"].text(),
            "topic_ecg": self._mqtt_fields["Topic ECG:"].text(),
            "topic_hr": self._mqtt_fields["Topic HR:"].text(),
            "qos": 0,
        }
        self._mqtt_cfg = cfg
        self._mqtt = MQTTWorker(cfg)
        self._mqtt.status_changed.connect(self._on_mqtt_status)
        self._mqtt.start()

    def _stop_mqtt(self):
        if self._mqtt:
            self._mqtt.stop()
            self._mqtt_dot.setText("⬤ Отключено")
            self._mqtt_dot.setStyleSheet(f"color:{C.T3};font-size:11px;")
            self._mqtt_connected = False

    def _on_mqtt_status(self, msg: str, ok: bool):
        self._mqtt_connected = ok
        col = C.GREEN if ok else C.RED
        self._mqtt_dot.setText(f"⬤ {msg}")
        self._mqtt_dot.setStyleSheet(f"color:{col};font-size:11px;")

    # ── ECG helpers ─────────────────────────────────────

    def _on_record_mode_changed(self, _index: int):
        self._record_mode = self._cmb_record_mode.currentData() or "live"
        if self._record_mode == "holter":
            self._allow_live_ecg_display = False
            self._tb_mode_hint.setText("HOLTER — для длительного мониторинга, запись на диск без хранения всего в памяти")
            if self._device_connected and not self._recording:
                self._set_ecg_notice("Подключено. Онлайн ЭКГ скрыто, пока не выбран режим «Онлайн ЭКГ». Для длительной записи нажмите «Запись».")
        elif self._record_mode == "json":
            self._allow_live_ecg_display = False
            self._tb_mode_hint.setText("JSON — для коротких записей")
            if self._device_connected and not self._recording:
                self._set_ecg_notice("Подключено. Онлайн ЭКГ скрыто, пока не выбран режим «Онлайн ЭКГ». Для короткой записи нажмите «Запись».")
        else:
            self._allow_live_ecg_display = False
            self._tb_mode_hint.setText("Онлайн ЭКГ — используйте переключатель LIVE ON/OFF для запуска и остановки потока")
            self._switch_ecg_live_view()
            if self._device_connected:
                self._set_ecg_notice("Режим Онлайн ЭКГ выбран. Нажмите LIVE ON, чтобы начать показ сигнала.")
                self._sb.showMessage("Режим Онлайн ЭКГ выбран. Нажмите LIVE ON.")
            else:
                self._set_ecg_notice("Выбран режим Онлайн ЭКГ. Подключите датчик, затем нажмите LIVE ON.")
                self._sb.showMessage("Выбран режим Онлайн ЭКГ. Подключите датчик.")
        self._sync_record_controls()

    def _sync_record_controls(self):
        if self._recording:
            self._tb_btn_start.setText("⏺ Запись")
            self._tb_btn_start.setEnabled(False)
            self._tb_btn_stop.setEnabled(True)
            self._cmb_record_mode.setEnabled(False)
            self._update_live_toggle_buttons()
            return

        self._cmb_record_mode.setEnabled(True)

        if self._record_mode == "live":
            self._tb_btn_start.setText("⏺ Запись")
            self._tb_btn_start.setEnabled(False)
            self._tb_btn_stop.setEnabled(False)
        else:
            self._tb_btn_start.setText("⏺ Запись")
            self._tb_btn_start.setEnabled(self._device_connected)
            self._tb_btn_stop.setEnabled(False)

        self._update_live_toggle_buttons()

    def _sanitize_name(self, value: str) -> str:
        cleaned = "".join(ch if ch.isalnum() or ch in ("-", "_", " ") else "_" for ch in value.strip())
        cleaned = "_".join(cleaned.split())
        return cleaned[:64] if cleaned else "patient"

    def _choose_patient_folder(self) -> bool:
        msg = QMessageBox(self)
        msg.setWindowTitle("Пациент")
        msg.setText("Это новый пациент или запись для уже существующего пациента?")
        btn_existing = msg.addButton("Существующий", QMessageBox.ButtonRole.AcceptRole)
        btn_new = msg.addButton("Новый", QMessageBox.ButtonRole.ActionRole)
        msg.addButton(QMessageBox.StandardButton.Cancel)
        msg.exec()
        clicked = msg.clickedButton()

        if clicked == btn_existing:
            patients = sorted([p.name for p in self.DATA_DIR.iterdir() if p.is_dir()])
            if not patients:
                QMessageBox.information(self, "Пациенты", "Папок пациентов пока нет. Создайте нового пациента.")
                return self._create_new_patient_folder()
            item, ok = QInputDialog.getItem(
                self,
                "Существующий пациент",
                "Выберите папку пациента:",
                patients,
                0,
                False,
            )
            if not ok or not item:
                return False
            self._current_patient_name = item
            self._current_patient_dir = self.DATA_DIR / item
            return True

        if clicked == btn_new:
            return self._create_new_patient_folder()

        return False

    def _create_new_patient_folder(self) -> bool:
        name, ok = QInputDialog.getText(self, "Новый пациент", "Введите имя/ID пациента:")
        if not ok or not name.strip():
            return False

        safe_name = self._sanitize_name(name)
        patient_dir = self.DATA_DIR / safe_name
        if patient_dir.exists():
            reuse = QMessageBox.question(
                self,
                "Папка уже существует",
                f"Папка пациента «{safe_name}» уже существует. Использовать её?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reuse != QMessageBox.StandardButton.Yes:
                return False
        patient_dir.mkdir(parents=True, exist_ok=True)
        self._current_patient_name = safe_name
        self._current_patient_dir = patient_dir
        return True

    def _measurement_stamp(self, dt: Optional[datetime] = None) -> str:
        base = dt or datetime.now()
        return base.strftime("%Y%m%d-%H%M%S")

    def _export_ai_text(self):
        base_dir, patient_label, stamp = self._resolve_save_context()
        out_path = base_dir / f"ecg-ai-{stamp}.txt"
        try:
            with open(out_path, "w", encoding="utf-8") as f:
                f.write("ECG DATA FOR AI ANALYSIS\n")
                f.write("=" * 40 + "\n")
                f.write(f"patient={self._current_patient_name or patient_label or 'unknown'}\n")
                f.write(f"source={self._loaded_source_path.name if self._loaded_source_path else 'live_or_recording'}\n")
                f.write(f"generated_at={datetime.now().isoformat()}\n")
                f.write(f"sample_rate={int(self._loaded_sample_rate if self._loaded_session_active else ECGClinicalSpec.POLAR_H10_SAMPLE_RATE)}\n")
                f.write("\n[HR_VALUES]\n")
                for v in (self._hr_hist if self._loaded_session_active else self._record_hr_all or self._hr_hist):
                    f.write(f"{v}\n")
                f.write("\n[RR_VALUES_MS]\n")
                for v in (self._rr_buf if self._loaded_session_active else self._record_rr_all or self._rr_buf):
                    f.write(f"{v}\n")
                f.write("\n[ECG_VALUES_MV]\n")

                if self._loaded_session_active and self._loaded_source_path and self._loaded_source_path.exists():
                    source = self._loaded_source_path
                    if source.name.endswith('.holter.json'):
                        with open(source, 'r', encoding='utf-8') as mf:
                            meta = json.load(mf)
                        ecg_total_count = int(meta.get('sample_counts', {}).get('ecg', 0) or 0)
                        ecg_name = meta.get('files', {}).get('ecg', '')
                        ecg_path = source.parent / ecg_name
                        if ecg_total_count > 0 and ecg_path.exists():
                            arr = np.memmap(ecg_path, dtype=np.float32, mode='r', shape=(ecg_total_count,))
                            chunk = 50000
                            for start in range(0, ecg_total_count, chunk):
                                part = np.asarray(arr[start:start+chunk], dtype=np.float32)
                                for val in part:
                                    f.write(f"{float(val):.6f}\n")
                    else:
                        with open(source, 'r', encoding='utf-8') as sf:
                            session = json.load(sf)
                        for d in session.get('data', []):
                            ecg = d.get('ecg_value') if 'ecg_value' in d else d.get('ecg', None)
                            if ecg is not None:
                                try:
                                    f.write(f"{float(ecg):.6f}\n")
                                except Exception:
                                    pass
                else:
                    ecg_vals = [getattr(s, 'ecg', None) for s in (self._session if self._session else list(self._buf_ecg))]
                    for val in ecg_vals:
                        if val is not None:
                            f.write(f"{float(val):.6f}\n")

            msg = QMessageBox(self)
            msg.setWindowTitle("Экспорт для ИИ")
            msg.setText(f"Файл сохранён:\n{out_path.name}")
            btn_open = msg.addButton("Открыть", QMessageBox.ButtonRole.AcceptRole)
            msg.addButton("Нет", QMessageBox.ButtonRole.RejectRole)
            msg.exec()
            if msg.clickedButton() == btn_open:
                self._open_or_print_file(out_path, do_print=False)
        except Exception as e:
            QMessageBox.warning(self, "Экспорт для ИИ", f"Не удалось сохранить файл: {e}")

    def _build_report_text(self, hr_vals: List[int], rr_vals: List[int], mode_label: str) -> str:
        td: Dict[str, Any] = {}
        fd: Dict[str, Any] = {}
        nl: Dict[str, Any] = {}
        if len(rr_vals) >= 20:
            try:
                calc = HRVCalculator()
                td = calc.calculate_time_domain_hrv(rr_vals)
                fd = calc.calculate_frequency_domain_hrv(rr_vals)
                nl = calc.calculate_nonlinear_hrv(rr_vals)
            except Exception:
                pass

        mean_hr = float(np.mean(hr_vals)) if hr_vals else 0.0
        rhythm = RhythmInterpreter.classify_rhythm(mean_hr, rr_vals, td.get("sdnn", 0), td.get("rmssd", 0))
        si, si_lv, si_desc = RhythmInterpreter.baevsky_stress_index(rr_vals) if rr_vals else (0.0, "—", "Нет данных")

        lines = [
            "КРАТКИЙ ОТЧЁТ ПО ЗАМЕРУ",
            "=" * 42,
            f"Пациент: {self._current_patient_name or '—'}",
            f"Режим: {mode_label}",
            f"Начало: {self._rec_start.isoformat() if self._rec_start else '—'}",
            f"Файл: {self._last_saved_path.name if self._last_saved_path else '—'}",
            f"Источник ECG: Polar H10, 1 канал, {ECGClinicalSpec.POLAR_H10_SAMPLE_RATE} Гц",
            f"Примечание: для полной морфологической диагностики по стандартам Хэмптона обычно требуется 12 отведений и ≥ {ECGClinicalSpec.DIAGNOSTIC_TARGET_SAMPLE_RATE} Гц.",
            "",
            "1. Ритм сердца",
            f"- Ритм: {rhythm.get('rhythm', '—')}",
            f"- Описание: {rhythm.get('description', '—')}",
            f"- Рекомендация: {rhythm.get('advice', '—')}",
            "",
            "2. Интервалы и HRV",
            f"- Средняя ЧСС: {mean_hr:.0f} уд/мин" if hr_vals else "- Средняя ЧСС: —",
            f"- Mean NN: {td.get('mean_nn', 0):.0f} мс" if td else "- Mean NN: —",
            f"- SDNN: {td.get('sdnn', 0):.0f} мс" if td else "- SDNN: —",
            f"- RMSSD: {td.get('rmssd', 0):.0f} мс" if td else "- RMSSD: —",
            f"- pNN50: {td.get('pnn50', 0):.1f}%" if td else "- pNN50: —",
            f"- LF/HF: {fd.get('lf_hf_ratio', 0):.2f}" if fd else "- LF/HF: —",
            "",
            "3. Вегетативный баланс",
            f"- Индекс Баевского: {si:.0f} ({si_lv})",
            f"- Комментарий: {si_desc}",
            "",
            "4. Ограничения интерпретации",
            "- Данная запись не является 12-канальной ЭКГ.",
            "- Амплитуда и форма могут искажаться артефактами, дрейфом изолинии и движением пациента.",
            "- Оценка ST/T и ишемии на Polar H10 допустима только ориентировочно и требует врачебной верификации.",
        ]
        return "\n".join(lines)

    def _save_measurement_report(self, mode_label: str):
        if not self._current_patient_dir or not self._current_measurement_stamp:
            return
        hr_vals = list(self._record_hr_all)
        rr_vals = list(self._record_rr_all)
        report_text = self._build_report_text(hr_vals, rr_vals, mode_label)
        report_path = self._current_patient_dir / f"report-{self._current_measurement_stamp}.txt"
        try:
            with open(report_path, "w", encoding="utf-8") as f:
                f.write(report_text)
        except Exception as e:
            self._sb.showMessage(f"Не удалось сохранить отчёт: {e}")

    def _on_sweep_changed(self, seconds: float):
        self._ecg_plot.set_time_window(float(seconds))
        if self._ecg_plot.has_record():
            max_off = self._ecg_plot.record_max_offset()
            self._ecg_pos_sl.blockSignals(True)
            self._ecg_pos_sl.setRange(0, max_off)
            self._ecg_pos_sl.setValue(min(self._ecg_pos_sl.value(), max_off))
            self._ecg_pos_sl.blockSignals(False)
            self._on_loaded_ecg_position_changed(self._ecg_pos_sl.value())

    def _set_ecg_notice(self, text: str = ""):
        if not hasattr(self, "_lbl_ecg_notice"):
            return
        self._lbl_ecg_notice.setText(text)
        self._lbl_ecg_notice.setVisible(bool(text))

    def _set_toolbar_toggle_visual(self, button: QPushButton, active: bool):
        bg = "#A8F5B6" if active else C.T3
        fg = "#000" if active else C.T1
        button.setStyleSheet(f"""
            QPushButton{{background:{bg};color:{fg};border:1px solid {C.BORDER};
                         border-radius:7px;padding:7px 10px;font-size:12px;text-align:left;}}
            QPushButton:hover{{border-color:{C.GREEN};}}
            QPushButton:pressed{{opacity:.75;}}
        """)

    def _update_live_toggle_buttons(self):
        live_selected = self._record_mode == "live"
        active = live_selected and self._device_connected and self._allow_live_ecg_display
        self._tb_live_toggle.setEnabled(live_selected)
        self._tb_live_toggle.setText("LIVE ON" if active else "LIVE OFF")
        self._set_toolbar_toggle_visual(self._tb_live_toggle, active)

    def _now_hhmmss(self) -> str:
        return datetime.now().strftime("%H:%M:%S")

    def _wait_seconds_for_mode(self) -> int:
        # Время, необходимое для стабилизации сигнала/загрузки данных для каждого режима.
        if self._record_mode == "holter":
            return 30
        elif self._record_mode == "json":
            return 15
        return 22  # live

    def _start_live_wait(self, seconds: int = None):
        if seconds is None:
            seconds = self._wait_seconds_for_mode()
        self._live_wait_deadline = datetime.now() + timedelta(seconds=max(1, seconds))
        self._update_live_wait_notice()

    def _stop_live_wait(self):
        self._live_wait_deadline = None

    def _update_live_wait_notice(self):
        if not self._allow_live_ecg_display:
            return
        if not self._live_wait_deadline:
            return
        left = int(math.ceil((self._live_wait_deadline - datetime.now()).total_seconds()))
        mode_titles = {
            "live": "Запуск онлайн ЭКГ",
            "json": "Запуск записи (JSON)",
            "holter": "Запуск длительного мониторинга (HOLTER)",
        }
        title = mode_titles.get(self._record_mode, "Запуск ЭКГ")
        if left > 0:
            self._set_ecg_notice(
                f"{title}: подождите {left} с. Проверьте датчик, слегка смочите электроды, поправьте ремень. Если ЧСС меняется — просто подождите."
            )
        else:
            self._set_ecg_notice("Сигнал ещё не появился. Смочите электроды / подтяните ремень / проверьте устройство.")

    def _update_diag_button_text(self):
        if hasattr(self, "_btn_dash_refresh"):
            self._btn_dash_refresh.setText(f"🔄  Обновить диагностику (только онлайн ЭКГ) · {self._last_diag_update_text}")

    def _update_hrv_button_text(self):
        if hasattr(self, "_btn_hrv_refresh"):
            self._btn_hrv_refresh.setText(f"🔄  Пересчитать HRV (только онлайн ЭКГ) · {self._last_hrv_update_text}")

    def _wire_report_buttons(self):
        if not hasattr(self, "_report_tab") or self._report_tab is None:
            return
        for btn in self._report_tab.findChildren(QPushButton):
            txt = btn.text().strip().lower()
            if "пациент" in txt:
                try:
                    btn.clicked.disconnect()
                except Exception:
                    pass
                btn.clicked.connect(lambda _=False: self._save_current_report(kind="patient"))
            elif "врач" in txt:
                try:
                    btn.clicked.disconnect()
                except Exception:
                    pass
                btn.clicked.connect(lambda _=False: self._save_current_report(kind="doctor"))
            elif "оба" in txt:
                try:
                    btn.clicked.disconnect()
                except Exception:
                    pass
                btn.clicked.connect(self._save_both_reports)

    def _open_or_print_file(self, path: Path, do_print: bool = False):
        try:
            if sys.platform == "win32":
                if do_print:
                    os.startfile(str(path), "print")
                else:
                    os.startfile(str(path))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception:
            pass

    def _prompt_after_report_saved(self, path: Path):
        msg = QMessageBox(self)
        msg.setWindowTitle("Отчёт сохранён")
        msg.setText(f"Отчёт сохранён:\n{path.name}")
        btn_open = msg.addButton("Открыть", QMessageBox.ButtonRole.AcceptRole)
        btn_print = msg.addButton("Напечатать", QMessageBox.ButtonRole.ActionRole)
        msg.addButton("Нет", QMessageBox.ButtonRole.RejectRole)
        msg.exec()
        clicked = msg.clickedButton()
        if clicked == btn_open:
            self._open_or_print_file(path, do_print=False)
        elif clicked == btn_print:
            self._open_or_print_file(path, do_print=True)

    def _prompt_after_reports_saved(self, paths: List[Path]):
        if not paths:
            return
        names = "\n".join(p.name for p in paths)
        msg = QMessageBox(self)
        msg.setWindowTitle("Отчёты сохранены")
        msg.setText(f"Сохранены отчёты:\n{names}")
        btn_open = msg.addButton("Открыть папку", QMessageBox.ButtonRole.AcceptRole)
        btn_print = msg.addButton("Напечатать", QMessageBox.ButtonRole.ActionRole)
        msg.addButton("Нет", QMessageBox.ButtonRole.RejectRole)
        msg.exec()
        clicked = msg.clickedButton()
        if clicked == btn_open:
            self._open_folder_of_path(paths[0])
        elif clicked == btn_print:
            for path in paths:
                self._open_or_print_file(path, do_print=True)

    def _open_folder_of_path(self, path: Path):
        folder = path.parent
        try:
            if sys.platform == "win32":
                os.startfile(str(folder))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except Exception:
            pass

    def _widget_text_value(self, widget) -> str:
        try:
            if hasattr(widget, "toPlainText"):
                return widget.toPlainText().strip()
            if hasattr(widget, "text"):
                return widget.text().strip()
            if hasattr(widget, "plainText"):
                return widget.plainText().strip()
        except Exception:
            pass
        return ""

    def _extract_report_text(self, kind: str) -> str:
        if not hasattr(self, "_report_tab") or self._report_tab is None:
            return ""

        # 1) Явные методы, если они реализованы внутри внешнего ReportTab
        method_candidates = {
            "patient": [
                "get_patient_report_text", "get_report_for_patient", "get_patient_text",
                "build_patient_report_text", "patient_report_text",
            ],
            "doctor": [
                "get_doctor_report_text", "get_report_for_doctor", "get_doctor_text",
                "build_doctor_report_text", "doctor_report_text",
            ],
        }
        for method_name in method_candidates.get(kind, []):
            method = getattr(self._report_tab, method_name, None)
            if callable(method):
                try:
                    text = method()
                    if isinstance(text, str) and text.strip():
                        return text.strip()
                except Exception:
                    pass

        # 2) Поиск по именам атрибутов/объектов
        widgets = []
        try:
            widgets.extend(self._report_tab.findChildren(QTextEdit))
            widgets.extend(self._report_tab.findChildren(QPlainTextEdit))
            widgets.extend(self._report_tab.findChildren(QLabel))
        except Exception:
            pass

        keyword_sets = {
            "patient": ("patient", "пациент", "pacient", "summary", "krat", "short"),
            "doctor": ("doctor", "врач", "full", "detail", "poln", "medical"),
        }
        preferred = []
        fallback = []
        keywords = keyword_sets.get(kind, ())
        for w in widgets:
            text = self._widget_text_value(w)
            if not text:
                continue
            obj_name = ""
            try:
                obj_name = (w.objectName() or "").lower()
            except Exception:
                obj_name = ""
            combined = f"{obj_name} {text[:80].lower()}"
            if any(k in combined for k in keywords):
                preferred.append(text)
            else:
                fallback.append(text)

        if preferred:
            # Берём самый длинный осмысленный текст среди подходящих
            preferred.sort(key=len, reverse=True)
            return preferred[0]

        # 3) Если на экране несколько отчётов — обычно первый для пациента, второй для врача
        long_texts = [t for t in fallback if len(t) > 40]
        if len(long_texts) >= 2:
            return long_texts[0] if kind == "patient" else long_texts[1]
        if len(long_texts) == 1:
            return long_texts[0]

        return ""

    def _save_current_report(self, kind: str = "patient", prompt: bool = True):
        if not self._loaded_report_payload:
            QMessageBox.information(self, "Отчёт", "Сначала загрузите запись для построения отчёта.")
            return None
        self._build_report_if_needed()

        base_dir: Optional[Path] = None
        stamp = None
        try:
            base_dir, _label, stamp = self._resolve_save_context()
        except Exception:
            base_dir, stamp = None, None

        if not base_dir or not stamp:
            QMessageBox.warning(self, "Отчёт", "Не удалось определить папку для сохранения отчёта.")
            return None

        report_type = "patient" if kind == "patient" else "doctor"
        out_path = base_dir / f"{report_type}-{stamp}.txt"

        text = self._extract_report_text(kind)
        if not text:
            payload = dict(self._loaded_report_payload)
            mode_name = "Отчёт для пациента" if kind == "patient" else "Отчёт для врача"
            text = self._build_report_text(payload.get("hr_vals", []), payload.get("rr_vals", []), mode_name)

        try:
            with open(out_path, "w", encoding="utf-8") as f:
                f.write(text)
            self._sb.showMessage(f"Отчёт сохранён: {out_path.name}")
            if prompt:
                self._prompt_after_report_saved(out_path)
            return out_path
        except Exception as e:
            QMessageBox.warning(self, "Отчёт", f"Не удалось сохранить отчёт: {e}")
            return None

    def _save_both_reports(self):
        saved_paths: List[Path] = []
        p1 = self._save_current_report(kind="patient", prompt=False)
        if p1:
            saved_paths.append(p1)
        p2 = self._save_current_report(kind="doctor", prompt=False)
        if p2:
            saved_paths.append(p2)
        if saved_paths:
            self._prompt_after_reports_saved(saved_paths)

    def _report_path_for_source(self, source_path: Path) -> Path:
        name = source_path.name
        if name.endswith(".holter.json"):
            stamp = name[:-len(".holter.json")]
            if stamp.startswith("holter-"):
                stamp = stamp[len("holter-"):]
            return source_path.parent / f"report-{stamp}.txt"
        stem = source_path.stem
        if stem.startswith("ecg-"):
            return source_path.parent / f"report-{stem[len('ecg-'): ]}.txt"
        return source_path.parent / f"report-{stem}.txt"

    def _resolve_save_context(self) -> Tuple[Path, str, str]:
        if self._loaded_source_path and self._loaded_source_path.exists():
            folder = self._loaded_source_path.parent
            label = self._sanitize_name(folder.name or "patient")
            stamp = self._report_path_for_source(self._loaded_source_path).stem.replace("report-", "")
            return folder, label, stamp
        if self._current_patient_dir and self._current_patient_dir.exists():
            label = self._sanitize_name(self._current_patient_name or self._current_patient_dir.name)
            stamp = self._current_measurement_stamp or self._measurement_stamp()
            return self._current_patient_dir, label, stamp
        return self.DATA_DIR, "patient", self._measurement_stamp()

    def _switch_ecg_live_view(self):
        self._ecg_plot.set_live_mode()
        self._ecg_pos_sl.setEnabled(False)
        self._lbl_ecg_pos.setText("LIVE")
        if self._allow_live_ecg_display:
            self._set_ecg_notice("")
        self._tabs.setCurrentIndex(0)

    def _render_recent_live_buffer(self):
        self._ecg_plot.clear()
        recent = [getattr(s, "ecg", None) for s in list(self._buf_ecg)[-self._ecg_plot._live_visible_samples:]]
        for v in recent:
            if v is not None:
                self._ecg_plot.push(v)
        self._ecg_plot.set_live_mode()

    def _reset_ecg_screen(self):
        self._buf_ecg.clear()
        self._stop_live_wait()
        self._ecg_plot.clear()
        if self._loaded_session_active:
            self._set_ecg_notice("Экран ЭКГ очищен. Чтобы снова увидеть запись, загрузите файл повторно.")
        elif self._allow_live_ecg_display:
            self._set_ecg_notice("Экран ЭКГ очищен. Новые live-данные будут отображаться дальше.")
        else:
            self._set_ecg_notice("Экран ЭКГ очищен.")

    def _get_available_ecg_duration(self) -> float:
        if self._loaded_session_active and self._loaded_ecg_total_count > 0 and self._loaded_sample_rate > 0:
            return self._loaded_ecg_total_count / self._loaded_sample_rate
        ecg_values = [getattr(s, "ecg", None) for s in self._session if getattr(s, "ecg", None) is not None]
        if ecg_values:
            return len(ecg_values) / float(ECGClinicalSpec.POLAR_H10_SAMPLE_RATE)
        live_values = [getattr(s, "ecg", None) for s in self._buf_ecg if getattr(s, "ecg", None) is not None]
        return len(live_values) / float(ECGClinicalSpec.POLAR_H10_SAMPLE_RATE)

    def _load_ecg_segment_for_print(self, start_sec: float, end_sec: float) -> Tuple[List[float], float, str]:
        if self._loaded_session_active and self._loaded_source_path and self._loaded_source_path.exists():
            source = self._loaded_source_path
            if source.name.endswith(".holter.json"):
                with open(source, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                sr = float(meta.get("sample_rate", ECGClinicalSpec.POLAR_H10_SAMPLE_RATE) or ECGClinicalSpec.POLAR_H10_SAMPLE_RATE)
                ecg_total_count = int(meta.get("sample_counts", {}).get("ecg", 0) or 0)
                ecg_name = meta.get("files", {}).get("ecg", "")
                ecg_path = source.parent / ecg_name
                start_idx = max(0, int(start_sec * sr))
                end_idx = min(ecg_total_count, int(end_sec * sr))
                if ecg_total_count > 0 and ecg_path.exists() and end_idx > start_idx:
                    arr = np.memmap(ecg_path, dtype=np.float32, mode="r", shape=(ecg_total_count,))
                    seg = np.asarray(arr[start_idx:end_idx], dtype=np.float32).astype(float).tolist()
                    seg = SessionLoadWorker._display_baseline_correct_array(seg, sr)
                    return seg, sr, source.name
            else:
                with open(source, "r", encoding="utf-8") as f:
                    session = json.load(f)
                sr = float(session.get("metadata", {}).get("sample_rate", ECGClinicalSpec.POLAR_H10_SAMPLE_RATE) or ECGClinicalSpec.POLAR_H10_SAMPLE_RATE)
                start_idx = max(0, int(start_sec * sr))
                end_idx = max(start_idx + 1, int(end_sec * sr))
                seg = []
                ecg_idx = 0
                for d in session.get("data", []):
                    ecg = d.get("ecg_value") if "ecg_value" in d else d.get("ecg", None)
                    if ecg is None:
                        continue
                    if start_idx <= ecg_idx < end_idx:
                        try:
                            seg.append(float(ecg))
                        except Exception:
                            pass
                    ecg_idx += 1
                    if ecg_idx >= end_idx:
                        break
                seg = SessionLoadWorker._display_baseline_correct_array(seg, sr)
                return seg, sr, source.name

        ecg_values = [float(s.ecg) for s in self._session if getattr(s, "ecg", None) is not None]
        if not ecg_values:
            ecg_values = [float(s.ecg) for s in self._buf_ecg if getattr(s, "ecg", None) is not None]
        sr = float(ECGClinicalSpec.POLAR_H10_SAMPLE_RATE)
        start_idx = max(0, int(start_sec * sr))
        end_idx = min(len(ecg_values), int(end_sec * sr))
        seg = ecg_values[start_idx:end_idx]
        seg = SessionLoadWorker._display_baseline_correct_array(seg, sr)
        return seg, sr, "live-buffer"

    def _draw_print_ecg_grid(self, painter: QPainter, x: int, y: int, w: int, h: int, dpi: int):
        mm_px = dpi / 25.4
        small = max(1, int(mm_px))
        large = max(1, int(mm_px * 5))
        painter.setPen(QPen(QColor(70, 90, 110, 60), 1))
        for xx in range(x, x + w + 1, small):
            painter.drawLine(xx, y, xx, y + h)
        for yy in range(y, y + h + 1, small):
            painter.drawLine(x, yy, x + w, yy)
        painter.setPen(QPen(QColor(100, 130, 160, 110), 1))
        for xx in range(x, x + w + 1, large):
            painter.drawLine(xx, y, xx, y + h)
        for yy in range(y, y + h + 1, large):
            painter.drawLine(x, yy, x + w, yy)

    def _get_print_speed_mm_s(self) -> float:
        if hasattr(self, "_cmb_print_speed"):
            try:
                return float(self._cmb_print_speed.currentData() or 25.0)
            except Exception:
                pass
        return 25.0

    def _ask_ecg_print_range(self) -> Optional[Tuple[float, float, List[float], float, str]]:
        total_duration = self._get_available_ecg_duration()
        if total_duration <= 0:
            QMessageBox.information(self, "Печать ЭКГ", "Нет доступных данных ЭКГ для печати.")
            return None

        start_sec, ok = QInputDialog.getDouble(self, "Печать ЭКГ", "Начало диапазона, сек:", 0.0, 0.0, total_duration, 1)
        if not ok:
            return None
        default_end = total_duration
        end_sec, ok = QInputDialog.getDouble(self, "Печать ЭКГ", "Конец диапазона, сек:", default_end, start_sec, total_duration, 1)
        if not ok or end_sec <= start_sec:
            return None

        samples, sr, source_name = self._load_ecg_segment_for_print(start_sec, end_sec)
        if not samples:
            QMessageBox.information(self, "Печать ЭКГ", "Не удалось получить данные ЭКГ для выбранного диапазона.")
            return None
        return start_sec, end_sec, samples, sr, source_name

    def _render_ecg_to_printer(self, printer: QPrinter, start_sec: float, end_sec: float, samples: List[float], sr: float, source_name: str, speed_mm_s: float):
        painter = QPainter(printer)
        if not painter.isActive():
            return

        try:
            page = printer.pageRect(QPrinter.Unit.DevicePixel)
            dpi = max(150, int(printer.resolution()))
            mm_px = dpi / 25.4
            margin = int(10 * mm_px)
            header_h = int(18 * mm_px)
            row_h = int(32 * mm_px)
            row_gap = int(4 * mm_px)
            usable_w = int(page.width()) - 2 * margin
            usable_h = int(page.height()) - 2 * margin - header_h
            rows_per_page = max(1, int(usable_h // max(1, (row_h + row_gap))))
            width_mm = max(1.0, usable_w / mm_px)
            row_duration = max(1.0, width_mm / max(float(speed_mm_s), 1.0))
            total_rows = max(1, int(math.ceil((end_sec - start_sec) / row_duration)))
            total_pages = max(1, int(math.ceil(total_rows / rows_per_page)))
            y_scale = 10.0 * mm_px

            title_font = QFont("Arial")
            title_font.setPointSize(11)
            title_font.setBold(True)
            info_font = QFont("Arial")
            info_font.setPointSize(8)
            small_font = QFont("Arial")
            small_font.setPointSize(7)

            for page_idx in range(total_pages):
                if page_idx > 0:
                    printer.newPage()
                painter.fillRect(page, QColor("white"))
                painter.setPen(QColor("black"))
                painter.setFont(title_font)
                painter.drawText(margin, margin + int(6 * mm_px), "Печать ЭКГ")
                painter.setFont(info_font)
                subtitle = (
                    f"Источник: {source_name} | Диапазон: {start_sec:.1f}–{end_sec:.1f} с | "
                    f"{sr:.0f} Гц | 1 мВ=10 мм | {int(speed_mm_s)} мм/с"
                )
                painter.drawText(margin, margin + int(12 * mm_px), subtitle)

                start_row = int(page_idx * rows_per_page)
                end_row = int(min(total_rows, start_row + rows_per_page))
                for row in range(start_row, end_row):
                    row_y = int(margin + header_h + (row - start_row) * (row_h + row_gap))
                    row_x = int(margin)
                    self._draw_print_ecg_grid(painter, row_x, row_y, int(usable_w), int(row_h), dpi)
                    seg_start_sec = start_sec + row * row_duration
                    seg_end_sec = min(end_sec, seg_start_sec + row_duration)
                    local_start_idx = max(0, int((seg_start_sec - start_sec) * sr))
                    local_end_idx = max(local_start_idx + 1, int((seg_end_sec - start_sec) * sr))
                    row_samples = samples[local_start_idx:local_end_idx]
                    if len(row_samples) >= 2:
                        baseline = float(np.median(row_samples))
                        path = QPainterPath()
                        first = True
                        for i, v in enumerate(row_samples):
                            rel_t = i / sr
                            x = int(row_x + (rel_t / row_duration) * usable_w)
                            y = int(row_y + row_h / 2 - (v - baseline) * y_scale)
                            y = max(row_y + 2, min(row_y + row_h - 2, y))
                            if first:
                                path.moveTo(x, y)
                                first = False
                            else:
                                path.lineTo(x, y)
                        painter.setPen(QPen(QColor("black"), 2))
                        painter.drawPath(path)
                    painter.setPen(QColor(90, 90, 90))
                    painter.setFont(small_font)
                    painter.drawText(row_x + 4, row_y + 12, f"{seg_start_sec:.1f}–{seg_end_sec:.1f} c")
        finally:
            painter.end()

    def _preview_ecg_with_range(self):
        args = self._ask_ecg_print_range()
        if not args:
            return
        start_sec, end_sec, samples, sr, source_name = args
        speed_mm_s = self._get_print_speed_mm_s()
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        printer.setDocName(f"ECG_preview_{source_name}_{start_sec:.0f}_{end_sec:.0f}")
        dlg = QPrintPreviewDialog(printer, self)
        dlg.paintRequested.connect(lambda p: self._render_ecg_to_printer(p, start_sec, end_sec, samples, sr, source_name, speed_mm_s))
        dlg.exec()

    def _print_ecg_with_range(self):
        args = self._ask_ecg_print_range()
        if not args:
            return
        start_sec, end_sec, samples, sr, source_name = args
        speed_mm_s = self._get_print_speed_mm_s()
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        printer.setDocName(f"ECG_{source_name}_{start_sec:.0f}_{end_sec:.0f}")
        dlg = QPrintDialog(printer, self)
        if not dlg.exec():
            return
        self._render_ecg_to_printer(printer, start_sec, end_sec, samples, sr, source_name, speed_mm_s)

    def _export_ecg_pdf_with_range(self):
        args = self._ask_ecg_print_range()
        if not args:
            return
        start_sec, end_sec, samples, sr, source_name = args
        speed_mm_s = self._get_print_speed_mm_s()
        base_dir, patient_label, stamp = self._resolve_save_context()
        default_name = f"ecgprint-{patient_label}-{stamp}.pdf"
        out_path, _ = QFileDialog.getSaveFileName(self, "Сохранить ЭКГ в PDF", str(base_dir / default_name), "PDF (*.pdf)")
        if not out_path:
            return
        if not out_path.lower().endswith('.pdf'):
            out_path += '.pdf'
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        printer.setOutputFileName(out_path)
        printer.setDocName(Path(out_path).stem)
        self._render_ecg_to_printer(printer, start_sec, end_sec, samples, sr, source_name, speed_mm_s)
        QMessageBox.information(self, "PDF ЭКГ", f"PDF сохранён:\n{out_path}")

    def _load_ecg_into_plot(self, ecg_values: List[float], sample_rate: Optional[float] = None, total_samples: Optional[int] = None, source_rate: Optional[float] = None):
        self._set_ecg_notice("")
        self._ecg_plot.load_record(ecg_values, sample_rate=sample_rate, total_samples=total_samples, source_rate=source_rate)
        max_off = self._ecg_plot.record_max_offset()
        self._ecg_pos_sl.blockSignals(True)
        self._ecg_pos_sl.setEnabled(True)
        self._ecg_pos_sl.setRange(0, max_off)
        self._ecg_pos_sl.setValue(max_off)
        self._ecg_pos_sl.blockSignals(False)
        self._on_loaded_ecg_position_changed(max_off)
        self._tabs.setCurrentIndex(0)

    def _on_loaded_ecg_position_changed(self, value: int):
        self._ecg_plot.set_record_position(value)
        start_sec, end_sec, _ = self._ecg_plot.record_position_seconds()
        self._lbl_ecg_pos.setText(f"{start_sec:.1f}-{end_sec:.1f} c")

    def _set_load_ui_state(self, busy: bool, message: str = ""):
        if busy:
            self._preload_btn_states = {
                "scan": self._btn_scan.isEnabled(),
                "conn": self._btn_conn.isEnabled(),
                "rec": self._btn_rec.isEnabled(),
                "stop": self._btn_stop.isEnabled(),
            }
            self._btn_scan.setEnabled(False)
            self._btn_conn.setEnabled(False)
            self._btn_rec.setEnabled(False)
            self._btn_stop.setEnabled(False)
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            self._sb.showMessage(message or "Загрузка записи…")
        else:
            states = getattr(self, "_preload_btn_states", {})
            self._btn_scan.setEnabled(states.get("scan", True))
            self._btn_conn.setEnabled(states.get("conn", self._cmb_dev.count() > 0))
            self._btn_rec.setEnabled(states.get("rec", False))
            self._btn_stop.setEnabled(states.get("stop", False))
            QApplication.restoreOverrideCursor()
            if message:
                self._sb.showMessage(message)
        self._sync_record_controls()

    def _on_session_loaded(self, result: Dict[str, Any]):
        self._set_load_ui_state(False)

        self._loaded_session_active = True
        self._loaded_source_path = Path(str(result.get("path", ""))) if result.get("path") else None
        if self._loaded_source_path:
            self._current_patient_dir = self._loaded_source_path.parent
            self._current_patient_name = self._loaded_source_path.parent.name
        self._loaded_sample_rate = float(result.get("sample_rate", ECGClinicalSpec.POLAR_H10_SAMPLE_RATE) or ECGClinicalSpec.POLAR_H10_SAMPLE_RATE)
        self._loaded_ecg_total_count = int(result.get("ecg_total_count", 0) or 0)
        self._allow_live_ecg_display = False
        self._rr_buf = result.get("rr_list", [])
        self._hr_hist = result.get("hr_list", [])
        self._rec_start = result.get("start")
        self._td = result.get("td", {})
        self._fd = result.get("fd", {})
        self._nl = result.get("nl", {})
        self._rhythm_cache = result.get("rhythm", {})

        self._buf_ecg = deque(maxlen=1000)
        for item in result.get("tail_samples", []):
            self._buf_ecg.append(BLESample(
                ts=item["ts"],
                ecg=item["ecg"],
                hr=item["hr"],
                rr=item["rr"],
                acc_x=None,
                acc_y=None,
                acc_z=None,
                ppg=None,
                quality=item.get("quality", 1.0),
            ))

        ecg_preview = result.get("ecg_preview", [])
        if ecg_preview:
            self._load_ecg_into_plot(
                ecg_preview,
                sample_rate=result.get("ecg_preview_sample_rate", 130),
                total_samples=result.get("ecg_total_count", len(ecg_preview)),
                source_rate=result.get("sample_rate", 130),
            )

        if self._rr_buf:
            self._refresh_hrv_tab()
            self._update_diagnostics()
            self._refresh_pqrst()
            self._poincare.set_rr(self._rr_buf)
        else:
            self._update_diagnostics()

        self._loaded_report_payload = {
            "hr_vals": result.get("hr_list", []),
            "rr_vals": result.get("rr_list", []),
            "td": self._td,
            "fd": self._fd,
            "nl": self._nl,
            "si": result.get("si", 0.0),
            "rhythm": result.get("rhythm", {}),
            "signal_q": 75.0,
            "duration_min": result.get("duration_min", 0.0),
            "rec_start": self._rec_start or datetime.now(),
        }
        src_name = self._loaded_source_path.name if self._loaded_source_path else "файл"
        self._last_diag_update_text = f"из файла: {src_name}"
        self._last_hrv_update_text = f"из файла: {src_name}"
        self._update_diag_button_text()
        self._update_hrv_button_text()
        self._report_built = False

        try:
            src_path = Path(str(result.get("path", "")))
            if src_path.exists():
                mode_label = "HOLTER" if src_path.name.endswith(".holter.json") else "JSON"
                report_text = self._build_report_text(result.get("hr_list", []), result.get("rr_list", []), f"Загруженная запись · {mode_label}")
                report_path = self._report_path_for_source(src_path)
                with open(report_path, "w", encoding="utf-8") as f:
                    f.write(report_text)
        except Exception as e:
            self._sb.showMessage(f"Не удалось автосохранить отчёт рядом с записью: {e}")

        self._tabs.setCurrentIndex(0)
        preview_note = ""
        if result.get("ecg_preview_stride", 1) > 1:
            preview_note = f" Показан ускоренный обзор ЭКГ (каждая {result.get('ecg_preview_stride')}-я точка)."
        self._sb.showMessage("Запись загружена и проанализирована. Отчёт будет построен при открытии вкладки «Отчёт».")
        src_name = Path(str(result.get('path', ''))).name
        QMessageBox.information(self, "✅ Готово", f"Файл «{src_name}» загружен. ЭКГ доступно во вкладке «ЭКГ»." + preview_note)
        self._load_worker = None

    def _on_session_load_error(self, msg: str):
        self._set_load_ui_state(False)
        self._load_worker = None
        QMessageBox.critical(self, "Ошибка", f"Не удалось загрузить запись:\n{msg}")

    def _build_report_if_needed(self):
        if self._report_built or not self._loaded_report_payload:
            return
        try:
            payload = dict(self._loaded_report_payload)
            hr_vals = payload.get("hr_vals", [])
            rr_vals = payload.get("rr_vals", [])

            # Для больших записей ограничиваем массивы для визуального отчёта,
            # сохраняя рассчитанные метрики по полным данным.
            if len(hr_vals) > 5000:
                step = max(1, len(hr_vals) // 5000)
                hr_vals = hr_vals[::step]
            if len(rr_vals) > 5000:
                step = max(1, len(rr_vals) // 5000)
                rr_vals = rr_vals[::step]

            report = ECGReportFull(
                hr_vals=hr_vals,
                rr_vals=rr_vals,
                td=payload.get("td", {}),
                fd=payload.get("fd", {}),
                nl=payload.get("nl", {}),
                si=payload.get("si", 0.0),
                rhythm=payload.get("rhythm", {}),
                signal_q=payload.get("signal_q", 75.0),
                duration_min=payload.get("duration_min", 0.0),
                rec_start=payload.get("rec_start", datetime.now()),
            )
            self._report_tab.update_reports(report)
            self._report_built = True
            self._wire_report_buttons()
            self._sb.showMessage("Отчёт построен")
        except Exception as e:
            QMessageBox.warning(self, "Отчёт", f"Отчёт не удалось построить: {e}")

    def _on_tab_changed(self, index: int):
        if index == 1:
            self._update_diagnostics()
        elif index == 2:
            self._run_hrv()
        elif index == 4:
            self._build_report_if_needed()

    # ── BLE обработчики ──────────────────────────────────

    def _update_channels(self):
        self._channels = {
            "ecg": self._ch_ecg.isChecked(),
            "hr": self._ch_hr.isChecked(),
            "acc": self._ch_acc.isChecked(),
            "ppg": self._ch_ppg.isChecked(),
        }

    def _do_scan(self):
        if not BLEAK_OK:
            QMessageBox.critical(self, "Ошибка", "Установите bleak:\npip install bleak")
            return

        self._btn_scan.setEnabled(False)
        self._btn_scan.setText("⏳  Сканирование…")
        self._cmb_dev.clear()

        if self._ble:
            self._ble.wait(1000)

        self._ble = BLEWorker(self._channels)
        self._ble.scan_done.connect(self._on_scan_done)
        self._ble.do_scan()

    def _on_scan_done(self, devs: list):
        self._btn_scan.setEnabled(True)
        self._btn_scan.setText("🔍  Сканировать")
        self._cmb_dev.clear()

        if devs:
            for name, addr, rssi in devs:
                self._cmb_dev.addItem(f"{name}  [{rssi} dBm]", addr)
            self._btn_conn.setEnabled(True)
            self._sb.showMessage(f"Найдено {len(devs)} устр.")
        else:
            self._sb.showMessage("Устройства не найдены")

    def _do_connect(self):
        addr = self._cmb_dev.currentData()
        if not addr:
            return

        self._btn_conn.setEnabled(False)
        self._btn_conn.setText("⏳  Подключение…")

        if self._ble:
            self._ble.wait(1000)

        self._ble = BLEWorker(self._channels)
        self._ble.connected.connect(self._on_connected)
        self._ble.sample.connect(self._on_sample)
        self._ble.error.connect(self._on_ble_err)
        self._ble.quality.connect(self._sig_bar.set_q)
        self._ble.battery.connect(self._on_battery)
        self._ble.do_connect(addr)

    def _on_connected(self, ok: bool, addr: str):
        self._device_connected = ok
        if ok:
            self._dot.setText("● Подключено")
            self._dot.setStyleSheet(f"color:{C.GREEN};font-size:12px;font-weight:700;")
            self._btn_conn.setText("✓  Подключено")
            self._btn_rec.setEnabled(True)
            self._allow_live_ecg_display = False
            if self._record_mode == "live":
                self._stop_live_wait()
                self._ecg_plot.clear()
                self._set_ecg_notice("Устройство подключено. Нажмите LIVE ON, чтобы начать показ онлайн ЭКГ.")
                self._sb.showMessage(f"Подключено: {addr}. Нажмите LIVE ON.")
            else:
                self._ecg_plot.clear()
                self._set_ecg_notice("Устройство подключено. Онлайн ЭКГ скрыто, пока не выбран режим «Онлайн ЭКГ». Для записи используйте кнопку «Запись».")
                self._sb.showMessage(f"Подключено: {addr}")
            self._sync_record_controls()
        else:
            was_recording = self._recording
            self._allow_live_ecg_display = False
            self._stop_live_wait()
            disconnect_autosave_enabled = bool(
                getattr(self, "_cb_autosave_on_disconnect", None) and self._cb_autosave_on_disconnect.isChecked()
            )
            if was_recording and addr == "lost" and disconnect_autosave_enabled:
                self._emergency_stop("Потеря Bluetooth-соединения с датчиком во время записи")
                self._apply_disconnected_ui("Соединение потеряно. Запись аварийно сохранена.")
            else:
                self._apply_disconnected_ui("Соединение потеряно")

    def _on_ble_err(self, msg: str):
        self._btn_conn.setEnabled(True)
        self._btn_conn.setText("⚡  Подключиться")
        self._sb.showMessage(f"BLE: {msg}")

    def _apply_disconnected_ui(self, message: str = "Соединение остановлено"):
        self._device_connected = False
        self._dot.setText("● Отключено")
        self._dot.setStyleSheet(f"color:{C.RED};font-size:12px;font-weight:700;")
        self._lbl_battery.setText("🔋 Заряд: —")
        self._lbl_battery.setStyleSheet(f"color:{C.T2};font-size:11px;font-weight:600;")
        self._btn_conn.setEnabled(True)
        self._btn_conn.setText("⚡  Подключиться")
        self._btn_rec.setEnabled(False)
        self._sig_bar.set_q(0.0)
        self._sync_record_controls()
        self._sb.showMessage(message)

    def _on_battery(self, level: int):
        if level is None or level < 0:
            self._lbl_battery.setText("🔋 Заряд: —")
            self._lbl_battery.setStyleSheet(f"color:{C.T2};font-size:11px;font-weight:600;")
            return

        level = max(0, min(100, int(level)))
        if level >= 60:
            col = C.GREEN
        elif level >= 25:
            col = C.YELLOW
        else:
            col = C.RED
        self._lbl_battery.setText(f"🔋 Заряд: {level}%")
        self._lbl_battery.setStyleSheet(f"color:{col};font-size:11px;font-weight:700;")

        low_battery_enabled = bool(getattr(self, "_cb_autosave_low_batt", None) and self._cb_autosave_low_batt.isChecked())
        if low_battery_enabled and self._recording and level < 10 and not self._low_battery_stop_triggered:
            self._low_battery_stop_triggered = True
            self._emergency_stop(f"Низкий заряд батареи датчика ({level}%)")
        elif level >= 15:
            self._low_battery_stop_triggered = False

    def _enable_live_display(self):
        if self._record_mode != "live":
            return
        if not self._device_connected:
            QMessageBox.information(self, "Онлайн ЭКГ", "Сначала подключите Polar H10.")
            return
        self._loaded_session_active = False
        self._allow_live_ecg_display = True
        self._switch_ecg_live_view()
        self._render_recent_live_buffer()
        self._start_live_wait(22)
        self._update_live_toggle_buttons()
        self._sb.showMessage("Онлайн ЭКГ включено")

    def _disable_live_display(self):
        if self._record_mode != "live":
            return
        if self._device_connected:
            self._stop_live_stream()
        else:
            self._allow_live_ecg_display = False
            self._ecg_plot.clear()
            self._set_ecg_notice("Онлайн ЭКГ выключено.")
            self._update_live_toggle_buttons()

    def _toggle_live_display(self):
        if self._record_mode != "live":
            return
        if self._device_connected and self._allow_live_ecg_display:
            self._disable_live_display()
        else:
            self._enable_live_display()

    def _stop_live_stream(self):
        self._allow_live_ecg_display = False
        self._stop_live_wait()
        if self._ble:
            try:
                self._ble.do_stop()
                self._ble.wait(1500)
            except Exception:
                pass
            self._ble = None
        self._ecg_plot.clear()
        self._set_ecg_notice("Онлайн ЭКГ остановлено. Устройство отключено для экономии батареи.")
        self._apply_disconnected_ui("Онлайн ЭКГ остановлено. Устройство отключено для экономии батареи.")
        self._update_live_toggle_buttons()

    def _on_sample(self, s):
        if self._loaded_session_active and not self._recording and not self._allow_live_ecg_display:
            return

        self._buf_ecg.append(s)

        if s.ecg is not None:
            if self._ecg_pos_sl.isEnabled() and self._ecg_plot._mode == "record":
                pass
            elif self._allow_live_ecg_display:
                self._stop_live_wait()
                self._set_ecg_notice("")
                self._ecg_plot.push(s.ecg)

        if getattr(s, "hr", None):
            self._hr_hist.append(s.hr)
        if getattr(s, "rr", 0) and s.rr > 0:
            self._rr_buf.append(s.rr)

        if len(self._hr_hist) > 2000:
            self._hr_hist.pop(0)
        if len(self._rr_buf) > 1000:
            self._rr_buf.pop(0)

        if self._recording:
            self._recorded_events_count += 1
            if getattr(s, "hr", None):
                self._record_hr_all.append(int(s.hr))
            if getattr(s, "rr", 0) and s.rr > 0:
                self._record_rr_all.append(int(s.rr))

            if self._record_mode == "holter" and self._long_writer:
                self._long_writer.append(s)
                self._session.append(s)
                if len(self._session) > 500:
                    self._session.pop(0)
            else:
                self._session.append(s)

        if self._mqtt_connected and self._mqtt:
            try:
                cfg = getattr(self, "_mqtt_cfg", {})
                if getattr(s, "hr", None) or getattr(s, "rr", 0):
                    self._mqtt.publish(
                        cfg.get("topic_hr", "polar/hr"),
                        json.dumps({"hr": s.hr, "rr": s.rr, "ts": s.ts.isoformat()}),
                    )
                if s.ecg is not None:
                    self._mqtt.publish(
                        cfg.get("topic_ecg", "polar/ecg"),
                        json.dumps({"ecg": round(s.ecg, 6), "ts": s.ts.isoformat()}),
                    )
            except Exception:
                pass

    # ── Запись ───────────────────────────────────────────

    def _do_record(self):
        self._record_mode = self._cmb_record_mode.currentData() or "live"

        if self._record_mode == "live":
            if not self._device_connected:
                QMessageBox.information(self, "Онлайн ЭКГ", "Сначала подключите Polar H10.")
                return
            self._loaded_session_active = False
            self._allow_live_ecg_display = True
            self._switch_ecg_live_view()
            self._start_live_wait(22)
            self._sync_record_controls()
            self._sb.showMessage("Онлайн ЭКГ активно — используйте «Стоп», чтобы отключить поток и сэкономить батарею")
            return

        if not self._choose_patient_folder():
            self._sb.showMessage("Запись отменена: пациент не выбран")
            return

        self._loaded_session_active = False
        self._loaded_source_path = None
        self._allow_live_ecg_display = True
        self._switch_ecg_live_view()
        self._render_recent_live_buffer()
        self._start_live_wait()
        self._recording = True
        self._recorded_events_count = 0
        self._session = []
        self._record_hr_all = []
        self._record_rr_all = []
        self._rec_start = datetime.now()
        self._current_measurement_stamp = self._measurement_stamp(self._rec_start)
        self._lbl_time.setText("00:00:00")
        self._lbl_pts.setText("0 событий")
        self._last_saved_path = None

        if self._record_mode == "holter":
            self._session_file = None
            self._long_writer = LongSessionWriter(self._current_patient_dir, self._rec_start, self._channels, sample_rate=130)
            save_name = self._long_writer.meta_path.name
        else:
            fn = f"ecg-{self._current_measurement_stamp}.json"
            self._session_file = self._current_patient_dir / fn
            self._long_writer = None
            save_name = fn

        self._btn_rec.setEnabled(False)
        self._btn_stop.setEnabled(True)
        self._sync_record_controls()
        self._lbl_rec_badge.setVisible(True)
        self._lbl_rec_badge.setText("⏺ REC")
        self._lbl_rec_badge.setStyleSheet(f"color:{C.RED};font-size:12px;font-weight:800;border:1px solid {C.RED};border-radius:6px;padding:2px 6px;")
        self._dot.setText("● Подключено")
        self._dot.setStyleSheet(f"color:{C.GREEN};font-size:12px;font-weight:700;")
        mode_txt = "HOLTER" if self._record_mode == "holter" else "JSON"
        self._sb.showMessage(f"Пациент: {self._current_patient_name} · Запись ({mode_txt}): {save_name}")

    def _do_stop(self):
        if not self._recording:
            if self._record_mode == "live" and self._device_connected:
                self._stop_live_stream()
            return

        self._recording = False
        self._btn_rec.setEnabled(True)
        self._btn_stop.setEnabled(False)
        self._sync_record_controls()
        self._lbl_rec_badge.setVisible(False)
        self._dot.setText("● Подключено")
        self._dot.setStyleSheet(f"color:{C.GREEN};font-size:12px;font-weight:700;")

        saved_path = None
        mode_label = "HOLTER" if self._record_mode == "holter" else "JSON"
        if self._record_mode == "holter" and self._long_writer:
            try:
                saved_path = self._long_writer.finalize(datetime.now())
                self._last_saved_path = saved_path
                self._sb.showMessage(f"HOLTER сохранён: {saved_path.name}")
            except Exception as e:
                self._sb.showMessage(f"Ошибка сохранения HOLTER: {e}")
            finally:
                self._long_writer = None
        else:
            if self._session:
                self._save_session(final=True)
                saved_path = self._session_file
            self._sb.showMessage(f"Сохранено {len(self._session)} событий")

        if saved_path:
            self._last_saved_path = saved_path
            # При остановке сохраняем только файл ЭКГ. Отдельный текстовый отчёт
            # больше не создаётся автоматически — вместо этого готовим данные
            # вкладки HRV, чтобы кнопки «Отчёт для пациента/врача» строили
            # отчёт из тех же самых значений, что показаны на вкладке HRV.
            self._finalize_hrv_for_report(mode_label, saved_path)

        self._allow_live_ecg_display = False
        self._ecg_plot.clear()
        self._set_ecg_notice("Запись остановлена и сохранена. Отчёт для пациента/врача можно сформировать во вкладке «Отчёт».")

    def _finalize_hrv_for_report(self, mode_label: str, saved_path: Optional[Path]):
        """Пересчитывает HRV по финальным данным сессии и готовит payload
        для вкладки «Отчёт», чтобы отчёт для врача строился из тех же
        значений, что отображаются на вкладке HRV."""
        hr_vals = list(self._record_hr_all)
        rr_vals = list(self._record_rr_all)

        if len(rr_vals) >= 20:
            try:
                calc = HRVCalculator()
                self._td = calc.calculate_time_domain_hrv(rr_vals)
                self._fd = calc.calculate_frequency_domain_hrv(rr_vals)
                self._nl = calc.calculate_nonlinear_hrv(rr_vals)
            except Exception as e:
                self._sb.showMessage(f"HRV: {e}")

        self._rr_buf = list(rr_vals)
        self._refresh_hrv_tab()
        self._last_hrv_update_text = self._now_hhmmss()
        self._update_hrv_button_text()

        mean_hr = float(np.mean(hr_vals)) if hr_vals else 0.0
        rhythm = RhythmInterpreter.classify_rhythm(mean_hr, rr_vals, self._td.get("sdnn", 0), self._td.get("rmssd", 0))
        si, _si_lv, _si_desc = RhythmInterpreter.baevsky_stress_index(rr_vals) if rr_vals else (0.0, "—", "Нет данных")
        duration_min = 0.0
        if self._rec_start:
            duration_min = max(0.0, (datetime.now() - self._rec_start).total_seconds() / 60.0)

        self._loaded_report_payload = {
            "hr_vals": hr_vals,
            "rr_vals": rr_vals,
            "td": self._td,
            "fd": self._fd,
            "nl": self._nl,
            "si": si,
            "rhythm": rhythm,
            "signal_q": 75.0,
            "duration_min": duration_min,
            "rec_start": self._rec_start or datetime.now(),
        }
        self._loaded_source_path = saved_path
        self._loaded_session_active = False
        self._report_built = False

    def _emergency_stop(self, reason: str):
        """Аварийная остановка записи: сохраняет только файл ЭКГ (как и обычная
        остановка) и дополнительно пишет файл с причиной остановки."""
        if not self._recording:
            return

        mode_label = "HOLTER" if self._record_mode == "holter" else "JSON"
        stamp = self._current_measurement_stamp

        self._recording = False
        self._btn_rec.setEnabled(True)
        self._btn_stop.setEnabled(False)
        self._sync_record_controls()
        self._lbl_rec_badge.setVisible(False)

        saved_path = None
        if self._record_mode == "holter" and self._long_writer:
            try:
                saved_path = self._long_writer.finalize(datetime.now())
                self._last_saved_path = saved_path
            except Exception as e:
                self._sb.showMessage(f"Ошибка аварийного сохранения HOLTER: {e}")
            finally:
                self._long_writer = None
        else:
            if self._session:
                self._save_session(final=True)
                saved_path = self._session_file

        if saved_path:
            self._last_saved_path = saved_path
            self._finalize_hrv_for_report(mode_label, saved_path)

        self._write_stop_reason_file(reason, stamp, saved_path)

        self._allow_live_ecg_display = False
        self._ecg_plot.clear()
        self._sb.showMessage(f"Запись аварийно остановлена: {reason}")

    def _write_stop_reason_file(self, reason: str, stamp: Optional[str], saved_path: Optional[Path]):
        target_dir = self._current_patient_dir
        if not target_dir and saved_path:
            target_dir = saved_path.parent
        if not target_dir:
            target_dir = self.DATA_DIR
        stamp = stamp or self._measurement_stamp()

        lines = [
            "ПРИЧИНА ОСТАНОВКИ ЗАПИСИ",
            "=" * 42,
            f"Время: {datetime.now().isoformat()}",
            f"Причина: {reason}",
            f"Файл записи: {saved_path.name if saved_path else '—'}",
        ]
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            with open(target_dir / f"stop-reason-{stamp}.txt", "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
        except Exception as e:
            self._sb.showMessage(f"Не удалось сохранить причину остановки: {e}")

    def _save_session(self, final=False):
        if self._record_mode == "holter":
            if self._long_writer:
                try:
                    self._long_writer.flush()
                except Exception as e:
                    self._sb.showMessage(f"Ошибка flush HOLTER: {e}")
            return

        if not self._session_file or not self._session or not self._rec_start:
            return

        try:
            payload = {
                "metadata": {
                    "device": "Polar H10",
                    "version": "3.2",
                    "format": "json_short",
                    "start_time": self._rec_start.isoformat(),
                    "end_time": datetime.now().isoformat(),
                    "sample_count": len(self._session),
                    "sample_rate": 130,
                    "channels": self._channels,
                },
                "data": [s.to_dict() for s in self._session],
            }
            with open(self._session_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, default=str)

            if final and getattr(self, "_cb_csv", None) and self._cb_csv.isChecked():
                csv_path = self._session_file.with_suffix(".csv")
                with open(csv_path, "w", newline="", encoding="utf-8") as f:
                    wr = csv.writer(f)
                    wr.writerow(["ts", "ecg", "hr", "rr", "acc_x", "acc_y", "acc_z", "ppg", "quality"])
                    for s in self._session:
                        wr.writerow([s.ts, s.ecg, s.hr, s.rr, s.acc_x, s.acc_y, s.acc_z, s.ppg, s.quality])
        except Exception as e:
            self._sb.showMessage(f"Ошибка сохранения: {e}")

    def _autosave(self):
        if not self._recording or not getattr(self, "_cb_autosave", None) or not self._cb_autosave.isChecked():
            return
        if self._record_mode == "holter":
            self._save_session()
        elif self._session:
            self._save_session()

    # ── HRV + Диагностика ────────────────────────────────

    def _run_hrv(self):
        if len(self._rr_buf) < 20:
            self._last_hrv_update_text = "нет данных"
            self._update_hrv_button_text()
            return

        try:
            calc = HRVCalculator()
            self._td = calc.calculate_time_domain_hrv(self._rr_buf)
            self._fd = calc.calculate_frequency_domain_hrv(self._rr_buf)
            self._nl = calc.calculate_nonlinear_hrv(self._rr_buf)
        except Exception as e:
            self._sb.showMessage(f"HRV: {e}")
            return

        if self._loaded_session_active and self._loaded_source_path:
            self._last_hrv_update_text = f"из файла: {self._loaded_source_path.name}"
        else:
            self._last_hrv_update_text = self._now_hhmmss()
        self._update_hrv_button_text()
        self._refresh_hrv_tab()
        self._update_diagnostics()
        self._refresh_pqrst()
        self._poincare.set_rr(self._rr_buf)

    def _refresh_hrv_tab(self):
        td, fd, nl = self._td, self._fd, self._nl
        mapping = {
            "Mean NN": f"{td.get('mean_nn', 0):.0f}",
            "SDNN": f"{td.get('sdnn', 0):.0f}",
            "RMSSD": f"{td.get('rmssd', 0):.0f}",
            "pNN50": f"{td.get('pnn50', 0):.1f}",
            "pNN20": f"{td.get('pnn20', 0):.1f}",
            "VLF": f"{fd.get('vlf', 0):.0f}",
            "LF": f"{fd.get('lf', 0):.0f}",
            "HF": f"{fd.get('hf', 0):.0f}",
            "LF/HF": f"{fd.get('lf_hf_ratio', 0):.2f}",
            "Total Power": f"{fd.get('total_power', 0):.0f}",
            "SD1": f"{nl.get('sd1', 0):.0f}",
            "SD2": f"{nl.get('sd2', 0):.0f}",
            "SD1/SD2": f"{nl.get('sd1_sd2_ratio', 0):.2f}",
        }
        for k, v in mapping.items():
            if k in self._hrv_cells:
                self._hrv_cells[k].setText(v)

    def _update_diagnostics(self):
        if not self._rr_buf:
            self._last_diag_update_text = "нет данных"
            self._update_diag_button_text()
            return

        if self._loaded_session_active and self._loaded_source_path:
            self._last_diag_update_text = f"из файла: {self._loaded_source_path.name}"
        else:
            self._last_diag_update_text = self._now_hhmmss()
        self._update_diag_button_text()

        hr = float(np.mean(self._hr_hist[-60:])) if self._hr_hist else 0
        sdnn = self._td.get("sdnn", 0)
        rmssd = self._td.get("rmssd", 0)
        lf = self._fd.get("lf", 0)
        hf = self._fd.get("hf", 0)

        rhythm = RhythmInterpreter.classify_rhythm(hr, self._rr_buf, sdnn, rmssd)
        self._rhythm_cache = rhythm

        sev_col = {
            "normal": C.GREEN,
            "mild": C.YELLOW,
            "moderate": C.ORANGE,
            "critical": C.RED,
            "none": C.T3,
        }.get(rhythm["severity"], C.T2)

        self._lbl_rhythm_icon.setText(rhythm.get("icon", "❔"))
        self._lbl_rhythm_name.setText(rhythm["rhythm"])
        self._lbl_rhythm_name.setStyleSheet(f"color:{sev_col};font-size:16px;font-weight:700;")
        self._lbl_rhythm_sev.setText(rhythm["severity"].upper())
        self._lbl_rhythm_sev.setStyleSheet(
            f"color:{sev_col};font-size:11px;border:1px solid {sev_col};border-radius:4px;padding:2px 6px;"
        )
        self._lbl_rhythm_desc.setText(rhythm["description"])
        self._lbl_rhythm_advice.setText(rhythm["advice"])

        si, si_lv, si_desc = RhythmInterpreter.baevsky_stress_index(self._rr_buf)
        si_col = {
            "Норма": C.GREEN,
            "Низкий": C.CYAN,
            "Умеренный": C.YELLOW,
            "Высокий": C.ORANGE,
            "Критический": C.RED,
        }.get(si_lv, C.T2)

        self._lbl_si.setText(f"{si:.0f}")
        self._lbl_si.setStyleSheet(f"color:{si_col};font-size:20px;font-weight:700;")
        self._lbl_si_level.setText(si_lv)
        self._lbl_si_level.setStyleSheet(f"color:{si_col};font-size:12px;font-weight:700;")
        self._lbl_si_desc.setText(si_desc)

        if sdnn > 0 or rmssd > 0:
            scores = RhythmInterpreter.welltory_scores(hr, rmssd, sdnn, lf, hf)
            s = scores["stress"]
            e = scores["energy"]
            h = scores["hrv_score"]
            self._g_stress.set_value(s["value"], s["label"], s["color"])
            self._g_energy.set_value(e["value"], e["label"], e["color"])
            self._g_hrv.set_value(h["value"], h["label"], h["color"])

    def _refresh_pqrst(self):
        if not self._rr_buf:
            return

        mean_rr = float(np.mean(self._rr_buf))
        sdnn = self._td.get("sdnn", 0)
        rmssd = self._td.get("rmssd", 0)
        items = RhythmInterpreter.interpret_pqrst(mean_rr, sdnn, rmssd)

        self._pqrst_tbl.setRowCount(len(items))
        for i, item in enumerate(items):
            col = C.GREEN if item["ok"] else C.RED
            status = "✅ Норма" if item["ok"] else "⚠ Отклонение"
            for j, txt in enumerate([item["name"], item["value"], item["normal"], status]):
                cell = QTableWidgetItem(txt)
                if j == 3:
                    cell.setForeground(QColor(col))
                self._pqrst_tbl.setItem(i, j, cell)

    # ── UI update ───────────────────────────────────────

    def _tick_ui(self):
        if self._live_wait_deadline:
            self._update_live_wait_notice()

        if not self._buf_ecg:
            return

        if self._hr_hist:
            current_hr = self._hr_hist[-1]
            self._pill_hr.set_value(
                current_hr,
                C.GREEN if 60 <= current_hr <= 100 else C.RED if current_hr > 100 else C.T1,
            )
            self._hr_zone.set_hr(current_hr)
            self._pill_min.set_value(min(self._hr_hist))
            self._pill_max.set_value(max(self._hr_hist))
            self._pill_avg.set_value(int(np.mean(self._hr_hist[-120:])))

        if self._rr_buf:
            self._pill_rr.set_value(self._rr_buf[-1])

        if self._recording and self._rec_start:
            e = datetime.now() - self._rec_start
            h, m, s = e.seconds // 3600, (e.seconds % 3600) // 60, e.seconds % 60
            self._lbl_time.setText(f"{h:02}:{m:02}:{s:02}")
            if self._record_mode == "holter" and self._long_writer:
                self._lbl_pts.setText(f"ECG: {self._long_writer.ecg_count:,} | событий: {self._recorded_events_count:,}")
            else:
                self._lbl_pts.setText(f"{len(self._session):,} событий")

        if self._session:
            recent = self._session[-30:]
            self._log_tbl.setRowCount(len(recent))
            for i, s in enumerate(reversed(recent)):
                q = s.quality if hasattr(s, "quality") else 1.0
                q_col = C.GREEN if q > 0.75 else C.YELLOW if q > 0.4 else C.RED
                ts = s.ts if hasattr(s, "ts") else datetime.now()
                hr = s.hr if hasattr(s, "hr") else 0
                rr = s.rr if hasattr(s, "rr") else 0
                ecg = s.ecg if hasattr(s, "ecg") else None
                vals = [
                    ts.strftime("%H:%M:%S.%f")[:-3] if hasattr(ts, "strftime") else str(ts),
                    str(hr),
                    str(rr),
                    f"{ecg:.5f}" if ecg is not None else "—",
                    f"{q:.0%}",
                    "ECG" if ecg is not None else "HR",
                ]
                for j, v in enumerate(vals):
                    item = QTableWidgetItem(v)
                    if j == 4:
                        item.setForeground(QColor(q_col))
                    self._log_tbl.setItem(i, j, item)

    # ── Экспорт + загрузка ──────────────────────────────

    def _export_csv(self):
        if not self._session:
            QMessageBox.warning(self, "Нет данных", "Запишите сеанс.")
            return

        p, _ = QFileDialog.getSaveFileName(self, "CSV", str(self.DATA_DIR / "export.csv"), "CSV (*.csv)")
        if not p:
            return

        with open(p, "w", newline="", encoding="utf-8") as f:
            wr = csv.writer(f)
            wr.writerow(["ts", "ecg_mV", "hr_bpm", "rr_ms", "quality"])
            for s in self._session:
                wr.writerow([s.ts, s.ecg, s.hr, s.rr, s.quality])
        QMessageBox.information(self, "Готово", f"CSV: {p}")

    def _export_json(self):
        if not self._session:
            QMessageBox.warning(self, "Нет данных", "Запишите сеанс.")
            return

        p, _ = QFileDialog.getSaveFileName(self, "JSON", str(self.DATA_DIR / "export.json"), "JSON (*.json)")
        if not p:
            return

        self._session_file = Path(p)
        self._save_session(final=True)
        QMessageBox.information(self, "Готово", f"JSON: {p}")

    def _load_session_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Загрузить ЭКГ сеанс", str(self.DATA_DIR), "Поддерживаемые файлы (*.json);;JSON (*.json)")
        if not path:
            return

        if self._load_worker and self._load_worker.isRunning():
            QMessageBox.information(self, "Загрузка", "Подождите, предыдущая запись ещё загружается.")
            return

        self._set_load_ui_state(True, "Загрузка и анализ записи…")
        self._load_worker = SessionLoadWorker(path)
        self._load_worker.loaded.connect(self._on_session_loaded)
        self._load_worker.failed.connect(self._on_session_load_error)
        self._load_worker.start()

    def _open_folder(self):
        if sys.platform == "win32":
            subprocess.Popen(["explorer", str(self.DATA_DIR)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(self.DATA_DIR)])
        else:
            subprocess.Popen(["xdg-open", str(self.DATA_DIR)])

    def _run_diag(self):
        d = Path(__file__).parent / "ecg_diagnostics.py"
        if d.exists():
            subprocess.Popen([sys.executable, str(d)])
        else:
            QMessageBox.information(self, "Нет файла", "ecg_diagnostics.py не найден рядом.")

    def _run_analyzer(self):
        d = Path(__file__).parent / "ecg_data_analyzer.py"
        if d.exists():
            subprocess.Popen([sys.executable, str(d)])
        else:
            QMessageBox.information(self, "Нет файла", "ecg_data_analyzer.py не найден рядом.")

    # ── Helpers ──────────────────────────────────────────

    @staticmethod
    def _lbl(text, color, size=12) -> QLabel:
        l = QLabel(text)
        l.setStyleSheet(f"color:{color};font-size:{size}px;")
        return l

    @staticmethod
    def _sec(text) -> QLabel:
        l = QLabel(text)
        l.setStyleSheet(f"color:{C.T3};font-size:9px;letter-spacing:2px;margin-top:4px;")
        return l

    @staticmethod
    def _div() -> QFrame:
        f = QFrame()
        f.setFrameShape(QFrame.Shape.HLine)
        f.setStyleSheet(f"background:{C.BORDER};max-height:1px;")
        return f

    @staticmethod
    def _btn(text, bg=C.BG2, dark=False) -> QPushButton:
        fg = "#000" if dark else C.T1
        b = QPushButton(text)
        b.setStyleSheet(f"""
            QPushButton{{background:{bg};color:{fg};border:1px solid {C.BORDER};
                         border-radius:7px;padding:7px 10px;font-size:12px;text-align:left;}}
            QPushButton:hover{{border-color:{C.GREEN};}}
            QPushButton:disabled{{background:{C.BG3};color:{C.T2};border-color:{C.BORDER};}}
            QPushButton:pressed{{opacity:.75;}}
        """)
        return b

    @staticmethod
    def _grp_style():
        return f"""
            QGroupBox{{background:{C.BG2};border:1px solid {C.BORDER};border-radius:8px;
                       color:{C.T2};font-size:11px;margin-top:6px;padding-top:4px;}}
            QGroupBox::title{{subcontrol-origin:margin;left:10px;padding:0 4px;}}
        """

    def _apply_theme(self):
        self.setStyleSheet(f"""
            QMainWindow,QWidget{{background:{C.BG0};color:{C.T1};font-family:'Segoe UI',Arial,sans-serif;}}
            QComboBox{{background:{C.BG1};color:{C.T1};border:1px solid {C.BORDER};border-radius:6px;padding:5px 10px;font-size:12px;}}
            QComboBox::drop-down{{border:none;}}
            QComboBox QAbstractItemView{{background:{C.BG1};color:{C.T1};selection-background-color:{C.GREEN};selection-color:#000;}}
            QTableWidget{{background:{C.BG1};color:{C.T1};gridline-color:{C.BORDER};border:none;alternate-background-color:{C.BG2};font-size:11px;}}
            QHeaderView::section{{background:{C.BG2};color:{C.T2};border:none;padding:5px;font-size:10px;}}
            QScrollBar:vertical{{background:{C.BG1};width:5px;border-radius:2px;}}
            QScrollBar::handle:vertical{{background:{C.BORDER};border-radius:2px;}}
            QLineEdit{{background:{C.BG2};border:1px solid {C.BORDER};border-radius:5px;padding:4px 8px;color:{C.T1};font-size:12px;}}
            QCheckBox{{color:{C.T1};font-size:12px;spacing:6px;}}
            QSlider::groove:horizontal{{background:{C.BG2};height:4px;border-radius:2px;}}
            QSlider::handle:horizontal{{background:{C.GREEN};width:14px;height:14px;margin:-5px 0;border-radius:7px;}}
            QSlider::sub-page:horizontal{{background:{C.GREEN};border-radius:2px;}}
        """)

    def closeEvent(self, e):
        if self._recording:
            self._emergency_stop("Приложение закрыто пользователем во время записи")
        if self._ble:
            self._ble.do_stop()
            self._ble.wait(1000)
        if self._mqtt:
            self._mqtt.stop()
            self._mqtt.wait(1000)
        e.accept()


# ─────────────────────────────────────────────────────────

def main():
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    app = QApplication(sys.argv)
    app.setApplicationName("ЭКГ Монитор Polar H10")
    app.setApplicationVersion("3.2")
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
