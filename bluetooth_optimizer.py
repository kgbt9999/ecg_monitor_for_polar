#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Модуль оптимизации Bluetooth соединения для квартиры площадью 45 м²
Включает диагностику, восстановление соединения, реконнект
"""

import asyncio
import time
from datetime import datetime, timedelta
from typing import Optional, Tuple
from dataclasses import dataclass
from enum import Enum
import logging

import bleak
from bleak import BleakClient, BleakScanner


# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s'
)
logger = logging.getLogger(__name__)


class ConnectionQuality(Enum):
    """Качество Bluetooth соединения"""
    EXCELLENT = 5  # > -50 dBm, нет потерь
    GOOD = 4       # -50 to -60 dBm, < 5% потерь
    FAIR = 3       # -60 to -70 dBm, 5-10% потерь
    POOR = 2       # -70 to -80 dBm, 10-20% потерь
    VERY_POOR = 1  # < -80 dBm, > 20% потерь
    NO_SIGNAL = 0  # Соединения нет


@dataclass
class SignalMetrics:
    """Метрики сигнала"""
    rssi: int  # Received Signal Strength Indicator (dBm)
    connection_quality: ConnectionQuality
    packet_loss: float  # 0-1
    latency_ms: int
    connection_time: datetime
    lost_packets: int
    total_packets: int


class BluetoothOptimizer:
    """Оптимизация Bluetooth соединения"""
    
    # Параметры для помещения 45 м²
    MAX_RECONNECT_ATTEMPTS = 5
    RECONNECT_DELAY = 2  # секунды
    HEARTBEAT_INTERVAL = 5  # секунды
    SIGNAL_CHECK_INTERVAL = 10  # секунды
    RSSI_THRESHOLD = -75  # dBm (критическое значение)
    
    # Рекомендации для разных помещений
    RSSI_RECOMMENDATIONS = {
        'kitchen_5m': -55,      # Кухня, 5 м
        'bedroom_3m': -50,      # Спальня, 3 м
        'living_room_4m': -58,  # Гостиная, 4 м
        'through_wall': -65,    # Через 1 стену
        'outdoor_10m': -70,     # На открытом воздухе, 10 м
    }
    
    def __init__(self):
        self.signal_metrics: Optional[SignalMetrics] = None
        self.reconnect_count = 0
        self.last_heartbeat = datetime.now()
        self.lost_packets = 0
        self.total_packets = 0
    
    @staticmethod
    def get_connection_quality(rssi: int) -> ConnectionQuality:
        """
        Определение качества соединения по RSSI
        
        RSSI значения:
        -30 дБм: Максимально возможное значение, расстояние < 1 м
        -50 дБм: Отличное качество, расстояние < 3 м
        -60 дБм: Хорошее качество, расстояние < 5 м
        -70 дБм: Слабое качество, расстояние < 10 м
        -80 дБм: Очень слабое, почти нет сигнала
        -90 дБм: Нет сигнала
        """
        if rssi > -50:
            return ConnectionQuality.EXCELLENT
        elif rssi > -60:
            return ConnectionQuality.GOOD
        elif rssi > -70:
            return ConnectionQuality.FAIR
        elif rssi > -80:
            return ConnectionQuality.POOR
        elif rssi > -90:
            return ConnectionQuality.VERY_POOR
        else:
            return ConnectionQuality.NO_SIGNAL
    
    async def check_signal_strength(self, client: BleakClient) -> Optional[int]:
        """
        Проверка силы сигнала RSSI
        
        Returns:
            RSSI значение в dBm или None если недоступно
        """
        try:
            # Попытка получить RSSI через свойства подключения
            if hasattr(client, '_backend'):
                # Windows (winrt)
                if hasattr(client._backend, '_device'):
                    device = client._backend._device
                    if hasattr(device, 'connectionSignalStrengthBars'):
                        # Конвертация в приблизительный RSSI
                        bars = device.connectionSignalStrengthBars
                        rssi = -30 - (5 - bars) * 10
                        return rssi
            
            # Стандартный метод через сканирование (менее эффективно)
            scanner = BleakScanner()
            await asyncio.sleep(0.1)
            devices = await scanner.discover(return_already_discovered=True)
            
            for device in devices:
                if device.address == client.address:
                    if device.rssi:
                        return device.rssi
            
            return None
        
        except Exception as e:
            logger.warning(f"Не удалось получить RSSI: {e}")
            return None
    
    async def diagnose_connection(self, client: BleakClient) -> dict:
        """
        Полная диагностика Bluetooth соединения
        
        Returns:
            Словарь с диагностической информацией
        """
        diagnostics = {
            'timestamp': datetime.now().isoformat(),
            'is_connected': await client.is_connected(),
            'rssi': None,
            'quality': None,
            'recommendations': []
        }
        
        # Проверка RSSI
        rssi = await self.check_signal_strength(client)
        diagnostics['rssi'] = rssi
        
        if rssi:
            quality = self.get_connection_quality(rssi)
            diagnostics['quality'] = quality.name
            diagnostics['quality_value'] = quality.value
            
            # Рекомендации по RSSI
            if rssi < -75:
                diagnostics['recommendations'].append(
                    "🔴 Сигнал критически слабый. Переместитесь ближе к датчику."
                )
                diagnostics['recommendations'].append(
                    "Убедитесь, что электроды хорошо смочены."
                )
            elif rssi < -65:
                diagnostics['recommendations'].append(
                    "🟡 Сигнал слабый. Избегайте препятствий между датчиком и компьютером."
                )
                diagnostics['recommendations'].append(
                    "Отключите WiFi на некоторое время для проверки."
                )
            elif rssi < -55:
                diagnostics['recommendations'].append(
                    "🟢 Сигнал хороший. Текущие параметры оптимальны."
                )
        
        return diagnostics
    
    async def monitor_connection_quality(self, client: BleakClient, 
                                        duration_seconds: int = 30) -> dict:
        """
        Мониторинг качества соединения в течение времени
        
        Args:
            client: Объект BleakClient
            duration_seconds: Длительность мониторинга
        
        Returns:
            Статистика по качеству
        """
        measurements = []
        start_time = time.time()
        
        logger.info(f"Начало мониторинга соединения на {duration_seconds} сек...")
        
        while time.time() - start_time < duration_seconds:
            if not await client.is_connected():
                logger.warning("Соединение потеряно во время мониторинга")
                break
            
            rssi = await self.check_signal_strength(client)
            if rssi:
                measurements.append(rssi)
            
            await asyncio.sleep(1)
        
        if measurements:
            import numpy as np
            return {
                'min_rssi': min(measurements),
                'max_rssi': max(measurements),
                'mean_rssi': np.mean(measurements),
                'std_rssi': np.std(measurements),
                'measurements_count': len(measurements),
                'quality': self.get_connection_quality(np.mean(measurements)).name
            }
        
        return {}
    
    async def implement_reconnection_strategy(self, device_address: str,
                                             max_attempts: int = 5) -> bool:
        """
        Стратегия восстановления соединения с экспоненциальной задержкой
        
        Args:
            device_address: MAC адрес устройства
            max_attempts: Максимум попыток переподключения
        
        Returns:
            True если успешно подключено
        """
        for attempt in range(1, max_attempts + 1):
            try:
                logger.info(f"Попытка подключения {attempt}/{max_attempts}...")
                
                async with BleakClient(device_address, timeout=10.0) as client:
                    if await client.is_connected():
                        logger.info("✅ Переподключение успешно!")
                        self.reconnect_count = 0
                        return True
            
            except Exception as e:
                logger.warning(f"Попытка {attempt} не удалась: {e}")
                
                # Экспоненциальная задержка: 2, 4, 8, 16, 32 сек
                delay = self.RECONNECT_DELAY * (2 ** (attempt - 1))
                logger.info(f"Ожидание {delay} сек перед следующей попыткой...")
                await asyncio.sleep(delay)
        
        logger.error("❌ Не удалось переподключиться после всех попыток")
        return False
    
    @staticmethod
    async def optimize_for_apartment_45m2() -> dict:
        """
        Рекомендации по оптимизации для квартиры 45 м²
        
        Returns:
            Словарь с рекомендациями
        """
        return {
            'optimal_distance': '1-3 метра',
            'max_distance': '8-10 метров',
            'recommended_placement': 'Центр помещения',
            'obstacles_to_avoid': [
                'Микроволновая печь (вызывает помехи)',
                'WiFi роутер прямо между датчиком и компьютером',
                'Металлические конструкции',
                'Большие зеркала (отражают сигнал)',
                'Аквариумы (вода поглощает RF)',
            ],
            'bluetooth_channels': {
                'used': '2.4 GHz ISM (40 каналов)',
                'conflicts': ['WiFi 2.4 GHz', 'микроволновки', 'другие BLE'],
                'solution': 'Изменение позиции или использование 5 GHz WiFi'
            },
            'connection_parameters': {
                'connection_interval': '30-100 ms',
                'supervision_timeout': '5000 ms',
                'slave_latency': '0',
            },
            'power_settings': {
                'tx_power': '+3 dBm (максимум для Polar H10)',
                'recommended_distance': '10 метров',
            }
        }


class BluetoothHealthChecker:
    """Проверка здоровья Bluetooth на Windows 11"""
    
    @staticmethod
    async def check_windows_bluetooth_status() -> dict:
        """
        Проверка статуса Bluetooth в Windows 11
        """
        import subprocess
        
        status = {
            'bluetooth_enabled': False,
            'devices_paired': 0,
            'errors': []
        }
        
        try:
            # Проверка Bluetooth сервиса
            result = subprocess.run(
                ['powershell', '-Command', 'Get-Service bthserv | Select-Object Status'],
                capture_output=True,
                text=True
            )
            
            status['bluetooth_service'] = 'Running' in result.stdout
            
            # Список сопряженных устройств
            result = subprocess.run(
                ['powershell', '-Command', 
                 'Get-PnpDevice -Class Bluetooth | Where-Object {$_.Status -eq "OK"} | Measure-Object'],
                capture_output=True,
                text=True
            )
            
            if 'Count' in result.stdout:
                status['bluetooth_enabled'] = True
        
        except Exception as e:
            status['errors'].append(f"Ошибка проверки: {e}")
        
        return status
    
    @staticmethod
    async def restart_bluetooth_service() -> bool:
        """
        Перезагрузка Bluetooth сервиса (требует администратора)
        """
        import subprocess
        import ctypes
        import os
        
        try:
            # Проверка администраторских прав
            if not ctypes.windll.shell32.IsUserAnAdmin():
                logger.error("Требуются администраторские права для перезагрузки Bluetooth")
                return False
            
            logger.info("Перезагрузка Bluetooth сервиса...")
            subprocess.run(['net', 'stop', 'bthserv'], 
                         capture_output=True, timeout=10)
            await asyncio.sleep(2)
            subprocess.run(['net', 'start', 'bthserv'],
                         capture_output=True, timeout=10)
            
            logger.info("✅ Bluetooth сервис перезагружен")
            return True
        
        except Exception as e:
            logger.error(f"Ошибка при перезагрузке: {e}")
            return False


class ConnectionStabilityMonitor:
    """Монитор стабильности соединения"""
    
    def __init__(self):
        self.connection_events = []
        self.disconnection_events = []
        self.signal_strength_history = []
    
    def log_connection(self):
        """Логирование подключения"""
        self.connection_events.append(datetime.now())
        logger.info(f"Подключение в {datetime.now().isoformat()}")
    
    def log_disconnection(self):
        """Логирование отключения"""
        self.disconnection_events.append(datetime.now())
        logger.warning(f"Отключение в {datetime.now().isoformat()}")
    
    def log_signal_strength(self, rssi: int):
        """Логирование силы сигнала"""
        self.signal_strength_history.append({
            'timestamp': datetime.now(),
            'rssi': rssi
        })
    
    def get_stability_report(self) -> dict:
        """Отчет о стабильности соединения"""
        if not self.connection_events and not self.disconnection_events:
            return {'status': 'Нет данных'}
        
        total_connections = len(self.connection_events)
        total_disconnections = len(self.disconnection_events)
        
        # Время подключения
        if self.connection_events and self.disconnection_events:
            # Последнее подключение
            last_connected = self.connection_events[-1]
            last_disconnected = self.disconnection_events[-1] if self.disconnection_events else None
            
            if last_disconnected and last_connected < last_disconnected:
                uptime = datetime.now() - last_disconnected
            elif last_connected:
                uptime = datetime.now() - last_connected
            else:
                uptime = timedelta(0)
        else:
            uptime = timedelta(0)
        
        # Среднее качество сигнала
        if self.signal_strength_history:
            import numpy as np
            rssi_values = [h['rssi'] for h in self.signal_strength_history]
            avg_rssi = np.mean(rssi_values)
            min_rssi = min(rssi_values)
            max_rssi = max(rssi_values)
        else:
            avg_rssi = min_rssi = max_rssi = None
        
        return {
            'total_connections': total_connections,
            'total_disconnections': total_disconnections,
            'reconnections': max(0, total_disconnections),
            'uptime': str(uptime),
            'avg_rssi': avg_rssi,
            'min_rssi': min_rssi,
            'max_rssi': max_rssi,
            'stability': 'Stable' if total_disconnections == 0 else 'Unstable'
        }
