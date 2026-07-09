#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Модуль для работы с Polar H10 через BLE
Парсинг расширенных ЭКГ данных
"""

import struct
from datetime import datetime
from dataclasses import dataclass
from typing import Optional


@dataclass
class PolarECGData:
    """Данные ЭКГ от Polar H10"""
    timestamp: datetime
    samples: list  # Raw ECG samples (250 Hz)
    heart_rate: int  # уд/мин
    contact_status: bool


class PolarH10Parser:
    """Парсер данных Polar H10"""
    
    # UUIDs услуг Polar
    HEART_RATE_SERVICE = "0000180d-0000-1000-8000-00805f9b34fb"
    PMD_SERVICE = "6217ff4b-fb1d-38a8-8f0b-a32d40b47920"
    PMD_CONTROL = "6217ff4c-fb1d-38a8-8f0b-a32d40b47920"
    PMD_DATA = "6217ff4d-fb1d-38a8-8f0b-a32d40b47920"
    
    # Команды PMD
    PMD_CONTROL_START_ECG = bytes([0x01, 0x00, 0x00, 0x00, 0x01, 0x82, 0x00, 0x01, 0x01, 0x0E, 0x00])
    PMD_CONTROL_STOP = bytes([0x03, 0x00])
    
    @staticmethod
    def parse_heart_rate_data(data: bytes) -> tuple:
        """
        Парсинг данных ЧСС из HR Service
        
        Формат:
        Байт 0: Flags
            Бит 0: HR формат (0=8bit, 1=16bit)
            Бит 4: RR интервалы
        
        Returns: (heart_rate, rr_interval)
        """
        if len(data) < 2:
            return None, None
        
        flags = data[0]
        
        # ЧСС
        if flags & 0x01:  # 16-bit HR
            heart_rate = struct.unpack('<H', data[1:3])[0]
            offset = 3
        else:  # 8-bit HR
            heart_rate = data[1]
            offset = 2
        
        # RR интервалы
        rr_interval = None
        if flags & 0x10:  # RR-интервалы присутствуют
            if offset + 1 < len(data):
                rr_interval = struct.unpack('<H', data[offset:offset+2])[0]
        
        return heart_rate, rr_interval
    
    @staticmethod
    def parse_pmd_ecg_data(data: bytes) -> Optional[PolarECGData]:
        """
        Парсинг PMD ЭКГ данных
        
        Формат PMD данных:
        - Байт 0: Data type (0x00 = ECG)
        - Байт 1: Status (0x00 = OK)
        - Байт 2-9: Timestamp (uint64)
        - Байт 10+: Sample data
        """
        if len(data) < 10:
            return None
        
        data_type = data[0]
        status = data[1]
        
        if data_type != 0x00:  # Not ECG
            return None
        
        # Распаковка timestamp (100 Hz units)
        timestamp_raw = struct.unpack('<Q', data[2:10])[0]
        
        # Парсинг ECG samples (16-bit signed)
        samples = []
        for i in range(10, len(data), 2):
            if i + 1 < len(data):
                sample = struct.unpack('<h', data[i:i+2])[0]
                # Конвертация в mV (Polar H10: 1 LSB = 0.5 uV)
                sample_mv = sample * 0.000001  # μV to mV
                samples.append(sample_mv)
        
        return PolarECGData(
            timestamp=datetime.now(),
            samples=samples,
            heart_rate=0,  # Требуется из HR Service
            contact_status=status == 0x00
        )
    
    @staticmethod
    def create_pmd_start_command() -> bytes:
        """Создание команды для начала передачи ЭКГ данных"""
        # Команда для Polar H10: включить ECG в PMD
        # Параметры: type=0 (ECG), frequency=130Hz, resolution=14bit
        return bytes([
            0x01,  # Command type: Start measurement
            0x00,  # Measurement type: ECG
            0x00,  # Flags
            0x00,
            0x01,  # ECG enabled
            0x82,  # Settings
            0x00,  # Frequency high byte
            0x01,  # Frequency low byte (= 130 Hz)
            0x01,  # Resolution
            0x0E,  # 14-bit
            0x00   # Padding
        ])
    
    @staticmethod
    def create_pmd_stop_command() -> bytes:
        """Создание команды для остановки передачи"""
        return bytes([
            0x03,  # Command type: Stop measurement
            0x00   # Measurement type
        ])


class ECGDataProcessor:
    """Обработка ЭКГ данных"""
    
    @staticmethod
    def calculate_heart_rate(rr_intervals: list) -> Optional[int]:
        """
        Вычисление ЧСС из RR интервалов
        
        Args:
            rr_intervals: Список RR интервалов (мс)
        
        Returns:
            ЧСС в уд/мин
        """
        if not rr_intervals or len(rr_intervals) < 2:
            return None
        
        # Средний RR интервал
        avg_rr = sum(rr_intervals[-5:]) / len(rr_intervals[-5:])  # Последние 5
        
        # ЧСС = 60000 / средний RR (т.к. RR в мс)
        if avg_rr > 0:
            return int(60000 / avg_rr)
        
        return None
    
    @staticmethod
    def detect_qrs_complexes(ecg_samples: list, sample_rate: int = 250) -> list:
        """
        Простое обнаружение QRS комплексов
        
        Args:
            ecg_samples: Образцы ЭКГ
            sample_rate: Частота дискретизации (Hz)
        
        Returns:
            Индексы обнаруженных R волн
        """
        if len(ecg_samples) < 10:
            return []
        
        # Простой алгоритм: поиск локальных максимумов
        window = sample_rate // 100  # 10 мс окно
        
        r_waves = []
        
        for i in range(window, len(ecg_samples) - window):
            # Берем локальный максимум
            if ecg_samples[i] > 0.5:  # Пороговое значение
                if all(ecg_samples[i] >= ecg_samples[i+j] 
                       for j in range(-window, window+1)):
                    r_waves.append(i)
        
        return r_waves
    
    @staticmethod
    def calculate_rr_intervals(r_waves: list, sample_rate: int = 250) -> list:
        """
        Вычисление RR интервалов из R волн
        
        Args:
            r_waves: Индексы R волн
            sample_rate: Частота дискретизации
        
        Returns:
            RR интервалы (мс)
        """
        if len(r_waves) < 2:
            return []
        
        rr_intervals = []
        
        for i in range(1, len(r_waves)):
            # Время между R волнами (в выборках) -> мс
            interval_samples = r_waves[i] - r_waves[i-1]
            interval_ms = (interval_samples / sample_rate) * 1000
            rr_intervals.append(int(interval_ms))
        
        return rr_intervals


class ECGQualityAnalyzer:
    """Анализ качества ЭКГ сигнала"""
    
    @staticmethod
    def calculate_snr(ecg_samples: list) -> float:
        """
        Вычисление отношения сигнал/шум
        
        Returns:
            SNR в дБ
        """
        import numpy as np
        
        if len(ecg_samples) < 100:
            return 0.0
        
        # Предполагаем, что сигнал - главный компонент
        signal_power = np.max(np.abs(ecg_samples))
        noise_power = np.std(ecg_samples) * 0.1
        
        if noise_power > 0:
            snr = 20 * np.log10(signal_power / noise_power)
            return snr
        
        return 0.0
    
    @staticmethod
    def is_contact_valid(contact_status: bool, signal_quality: float) -> bool:
        """
        Проверка валидности контакта
        
        Returns:
            True если контакт хороший
        """
        return contact_status and signal_quality > 20.0


# Вспомогательные функции

def create_ble_notification_handler(parser: 'PolarH10Parser'):
    """
    Создание обработчика BLE уведомлений
    
    Returns:
        Функция обработчика
    """
    def handler(sender, data):
        try:
            heart_rate, rr_interval = parser.parse_heart_rate_data(data)
            if heart_rate:
                print(f"ЧСС: {heart_rate} уд/мин, RR: {rr_interval} мс")
        except Exception as e:
            print(f"Ошибка парсинга: {e}")
    
    return handler
