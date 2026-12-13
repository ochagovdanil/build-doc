"""Вопрос-ответ по документам проекта (или одного файла).

Схема простая и без векторной базы:
1. Текст каждого документа режется на перекрывающиеся фрагменты.
2. Фрагменты ранжируются по совпадению основ слов вопроса (с весом для названий файлов).
3. Лучшие фрагменты передаются модели, которой велено отвечать только по ним и ссылаться на номера источников.
Если совпадений нет, модель не вызывается: ответ «в документах не найдено».
"""
import re
from dataclasses import dataclass

from .ai import AIServiceError, extract_full_text, get_ai_client

CHUNK_CHARS = 1200
CHUNK_OVERLAP = 200
TOP_CHUNKS = 6
CONTEXT_CHARS = 8000
MAX_QUESTION_CHARS = 500

NOT_FOUND_ANSWER = 'В документах проекта не найдено информации по этому вопросу.'

STOP_WORDS = {
    'что', 'как', 'где', 'когда', 'какой', 'какая', 'какие', 'каков', 'каком', 'для', 'при',
    'это', 'этот', 'эта', 'есть', 'ли', 'или', 'the', 'and', 'for', 'что-то', 'про', 'всех',
}


@dataclass
class Chunk:
    file_id: int
    title: str
    index: int
    text: str


def split_into_chunks(text, size=CHUNK_CHARS, overlap=CHUNK_OVERLAP):
    """Режет текст на фрагменты по границам абзацев/пробелов, с перекрытием."""
    text = re.sub(r'[ \t]+', ' ', text).strip()
    if not text:
        return []
    chunks, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            # Стараемся закончить фрагмент на конце строки или пробела.
            cut = text.rfind('\n', start + size // 2, end)
            if cut == -1:
                cut = text.rfind(' ', start + size // 2, end)
            if cut > start:
                end = cut
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return chunks


def question_stems(question):
    """Основы слов вопроса: первые 5 символов слова (грубая замена стеммера для русского)."""
    words = re.findall(r'[a-zA-Zа-яА-ЯёЁ0-9]+', question.lower())
    stems = set()
    for word in words:
        if len(word) < 3 or word in STOP_WORDS:
            continue
        stems.add(word[:5])
    return stems


def score_chunk(chunk, stems):
    text = chunk.text.lower()
    title = chunk.title.lower()
    score = 0.0
    for stem in stems:
        hits = text.count(stem)
        score += min(hits, 3)
        if stem in title:
            score += 2
    return score


def collect_chunks(files):
    """files: список UserFile. Возвращает (все фрагменты, список имён без текста)."""
    chunks, without_text = [], []
    for f in files:
        text = extract_full_text(f)
        if not text:
            without_text.append(f.title)
            continue
        for index, piece in enumerate(split_into_chunks(text)):
            chunks.append(Chunk(file_id=f.id, title=f.title, index=index, text=piece))
    return chunks, without_text


def retrieve(chunks, question, top=TOP_CHUNKS, budget=CONTEXT_CHARS):
    """Лучшие фрагменты по вопросу в пределах бюджета символов. Пустой список, если совпадений нет."""
    stems = question_stems(question)
    if not stems:
        return []
    scored = [(score_chunk(c, stems), c) for c in chunks]
    scored = [item for item in scored if item[0] > 0]
    scored.sort(key=lambda item: item[0], reverse=True)

    selected, used = [], 0
    for _, chunk in scored[:top]:
        if used + len(chunk.text) > budget:
            break
        selected.append(chunk)
        used += len(chunk.text)
    return selected


ANSWER_SYSTEM_PROMPT = (
    'Ты помощник инженера-строителя. Отвечаешь на русском языке, только на основе фрагментов документов. '
    'Если в фрагментах нет ответа, так и напиши. Не придумывай данных. '
    'Ссылайся на источники в квадратных скобках по номеру, например [1] или [2][3].'
)

ANSWER_PROMPT_TEMPLATE = """Вопрос: {question}

Фрагменты документов:
{fragments}

Ответь кратко и по существу. Укажи номера источников в квадратных скобках."""


def answer_question(files, question, client=None):
    """Отвечает на вопрос по списку файлов. Возвращает словарь с ответом и источниками."""
    question = (question or '').strip()
    if not question:
        raise AIServiceError('Вопрос не задан.')
    question = question[:MAX_QUESTION_CHARS]

    chunks, without_text = collect_chunks(files)
    selected = retrieve(chunks, question)

    sources = [
        {'number': i, 'file_id': c.file_id, 'title': c.title, 'excerpt': c.text[:300]}
        for i, c in enumerate(selected, start=1)
    ]
    base = {
        'question': question,
        'sources': sources,
        'files_total': len(files),
        'files_without_text': without_text,
    }

    if not selected:
        return {**base, 'answer': NOT_FOUND_ANSWER, 'model': None}

    fragments = '\n\n'.join(
        f'[{i}] Документ «{c.title}»:\n{c.text}' for i, c in enumerate(selected, start=1)
    )
    client = client or get_ai_client()
    answer = client.generate(
        ANSWER_PROMPT_TEMPLATE.format(question=question, fragments=fragments),
        system=ANSWER_SYSTEM_PROMPT,
    ).strip()
    return {**base, 'answer': answer or NOT_FOUND_ANSWER, 'model': client.model}
