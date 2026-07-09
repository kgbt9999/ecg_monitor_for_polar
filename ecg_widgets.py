#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ecg_widgets.py — v3.1
Медицинский ЭКГ-виджет (как ECG Analysis for Polar H10):
  • классическая розовая мм-бумага
  • синяя трасса + R-пики с маркерами и ЧСС над каждым
  • скорость 25 мм/с, масштаб 10 мм/мВ
  • панель контекстных фрагментов (макс ЧСС, мин RR и т.д.)

ECGReportFull — двойной отчёт:
  • для кардиолога: клинические значения + нормы + флаги
  • для пациента:  простой язык + цветовые оценки
"""

import math
import numpy as np
from datetime import datetime
from typing import List, Dict, Optional, Tuple
from collections import deque

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QScrollArea,
    QFrame, QSizePolicy, QTabWidget, QPushButton, QTextEdit,
    QFileDialog, QApplication
)
from PyQt6.QtCore import Qt, QTimer, QRectF, QPointF
from PyQt6.QtGui import (
    QPainter, QPen, QColor, QBrush, QFont, QPainterPath,
    QLinearGradient, QFontMetrics
)


# ──────────────────────────────────────────────────────────────
#  Цвета (ECG Analysis for Polar H10 стиль)
# ──────────────────────────────────────────────────────────────

ECG_BG       = QColor(255, 248, 248)      # тёплый белый, как бумага
ECG_GRID_MIN = QColor(255, 192, 192)      # мелкая сетка — розовая
ECG_GRID_MAJ = QColor(220, 100, 100, 160) # крупная — тёмно-розовая
ECG_TRACE    = QColor(20,  30,  180)      # синяя трасса
ECG_RPEAK    = QColor(220, 30,  60)       # R-пик маркер
ECG_HR_TEXT  = QColor(30,  80,  180)      # ЧСС над R
ECG_LABEL    = QColor(40,  100, 160)
ECG_HEADER   = QColor(30,  90,  140)      # заголовок полосы


# ──────────────────────────────────────────────────────────────
#  Алгоритм детекции R-пиков (Pan-Tompkins упрощённый)
# ──────────────────────────────────────────────────────────────

class RPeakDetector:
    """
    Простой детектор R-пиков для реального времени.
    Метод: скользящее окно + адаптивный порог (как в ECG Analysis for Polar H10)
    """

    def __init__(self, sample_rate: int = 130):
        self.fs       = sample_rate
        self.min_dist = int(sample_rate * 0.33)   # минимум 330 мс между пиками
        self._buf     : List[float] = []
        self._peaks   : List[int]   = []           # индексы в _buf
        self._thresh  = 0.3
        self._refrac  = 0                          # счётчик рефрактерности

    def add_samples(self, samples: List[float]) -> List[int]:
        """Добавляет сэмплы, возвращает абсолютные индексы новых R-пиков"""
        base = len(self._buf)
        self._buf.extend(samples)
        found = []

        for i in range(max(base - 1, 2), len(self._buf) - 2):
            v = self._buf[i]
            if self._refrac > 0:
                self._refrac -= 1
                continue
            if (v > self._thresh and
                    v > self._buf[i - 1] and
                    v > self._buf[i + 1] and
                    v > self._buf[i - 2]):
                # адаптируем порог
                self._thresh = 0.7 * v + 0.3 * self._thresh
                self._refrac = self.min_dist
                self._peaks.append(i)
                found.append(i)

        # Сброс буфера при накоплении > 10 сек
        if len(self._buf) > self.fs * 10:
            drop = len(self._buf) - self.fs * 8
            self._buf = self._buf[drop:]
            self._peaks = [p - drop for p in self._peaks if p >= drop]

        return found

    def get_rr_intervals(self) -> List[int]:
        """RR в мс"""
        if len(self._peaks) < 2:
            return []
        return [int((self._peaks[i] - self._peaks[i-1]) / self.fs * 1000)
                for i in range(1, len(self._peaks))]

    def get_instant_hr(self, peak_idx: int) -> int:
        """ЧСС в данной точке по предыдущему RR"""
        pos = self._peaks.index(peak_idx) if peak_idx in self._peaks else -1
        if pos < 1:
            return 0
        rr_ms = (self._peaks[pos] - self._peaks[pos - 1]) / self.fs * 1000
        return int(60000 / rr_ms) if rr_ms > 0 else 0


# ──────────────────────────────────────────────────────────────
#  Медицинский ЭКГ-виджет — один «стрип»
# ──────────────────────────────────────────────────────────────

class ECGStrip(QWidget):
    """
    Один горизонтальный стрип ЭКГ (как в ECG Analysis for Polar H10):
    - розовая мм-бумага (мелкая 1 мм, крупная 5 мм)
    - синяя трасса
    - красные вертикальные линии на R-пиках
    - синие точки на вершинах R
    - ЧСС подписан над каждым R (синим)
    - заголовок полосы (Header)
    """

    MM_PX    = 4.0       # 1 мм = 4 пикселя (можно менять для зума)
    MV_MM    = 10.0      # 10 мм/мВ — стандарт
    SPEED_MM = 25.0      # 25 мм/сек — стандартная скорость
    HEADER_H = 22        # высота заголовка

    def __init__(self, header: str = "", sample_rate: int = 130, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(self.HEADER_H + 120)

        self._header   = header
        self._fs       = sample_rate
        self._samples  : List[float] = []
        self._r_peaks  : List[int]   = []    # индексы в _samples
        self._r_hr     : Dict[int, int] = {} # peak_idx → bpm

        # пиксель/сэмпл: при fs=130 и 25мм/с → 25*MM_PX/сек / 130 сэмп = 0.77 px/sample
        self._px_per_sample = (self.SPEED_MM * self.MM_PX) / self._fs

    # ── публичный API ──────────────────────────────────────────

    def set_data(self, samples: List[float],
                 r_peaks: List[int],
                 r_hr: Dict[int, int]):
        """Установить данные и перерисовать"""
        self._samples = samples
        self._r_peaks = r_peaks
        self._r_hr    = r_hr
        total_px = int(len(samples) * self._px_per_sample) + 60
        self.setFixedWidth(max(total_px, 400))
        self.update()

    def set_header(self, h: str):
        self._header = h
        self.update()

    # ── отрисовка ─────────────────────────────────────────────

    def paintEvent(self, _):
        if not self.width() or not self.height():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w, h   = self.width(), self.height()
        hdr_h  = self.HEADER_H
        plot_h = h - hdr_h
        cy     = hdr_h + plot_h * 0.55   # базовая линия чуть выше середины

        # 1) Заголовок полосы
        p.fillRect(0, 0, w, hdr_h, QColor(ECG_HEADER))
        p.setPen(QColor("white"))
        p.setFont(QFont("Arial", 9, QFont.Weight.Bold))
        p.drawText(6, 0, w - 6, hdr_h,
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   self._header)

        # 2) Фон — розовая «бумага»
        p.fillRect(0, hdr_h, w, plot_h, ECG_BG)

        # 3) Мелкая сетка (1 мм = MM_PX px)
        mm = self.MM_PX
        p.setPen(QPen(ECG_GRID_MIN, 0.5))
        x = 0.0
        while x <= w:
            p.drawLine(int(x), hdr_h, int(x), h)
            x += mm
        y = hdr_h
        while y <= h:
            p.drawLine(0, int(y), w, int(y))
            y += mm

        # 4) Крупная сетка (5 мм)
        p.setPen(QPen(ECG_GRID_MAJ, 1.0))
        x = 0.0
        while x <= w:
            p.drawLine(int(x), hdr_h, int(x), h)
            x += mm * 5
        y = float(hdr_h)
        while y <= h:
            p.drawLine(0, int(y), w, int(y))
            y += mm * 5

        # 5) Нулевая линия
        p.setPen(QPen(QColor(180, 100, 100, 120), 1, Qt.PenStyle.DashLine))
        p.drawLine(0, int(cy), w, int(cy))

        # 6) Трасса ЭКГ
        if len(self._samples) < 2:
            p.end(); return

        mv_to_px = self.MV_MM * mm   # px/мВ (при 10мм/мВ и 4px/мм = 40 px/мВ)
        path = QPainterPath()
        for i, v in enumerate(self._samples):
            x = i * self._px_per_sample + 20
            y = cy - v * mv_to_px
            y = max(float(hdr_h + 2), min(float(h - 2), y))
            if i == 0:
                path.moveTo(x, y)
            else:
                path.lineTo(x, y)

        p.setPen(QPen(ECG_TRACE, 1.2,
                      Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap,
                      Qt.PenJoinStyle.RoundJoin))
        p.drawPath(path)

        # 7) R-пики
        font_hr = QFont("Arial", 8, QFont.Weight.Bold)
        p.setFont(font_hr)
        fm = QFontMetrics(font_hr)

        for idx in self._r_peaks:
            if idx >= len(self._samples):
                continue
            px = idx * self._px_per_sample + 20
            v  = self._samples[idx]
            py = cy - v * mv_to_px
            py = max(float(hdr_h + 2), min(float(h - 2), py))

            # Вертикальная красная линия
            p.setPen(QPen(ECG_RPEAK, 1.0, Qt.PenStyle.SolidLine))
            p.drawLine(int(px), hdr_h + 2, int(px), h - 2)

            # Синяя точка на вершине
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(ECG_TRACE))
            p.drawEllipse(QPointF(px, py), 3.5, 3.5)
            p.setBrush(Qt.BrushStyle.NoBrush)

            # ЧСС текст над R
            hr = self._r_hr.get(idx, 0)
            if hr > 0:
                txt = str(hr)
                tw  = fm.horizontalAdvance(txt)
                tx  = int(px - tw / 2)
                ty  = max(hdr_h + 2, int(py - 14))
                p.setPen(ECG_HR_TEXT)
                p.drawText(tx, ty + fm.ascent(), txt)

        # 8) Шкала 1 мВ / 1 сек
        self._draw_calibration(p, hdr_h, h, cy, mv_to_px)
        p.end()

    def _draw_calibration(self, p, hdr_h, h, cy, mv_to_px):
        """Калибровочная метка 1 мВ и подпись скорости"""
        # Вертикальная метка 1 мВ слева
        p.setPen(QPen(ECG_LABEL, 1.5))
        cal_x = 6
        cal_y0 = int(cy)
        cal_y1 = int(cy - mv_to_px)   # 1 мВ
        p.drawLine(cal_x, cal_y0, cal_x, cal_y1)
        p.drawLine(cal_x - 3, cal_y0, cal_x + 3, cal_y0)
        p.drawLine(cal_x - 3, cal_y1, cal_x + 3, cal_y1)

        p.setPen(ECG_LABEL)
        p.setFont(QFont("Arial", 7))
        p.drawText(cal_x + 4, cal_y1, "1 мВ")
        p.drawText(cal_x + 4, int(cy) + 10, f"{self.SPEED_MM} мм/с")


# ──────────────────────────────────────────────────────────────
#  Полный ЭКГ-вьювер (несколько стрипов — как в приложении)
# ──────────────────────────────────────────────────────────────

class ECGViewer(QWidget):
    """
    Прокручиваемый вьювер с несколькими стрипами:
      Strip 0: «Signal sample» — случайный 8-секундный фрагмент
      Strip 1: «Maximum HR: N bpm at HH:MM:SS» — фрагмент с макс. ЧСС
      Strip 2: «Minimum HR: N bpm at HH:MM:SS» — фрагмент с мин. ЧСС
      Strip 3: «Highest 1-min mean HR» — минута с наибольшим средним
    Каждый стрип горизонтально прокручиваем.
    """

    FS = 130   # Polar H10 ECG sample rate

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        self._detector = RPeakDetector(self.FS)
        self._all_samples  : List[float] = []
        self._all_timestamps: List[datetime] = []
        self._strips: List[Tuple[ECGStrip, QScrollArea]] = []

        # Создаём 4 полосы
        headers = [
            "Signal sample",
            "Maximum HR",
            "Minimum HR",
            "Highest 1-minute mean HR",
        ]
        for hdr in headers:
            strip = ECGStrip(hdr, self.FS)
            scroll = QScrollArea()
            scroll.setWidget(strip)
            scroll.setWidgetResizable(False)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setFixedHeight(strip.minimumHeight() + 6)
            scroll.setStyleSheet("QScrollArea{border:none;background:transparent;}"
                                 "QScrollBar:horizontal{height:6px;}")
            self._strips.append((strip, scroll))
            lay.addWidget(scroll)

    # ── публичный API ──────────────────────────────────────────

    def feed_samples(self, samples: List[float],
                     timestamps: Optional[List[datetime]] = None):
        """Добавляет сырые ЭКГ-сэмплы и обновляет вьювер"""
        self._all_samples.extend(samples)
        if timestamps:
            self._all_timestamps.extend(timestamps)
        # Детекция R-пиков
        self._detector.add_samples(samples)
        self._refresh()

    def set_full_session(self, samples: List[float],
                         timestamps: Optional[List[datetime]] = None):
        """Установить весь сеанс (для анализатора)"""
        self._all_samples = list(samples)
        self._all_timestamps = list(timestamps) if timestamps else []
        self._detector = RPeakDetector(self.FS)
        self._detector.add_samples(samples)
        self._refresh()

    # ── внутренняя логика ─────────────────────────────────────

    def _refresh(self):
        if len(self._all_samples) < self.FS * 3:
            return

        samples = np.array(self._all_samples, dtype=float)
        peaks   = list(self._detector._peaks)
        if len(peaks) < 2:
            return

        # Мгновенный ЧСС для каждого пика
        hr_map: Dict[int, int] = {}
        for i in range(1, len(peaks)):
            rr_ms = (peaks[i] - peaks[i-1]) / self.FS * 1000
            if rr_ms > 0:
                hr_map[peaks[i]] = int(60000 / rr_ms)

        # strip 0 — Signal sample: первые 8 сек
        seg_len = self.FS * 8
        self._set_strip(0, samples, peaks, hr_map, 0, seg_len,
                        "Signal sample")

        # strip 1 — Maximum HR
        if hr_map:
            max_peak = max(hr_map, key=hr_map.get)
            max_hr   = hr_map[max_peak]
            ts_str   = self._ts_str(max_peak)
            lo, hi   = self._window(max_peak, len(samples), self.FS * 6)
            self._set_strip(1, samples, peaks, hr_map, lo, hi,
                            f"Maximum HR: {max_hr} bpm  at {ts_str}")

            # strip 2 — Minimum HR
            min_peak = min(hr_map, key=hr_map.get)
            min_hr   = hr_map[min_peak]
            ts_str2  = self._ts_str(min_peak)
            lo2, hi2 = self._window(min_peak, len(samples), self.FS * 6)
            self._set_strip(2, samples, peaks, hr_map, lo2, hi2,
                            f"Minimum HR: {min_hr} bpm  at {ts_str2}")

        # strip 3 — Highest 1-min mean HR
        best_lo, best_hi, best_mean = self._best_minute(samples, peaks, hr_map)
        if best_lo is not None:
            ts_s = self._ts_str(best_lo)
            ts_e = self._ts_str(best_hi)
            self._set_strip(3, samples, peaks, hr_map, best_lo, best_hi,
                            f"Highest 1-minute mean HR: {best_mean:.0f} bpm  "
                            f"({ts_s} – {ts_e})")

    def _set_strip(self, idx: int, samples: np.ndarray,
                   peaks: List[int], hr_map: Dict[int, int],
                   lo: int, hi: int, header: str):
        seg  = list(samples[lo:hi])
        offs = lo
        s_peaks = [p - offs for p in peaks if lo <= p < hi]
        s_hr    = {p - offs: hr_map[p] for p in peaks
                   if lo <= p < hi and p in hr_map}
        strip, _ = self._strips[idx]
        strip.set_header(header)
        strip.set_data(seg, s_peaks, s_hr)

    @staticmethod
    def _window(center: int, total: int, width: int) -> Tuple[int, int]:
        lo = max(0, center - width // 2)
        hi = min(total, lo + width)
        lo = max(0, hi - width)
        return lo, hi

    def _ts_str(self, sample_idx: int) -> str:
        if self._all_timestamps and sample_idx < len(self._all_timestamps):
            return self._all_timestamps[sample_idx].strftime("%H:%M:%S")
        secs = sample_idx / self.FS
        h, m, s = int(secs//3600), int((secs%3600)//60), int(secs%60)
        return f"{h:02}:{m:02}:{s:02}"

    @staticmethod
    def _best_minute(samples: np.ndarray, peaks: List[int],
                     hr_map: Dict[int, int]) -> Tuple:
        fs = ECGViewer.FS
        win = fs * 60
        if len(samples) < win:
            return None, None, 0
        best_mean, best_lo, best_hi = 0.0, 0, win
        step = fs * 10
        for lo in range(0, len(samples) - win, step):
            hi = lo + win
            seg_hr = [hr_map[p] for p in peaks
                      if lo <= p < hi and p in hr_map]
            if seg_hr:
                m = float(np.mean(seg_hr))
                if m > best_mean:
                    best_mean, best_lo, best_hi = m, lo, hi
        return best_lo, best_hi, best_mean


# ──────────────────────────────────────────────────────────────
#  Двойной отчёт: врач + пациент
# ──────────────────────────────────────────────────────────────

class ECGReportFull:
    """
    Генерирует два отчёта из одного набора данных:
    1. _make_doctor_report()  — клинические значения, нормы, флаги
    2. _make_patient_report() — простой язык, смайлы, советы
    """

    NORMS = {
        "mean_nn":      (600,  1200, "мс",  "Средний RR-интервал"),
        "sdnn":         (40,   150,  "мс",  "SDNN — общая вариабельность"),
        "rmssd":        (20,   100,  "мс",  "RMSSD — парасимпатика"),
        "pnn50":        (5,    60,   "%",   "pNN50"),
        "pnn20":        (15,   80,   "%",   "pNN20"),
        "lf_hf_ratio":  (0.5,  3.0,  "",    "LF/HF — вегетативный баланс"),
        "sd1":          (10,   60,   "мс",  "SD1 (Пуанкаре)"),
        "sd2":          (20,   150,  "мс",  "SD2 (Пуанкаре)"),
        "dfa_alpha1":   (0.75, 1.25, "",    "DFA α1"),
    }

    def __init__(self,
                 hr_vals:   List[int],
                 rr_vals:   List[int],
                 td:  Dict, fd:  Dict, nl:  Dict,
                 si:  float,
                 rhythm:    Dict,
                 signal_q:  float,
                 duration_min: float,
                 rec_start: Optional[datetime] = None):
        self.hr      = hr_vals
        self.rr      = rr_vals
        self.td      = td
        self.fd      = fd
        self.nl      = nl
        self.si      = si
        self.rhythm  = rhythm
        self.sig_q   = signal_q
        self.dur     = duration_min
        self.start   = rec_start or datetime.now()

    # ── Врачебный отчёт ───────────────────────────────────────

    def doctor_report(self) -> str:
        hr  = self.hr
        td, fd, nl = self.td, self.fd, self.nl
        r   = self.rhythm

        mean_hr = float(np.mean(hr)) if hr else 0
        min_hr  = int(min(hr)) if hr else 0
        max_hr  = int(max(hr)) if hr else 0
        hr_std  = float(np.std(hr)) if hr else 0

        sev_map = {
            "normal": "НОРМА", "mild": "НЕЗНАЧИТЕЛЬНОЕ ОТКЛОНЕНИЕ",
            "moderate": "УМЕРЕННОЕ ОТКЛОНЕНИЕ", "critical": "ТРЕБУЕТ ВНИМАНИЯ"
        }
        sev_lbl = sev_map.get(r.get("severity", "none"), "—")

        lines = [
            "╔══════════════════════════════════════════════════════════════╗",
            "║       ЭЛЕКТРОКАРДИОГРАФИЧЕСКИЙ ОТЧЁТ — ДЛЯ ВРАЧА            ║",
            "║       Polar H10 · PMD ECG 130 Гц                            ║",
            "╚══════════════════════════════════════════════════════════════╝",
            "",
            f"  Дата/время:     {self.start.strftime('%d.%m.%Y  %H:%M:%S')}",
            f"  Длительность:   {self.dur:.1f} мин",
            f"  Точек данных:   {len(self.rr)} RR-интервалов",
            f"  Качество сигн.: {self.sig_q:.0f}/100",
            "",
            "─" * 62,
            "  1. РИТМ И ЧАСТОТА",
            "─" * 62,
            f"  Ритм:                {r.get('rhythm', '—')}",
            f"  Заключение:          {sev_lbl}",
            f"  Средняя ЧСС:         {mean_hr:.0f} уд/мин",
            f"  Диапазон ЧСС:        {min_hr} – {max_hr} уд/мин",
            f"  СО ЧСС:              {hr_std:.1f} уд/мин",
            "",
        ]

        if td:
            lines += [
                "─" * 62,
                "  2. ВАРИАБЕЛЬНОСТЬ СЕРДЕЧНОГО РИТМА (HRV) — TIME DOMAIN",
                "─" * 62,
            ]
            items = [
                ("mean_nn",  td.get("mean_nn", 0)),
                ("sdnn",     td.get("sdnn", 0)),
                ("rmssd",    td.get("rmssd", 0)),
                ("pnn50",    td.get("pnn50", 0)),
                ("pnn20",    td.get("pnn20", 0)),
            ]
            for key, val in items:
                if key in self.NORMS:
                    lo, hi, unit, desc = self.NORMS[key]
                    flag = "  ✓" if lo <= val <= hi else ("  ↑" if val > hi else "  ↓")
                    lines.append(f"  {desc:<32} {val:>8.1f} {unit:<4}  [{lo}–{hi}]{flag}")

        if fd:
            lines += [
                "",
                "─" * 62,
                "  3. HRV — FREQUENCY DOMAIN",
                "─" * 62,
                f"  VLF (0.003–0.04 Гц):   {fd.get('vlf', 0):>8.0f} мс²",
                f"  LF  (0.04–0.15 Гц):    {fd.get('lf', 0):>8.0f} мс²  "
                f"({fd.get('lf_norm', 0):.0f}% норм.)",
                f"  HF  (0.15–0.40 Гц):    {fd.get('hf', 0):>8.0f} мс²  "
                f"({fd.get('hf_norm', 0):.0f}% норм.)",
                f"  Total Power:            {fd.get('total_power', 0):>8.0f} мс²",
            ]
            lf_hf = fd.get("lf_hf_ratio", 0)
            lo, hi, unit, desc = self.NORMS["lf_hf_ratio"]
            flag = "✓" if lo <= lf_hf <= hi else ("↑" if lf_hf > hi else "↓")
            lines.append(f"  LF/HF ratio:            {lf_hf:>8.2f}       [{lo}–{hi}] {flag}")

        if nl:
            lines += [
                "",
                "─" * 62,
                "  4. НЕЛИНЕЙНЫЙ АНАЛИЗ",
                "─" * 62,
                f"  SD1 (краткосрочная):    {nl.get('sd1', 0):>8.1f} мс",
                f"  SD2 (долгосрочная):     {nl.get('sd2', 0):>8.1f} мс",
                f"  SD1/SD2:                {nl.get('sd1_sd2_ratio', 0):>8.2f}",
                f"  Sample Entropy:         {nl.get('sampen', 0):>8.2f}",
                f"  DFA α1:                 {nl.get('dfa_alpha1', 0):>8.2f}",
            ]

        lines += [
            "",
            "─" * 62,
            "  5. ВЕГЕТАТИВНЫЙ БАЛАНС",
            "─" * 62,
            f"  Индекс стресса Баевского (SI): {self.si:.0f} у.е.",
        ]
        si = self.si
        if si < 50:
            lines.append("  → Преобладание парасимпатики. Возможно переутомление.")
        elif si < 150:
            lines.append("  → Оптимальный вегетативный баланс (норма).")
        elif si < 300:
            lines.append("  → Умеренная симпатическая активация.")
        elif si < 500:
            lines.append("  → Выраженное напряжение регуляторных систем.")
        else:
            lines.append("  → Резкое преобладание симпатики, ригидный ритм. Внимание!")

        lines += [
            "",
            "─" * 62,
            "  ПРИМЕЧАНИЯ",
            "─" * 62,
            "  • Polar H10: клинически валидированный ЭКГ-сенсор (FDA 510k, CE)",
            "  • Данные получены через PMD ECG сервис (130 Гц, 14-бит)",
            "  • Точная интерпретация QRS/ST/T требует 12-канального ЭКГ",
            "  • Отчёт не является медицинским заключением",
            "",
            f"  Создан: {datetime.now().strftime('%d.%m.%Y %H:%M:%S')}",
            "╚" + "═" * 62 + "╝",
        ]
        return "\n".join(lines)

    # ── Пациентский отчёт ─────────────────────────────────────

    def patient_report(self) -> str:
        hr     = self.hr
        td, fd = self.td, self.fd
        r      = self.rhythm
        si     = self.si

        mean_hr  = float(np.mean(hr)) if hr else 0
        min_hr   = int(min(hr)) if hr else 0
        max_hr   = int(max(hr)) if hr else 0
        rmssd    = td.get("rmssd", 0)
        lf_hf    = fd.get("lf_hf_ratio", 1.0)
        sev      = r.get("severity", "none")

        # Общая оценка
        if sev == "normal":
            overall_icon = "💚"
            overall_text = "Всё хорошо!"
            overall_desc = ("Ваше сердце работает ритмично и правильно. "
                            "Отклонений не обнаружено.")
        elif sev == "mild":
            overall_icon = "🟡"
            overall_text = "Небольшое отклонение"
            overall_desc = "Есть незначительные отклонения — скорее всего норма, но стоит следить."
        elif sev == "moderate":
            overall_icon = "🟠"
            overall_text = "Нужно внимание"
            overall_desc = "Обнаружены умеренные отклонения. Рекомендуем проконсультироваться с врачом."
        else:
            overall_icon = "🔴"
            overall_text = "Требуется консультация врача"
            overall_desc = ("Обнаружены значимые изменения. Пожалуйста, обратитесь "
                            "к кардиологу для уточнения.")

        # Пульс
        if 60 <= mean_hr <= 100:
            hr_icon, hr_text = "✅", f"Пульс в норме — {mean_hr:.0f} уд/мин"
            hr_hint = "Нормальный пульс в покое: 60–100 уд/мин."
        elif mean_hr < 60:
            hr_icon = "🔵"
            hr_text = f"Пульс немного низкий — {mean_hr:.0f} уд/мин"
            hr_hint = "У спортсменов пульс ниже 60 — норма. Если вы не спортсмен и есть головокружение — к врачу."
        else:
            hr_icon = "🟡"
            hr_text = f"Пульс учащён — {mean_hr:.0f} уд/мин"
            hr_hint = "Могут влиять: кофе, стресс, физическая нагрузка, недосып. Если в покое — обсудите с врачом."

        # Ритм
        rhythm_name = r.get("rhythm", "—")
        rhythm_desc = r.get("description", "")
        rhythm_advice = r.get("advice", "")

        # Стресс/восстановление
        if si < 50:
            stress_icon = "😴"
            stress_text = "Организм перегружен или расслаблен"
            stress_hint = "Возможно, вы устали или только проснулись. Дайте себе отдохнуть."
        elif si < 150:
            stress_icon = "😌"
            stress_text = "Нервная система в балансе"
            stress_hint = "Хороший показатель — организм справляется со стрессом нормально."
        elif si < 300:
            stress_icon = "😐"
            stress_text = "Умеренный стресс"
            stress_hint = "Нервная система немного напряжена. Попробуйте дыхательные упражнения или прогулку."
        else:
            stress_icon = "😰"
            stress_text = "Высокий стресс"
            stress_hint = "Организм испытывает значительную нагрузку. Отдых, сон, меньше кофе — и повторите замер."

        # Вариабельность
        if rmssd >= 30:
            hrv_icon = "💪"
            hrv_text = "Хорошее восстановление"
            hrv_hint = "Высокая вариабельность ритма — признак здорового, тренированного сердца."
        elif rmssd >= 15:
            hrv_icon = "🙂"
            hrv_text = "Нормальное восстановление"
            hrv_hint = "Вариабельность в приемлемом диапазоне. Можно улучшить сном и умеренными тренировками."
        else:
            hrv_icon = "⚠"
            hrv_text = "Низкая вариабельность"
            hrv_hint = "Может указывать на стресс, усталость или недосып. Отдохните и повторите."

        lines = [
            "╔══════════════════════════════════════════════════════════════╗",
            "║         РЕЗУЛЬТАТЫ ЭКГ — ПОНЯТНО ДЛЯ ПАЦИЕНТА               ║",
            "╚══════════════════════════════════════════════════════════════╝",
            "",
            f"  {overall_icon}  ОБЩАЯ ОЦЕНКА: {overall_text}",
            f"  {overall_desc}",
            "",
            "──────────────────────────────────────────────────────────────",
            "",
            f"  {hr_icon}  ПУЛЬС",
            f"  {hr_text}",
            f"  Диапазон за сеанс: {min_hr} – {max_hr} уд/мин",
            f"  💡 {hr_hint}",
            "",
            "──────────────────────────────────────────────────────────────",
            "",
            f"  {r.get('icon', '❔')}  РИТМ СЕРДЦА",
            f"  {rhythm_name}",
            f"  {rhythm_desc}",
        ]
        if rhythm_advice:
            lines.append(f"  💡 {rhythm_advice}")

        lines += [
            "",
            "──────────────────────────────────────────────────────────────",
            "",
            f"  {stress_icon}  УРОВЕНЬ СТРЕССА",
            f"  {stress_text}",
            f"  💡 {stress_hint}",
            "",
            "──────────────────────────────────────────────────────────────",
            "",
            f"  {hrv_icon}  ВОССТАНОВЛЕНИЕ (HRV)",
            f"  {hrv_text}  (RMSSD = {rmssd:.0f} мс)",
            f"  💡 {hrv_hint}",
            "",
            "──────────────────────────────────────────────────────────────",
            "",
            "  📋  ЧТО ДЕЛАТЬ ДАЛЬШЕ",
            "",
        ]

        # Рекомендации по совокупности
        if sev in ("normal",) and si < 200 and rmssd >= 20:
            lines += [
                "  ✅ Продолжайте вести активный образ жизни.",
                "  ✅ Делайте замеры регулярно (1–2 раза в неделю) для отслеживания динамики.",
                "  ✅ Контролируйте ЧСС во время тренировок.",
            ]
        elif sev in ("mild", "moderate"):
            lines += [
                "  🔹 Повторите замер через 10–15 минут в спокойном состоянии.",
                "  🔹 Ограничьте кофеин и стресс перед следующим замером.",
                "  🔹 Если показатели повторяются — проконсультируйтесь с терапевтом или кардиологом.",
            ]
        else:
            lines += [
                "  🔴 Обратитесь к кардиологу для полноценного ЭКГ-исследования.",
                "  🔴 Не занимайтесь самодиагностикой.",
                "  🔴 Возьмите этот отчёт на приём — врач использует данные для анализа.",
            ]

        lines += [
            "",
            "──────────────────────────────────────────────────────────────",
            "  ⚠  Отчёт создан устройством Polar H10 для информационных",
            "     целей. Не является медицинским заключением.",
            f"  Создан: {datetime.now().strftime('%d.%m.%Y %H:%M')}",
            "╚" + "═" * 62 + "╝",
        ]
        return "\n".join(lines)


# ──────────────────────────────────────────────────────────────
#  Виджет вкладки с отчётами
# ──────────────────────────────────────────────────────────────

class ReportTab(QWidget):
    """
    Вкладка с двумя подвкладками:
     • «Для врача» — клинический отчёт (моноширинный)
     • «Для пациента» — понятный отчёт
    + кнопки «Сохранить врачебный» / «Сохранить пациентский»
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._doc_text = ""
        self._pat_text = ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)

        sub = QTabWidget()
        sub.setStyleSheet("""
            QTabWidget::pane{border:1px solid #243450;border-radius:6px;background:#0F1923;}
            QTabBar::tab{background:#162133;color:#7E9BBF;padding:6px 16px;
                         border:1px solid #243450;border-bottom:none;
                         border-radius:5px 5px 0 0;font-size:12px;}
            QTabBar::tab:selected{background:#0F1923;color:#30EA5D;font-weight:700;}
        """)

        # Врачебный
        self._doc_edit = QTextEdit()
        self._doc_edit.setReadOnly(True)
        self._doc_edit.setFont(QFont("Consolas", 10))
        self._doc_edit.setStyleSheet(
            "background:#080E14;color:#C8E6FF;border:none;")
        sub.addTab(self._doc_edit, "🩺  Для кардиолога")

        # Пациентский
        self._pat_edit = QTextEdit()
        self._pat_edit.setReadOnly(True)
        self._pat_edit.setFont(QFont("Segoe UI", 11))
        self._pat_edit.setStyleSheet(
            "background:#080E14;color:#EBF2FF;border:none;line-height:1.6;")
        sub.addTab(self._pat_edit, "👤  Для пациента")

        lay.addWidget(sub, 1)

        # Кнопки
        btn_row = QHBoxLayout()
        for txt, fn in [("💾  Сохранить отчёт для врача",   self._save_doc),
                        ("💾  Сохранить отчёт для пациента", self._save_pat),
                        ("🖨  Сохранить оба отчёта",         self._save_both)]:
            b = QPushButton(txt)
            b.setStyleSheet("""
                QPushButton{background:#162133;color:#EBF2FF;
                            border:1px solid #243450;border-radius:7px;
                            padding:7px 12px;font-size:12px;}
                QPushButton:hover{border-color:#30EA5D;}
            """)
            btn_row.addWidget(b)
            b.clicked.connect(fn)
        lay.addLayout(btn_row)

    def update_reports(self, report: ECGReportFull):
        self._doc_text = report.doctor_report()
        self._pat_text = report.patient_report()
        self._doc_edit.setPlainText(self._doc_text)
        self._pat_edit.setPlainText(self._pat_text)

    def _save_doc(self):
        self._save_text(self._doc_text, "ecg_report_doctor.txt", "Отчёт для кардиолога")

    def _save_pat(self):
        self._save_text(self._pat_text, "ecg_report_patient.txt", "Отчёт для пациента")

    def _save_both(self):
        self._save_doc()
        self._save_pat()

    def _save_text(self, text: str, default_name: str, title: str):
        if not text:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, f"Сохранить: {title}",
            str(Path.home() / "Documents" / "ECG_Monitor" / default_name),
            "Текстовый файл (*.txt)")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)


from pathlib import Path
