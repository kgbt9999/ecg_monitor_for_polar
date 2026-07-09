# Руководство для контрибьюторов / Contributing Guide

English | [Русский](#руководство-для-контрибьюторов)

## 🤝 Contributing to ECG Monitor

Thank you for your interest in contributing! We welcome contributions of all kinds.

### Types of Contributions

We appreciate help with:
- 🐛 **Bug Reports** - Found an issue? Let us know
- 🚀 **Feature Requests** - Have an idea? Share it
- 🔧 **Code Contributions** - Pull requests welcome
- 📖 **Documentation** - Help improve docs
- 🧪 **Testing** - Test and report issues
- 💬 **Feedback** - General suggestions and ideas

### Code Contribution Process

1. **Fork the Repository**
   ```bash
   git clone https://github.com/yourusername/ecg-monitor.git
   cd ecg-monitor
   ```

2. **Create a Branch**
   ```bash
   git checkout -b feature/your-feature-name
   # or
   git checkout -b bugfix/issue-description
   ```

3. **Make Changes**
   - Follow Python PEP 8 style guide
   - Add comments for complex logic
   - Update docstrings
   - Keep commits atomic and meaningful

4. **Test Your Changes**
   ```bash
   # Install development dependencies
   pip install -r requirements-dev.txt
   
   # Run tests
   python -m pytest
   
   # Check code quality
   python -m pylint your_module.py
   ```

5. **Commit and Push**
   ```bash
   git add .
   git commit -m "feat: add amazing feature"
   git push origin feature/your-feature-name
   ```

6. **Submit Pull Request**
   - Fill out the PR template
   - Reference related issues
   - Describe changes clearly
   - Include screenshots if UI changes

### Code Style Guidelines

- **Language**: Python 3.10+
- **Style**: PEP 8
- **Line Length**: Max 100 characters
- **Docstrings**: Google style format
- **Type Hints**: Use where practical

### Example Code Structure

```python
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Module description

This module does something important.
"""

from typing import Optional, Dict, List


class MyAnalyzer:
    """
    Description of what this class does.
    
    Attributes:
        param1: Description of param1
        param2: Description of param2
    """
    
    def __init__(self, param1: str, param2: int):
        """Initialize the analyzer."""
        self.param1 = param1
        self.param2 = param2
    
    def analyze_data(self, data: List[float]) -> Optional[Dict]:
        """
        Analyze input data.
        
        Args:
            data: Input data list
            
        Returns:
            Dictionary with results or None if error
            
        Raises:
            ValueError: If data is empty
        """
        if not data:
            raise ValueError("Data cannot be empty")
        
        # Implementation here
        return {"result": sum(data) / len(data)}
```

### Commit Message Format

```
type: subject

body

footer
```

**Types:**
- `feat:` - New feature
- `fix:` - Bug fix
- `docs:` - Documentation
- `style:` - Code style changes
- `refactor:` - Code refactoring
- `test:` - Test additions/changes
- `chore:` - Build, dependencies, etc

**Examples:**
```
feat: add ECG waveform smoothing filter
fix: resolve Bluetooth connection timeout
docs: update quick start guide
```

### Issue Report Format

**For Bug Reports:**
```
## Description
Clear description of the bug

## Steps to Reproduce
1. Step 1
2. Step 2
3. ...

## Expected Behavior
What should happen

## Actual Behavior
What actually happens

## Environment
- OS: Windows 11
- Python: 3.10
- Polar H10: Yes/No

## Screenshots/Logs
If applicable, add screenshots or error logs
```

**For Feature Requests:**
```
## Description
What feature would you like?

## Use Case
Why would this be useful?

## Proposed Solution
How should it work?

## Alternatives
Other ways to solve this?
```

### Branch Naming

- `feature/description` - New features
- `bugfix/issue-number` - Bug fixes
- `docs/description` - Documentation
- `refactor/description` - Code refactoring
- `test/description` - Test additions

### Pull Request Checklist

- [ ] Code follows PEP 8 style
- [ ] Changes tested locally
- [ ] All tests pass
- [ ] Documentation updated
- [ ] No breaking changes
- [ ] Commit messages are clear
- [ ] Related issues referenced

### Development Setup

```bash
# Clone repository
git clone https://github.com/yourusername/ecg-monitor.git
cd ecg-monitor

# Create virtual environment
python -m venv venv
source venv/bin/activate  # Linux/Mac
venv\Scripts\activate     # Windows

# Install dependencies
pip install -r requirements.txt
pip install -r requirements-dev.txt

# Run tests
python -m pytest

# Run linter
pylint *.py

# Format code
black *.py
```

### Testing

```bash
# Run all tests
pytest

# Run specific test file
pytest tests/test_analysis.py

# Run with coverage
pytest --cov=ecg_analysis

# Run specific test
pytest tests/test_analysis.py::TestHRVCalculator::test_time_domain
```

### Documentation

- Use Markdown for documentation
- Include code examples where relevant
- Keep language simple and clear
- Update TABLE OF CONTENTS if adding sections
- Include links to related documentation

### Recognition

Contributors will be recognized in:
- CONTRIBUTORS.md file
- GitHub contributors page
- Release notes for major contributions

### Questions?

- 💬 Start a GitHub Discussion
- 📧 Email: your.email@example.com
- 🐙 Open an Issue for clarification

---

# Руководство для контрибьюторов

Спасибо за интерес к участию в проекте! Мы приветствуем любые вклады.

### Виды вкладов

Мы благодарны за помощь с:
- 🐛 **Сообщения об ошибках** - Нашли проблему? Расскажите
- 🚀 **Запросы функций** - Есть идея? Поделитесь
- 🔧 **Код** - Pull requests приветствуются
- 📖 **Документация** - Помогите улучшить доку
- 🧪 **Тестирование** - Тестируйте и докладывайте
- 💬 **Обратная связь** - Предложения и идеи

### Процесс контрибьюции кода

1. **Форкните репозиторий**
   ```bash
   git clone https://github.com/yourusername/ecg-monitor.git
   cd ecg-monitor
   ```

2. **Создайте ветку**
   ```bash
   git checkout -b feature/описание-функции
   # или
   git checkout -b bugfix/описание-ошибки
   ```

3. **Внесите изменения**
   - Следуйте PEP 8
   - Добавляйте комментарии
   - Обновляйте docstrings
   - Делайте atomic commits

4. **Протестируйте**
   ```bash
   pip install -r requirements-dev.txt
   pytest
   ```

5. **Сделайте commit**
   ```bash
   git commit -m "feat: добавить отличную функцию"
   git push origin feature/описание-функции
   ```

6. **Отправьте Pull Request**
   - Заполните шаблон PR
   - Ссылайтесь на issues
   - Опишите изменения ясно

### Стиль кода

- **Язык**: Python 3.10+
- **Стиль**: PEP 8
- **Макс длина строки**: 100 символов
- **Docstrings**: Google формат
- **Type Hints**: Где возможно

### Формат сообщения коммита

```
type: описание

описание

footer
```

**Типы:**
- `feat:` - Новая функция
- `fix:` - Исправление ошибки
- `docs:` - Документация
- `style:` - Стиль кода
- `refactor:` - Рефакторинг
- `test:` - Тесты
- `chore:` - Сборка, зависимости

### Наименование веток

- `feature/описание` - Новые функции
- `bugfix/номер-issue` - Исправления
- `docs/описание` - Документация
- `refactor/описание` - Рефакторинг
- `test/описание` - Тесты

### Признание вкладов

Контрибьюторы будут упомянуты в:
- Файле CONTRIBUTORS.md
- GitHub contributors странице
- Release notes

### Вопросы?

- 💬 GitHub Discussions
- 📧 Email: your.email@example.com
- 🐙 Создайте Issue

---

**Спасибо за вклад! 🙏**
