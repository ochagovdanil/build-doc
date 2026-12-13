"""Интеграция с локальной LLM через Ollama (модели семейства Qwen).

Ollama запускается отдельно (https://ollama.com), например:
    ollama pull qwen2.5:7b
    ollama serve

Настройки читаются из переменных окружения:
    OLLAMA_BASE_URL  — адрес сервера Ollama (по умолчанию http://localhost:11434)
    OLLAMA_MODEL     — имя модели (по умолчанию qwen2.5:7b)
    OLLAMA_TIMEOUT   — таймаут запроса в секундах (по умолчанию 120)
    OLLAMA_API_KEY   — ключ для облачного API Ollama (https://ollama.com).
                       Если задан, запросы идут с заголовком Authorization: Bearer,
                       локальная установка Ollama не нужна.

Облачный режим: OLLAMA_BASE_URL=https://ollama.com и OLLAMA_API_KEY=<ключ>.
"""
import io
import json
import os
import re
import urllib.error
import urllib.request
from collections import Counter

from .models import UserFile

def _env(name, default=''):
    """Читает переменную окружения и убирает пробелы и кавычки, которые часто
    попадают в значение при вводе в cmd/PowerShell (например, set X="value")."""
    value = os.environ.get(name, default)
    return value.strip().strip('"\'').strip()


OLLAMA_BASE_URL = (_env('OLLAMA_BASE_URL', 'http://localhost:11434') or 'http://localhost:11434').rstrip('/')
OLLAMA_MODEL = _env('OLLAMA_MODEL', 'qwen2.5:7b') or 'qwen2.5:7b'
OLLAMA_TIMEOUT = float(_env('OLLAMA_TIMEOUT', '120') or 120)
OLLAMA_API_KEY = _env('OLLAMA_API_KEY')

# Максимум символов текста документа, который передаём модели.
MAX_TEXT_CHARS = 12000

STAGE_CODES = [
    'preproject', 'design', 'expertise', 'preconstruction',
    'construction', 'commissioning', 'handover', 'operation',
]


class AIServiceError(Exception):
    """Ollama недоступна или вернула ошибку."""


class OllamaClient:
    def __init__(self, base_url=None, model=None, timeout=None, api_key=None):
        self.base_url = (base_url or OLLAMA_BASE_URL).strip().strip('"\'').rstrip('/')
        if not self.base_url.startswith(('http://', 'https://')):
            raise AIServiceError(
                f'Некорректный адрес OLLAMA_BASE_URL: «{self.base_url}». '
                'Адрес должен начинаться с http:// или https://, например https://ollama.com. '
                'Проверьте переменные окружения в этом окне cmd.'
            )
        self.model = model or OLLAMA_MODEL
        self.timeout = timeout or OLLAMA_TIMEOUT
        self.api_key = OLLAMA_API_KEY if api_key is None else api_key

    def _headers(self, with_json=False):
        headers = {}
        if with_json:
            headers['Content-Type'] = 'application/json'
        if self.api_key:
            headers['Authorization'] = f'Bearer {self.api_key}'
        return headers

    def is_available(self):
        """Проверяет, отвечает ли сервер Ollama (запрос списка моделей, без генерации).

        В облачном режиме (задан API-ключ) проверку сети не делаем: ошибки
        ключа или сети всё равно будут видны при анализе файла.
        """
        if self.api_key:
            return True
        try:
            with urllib.request.urlopen(f'{self.base_url}/api/tags', timeout=5):
                return True
        except (urllib.error.URLError, TimeoutError, OSError):
            return False

    @staticmethod
    def _error_detail(exc):
        try:
            body = exc.read().decode('utf-8', errors='ignore')
            return json.loads(body).get('error', body)[:300]
        except Exception:
            return 'нет текста ошибки'

    def generate(self, prompt, system=None, json_mode=False):
        """Отправляет запрос в /api/generate и возвращает текст ответа."""
        payload = {
            'model': self.model,
            'prompt': prompt,
            'stream': False,
            'options': {'temperature': 0.2},
        }
        if system:
            payload['system'] = system
        if json_mode:
            payload['format'] = 'json'

        request = urllib.request.Request(
            f'{self.base_url}/api/generate',
            data=json.dumps(payload).encode('utf-8'),
            headers=self._headers(with_json=True),
            method='POST',
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = json.loads(response.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            detail = self._error_detail(exc)
            if exc.code in (401, 403):
                raise AIServiceError(
                    f'Ollama отклонила ключ доступа (OLLAMA_API_KEY). Проверьте ключ. Ответ сервера: {detail}'
                )
            if exc.code == 404:
                raise AIServiceError(
                    f'Модель «{self.model}» не найдена на сервере {self.base_url}. '
                    f'Проверьте OLLAMA_MODEL и OLLAMA_BASE_URL. Ответ сервера: {detail}'
                )
            if exc.code == 402:
                raise AIServiceError(
                    'Ollama требует оплаты или кредитов для этой модели (HTTP 402). '
                    'Бесплатный аккаунт не даёт доступа к облачным моделям. '
                    'Используйте AI_PROVIDER=openrouter или оформите подписку на ollama.com/plans.'
                )
            if exc.code == 429:
                raise AIServiceError('Превышен лимит запросов к Ollama. Попробуйте позже.')
            raise AIServiceError(f'Ollama вернула ошибку HTTP {exc.code}: {detail}')
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise AIServiceError(f'Не удалось подключиться к Ollama ({self.base_url}): {exc}')
        except json.JSONDecodeError:
            raise AIServiceError('Ollama вернула некорректный ответ.')

        return body.get('response', '')


OPENROUTER_BASE_URL = 'https://openrouter.ai/api/v1'
OPENROUTER_MODEL = _env('OPENROUTER_MODEL', 'qwen/qwen3.8-27b:free') or 'qwen/qwen3.8-27b:free'
OPENROUTER_API_KEY = _env('OPENROUTER_API_KEY')
AI_PROVIDER = (_env('AI_PROVIDER', 'ollama') or 'ollama').lower()


class OpenRouterClient:
    """Клиент OpenRouter (OpenAI-совместимый API). Есть бесплатные модели Qwen с суффиксом :free.

    Ключ создаётся на https://openrouter.ai/keys и передаётся в OPENROUTER_API_KEY.
    """

    def __init__(self, model=None, timeout=None, api_key=None):
        self.base_url = OPENROUTER_BASE_URL
        self.model = model or OPENROUTER_MODEL
        self.timeout = timeout or OLLAMA_TIMEOUT
        self.api_key = OPENROUTER_API_KEY if api_key is None else api_key

    def is_available(self):
        # Проверка сети здесь не нужна: ошибки ключа/лимитов придут при анализе.
        return bool(self.api_key)

    def generate(self, prompt, system=None, json_mode=False):
        messages = []
        if system:
            messages.append({'role': 'system', 'content': system})
        messages.append({'role': 'user', 'content': prompt})
        payload = {'model': self.model, 'messages': messages, 'temperature': 0.2}

        headers = {'Content-Type': 'application/json', 'Authorization': f'Bearer {self.api_key}'}
        request = urllib.request.Request(
            f'{self.base_url}/chat/completions',
            data=json.dumps(payload).encode('utf-8'),
            headers=headers,
            method='POST',
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = json.loads(response.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            detail = OllamaClient._error_detail(exc)
            if exc.code in (401, 403):
                raise AIServiceError(f'OpenRouter отклонил ключ (OPENROUTER_API_KEY). Ответ: {detail}')
            if exc.code == 402:
                raise AIServiceError(f'OpenRouter: недостаточно кредитов для модели. Ответ: {detail}')
            if exc.code == 404:
                raise AIServiceError(f'OpenRouter: модель «{self.model}» не найдена. Ответ: {detail}')
            if exc.code == 429:
                raise AIServiceError(
                    'OpenRouter: превышен лимит бесплатных запросов (около 20 в минуту и 50 в сутки). '
                    'Подождите и попробуйте снова.'
                )
            raise AIServiceError(f'OpenRouter вернул ошибку HTTP {exc.code}: {detail}')
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise AIServiceError(f'Не удалось подключиться к OpenRouter: {exc}')
        except json.JSONDecodeError:
            raise AIServiceError('OpenRouter вернул некорректный ответ.')

        try:
            return body['choices'][0]['message']['content'] or ''
        except (KeyError, IndexError, TypeError):
            raise AIServiceError('OpenRouter вернул ответ без текста.')


def get_ai_client():
    """Возвращает клиент выбранного провайдера: AI_PROVIDER=ollama (по умолчанию) или openrouter."""
    if AI_PROVIDER == 'openrouter':
        return OpenRouterClient()
    return OllamaClient()


# ---------------------------------------------------------------------------
# Извлечение текста из файлов
# ---------------------------------------------------------------------------

def _decode_text(raw):
    for encoding in ('utf-8', 'cp1251'):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', errors='ignore')


def _extract_pdf(raw):
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw))
    return '\n'.join((page.extract_text() or '') for page in reader.pages)


def _extract_docx(raw):
    from docx import Document

    document = Document(io.BytesIO(raw))
    return '\n'.join(p.text for p in document.paragraphs)


# Строительные классы IFC, которые интересны для сводки (без геометрии и свойств).
IFC_BUILDING_CLASSES = {
    'IFCPROJECT', 'IFCSITE', 'IFCBUILDING', 'IFCBUILDINGSTOREY', 'IFCSPACE',
    'IFCWALL', 'IFCWALLSTANDARDCASE', 'IFCSLAB', 'IFCCOLUMN', 'IFCBEAM',
    'IFCDOOR', 'IFCWINDOW', 'IFCSTAIR', 'IFCSTAIRFLIGHT', 'IFCRAILING',
    'IFCROOF', 'IFCFOOTING', 'IFCPILE', 'IFCPLATE', 'IFCMEMBER', 'IFCCOVERING',
    'IFCFURNISHINGELEMENT', 'IFCOPENINGELEMENT', 'IFCBUILDINGELEMENTPROXY',
    'IFCFLOWSEGMENT', 'IFCFLOWTERMINAL', 'IFCFLOWFITTING', 'IFCDISTRIBUTIONELEMENT',
    'IFCMATERIAL', 'IFCCURTAINWALL',
}


def _extract_ifc(raw):
    """IFC (STEP) — текстовый формат. Передаём модели сводку, а не весь файл.

    Сводка: заголовок файла, общее число сущностей и количество строительных
    элементов по классам (стены, перекрытия, двери и т. д.).
    """
    text = _decode_text(raw)
    header_match = re.search(r'HEADER;(.*?)ENDSEC;', text, re.S)
    header = header_match.group(1).strip() if header_match else ''

    entities = re.findall(r'=\s*(IFC[A-Z0-9]+)\s*\(', text)
    total = len(entities)
    building = Counter(name for name in entities if name in IFC_BUILDING_CLASSES)

    lines = [f'Заголовок IFC-файла:\n{header}', f'Всего сущностей в файле: {total}',
             'Строительные элементы по классам IFC:']
    if building:
        lines += [f'- {name}: {count}' for name, count in building.most_common()]
    else:
        lines.append('- строительные элементы не найдены')
    return '\n'.join(lines)


def extract_text(user_file: UserFile):
    """Возвращает текст файла или None, если формат не поддерживается."""
    name = user_file.file.name.lower()
    user_file.file.open('rb')
    try:
        raw = user_file.file.read()
    finally:
        user_file.file.close()

    try:
        if name.endswith('.txt'):
            text = _decode_text(raw)
        elif name.endswith('.pdf'):
            text = _extract_pdf(raw)
        elif name.endswith('.docx'):
            text = _extract_docx(raw)
        elif name.endswith('.ifc'):
            text = _extract_ifc(raw)
        else:
            return None
    except Exception:
        # Битый или защищённый файл — считаем, что текста нет.
        return None

    text = text.strip()
    return text[:MAX_TEXT_CHARS] if text else None


# ---------------------------------------------------------------------------
# Анализ документа
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = (
    'Ты — помощник инженера-строителя в системе информационного сопровождения '
    'строительства. Отвечай только на русском языке и только в формате JSON.'
)

ANALYSIS_PROMPT_TEMPLATE = """Проанализируй строительный документ и верни JSON со следующими полями:
- "summary": краткое содержание документа в 3–5 предложениях;
- "suggested_stage": один из кодов этапов: {stage_codes};
- "stage_reason": короткое обоснование выбора этапа;
- "keywords": список из 3–7 ключевых слов.

Название файла: {title}

Текст документа:
\"\"\"
{text}
\"\"\"
"""


def _parse_json_object(raw_text):
    """Достаёт JSON-объект из ответа модели (даже если вокруг есть лишний текст)."""
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        match = re.search(r'\{.*\}', raw_text, re.S)
        if not match:
            raise AIServiceError('Модель вернула ответ без JSON.')
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            raise AIServiceError('Модель вернула некорректный JSON.')
    if not isinstance(data, dict):
        raise AIServiceError('Модель вернула JSON неожиданной структуры.')
    return data


def analyze_document(title, text, client=None):
    """Возвращает словарь с кратким содержанием, этапом и ключевыми словами."""
    client = client or get_ai_client()
    prompt = ANALYSIS_PROMPT_TEMPLATE.format(
        stage_codes=', '.join(STAGE_CODES), title=title, text=text
    )
    raw = client.generate(prompt, system=SYSTEM_PROMPT, json_mode=True)
    data = _parse_json_object(raw)

    suggested_stage = data.get('suggested_stage')
    if suggested_stage not in STAGE_CODES:
        suggested_stage = None

    keywords = data.get('keywords') or []
    if not isinstance(keywords, list):
        keywords = [str(keywords)]

    return {
        'summary': str(data.get('summary', '')).strip(),
        'suggested_stage': suggested_stage,
        'stage_reason': str(data.get('stage_reason', '')).strip(),
        'keywords': [str(k) for k in keywords][:7],
        'model': client.model,
    }
