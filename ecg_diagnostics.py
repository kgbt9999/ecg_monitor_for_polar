#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Диагностика Bluetooth соединения для ЭКГ Монитора
Помощь в решении проблем с подключением Polar H10
"""

import asyncio
import sys
from pathlib import Path

# Добавляем текущую папку в path для импорта модулей
sys.path.insert(0, str(Path(__file__).parent))

from bleak import BleakScanner, BleakClient
from datetime import datetime
import time


class BluetoothDiagnostics:
    """Класс для диагностики Bluetooth"""
    
    @staticmethod
    def print_header(text):
        """Красивый заголовок"""
        print(f"\n{'='*60}")
        print(f"  {text}")
        print(f"{'='*60}\n")
    
    @staticmethod
    def print_info(text, status="ℹ"):
        """Информационное сообщение"""
        print(f"[{status}] {text}")
    
    @staticmethod
    def print_success(text):
        """Успешное сообщение"""
        print(f"[✅] {text}")
    
    @staticmethod
    def print_warning(text):
        """Предупреждение"""
        print(f"[⚠️] {text}")
    
    @staticmethod
    def print_error(text):
        """Ошибка"""
        print(f"[❌] {text}")
    
    async def scan_devices(self, timeout=5):
        """Сканирование BLE устройств"""
        self.print_header("1. СКАНИРОВАНИЕ BLE УСТРОЙСТВ")
        
        self.print_info(f"Сканирование в течение {timeout} секунд...")
        
        try:
            scanner = BleakScanner()
            devices = await scanner.discover(timeout=float(timeout))
            
            if not devices:
                self.print_warning("Устройства не найдены")
                return []
            
            self.print_success(f"Найдено {len(devices)} устройств:")
            
            polar_devices = []
            
            for i, device in enumerate(devices, 1):
                name = device.name or "(без названия)"
                rssi = device.rssi or "N/A"
                
                print(f"\n  {i}. {name}")
                print(f"     Адрес: {device.address}")
                print(f"     RSSI: {rssi} dBm")
                print(f"     Детали: {device.details if hasattr(device, 'details') else 'N/A'}")
                
                if device.name and 'Polar' in device.name or 'H10' in device.name:
                    polar_devices.append((device.name, device.address))
                    self.print_info(f"   >>> Это Polar H10! <<<", "⭐")
            
            return polar_devices
        
        except Exception as e:
            self.print_error(f"Ошибка при сканировании: {e}")
            return []
    
    async def test_connection(self, device_address, timeout=10):
        """Тест подключения к устройству"""
        self.print_header("2. ТЕСТ ПОДКЛЮЧЕНИЯ К УСТРОЙСТВУ")
        
        self.print_info(f"Подключение к {device_address}...")
        
        try:
            async with BleakClient(device_address, timeout=float(timeout)) as client:
                is_connected = await client.is_connected()
                
                if is_connected:
                    self.print_success("Успешное подключение!")
                    
                    # Информация об устройстве
                    self.print_info("\nСведения об устройстве:")
                    
                    try:
                        mtu = await client.get_mtu()
                        self.print_info(f"  MTU (Maximum Transmission Unit): {mtu} байт")
                    except:
                        pass
                    
                    # Список сервисов
                    await self._list_services(client)
                    
                    return True
                else:
                    self.print_error("Соединение не установлено")
                    return False
        
        except asyncio.TimeoutError:
            self.print_error(f"Timeout при подключении (>{timeout} сек)")
            return False
        except Exception as e:
            self.print_error(f"Ошибка подключения: {e}")
            return False
    
    async def _list_services(self, client: BleakClient):
        """Список услуг и характеристик"""
        self.print_info("\nДоступные сервисы:")
        
        try:
            services = await client.get_services()
            
            for service in services:
                print(f"\n  Service: {service.uuid}")
                print(f"    Описание: {service.description}")
                
                for char in service.characteristics:
                    props = ", ".join(char.properties)
                    print(f"    └─ Characteristic: {char.uuid}")
                    print(f"       Свойства: {props}")
                    
                    # Пытаемся прочитать значение
                    if "read" in char.properties:
                        try:
                            value = await client.read_gatt_char(char)
                            print(f"       Значение: {value[:20]}..." if len(value) > 20 else f"       Значение: {value}")
                        except:
                            pass
        
        except Exception as e:
            self.print_warning(f"Не удалось получить список сервисов: {e}")
    
    async def test_data_reception(self, device_address, duration=10):
        """Тест приема данных"""
        self.print_header("3. ТЕСТ ПРИЕМА ДАННЫХ")
        
        self.print_info(f"Слушание данных в течение {duration} секунд...")
        
        data_received = []
        
        async def notification_handler(sender, data):
            data_received.append({
                'timestamp': datetime.now(),
                'sender': sender,
                'data': data.hex()[:50]  # Первые 25 байт в hex
            })
        
        try:
            async with BleakClient(device_address) as client:
                if not await client.is_connected():
                    self.print_error("Не удалось подключиться")
                    return False
                
                # Пытаемся подписаться на характеристику ЧСС
                hr_char_uuid = "00002a37-0000-1000-8000-00805f9b34fb"
                
                try:
                    await client.start_notify(hr_char_uuid, notification_handler)
                    self.print_success(f"Подписаны на характеристику {hr_char_uuid}")
                    
                    # Ждем данные
                    await asyncio.sleep(duration)
                    
                    await client.stop_notify(hr_char_uuid)
                
                except Exception as e:
                    self.print_warning(f"Не удалось подписаться: {e}")
                    self.print_info("Это может быть нормально - зависит от конкретного устройства")
                
                if data_received:
                    self.print_success(f"Получено {len(data_received)} уведомлений:")
                    for i, notification in enumerate(data_received[:5], 1):
                        print(f"  {i}. {notification['timestamp'].strftime('%H:%M:%S.%f')[:-3]}")
                        print(f"     Данные: {notification['data']}")
                else:
                    self.print_warning("Данные не были получены")
                    self.print_info("Это может означать:")
                    self.print_info("  • Устройство не отправляет данные")
                    self.print_info("  • Характеристика имеет другой UUID")
                    self.print_info("  • Необходимо включить устройство")
        
        except Exception as e:
            self.print_error(f"Ошибка при слушании: {e}")
            return False
        
        return len(data_received) > 0
    
    async def test_signal_strength(self, device_address):
        """Тест силы сигнала"""
        self.print_header("4. ТЕСТ СИЛЫ СИГНАЛА (RSSI)")
        
        measurements = []
        
        try:
            for i in range(10):
                scanner = BleakScanner()
                devices = await scanner.discover(timeout=1, return_already_discovered=True)
                
                for device in devices:
                    if device.address == device_address:
                        if device.rssi:
                            measurements.append(device.rssi)
                            self.print_info(f"  Измерение {i+1}: {device.rssi} dBm")
                
                if not measurements:
                    self.print_warning("Устройство не найдено в этом сканировании")
                
                await asyncio.sleep(0.5)
            
            if measurements:
                import statistics
                avg_rssi = statistics.mean(measurements)
                min_rssi = min(measurements)
                max_rssi = max(measurements)
                
                self.print_success(f"\nРезультаты RSSI:")
                self.print_info(f"  Минимум: {min_rssi} dBm")
                self.print_info(f"  Максимум: {max_rssi} dBm")
                self.print_info(f"  Среднее: {avg_rssi:.1f} dBm")
                
                self._interpret_rssi(avg_rssi)
            else:
                self.print_error("Не удалось измерить RSSI")
        
        except Exception as e:
            self.print_error(f"Ошибка при измерении RSSI: {e}")
    
    def _interpret_rssi(self, rssi):
        """Интерпретация значения RSSI"""
        print(f"\n  Интерпретация:")
        
        if rssi > -50:
            self.print_success("  Отличный сигнал (очень близко)")
        elif rssi > -60:
            self.print_success("  Хороший сигнал (близко)")
        elif rssi > -70:
            self.print_info("  Средний сигнал (нормально)")
        elif rssi > -80:
            self.print_warning("  Слабый сигнал (далеко)")
        else:
            self.print_error("  Очень слабый сигнал (очень далеко)")
    
    async def full_diagnostic(self):
        """Полная диагностика"""
        self.print_header("ЭКГ МОНИТОР - ДИАГНОСТИКА BLUETOOTH")
        self.print_info("Версия: 1.0.0")
        self.print_info(f"Время: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        
        # Этап 1: Сканирование
        polar_devices = await self.scan_devices()
        
        if not polar_devices:
            self.print_warning("\nПолезные советы:")
            self.print_info("  1. Убедитесь, что Polar H10 включен (светодиод должен мигать)")
            self.print_info("  2. Смочите электроды датчика водой")
            self.print_info("  3. Расстояние между датчиком и ПК < 10 метров")
            self.print_info("  4. Проверьте, что Bluetooth включен в Windows")
            return
        
        # Этап 2-4: Тестирование первого найденного устройства
        device_name, device_address = polar_devices[0]
        
        # Подключение
        if not await self.test_connection(device_address):
            self.print_error("\nНе удалось подключиться к устройству")
            return
        
        # Сила сигнала
        await self.test_signal_strength(device_address)
        
        # Прием данных
        await self.test_data_reception(device_address, duration=5)
        
        # Итоговый отчет
        self.print_header("ИТОГОВЫЙ ОТЧЕТ")
        self.print_success("Диагностика завершена!")
        self.print_info("\nЗатем вы можете:")
        self.print_info("  • Запустить основное приложение: python ecg_monitor_windows.py")
        self.print_info("  • Или: run_ecg_monitor.bat")


async def main():
    """Главная функция"""
    diag = BluetoothDiagnostics()
    
    try:
        await diag.full_diagnostic()
    except KeyboardInterrupt:
        print("\n\nДиагностика прервана пользователем")
    except Exception as e:
        diag.print_error(f"Неожиданная ошибка: {e}")
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    # Для Windows
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    
    asyncio.run(main())
