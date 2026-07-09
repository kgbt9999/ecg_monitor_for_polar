#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Модуль анализа ЭКГ — v3.0
Расширен по образцу: ECG Analysis for Polar H10, ECG Buddy, Qaly
Добавлены: pNN20, нелинейные SD1/SD2, Sample Entropy, DFA-α1,
           нормативные диапазоны, индекс Баевского, автономный баланс
"""

import numpy as np
from datetime import datetime
from typing import List, Dict, Tuple, Optional
from dataclasses import dataclass, field
import json


# ──────────────────────────────────────────────────────────────
#   Нормативные диапазоны (ECG Analysis for Polar H10 + UpToDate)
# ──────────────────────────────────────────────────────────────

NORMS: Dict[str, Tuple[float, float, str]] = {
    # (min_ok, max_ok, единица)
    "mean_nn":   (600, 1200, "мс"),
    "sdnn":      (40,  200,  "мс"),
    "rmssd":     (20,  100,  "мс"),
    "pnn50":     (5,   60,   "%"),
    "pnn20":     (15,  80,   "%"),
    "vlf":       (0,   1000, "мс²"),
    "lf":        (200, 2000, "мс²"),
    "hf":        (100, 1500, "мс²"),
    "lf_hf":     (0.5, 3.0,  ""),
    "sd1":       (10,  60,   "мс"),
    "sd2":       (20,  150,  "мс"),
    "sd1_sd2":   (0.3, 0.8,  ""),
    "sampen":    (1.0, 2.5,  ""),
    "dfa_alpha1":(0.75,1.25, ""),
}


def norm_status(key: str, value: float) -> str:
    """Возвращает '↑', '↓' или '✓' относительно нормы"""
    if key not in NORMS:
        return ""
    lo, hi, _ = NORMS[key]
    if value < lo: return "↓"
    if value > hi: return "↑"
    return "✓"


# ──────────────────────────────────────────────────────────────

@dataclass
class HRVMetrics:
    # Временные
    mean_nn:  float = 0.0
    sdnn:     float = 0.0
    rmssd:    float = 0.0
    pnn50:    float = 0.0
    pnn20:    float = 0.0
    nn50:     int   = 0
    # Частотные
    vlf:          float = 0.0
    lf:           float = 0.0
    hf:           float = 0.0
    lf_hf_ratio:  float = 0.0
    total_power:  float = 0.0
    lf_norm:      float = 0.0   # нормализованная LF (%)
    hf_norm:      float = 0.0   # нормализованная HF (%)
    # Нелинейные
    sd1:           float = 0.0
    sd2:           float = 0.0
    sd1_sd2_ratio: float = 0.0
    sampen:        float = 0.0  # Sample Entropy
    dfa_alpha1:    float = 0.0  # DFA краткосрочный


@dataclass
class ECGAnalysisResult:
    timestamp:      datetime
    duration_min:   float
    sample_count:   int
    mean_hr:        float
    max_hr:         int
    min_hr:         int
    hr_std:         float
    arrhythmias_count: int
    arrhythmia_types:  Dict[str, int]
    hrv:            Optional[HRVMetrics]
    signal_quality: float        # 0–100
    baevsky_si:     float = 0.0  # индекс стресса Баевского
    autonomic_balance: str = ""  # Para / Sympa / Balance


# ──────────────────────────────────────────────────────────────

class HRVCalculator:
    """Полный калькулятор HRV: временные + частотные + нелинейные"""

    # ── Временные ─────────────────────────────────────────────

    @staticmethod
    def calculate_time_domain_hrv(rr: List[int]) -> Dict[str, float]:
        if len(rr) < 10:
            return {}
        a = np.array(rr, dtype=float)
        diffs = np.diff(a)
        nn50  = int(np.sum(np.abs(diffs) > 50))
        nn20  = int(np.sum(np.abs(diffs) > 20))
        n     = len(diffs)
        return {
            "mean_nn":   float(np.mean(a)),
            "sdnn":      float(np.std(a, ddof=1)),
            "rmssd":     float(np.sqrt(np.mean(diffs**2))),
            "pnn50":     nn50 / n * 100 if n else 0.0,
            "pnn20":     nn20 / n * 100 if n else 0.0,
            "nn50_count": nn50,
        }

    # ── Частотные (Lomb-Scargle для неравномерных данных) ────

    @staticmethod
    def calculate_frequency_domain_hrv(rr: List[int],
                                        fs: float = 4.0) -> Dict[str, float]:
        if len(rr) < 64:
            return {}
        try:
            a = np.array(rr, dtype=float)

            # Удаляем артефакты (± 2σ)
            mu, sigma = np.mean(a), np.std(a)
            a = a[np.abs(a - mu) < 2 * sigma]
            if len(a) < 64:
                return {}

            # Интерполяция на равномерную сетку
            t_orig = np.cumsum(a) / 1000.0  # мс → сек
            t_grid = np.arange(t_orig[0], t_orig[-1], 1.0 / fs)
            rr_grid = np.interp(t_grid, t_orig, a)
            rr_grid -= np.mean(rr_grid)

            # Хэннинговское окно
            window = np.hanning(len(rr_grid))
            rr_grid *= window

            # FFT
            N    = len(rr_grid)
            fft  = np.fft.rfft(rr_grid, n=N)
            freq = np.fft.rfftfreq(N, d=1.0 / fs)
            psd  = (np.abs(fft) ** 2) / (N * fs)

            def band(lo, hi):
                m = (freq >= lo) & (freq < hi)
                return float(np.trapz(psd[m], freq[m])) if m.any() else 0.0

            vlf = band(0.0033, 0.04)
            lf  = band(0.04,   0.15)
            hf  = band(0.15,   0.40)
            tp  = vlf + lf + hf

            lf_hf   = lf / hf if hf > 0 else 0.0
            lf_norm = lf / (lf + hf) * 100 if (lf + hf) > 0 else 0.0
            hf_norm = hf / (lf + hf) * 100 if (lf + hf) > 0 else 0.0

            return {
                "vlf": vlf, "lf": lf, "hf": hf,
                "lf_hf_ratio": lf_hf,
                "total_power": tp,
                "lf_norm": lf_norm,
                "hf_norm": hf_norm,
            }
        except Exception as e:
            print(f"FFT HRV error: {e}")
            return {}

    # ── Нелинейные ────────────────────────────────────────────

    @staticmethod
    def calculate_nonlinear_hrv(rr: List[int]) -> Dict[str, float]:
        if len(rr) < 20:
            return {}
        a = np.array(rr, dtype=float)
        d = np.diff(a)

        # Пуанкаре SD1/SD2
        sd1 = float(np.sqrt(np.sum(d**2) / (2 * len(d))))
        sd2_sq = 2 * float(np.var(a, ddof=1)) - 0.5 * float(np.var(d, ddof=1))
        sd2 = float(np.sqrt(max(sd2_sq, 0)))
        ratio = sd1 / sd2 if sd2 > 0 else 0.0

        # Sample Entropy (m=2, r=0.2*std)
        sampen = HRVCalculator._sample_entropy(a, m=2)

        # DFA α1 (краткосрочный, шкалы 4–16)
        dfa_a1 = HRVCalculator._dfa(a, scales=range(4, 17))

        return {
            "sd1": sd1, "sd2": sd2, "sd1_sd2_ratio": ratio,
            "sampen": sampen, "dfa_alpha1": dfa_a1,
        }

    @staticmethod
    def _sample_entropy(a: np.ndarray, m: int = 2) -> float:
        """Sample Entropy — мера нерегулярности сигнала"""
        try:
            n = len(a)
            r = 0.2 * float(np.std(a, ddof=1))
            if r == 0 or n < 10:
                return 0.0

            def count_matches(template_len):
                count = 0
                for i in range(n - template_len):
                    template = a[i:i + template_len]
                    for j in range(i + 1, n - template_len):
                        if np.max(np.abs(a[j:j + template_len] - template)) <= r:
                            count += 1
                return count

            A = count_matches(m + 1)
            B = count_matches(m)
            if B == 0:
                return 0.0
            return float(-np.log(A / B)) if A > 0 else 0.0
        except Exception:
            return 0.0

    @staticmethod
    def _dfa(a: np.ndarray, scales) -> float:
        """Detrended Fluctuation Analysis (α1)"""
        try:
            y = np.cumsum(a - np.mean(a))
            f_vals, s_vals = [], []
            for s in scales:
                if s >= len(y):
                    continue
                n_seg = len(y) // s
                if n_seg < 1:
                    continue
                rms_list = []
                for k in range(n_seg):
                    seg = y[k * s:(k + 1) * s]
                    x   = np.arange(len(seg), dtype=float)
                    p   = np.polyfit(x, seg, 1)
                    res = seg - np.polyval(p, x)
                    rms_list.append(float(np.sqrt(np.mean(res**2))))
                f_vals.append(float(np.mean(rms_list)))
                s_vals.append(float(s))

            if len(s_vals) < 2:
                return 0.0
            log_s = np.log(s_vals)
            log_f = np.log(f_vals)
            alpha, _ = np.polyfit(log_s, log_f, 1)
            return float(alpha)
        except Exception:
            return 0.0

    # ── Индекс стресса Баевского ──────────────────────────────

    @staticmethod
    def baevsky_stress_index(rr: List[int]) -> float:
        """
        SI = AMo / (2 × Mo × MxDMn)
        Норма: 50–150 у.е.
        """
        if len(rr) < 20:
            return 0.0
        a   = np.array(rr, dtype=float)
        mo  = float(np.median(a))
        mx, mn = float(np.max(a)), float(np.min(a))
        mxdmn = mx - mn
        if mxdmn < 1 or mo < 1:
            return 0.0
        amo_count = int(np.sum((a >= mo - 50) & (a <= mo + 50)))
        amo = amo_count / len(a) * 100
        return amo / (2 * mo * mxdmn) * 1000


# ──────────────────────────────────────────────────────────────

class ArrhythmiaDetector:
    """Детектор аритмий — ECG Buddy / Qaly классификация"""

    @staticmethod
    def detect_arrhythmias(rr: List[int], hr: List[int]) -> Dict:
        out = {"count": 0, "types": {}, "details": []}
        if not rr or not hr:
            return out

        a = np.array(rr, dtype=float)
        mu, sigma = float(np.mean(a)), float(np.std(a))

        for i, (r, h) in enumerate(zip(rr, hr)):
            ev_type = None

            if h < 40:
                ev_type = "Выраженная брадикардия"
            elif h < 60:
                ev_type = "Брадикардия"
            elif h > 150:
                ev_type = "Тахикардия"
            elif h > 100:
                ev_type = "Синусовая тахикардия"

            if r < mu - 2.5 * sigma and r < mu * 0.75:
                ev_type = "Экстрасистола (PAC/PVC)"
            elif r > mu + 2.5 * sigma and r > mu * 1.5:
                ev_type = "Пауза"

            if ev_type:
                out["types"][ev_type] = out["types"].get(ev_type, 0) + 1
                out["details"].append({"type": ev_type, "index": i,
                                        "rr": r, "hr": h})

        # AFib
        cv = float(np.std(a) / np.mean(a)) if np.mean(a) > 0 else 0
        diffs = np.diff(a)
        irreg = float(np.sum(np.abs(diffs) > 50) / max(len(diffs), 1))
        if cv > 0.20 and irreg > 0.40:
            cnt = len(rr)
            out["types"]["Фибрилляция предсердий (признаки)"] = cnt
            out["details"].append({"type": "AFib", "cv": round(cv,3),
                                    "irregularity": round(irreg,3)})

        out["count"] = len(out["details"])
        return out

    @staticmethod
    def check_atrial_fibrillation(rr: List[int]) -> Tuple[bool, float]:
        if len(rr) < 20:
            return False, 0.0
        a  = np.array(rr, dtype=float)
        cv = float(np.std(a) / np.mean(a))
        return cv > 0.20, min(cv, 1.0)


# ──────────────────────────────────────────────────────────────

class SignalQualityAnalyzer:
    """Оценка качества сигнала 0–100"""

    @staticmethod
    def calculate_signal_quality(ecg: List[float],
                                  contact_valid: bool,
                                  hr_vals: List[int]) -> Tuple[float, Dict]:
        detail = {}
        if not ecg:
            return 0.0, detail

        contact_score = 100.0 if contact_valid else 25.0
        detail["contact"] = contact_score

        arr = np.array(ecg, dtype=float)
        sig = float(np.max(np.abs(arr)))
        noi = float(np.std(arr))
        snr = (sig / noi) if noi > 0 else 100
        snr_db = 20 * np.log10(max(snr, 0.001))
        detail["snr"] = float(min(100, max(0, (snr_db - 10) * 5)))

        if len(hr_vals) > 5:
            hr_std = float(np.std(hr_vals[-20:]))
            detail["stability"] = float(max(0, 100 - hr_std * 2))
        else:
            detail["stability"] = 50.0

        detail["completeness"] = 100.0

        w = {"contact": 0.25, "snr": 0.35, "stability": 0.25, "completeness": 0.15}
        score = sum(detail[k] * w[k] for k in detail)
        return float(score), detail


# ──────────────────────────────────────────────────────────────

class ECGAnalyzer:
    """Главный анализатор: объединяет все модули"""

    def __init__(self):
        self.hrv = HRVCalculator()
        self.arr = ArrhythmiaDetector()
        self.sig = SignalQualityAnalyzer()

    def analyze_session(self, ecg_data, hr_vals: List[int],
                        rr_vals: List[int],
                        contact_status: List[bool]) -> ECGAnalysisResult:

        n = len(ecg_data)
        dur = n / (130 * 60)

        mean_hr = float(np.mean(hr_vals)) if hr_vals else 0
        td  = self.hrv.calculate_time_domain_hrv(rr_vals)
        fd  = self.hrv.calculate_frequency_domain_hrv(rr_vals)
        nl  = self.hrv.calculate_nonlinear_hrv(rr_vals)
        si  = self.hrv.baevsky_stress_index(rr_vals)

        hrv_m = None
        if td:
            hrv_m = HRVMetrics(
                mean_nn=td.get("mean_nn", 0),
                sdnn=td.get("sdnn", 0),
                rmssd=td.get("rmssd", 0),
                pnn50=td.get("pnn50", 0),
                pnn20=td.get("pnn20", 0),
                nn50=int(td.get("nn50_count", 0)),
                vlf=fd.get("vlf", 0),
                lf=fd.get("lf", 0),
                hf=fd.get("hf", 0),
                lf_hf_ratio=fd.get("lf_hf_ratio", 0),
                total_power=fd.get("total_power", 0),
                lf_norm=fd.get("lf_norm", 0),
                hf_norm=fd.get("hf_norm", 0),
                sd1=nl.get("sd1", 0),
                sd2=nl.get("sd2", 0),
                sd1_sd2_ratio=nl.get("sd1_sd2_ratio", 0),
                sampen=nl.get("sampen", 0),
                dfa_alpha1=nl.get("dfa_alpha1", 0),
            )

        arr_res  = self.arr.detect_arrhythmias(rr_vals, hr_vals)
        vcr      = sum(contact_status) / len(contact_status) if contact_status else 0
        ecg_raw  = [d.ecg_value if hasattr(d, "ecg_value") else float(d) for d in ecg_data]
        q, _     = self.sig.calculate_signal_quality(ecg_raw, vcr > 0.8, hr_vals)

        lf_hf = fd.get("lf_hf_ratio", 1.0)
        if lf_hf < 0.5:
            balance = "Парасимпатическое преобладание"
        elif lf_hf > 3.0:
            balance = "Симпатическое преобладание"
        else:
            balance = "Вегетативный баланс"

        return ECGAnalysisResult(
            timestamp=datetime.now(),
            duration_min=dur,
            sample_count=n,
            mean_hr=mean_hr,
            max_hr=int(max(hr_vals)) if hr_vals else 0,
            min_hr=int(min(hr_vals)) if hr_vals else 0,
            hr_std=float(np.std(hr_vals)) if hr_vals else 0,
            arrhythmias_count=arr_res["count"],
            arrhythmia_types=arr_res["types"],
            hrv=hrv_m,
            signal_quality=q,
            baevsky_si=si,
            autonomic_balance=balance,
        )

    def get_analysis_report(self, r: ECGAnalysisResult) -> str:
        lines = [
            "╔══════════════════════════════════════════════════════════╗",
            "║        ОТЧЕТ АНАЛИЗА ЭКГ · Polar H10 · v3.0            ║",
            "╚══════════════════════════════════════════════════════════╝",
            "",
            f"  Время:        {r.timestamp.strftime('%Y-%m-%d %H:%M:%S')}",
            f"  Длительность: {r.duration_min:.1f} мин  •  {r.sample_count} точек",
            "",
            "── СЕРДЕЧНО-СОСУДИСТЫЕ ПАРАМЕТРЫ ──────────────────────────",
            f"  Средняя ЧСС:     {r.mean_hr:.0f} уд/мин",
            f"  Мин/Макс ЧСС:    {r.min_hr} / {r.max_hr} уд/мин",
            f"  СО ЧСС:          {r.hr_std:.1f} уд/мин",
            "",
            "── HRV ─────────────────────────────────────────────────────",
        ]

        if r.hrv:
            h = r.hrv
            lines += [
                f"  Mean NN: {h.mean_nn:.0f} мс    SDNN: {h.sdnn:.0f} мс {norm_status('sdnn', h.sdnn)}",
                f"  RMSSD:   {h.rmssd:.0f} мс {norm_status('rmssd', h.rmssd)}    pNN50: {h.pnn50:.1f}%    pNN20: {h.pnn20:.1f}%",
                f"  LF: {h.lf:.0f} мс²  HF: {h.hf:.0f} мс²  LF/HF: {h.lf_hf_ratio:.2f} {norm_status('lf_hf', h.lf_hf_ratio)}",
                f"  SD1: {h.sd1:.1f} мс  SD2: {h.sd2:.1f} мс  SD1/SD2: {h.sd1_sd2_ratio:.2f}",
                f"  SampEn: {h.sampen:.2f}  DFA α1: {h.dfa_alpha1:.2f}",
            ]
        else:
            lines.append("  (Недостаточно данных)")

        lines += [
            "",
            "── ВЕГЕТАТИВНЫЙ БАЛАНС ─────────────────────────────────────",
            f"  {r.autonomic_balance}",
            f"  Индекс стресса Баевского: {r.baevsky_si:.0f} у.е.",
            "",
            "── АРИТМИИ ─────────────────────────────────────────────────",
            f"  Всего событий: {r.arrhythmias_count}",
        ]
        for t, c in r.arrhythmia_types.items():
            lines.append(f"  • {t}: {c}")

        lines += [
            "",
            f"  Качество сигнала: {r.signal_quality:.0f}/100",
            "",
            "╔══════════════════════════════════════════════════════════╗",
            "║  ⚠  Только для справочных целей. Консультируйтесь       ║",
            "║     с кардиологом для медицинских заключений.            ║",
            "╚══════════════════════════════════════════════════════════╝",
        ]
        return "\n".join(lines)
