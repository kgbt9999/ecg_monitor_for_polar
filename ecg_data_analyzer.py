#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Анализатор ЭКГ данных
Загрузка и анализ сохраненных JSON файлов
Генерация отчетов и графиков
"""

import json
import sys
from pathlib import Path
from datetime import datetime
import numpy as np
from typing import List, Dict, Optional

# Добавляем текущую папку в path
sys.path.insert(0, str(Path(__file__).parent))

try:
    from ecg_analysis import (
        HRVCalculator, ArrhythmiaDetector, SignalQualityAnalyzer, ECGAnalyzer
    )
except ImportError:
    print("⚠️ Предупреждение: не удалось импортировать модули анализа")
    print("Убедитесь, что все файлы находятся в одной папке")


class ECGDataLoader:
    """Загрузчик ЭКГ данных из JSON"""
    
    @staticmethod
    def load_session(filepath: Path) -> Optional[Dict]:
        """
        Загрузка сеанса ЭКГ из JSON файла
        
        Returns:
            Словарь с metadata и data
        """
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            print(f"❌ Ошибка при загрузке файла: {e}")
            return None
    
    @staticmethod
    def find_sessions(data_dir: Path) -> List[Path]:
        """
        Поиск всех сеансов в папке
        
        Returns:
            Список файлов сеансов
        """
        return sorted(data_dir.glob("ecg_session_*.json"), reverse=True)
    
    @staticmethod
    def get_session_info(session: Dict) -> Dict:
        """
        Получение информации о сеансе
        """
        meta = session.get('metadata', {})
        data = session.get('data', [])
        
        start = datetime.fromisoformat(meta.get('start_time', ''))
        end = datetime.fromisoformat(meta.get('end_time', ''))
        duration = (end - start).total_seconds() / 60  # минуты
        
        return {
            'start_time': start,
            'end_time': end,
            'duration_minutes': duration,
            'sample_count': len(data),
            'device': meta.get('device', 'Unknown'),
            'sample_rate': meta.get('sample_rate', 0)
        }


class ECGReportGenerator:
    """Генератор отчетов ЭКГ"""
    
    def __init__(self):
        self.analyzer = ECGAnalyzer()
    
    def generate_text_report(self, session: Dict, filepath: Optional[Path] = None) -> str:
        """
        Генерация текстового отчета
        """
        info = ECGDataLoader.get_session_info(session)
        data = session.get('data', [])
        
        # Извлечение параметров (совместимость со старыми и новыми форматами)
        hr_values = [d.get('heart_rate') or d.get('hr', 0) for d in data if d.get('heart_rate') or d.get('hr')]
        rr_intervals = [d.get('rr_interval') or d.get('rr', 0) for d in data if (d.get('rr_interval') or d.get('rr', 0)) > 0]
        ecg_values = [d.get('ecg_value') or d.get('ecg', 0) for d in data]
        
        # Анализ
        report = f"""
╔════════════════════════════════════════════════════════════════╗
║                    ОТЧЕТ АНАЛИЗА ЭКГ                          ║
║                  Polar H10 - ЭКГ Монитор                       ║
╚════════════════════════════════════════════════════════════════╝

📅 ИНФОРМАЦИЯ О СЕАНСЕ
{'─'*60}
Устройство:              {info['device']}
Время начала:            {info['start_time'].strftime('%Y-%m-%d %H:%M:%S')}
Время окончания:         {info['end_time'].strftime('%Y-%m-%d %H:%M:%S')}
Длительность:            {info['duration_minutes']:.1f} минут
Количество точек:        {info['sample_count']} образцов
Частота дискретизации:   {info['sample_rate']} Гц

💓 СЕРДЕЧНО-СОСУДИСТЫЕ ПАРАМЕТРЫ
{'─'*60}
Средняя ЧСС:             {np.mean(hr_values):.0f} уд/мин
Максимальная ЧСС:        {np.max(hr_values)} уд/мин
Минимальная ЧСС:         {np.min(hr_values)} уд/мин
Стандартное отклонение:  {np.std(hr_values):.1f} уд/мин

📊 ВАРИАБЕЛЬНОСТЬ СЕРДЕЧНОГО РИТМА (HRV)
{'─'*60}"""
        
        if rr_intervals:
            hrv_calc = HRVCalculator()
            time_domain = hrv_calc.calculate_time_domain_hrv(rr_intervals)
            freq_domain = hrv_calc.calculate_frequency_domain_hrv(rr_intervals)
            
            if time_domain:
                report += f"""
Временные показатели:
  Mean NN:                 {time_domain.get('mean_nn', 0):.0f} мс
  SDNN:                    {time_domain.get('sdnn', 0):.0f} мс
  RMSSD:                   {time_domain.get('rmssd', 0):.0f} мс
  pNN50:                   {time_domain.get('pnn50', 0):.1f}%
"""
            
            if freq_domain:
                report += f"""
Частотные показатели:
  VLF:                     {freq_domain.get('vlf', 0):.0f} мс²
  LF:                      {freq_domain.get('lf', 0):.0f} мс²
  HF:                      {freq_domain.get('hf', 0):.0f} мс²
  LF/HF ratio:             {freq_domain.get('lf_hf_ratio', 0):.2f}
"""
        else:
            report += "\n(Недостаточно данных для расчета HRV)\n"
        
        # Аритмии
        report += f"""
🔔 ОБНАРУЖЕННЫЕ АРИТМИИ
{'─'*60}"""
        
        if rr_intervals:
            arr_detector = ArrhythmiaDetector()
            arrhythmias = arr_detector.detect_arrhythmias(rr_intervals, hr_values)
            
            report += f"\nВсего аритмий:           {arrhythmias['count']}\n"
            
            if arrhythmias['types']:
                for arr_type, count in arrhythmias['types'].items():
                    report += f"  • {arr_type}: {count}\n"
            else:
                report += "  (Аритмии не обнаружены)\n"
        else:
            report += "\n(Недостаточно данных для анализа)\n"
        
        # Качество сигнала
        report += f"""
📈 КАЧЕСТВО СИГНАЛА
{'─'*60}
Уровень шума:            {np.std(ecg_values):.4f} мВ
Пиковое значение:        {np.max(np.abs(ecg_values)):.4f} мВ
Размах сигнала:          {np.max(ecg_values) - np.min(ecg_values):.4f} мВ

╔════════════════════════════════════════════════════════════════╗
║               КОНЕЦ ОТЧЕТА                                    ║
║  Дата создания: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}                     ║
╚════════════════════════════════════════════════════════════════╝
"""
        
        # Сохранение в файл если указан
        if filepath:
            with open(filepath, 'w', encoding='utf-8') as f:
                f.write(report)
            print(f"✅ Отчет сохранен: {filepath}")
        
        return report
    
    def generate_csv_export(self, session: Dict, filepath: Path):
        """
        Экспорт в CSV
        """
        import csv
        
        data = session.get('data', [])
        
        with open(filepath, 'w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=['timestamp', 'ecg_value', 'heart_rate', 'rr_interval'])
            writer.writeheader()
            
            for record in data:
                writer.writerow(record)
        
        print(f"✅ CSV сохранен: {filepath}")


class ECGSessionBrowser:
    """Браузер сеансов"""
    
    @staticmethod
    def list_sessions(data_dir: Path):
        """
        Список всех сеансов
        """
        sessions = ECGDataLoader.find_sessions(data_dir)
        
        if not sessions:
            print("❌ Сеансы не найдены")
            return []
        
        print(f"\n📋 Найдено {len(sessions)} сеансов:\n")
        
        session_list = []
        for i, session_file in enumerate(sessions, 1):
            session = ECGDataLoader.load_session(session_file)
            if session:
                info = ECGDataLoader.get_session_info(session)
                session_list.append((i, session_file, info))
                
                print(f"{i:2}. {session_file.name}")
                print(f"    Время: {info['start_time'].strftime('%Y-%m-%d %H:%M:%S')}")
                print(f"    Длительность: {info['duration_minutes']:.1f} мин")
                print(f"    Точек данных: {info['sample_count']}\n")
        
        return session_list
    
    @staticmethod
    def select_session(session_list: List) -> Optional[tuple]:
        """
        Выбор сеанса
        """
        if not session_list:
            return None
        
        try:
            choice = int(input("Выберите номер сеанса (0 для выхода): "))
            
            if choice == 0:
                return None
            
            for num, filepath, info in session_list:
                if num == choice:
                    return (filepath, info)
            
            print("❌ Неверный выбор")
            return None
        
        except ValueError:
            print("❌ Введите число")
            return None


def main():
    """Главная функция"""
    
    print("""
╔════════════════════════════════════════════════════════════════╗
║       АНАЛИЗАТОР ЭКГ ДАННЫХ - ЭКГ Монитор Polar H10          ║
╚════════════════════════════════════════════════════════════════╝
""")
    
    # Путь к папке с данными
    data_dir = Path.home() / "Documents" / "ECG_Monitor"
    
    if not data_dir.exists():
        print(f"❌ Папка не найдена: {data_dir}")
        print("Убедитесь, что вы запускали основное приложение")
        return
    
    # Список сеансов
    session_list = ECGSessionBrowser.list_sessions(data_dir)
    
    if not session_list:
        return
    
    # Выбор сеанса
    selected = ECGSessionBrowser.select_session(session_list)
    
    if not selected:
        print("Выход")
        return
    
    filepath, info = selected
    
    # Загрузка данных
    print(f"\n📂 Загрузка {filepath.name}...")
    session = ECGDataLoader.load_session(filepath)
    
    if not session:
        return
    
    print("✅ Данные загружены\n")
    
    # Меню действий
    while True:
        print("""
Что вы хотите сделать?
  1. Просмотреть текстовый отчет
  2. Экспортировать в CSV
  3. Показать статистику
  4. Выбрать другой сеанс
  0. Выход
        """)
        
        choice = input("Выберите: ").strip()
        
        if choice == "1":
            # Отчет
            generator = ECGReportGenerator()
            report = generator.generate_text_report(session)
            print(report)
            
            save = input("\nСохранить отчет в файл? (д/н): ").strip().lower()
            if save == 'д':
                report_file = filepath.parent / f"{filepath.stem}_report.txt"
                generator.generate_text_report(session, report_file)
        
        elif choice == "2":
            # CSV
            generator = ECGReportGenerator()
            csv_file = filepath.parent / f"{filepath.stem}_export.csv"
            generator.generate_csv_export(session, csv_file)
            print(f"\n📊 Файл готов к открытию в Excel")
        
        elif choice == "3":
            # Статистика
            data = session.get('data', [])
            hr_values = [d['heart_rate'] for d in data]
            
            print(f"""
📊 СТАТИСТИКА:
  Всего точек:        {len(data)}
  Средняя ЧСС:        {np.mean(hr_values):.0f} уд/мин
  Мин ЧСС:            {np.min(hr_values)} уд/мин
  Макс ЧСС:           {np.max(hr_values)} уд/мин
  Стд. отклонение:    {np.std(hr_values):.1f} уд/мин
            """)
        
        elif choice == "4":
            # Новый сеанс
            session_list = ECGSessionBrowser.list_sessions(data_dir)
            selected = ECGSessionBrowser.select_session(session_list)
            
            if selected:
                filepath, info = selected
                session = ECGDataLoader.load_session(filepath)
                if session:
                    print("✅ Новый сеанс загружен")
            else:
                return
        
        elif choice == "0":
            print("До встречи!")
            return
        
        else:
            print("❌ Неверный выбор")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\nПрервано пользователем")
    except Exception as e:
        print(f"❌ Ошибка: {e}")
        import traceback
        traceback.print_exc()
