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

YANDEX_BASE_URL = 'https://ai.api.cloud.yandex.net/v1'
YANDEX_FOLDER_ID = _env('YANDEX_FOLDER_ID')
YANDEX_API_KEY = _env('YANDEX_API_KEY')
YANDEX_MODEL = _env('YANDEX_MODEL', 'qwen3-235b-a22b-fp8/latest') or 'qwen3-235b-a22b-fp8/latest'

AI_PROVIDER = (_env('AI_PROVIDER', 'ollama') or 'ollama').lower()


class OpenAICompatibleClient:
    """Клиент для любого сервиса с OpenAI-совместимым chat/completions API."""

    provider_name = 'Провайдер'
    key_hint = 'API-ключ'

    def __init__(self, base_url, model, api_key, timeout=None):
        self.base_url = base_url.rstrip('/')
        self.model = model
        self.api_key = api_key
        self.timeout = timeout or OLLAMA_TIMEOUT

    def _auth_header(self):
        return f'Bearer {self.api_key}'

    def is_available(self):
        # Проверка сети не делается: ошибки ключа/лимитов придут при анализе.
        return bool(self.api_key)

    def generate(self, prompt, system=None, json_mode=False):
        messages = []
        if system:
            messages.append({'role': 'system', 'content': system})
        messages.append({'role': 'user', 'content': prompt})
        payload = {'model': self.model, 'messages': messages, 'temperature': 0.2}

        headers = {'Content-Type': 'application/json', 'Authorization': self._auth_header()}
        request = urllib.request.Request(
            f'{self.base_url}/chat/completions',
            data=json.dumps(payload).encode('utf-8'),
            headers=headers,
            method='POST',
        )
        name = self.provider_name
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = json.loads(response.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            detail = OllamaClient._error_detail(exc)
            if exc.code in (401, 403):
                raise AIServiceError(f'{name} отклонил {self.key_hint}. Проверьте ключ и права. Ответ: {detail}')
            if exc.code == 402:
                raise AIServiceError(f'{name}: недостаточно средств или кредитов. Ответ: {detail}')
            if exc.code == 404:
                raise AIServiceError(f'{name}: модель «{self.model}» не найдена. Проверьте имя модели. Ответ: {detail}')
            if exc.code == 429:
                raise AIServiceError(f'{name}: превышен лимит запросов. Подождите и попробуйте снова.')
            raise AIServiceError(f'{name} вернул ошибку HTTP {exc.code}: {detail}')
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise AIServiceError(f'Не удалось подключиться к {name}: {exc}')
        except json.JSONDecodeError:
            raise AIServiceError(f'{name} вернул некорректный ответ.')

        try:
            return body['choices'][0]['message']['content'] or ''
        except (KeyError, IndexError, TypeError):
            raise AIServiceError(f'{name} вернул ответ без текста.')


class OpenRouterClient(OpenAICompatibleClient):
    """OpenRouter. Есть бесплатные модели с суффиксом :free. Может быть недоступен без VPN в РФ."""

    provider_name = 'OpenRouter'
    key_hint = 'ключ OPENROUTER_API_KEY'

    def __init__(self, model=None, timeout=None, api_key=None):
        super().__init__(
            OPENROUTER_BASE_URL,
            model or OPENROUTER_MODEL,
            OPENROUTER_API_KEY if api_key is None else api_key,
            timeout,
        )


class YandexAIClient(OpenAICompatibleClient):
    """Яндекс AI Studio: открытые модели Qwen в России, без VPN.

    Модель адресуется URI вида gpt://<folder_id>/<модель>. Ключ создаётся в AI Studio.
    """

    provider_name = 'Яндекс AI Studio'
    key_hint = 'ключ YANDEX_API_KEY'

    def __init__(self, model=None, timeout=None, api_key=None, folder_id=None):
        folder = YANDEX_FOLDER_ID if folder_id is None else folder_id
        name = model or YANDEX_MODEL
        if not name.startswith('gpt://'):
            name = f'gpt://{folder}/{name}'
        super().__init__(
            YANDEX_BASE_URL,
            name,
            YANDEX_API_KEY if api_key is None else api_key,
            timeout,
        )
        self.folder_id = folder

    def is_available(self):
        return bool(self.api_key and self.folder_id)


def get_ai_client():
    """Клиент выбранного провайдера: AI_PROVIDER = ollama (по умолчанию) | openrouter | yandex."""
    if AI_PROVIDER == 'openrouter':
        return OpenRouterClient()
    if AI_PROVIDER == 'yandex':
        return YandexAIClient()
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


# Верхняя граница полного текста, чтобы не читать гигантские файлы целиком.
MAX_FULL_TEXT_CHARS = 300000


def extract_full_text(user_file: UserFile):
    """Полный текст файла (до MAX_FULL_TEXT_CHARS) или None, если текста нет."""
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
    return text[:MAX_FULL_TEXT_CHARS] if text else None


def extract_text(user_file: UserFile):
    """Текст файла, обрезанный под один запрос к модели (MAX_TEXT_CHARS)."""
    text = extract_full_text(user_file)
    return text[:MAX_TEXT_CHARS] if text else None


# ---------------------------------------------------------------------------
# Анализ документа
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = (
    'Ты — помощник инженера-строителя в системе информационного сопровождения '
    'строительства. Отвечай только на русском языке и только в формате JSON.'
)

ANALYSIS_PROMPT_TEMPLATE = """Проанализируй строительный документ для сотрудников стройки (прораба, инженера ПТО, технадзора, сметчика). Верни JSON со следующими полями:
- "summary": краткое содержание документа в 3–5 предложениях: что это за документ и о чём он;
- "doc_type": тип документа одним-двумя словами (например: акт, смета, чертёж, заключение экспертизы, норматив, переписка, письмо, спецификация, модель IFC, другое);
- "key_facts": список объектов {{"label": "что за показатель", "value": "значение"}} — ключевые цифры, даты, номера, суммы, марки, объёмы, сроки. Только то, что есть в тексте;
- "participants": список участников и подписантов (организации, должности, ФИО), если указаны;
- "action_items": список конкретных действий, которые нужно выполнить по документу (подписать, согласовать, устранить замечание, проверить срок), только если они прямо следуют из текста;
- "keywords": список из 3–7 ключевых слов.

Не выдумывай данных. Если какого-то раздела в документе нет, верни пустой список.

Название файла: {title}

Текст документа:
\"\"\"
{text}
\"\"\"
"""


def as_list_value(value):
    if not value:
        return []
    return value if isinstance(value, list) else [value]


def str_list(value):
    """Список строк из ответа модели; пустые элементы отбрасываются."""
    result = []
    for item in as_list_value(value):
        text = str(item).strip()
        if text and text not in result:
            result.append(text)
    return result


def fact_list(value, with_source=False):
    """Список пар «показатель — значение» (с необязательным источником)."""
    result = []
    for item in as_list_value(value):
        if isinstance(item, dict):
            label = str(item.get('label', '')).strip()
            val = str(item.get('value', '')).strip()
            source = str(item.get('source', '')).strip()
        else:
            label, val, source = '', str(item).strip(), ''
        if not val:
            continue
        fact = {'label': label, 'value': val}
        if with_source:
            fact['source'] = source
        result.append(fact)
    return result


def deadline_list(value):
    result = []
    for item in as_list_value(value):
        if isinstance(item, dict):
            what = str(item.get('what', '')).strip()
            when = str(item.get('when', '')).strip()
        else:
            what, when = str(item).strip(), ''
        if what:
            result.append({'what': what, 'when': when})
    return result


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
    """Возвращает краткое содержание и ключевые слова документа.

    Этап строительства не определяется: он выбирается пользователем при загрузке.
    """
    client = client or get_ai_client()
    prompt = ANALYSIS_PROMPT_TEMPLATE.format(title=title, text=text)
    raw = client.generate(prompt, system=SYSTEM_PROMPT, json_mode=True)
    data = _parse_json_object(raw)

    return {
        'summary': str(data.get('summary', '')).strip(),
        'doc_type': str(data.get('doc_type', '')).strip(),
        'key_facts': fact_list(data.get('key_facts'))[:12],
        'participants': str_list(data.get('participants'))[:10],
        'action_items': str_list(data.get('action_items'))[:8],
        'keywords': str_list(data.get('keywords'))[:7],
    }


# ---------------------------------------------------------------------------
# Саммари по проекту (строительному объекту)
# ---------------------------------------------------------------------------

# Бюджет символов на весь проект и на один документ.
PROJECT_CONTEXT_CHARS = 24000
PER_FILE_CHARS = 2500


def build_project_context(project):
    """Собирает текст проекта: список всех документов и выдержки из них в пределах бюджета."""
    project_files = list(project.project_files.select_related('file').order_by('added_at'))
    lines = [f'Документов в проекте: {len(project_files)}']
    stage_labels = dict(UserFile.STAGE_CHOICES)
    excerpts = []
    budget = PROJECT_CONTEXT_CHARS

    for index, pf in enumerate(project_files, start=1):
        f = pf.file
        stage = stage_labels.get(f.stage, f.stage)
        lines.append(f'{index}. «{f.title}» (этап: {stage}, файл: {f.file.name.rsplit("/", 1)[-1]})')

        if budget <= 0:
            continue
        text = extract_text(f)
        if not text:
            continue
        excerpt = text[:min(PER_FILE_CHARS, budget)]
        budget -= len(excerpt)
        excerpts.append(f'--- Документ «{f.title}» ---\n{excerpt}')

    if not excerpts:
        excerpts_text = 'Текст из документов извлечь не удалось (поддерживаются TXT, PDF, DOCX, IFC).'
    else:
        excerpts_text = '\n\n'.join(excerpts)

    return {
        'project_name': project.name,
        'documents_list': '\n'.join(lines),
        'excerpts': excerpts_text,
        'files_count': len(project_files),
        'excerpted_count': len(excerpts),
    }


PROJECT_SUMMARY_PROMPT_TEMPLATE = """Ты помогаешь команде строительного объекта (руководителю проекта, прорабу, инженеру ПТО, технадзору, заказчику) быстро понять состояние объекта по его документам.
По списку документов проекта и выдержкам из них составь саммари. Верни JSON со следующими полями:
- "overview": о чём объект (назначение, адрес, основные параметры), 3–5 предложений;
- "current_status": где объект сейчас по последним документам и что уже подтверждено, 1–3 предложения;
- "key_facts": список объектов {{"label": "показатель", "value": "значение", "source": "название документа"}} — адрес, этажность, площадь, сметная стоимость, сроки, номера разрешений и заключений. Только то, что есть в тексте;
- "deadlines": список объектов {{"what": "что", "when": "срок или дата"}} — сроки, даты окончания и сроки действия документов, если указаны;
- "participants": список участников проекта (заказчик, проектировщик, подрядчик, технадзор и т. п.), если указаны;
- "documents": список объектов {{"title": "название документа", "purpose": "для чего нужен этот документ"}};
- "stages_covered": список этапов строительства, которые покрыты документами (используй названия этапов из списка документов);
- "missing_documents": конкретные названия документов, которых явно не хватает для данного проекта (например, «Акт освидетельствования скрытых работ», «Журнал бетонных работ»). Общие фразы запрещены. Если пробелов не видно, верни пустой список;
- "open_issues": замечания, противоречия между документами, незакрытые вопросы, неполные данные, на которые стоит обратить внимание;
- "next_steps": конкретные ближайшие действия, которые следуют из документов (например, продлить срок действия, согласовать изменение, передать акт на подпись).

Не выдумывай данных. Если раздела нет в документах, верни пустой список или пустую строку.

Название проекта: {project_name}

Список документов ({files_count} шт.):
{documents_list}

Выдержки из документов:
\"\"\"
{excerpts}
\"\"\"
"""


GENERIC_MISSING_MARKERS = (
    'не указан', 'не хватает', 'недостаточно', 'отсутствует информация', 'документы',
    'документация', 'полноты', 'не определ', 'требуется уточн', 'неизвестн',
)


def clean_missing_documents(value):
    """Оставляет только конкретные названия документов, отбрасывая общие фразы."""
    result = []
    for item in as_list_value(value):
        name = str(item).strip().strip('«»"').strip()
        if len(name) < 8:
            continue
        lowered = name.lower()
        if any(marker in lowered for marker in GENERIC_MISSING_MARKERS):
            continue
        if name not in result:
            result.append(name)
    return result[:10]


def summarize_project(project, client=None):
    """Возвращает саммари проекта: о чём он, какие документы есть и для чего."""
    context = build_project_context(project)
    if context['files_count'] == 0:
        raise AIServiceError('В проекте нет документов для анализа.')

    client = client or get_ai_client()
    prompt = PROJECT_SUMMARY_PROMPT_TEMPLATE.format(**context)
    raw = client.generate(prompt, system=SYSTEM_PROMPT, json_mode=True)
    data = _parse_json_object(raw)

    documents = []
    for item in as_list_value(data.get('documents')):
        if isinstance(item, dict):
            documents.append({
                'title': str(item.get('title', '')).strip(),
                'purpose': str(item.get('purpose', '')).strip(),
            })
        else:
            documents.append({'title': str(item).strip(), 'purpose': ''})

    return {
        'project_id': project.id,
        'project_name': project.name,
        'overview': str(data.get('overview', '')).strip(),
        'current_status': str(data.get('current_status', '')).strip(),
        'key_facts': fact_list(data.get('key_facts'), with_source=True)[:15],
        'deadlines': deadline_list(data.get('deadlines'))[:10],
        'participants': str_list(data.get('participants'))[:12],
        'documents': documents,
        'stages_covered': str_list(data.get('stages_covered')),
        'missing_documents': clean_missing_documents(data.get('missing_documents')),
        'open_issues': str_list(data.get('open_issues'))[:8],
        'next_steps': str_list(data.get('next_steps'))[:8],
        'files_count': context['files_count'],
        'files_with_text': context['excerpted_count'],
        'model': client.model,
    }
