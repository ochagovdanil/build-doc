import json
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from .ai import (
    AIServiceError, OllamaClient, OpenRouterClient, YandexAIClient, _extract_ifc, analyze_document, extract_text,
    summarize_project,
)
from .models import UserFile, Project, ProjectFile

FAKE_MODEL_ANSWER = json.dumps({
    'summary': 'Пояснительная записка к проекту жилого дома.',
    'keywords': ['проект', 'дом', 'записка'],
})


class FakeClient:
    model = 'qwen-test'

    def __init__(self, answer=FAKE_MODEL_ANSWER):
        self.answer = answer
        self.prompts = []

    def generate(self, prompt, system=None, json_mode=False):
        self.prompts.append(prompt)
        return self.answer


class AnalyzeDocumentTests(TestCase):
    def test_parses_valid_json(self):
        result = analyze_document('Записка', 'текст', client=FakeClient())
        self.assertEqual(result['keywords'], ['проект', 'дом', 'записка'])
        self.assertNotIn('suggested_stage', result)
        self.assertNotIn('model', result)

    def test_json_surrounded_by_text_is_extracted(self):
        answer = 'Вот ответ: ' + FAKE_MODEL_ANSWER + ' Спасибо!'
        result = analyze_document('Записка', 'текст', client=FakeClient(answer))
        self.assertEqual(result['keywords'], ['проект', 'дом', 'записка'])

    def test_garbage_answer_raises(self):
        with self.assertRaises(AIServiceError):
            analyze_document('Записка', 'текст', client=FakeClient('не JSON вообще'))

    def test_prompt_contains_document_text(self):
        client = FakeClient()
        analyze_document('Записка', 'УНИКАЛЬНЫЙ_ТЕКСТ', client=client)
        self.assertIn('УНИКАЛЬНЫЙ_ТЕКСТ', client.prompts[0])


class OllamaClientTests(TestCase):
    def test_unreachable_server_raises_service_error(self):
        client = OllamaClient(base_url='http://127.0.0.1:1', timeout=1)
        with self.assertRaises(AIServiceError):
            client.generate('привет')


class IfcExtractionTests(TestCase):
    def test_ifc_summary_counts_entities(self):
        ifc = (
            b"ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('ViewDefinition'),'2;1');\nENDSEC;\n"
            b"DATA;\n#1=IFCWALL('a',$,$);\n#2=IFCWALL('b',$,$);\n#3=IFCDOOR('c',$,$);\n"
            b"ENDSEC;\nEND-ISO-10303-21;\n"
        )
        text = _extract_ifc(ifc)
        self.assertIn('IFCWALL: 2', text)
        self.assertIn('IFCDOOR: 1', text)
        self.assertIn('ViewDefinition', text)


@override_settings(MEDIA_ROOT='/tmp/build_doc_test_media')
class AnalyzeEndpointTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='ivan', email='ivan@example.com', password='pass-12345')
        self.client_api = APIClient()
        self.client_api.force_authenticate(self.user)

    def _make_file(self, name, content):
        return UserFile.objects.create(
            owner=self.user, title=name,
            file=SimpleUploadedFile(name, content),
        )

    def test_txt_file_is_analyzed(self):
        f = self._make_file('zapiska.txt', 'Пояснительная записка'.encode('utf-8'))
        with mock.patch('files.ai_views.get_ai_client', return_value=FakeClient()):
            response = self.client_api.post(f'/api/files/ai/analyze/{f.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['summary'], 'Пояснительная записка к проекту жилого дома.')
        self.assertNotIn('suggested_stage', response.data)
        self.assertEqual(response.data['file_id'], f.id)

    def test_unsupported_file_returns_422(self):
        f = self._make_file('plan.dwg', b'\x00\x01binary')
        response = self.client_api.post(f'/api/files/ai/analyze/{f.id}/')
        self.assertEqual(response.status_code, 422)

    def test_ollama_down_returns_503(self):
        f = self._make_file('zapiska2.txt', 'текст'.encode('utf-8'))

        class Broken(FakeClient):
            def generate(self, *a, **kw):
                raise AIServiceError('нет связи')

        with mock.patch('files.ai_views.get_ai_client', return_value=Broken()):
            response = self.client_api.post(f'/api/files/ai/analyze/{f.id}/')
        self.assertEqual(response.status_code, 503)

    def test_missing_file_returns_404(self):
        response = self.client_api.post('/api/files/ai/analyze/999999/')
        self.assertEqual(response.status_code, 404)

    def test_requires_authentication(self):
        response = APIClient().post('/api/files/ai/analyze/1/')
        self.assertIn(response.status_code, (401, 403))


class AiStatusTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='st', email='st@example.com', password='pass-12345')
        self.api = APIClient()
        self.api.force_authenticate(self.user)

    def test_status_reports_unavailable_when_ollama_is_down(self):
        with mock.patch('files.ai_views.get_ai_client') as cls:
            cls.return_value.is_available.return_value = False
            cls.return_value.model = 'qwen2.5:7b'
            cls.return_value.base_url = 'http://localhost:11434'
            response = self.api.get('/api/files/ai/status/')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['available'])
        self.assertEqual(response.data['model'], 'qwen2.5:7b')


class OllamaCloudTests(TestCase):
    """Облачный режим: запрос уходит с ключом в заголовке Authorization."""

    def _fake_response(self):
        body = json.dumps({'response': '{"summary": "ok"}'}).encode('utf-8')
        response = mock.MagicMock()
        response.read.return_value = body
        response.__enter__.return_value = response
        return response

    def test_api_key_is_sent_as_bearer_header(self):
        client = OllamaClient(base_url='https://ollama.com', model='m', api_key='secret-key')
        with mock.patch('urllib.request.urlopen', return_value=self._fake_response()) as urlopen:
            client.generate('привет')
        request = urlopen.call_args[0][0]
        self.assertEqual(request.full_url, 'https://ollama.com/api/generate')
        self.assertEqual(request.get_header('Authorization'), 'Bearer secret-key')

    def test_no_auth_header_without_key(self):
        client = OllamaClient(base_url='http://localhost:11434', model='m', api_key='')
        with mock.patch('urllib.request.urlopen', return_value=self._fake_response()) as urlopen:
            client.generate('привет')
        request = urlopen.call_args[0][0]
        self.assertFalse(request.has_header('Authorization'))

    def test_bad_key_gives_clear_error(self):
        import urllib.error
        err = urllib.error.HTTPError('https://ollama.com/api/generate', 401, 'Unauthorized', {}, None)
        client = OllamaClient(base_url='https://ollama.com', model='m', api_key='bad')
        with mock.patch('urllib.request.urlopen', side_effect=err):
            with self.assertRaises(AIServiceError) as ctx:
                client.generate('привет')
        self.assertIn('ключ', str(ctx.exception))

    def test_status_with_key_does_not_probe_network(self):
        client = OllamaClient(base_url='https://ollama.com', model='m', api_key='k')
        with mock.patch('urllib.request.urlopen') as urlopen:
            self.assertTrue(client.is_available())
        urlopen.assert_not_called()


class OllamaErrorMessageTests(TestCase):
    def test_404_mentions_model_and_server(self):
        import io
        import urllib.error
        body = io.BytesIO(b'{"error":"model not found"}')
        err = urllib.error.HTTPError('https://ollama.com/api/generate', 404, 'Not Found', {}, body)
        client = OllamaClient(base_url='https://ollama.com', model='bad:model', api_key='k')
        with mock.patch('urllib.request.urlopen', side_effect=err):
            with self.assertRaises(AIServiceError) as ctx:
                client.generate('привет')
        message = str(ctx.exception)
        self.assertIn('bad:model', message)
        self.assertIn('https://ollama.com', message)
        self.assertIn('model not found', message)


class EnvParsingTests(TestCase):
    def test_quotes_and_spaces_are_stripped(self):
        import os
        from . import ai
        with mock.patch.dict(os.environ, {'OLLAMA_BASE_URL': '"https://ollama.com"  ',
                                          'OLLAMA_MODEL': ' "gemma4:31b" '}):
            self.assertEqual(ai._env('OLLAMA_BASE_URL'), 'https://ollama.com')
            self.assertEqual(ai._env('OLLAMA_MODEL'), 'gemma4:31b')

    def test_bad_scheme_gives_clear_error(self):
        with self.assertRaises(AIServiceError) as ctx:
            OllamaClient(base_url='ollama.com', model='m', api_key='k')
        self.assertIn('http://', str(ctx.exception))


class OpenRouterClientTests(TestCase):
    def _fake_response(self, content):
        body = json.dumps({'choices': [{'message': {'content': content}}]}).encode('utf-8')
        response = mock.MagicMock()
        response.read.return_value = body
        response.__enter__.return_value = response
        return response

    def test_request_goes_to_openrouter_with_key(self):
        client = OpenRouterClient(model='qwen/qwen3.8-27b:free', api_key='or-key')
        with mock.patch('urllib.request.urlopen', return_value=self._fake_response('{"summary": "x"}')) as urlopen:
            answer = client.generate('привет', system='sys')
        request = urlopen.call_args[0][0]
        self.assertEqual(request.full_url, 'https://openrouter.ai/api/v1/chat/completions')
        self.assertEqual(request.get_header('Authorization'), 'Bearer or-key')
        sent = json.loads(request.data.decode('utf-8'))
        self.assertEqual(sent['model'], 'qwen/qwen3.8-27b:free')
        self.assertEqual(sent['messages'][0]['role'], 'system')
        self.assertEqual(answer, '{"summary": "x"}')

    def test_402_mentions_credits(self):
        import io
        import urllib.error
        err = urllib.error.HTTPError('https://openrouter.ai', 402, 'Payment', {}, io.BytesIO(b'{}'))
        client = OpenRouterClient(model='m', api_key='k')
        with mock.patch('urllib.request.urlopen', side_effect=err):
            with self.assertRaises(AIServiceError) as ctx:
                client.generate('x')
        self.assertIn('кредит', str(ctx.exception))

    def test_is_available_depends_on_key(self):
        self.assertTrue(OpenRouterClient(api_key='k').is_available())
        self.assertFalse(OpenRouterClient(api_key='').is_available())


class ProviderSelectionTests(TestCase):
    def test_default_provider_is_ollama(self):
        from . import ai
        with mock.patch.object(ai, 'AI_PROVIDER', 'ollama'):
            self.assertIsInstance(ai.get_ai_client(), OllamaClient)

    def test_openrouter_provider_selected(self):
        from . import ai
        with mock.patch.object(ai, 'AI_PROVIDER', 'openrouter'):
            self.assertIsInstance(ai.get_ai_client(), OpenRouterClient)


class YandexAIClientTests(TestCase):
    def _fake_response(self, content):
        body = json.dumps({'choices': [{'message': {'content': content}}]}).encode('utf-8')
        response = mock.MagicMock()
        response.read.return_value = body
        response.__enter__.return_value = response
        return response

    def test_model_uri_and_endpoint(self):
        client = YandexAIClient(model='qwen3-235b-a22b-fp8/latest', api_key='ya-key', folder_id='b1gfolder')
        self.assertEqual(client.model, 'gpt://b1gfolder/qwen3-235b-a22b-fp8/latest')
        self.assertTrue(client.is_available())
        with mock.patch('urllib.request.urlopen', return_value=self._fake_response('ok')) as urlopen:
            answer = client.generate('привет')
        request = urlopen.call_args[0][0]
        self.assertEqual(request.full_url, 'https://ai.api.cloud.yandex.net/v1/chat/completions')
        self.assertEqual(request.get_header('Authorization'), 'Bearer ya-key')
        sent = json.loads(request.data.decode('utf-8'))
        self.assertEqual(sent['model'], 'gpt://b1gfolder/qwen3-235b-a22b-fp8/latest')
        self.assertEqual(answer, 'ok')

    def test_full_uri_is_kept(self):
        client = YandexAIClient(model='gpt://f1/qwen3-235b-a22b-fp8/latest', api_key='k', folder_id='f1')
        self.assertEqual(client.model, 'gpt://f1/qwen3-235b-a22b-fp8/latest')

    def test_missing_folder_is_not_available(self):
        self.assertFalse(YandexAIClient(api_key='k', folder_id='').is_available())

    def test_yandex_provider_selected(self):
        from . import ai
        with mock.patch.object(ai, 'AI_PROVIDER', 'yandex'):
            self.assertIsInstance(ai.get_ai_client(), YandexAIClient)


PROJECT_ANSWER = json.dumps({
    'overview': 'Жилой дом на 5 этажей.',
    'documents': [{'title': 'Записка', 'purpose': 'Описывает проектные решения'}, 'Смета'],
    'stages_covered': ['Проектирование'],
    'missing_documents': ['Акт освидетельствования скрытых работ'],
    'notes': [],
})


@override_settings(MEDIA_ROOT='/tmp/build_doc_test_media')
class ProjectSummaryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='pm', email='pm@example.com', password='pass-12345')
        self.project = Project.objects.create(owner=self.user, name='Дом на Ленина')
        self.file1 = UserFile.objects.create(
            owner=self.user, title='Пояснительная записка', stage='design',
            file=SimpleUploadedFile('zap.txt', 'Записка о доме'.encode('utf-8')))
        self.file2 = UserFile.objects.create(
            owner=self.user, title='Чертёж.dwg', stage='design',
            file=SimpleUploadedFile('plan.dwg', b'\x00binary'))
        ProjectFile.objects.create(project=self.project, file=self.file1)
        ProjectFile.objects.create(project=self.project, file=self.file2)
        self.api = APIClient()
        self.api.force_authenticate(self.user)

    def test_summary_contains_documents_and_excerpts(self):
        client = FakeClient(PROJECT_ANSWER)
        result = summarize_project(self.project, client=client)
        prompt = client.prompts[0]
        self.assertIn('Пояснительная записка', prompt)
        self.assertIn('Чертёж.dwg', prompt)
        self.assertIn('Записка о доме', prompt)
        self.assertEqual(result['overview'], 'Жилой дом на 5 этажей.')
        self.assertEqual(result['documents'][0]['purpose'], 'Описывает проектные решения')
        self.assertEqual(result['documents'][1], {'title': 'Смета', 'purpose': ''})
        self.assertEqual(result['files_count'], 2)
        self.assertEqual(result['files_with_text'], 1)

    def test_endpoint_returns_summary(self):
        with mock.patch('files.ai_views.get_ai_client', return_value=FakeClient(PROJECT_ANSWER)):
            response = self.api.post(f'/api/files/projects/{self.project.id}/ai_summary/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['project_name'], 'Дом на Ленина')

    def test_empty_project_returns_422(self):
        empty = Project.objects.create(owner=self.user, name='Пустой')
        response = self.api.post(f'/api/files/projects/{empty.id}/ai_summary/')
        self.assertEqual(response.status_code, 422)

    def test_other_users_project_returns_404(self):
        other = User.objects.create_user(username='x', email='x@example.com', password='pass-12345')
        foreign = Project.objects.create(owner=other, name='Чужой')
        response = self.api.post(f'/api/files/projects/{foreign.id}/ai_summary/')
        self.assertEqual(response.status_code, 404)


class QaChunkingTests(TestCase):
    def test_long_text_is_split_with_overlap(self):
        from .ai_qa import split_into_chunks
        text = ' '.join(f'слово{i}' for i in range(1000))
        chunks = split_into_chunks(text, size=300, overlap=50)
        self.assertGreater(len(chunks), 3)
        self.assertTrue(all(len(c) <= 300 for c in chunks))

    def test_short_text_is_one_chunk(self):
        from .ai_qa import split_into_chunks
        self.assertEqual(split_into_chunks('коротко'), ['коротко'])
        self.assertEqual(split_into_chunks('   '), [])

    def test_retrieval_prefers_relevant_chunk(self):
        from .ai_qa import Chunk, retrieve
        chunks = [
            Chunk(1, 'Смета', 0, 'Стоимость работ по гидроизоляции фундамента составляет 1200000 рублей.'),
            Chunk(2, 'Записка', 0, 'Здание имеет пять этажей и плоскую кровлю.'),
        ]
        found = retrieve(chunks, 'Какая стоимость гидроизоляции?')
        self.assertEqual(found[0].file_id, 1)
        self.assertEqual(retrieve(chunks, 'про космодром'), [])


@override_settings(MEDIA_ROOT='/tmp/build_doc_test_media')
class QaEndpointTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='qa', email='qa@example.com', password='pass-12345')
        self.project = Project.objects.create(owner=self.user, name='Объект Б')
        self.doc = UserFile.objects.create(
            owner=self.user, title='Смета на фундамент', stage='design',
            file=SimpleUploadedFile('smeta.txt', 'Гидроизоляция фундамента: 1200000 рублей.'.encode('utf-8')))
        ProjectFile.objects.create(project=self.project, file=self.doc)
        self.api = APIClient()
        self.api.force_authenticate(self.user)

    def test_answer_with_sources(self):
        client = FakeClient('Гидроизоляция стоит 1 200 000 рублей [1].')
        with mock.patch('files.ai_views.get_ai_client', return_value=client):
            response = self.api.post(f'/api/files/projects/{self.project.id}/ai_ask/',
                                     {'question': 'Сколько стоит гидроизоляция фундамента?'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIn('1 200 000', response.data['answer'])
        self.assertEqual(response.data['sources'][0]['title'], 'Смета на фундамент')
        self.assertIn('Гидроизоляция фундамента', client.prompts[0])

    def test_no_match_skips_model(self):
        client = FakeClient('не должно вызываться')
        with mock.patch('files.ai_views.get_ai_client', return_value=client):
            response = self.api.post(f'/api/files/projects/{self.project.id}/ai_ask/',
                                     {'question': 'Где находится космодром?'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(client.prompts, [])
        self.assertEqual(response.data['sources'], [])

    def test_empty_question_is_400(self):
        response = self.api.post(f'/api/files/projects/{self.project.id}/ai_ask/', {'question': '  '}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_file_level_question(self):
        client = FakeClient('Смета на 1200000 рублей [1].')
        with mock.patch('files.ai_views.get_ai_client', return_value=client):
            response = self.api.post(f'/api/files/ai/ask/{self.doc.id}/',
                                     {'question': 'Сколько стоит фундамент?'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['file_id'], self.doc.id)

    def test_foreign_project_is_404(self):
        other = User.objects.create_user(username='oth', email='oth@example.com', password='pass-12345')
        foreign = Project.objects.create(owner=other, name='Чужой')
        response = self.api.post(f'/api/files/projects/{foreign.id}/ai_ask/', {'question': 'вопрос'}, format='json')
        self.assertEqual(response.status_code, 404)


class MissingDocumentsFilterTests(TestCase):
    def test_generic_phrases_are_dropped(self):
        from .ai import clean_missing_documents
        raw = [
            'Не указаны конкретные документы, необходимые для полноты проекта',
            'Документация не полная',
            'Акт освидетельствования скрытых работ',
            'Журнал бетонных работ',
            'ок',
        ]
        self.assertEqual(
            clean_missing_documents(raw),
            ['Акт освидетельствования скрытых работ', 'Журнал бетонных работ'],
        )

    def test_empty_value(self):
        from .ai import clean_missing_documents
        self.assertEqual(clean_missing_documents(None), [])
        self.assertEqual(clean_missing_documents([]), [])


class StructuredAnswerTests(TestCase):
    def test_document_analysis_returns_new_fields(self):
        answer = json.dumps({
            'summary': 'Акт скрытых работ.',
            'doc_type': 'акт',
            'key_facts': [{'label': 'Дата', 'value': '10.11.2026'}, 'Вид работ: армирование'],
            'participants': ['Иванов А. С., прораб', 'Иванов А. С., прораб'],
            'action_items': [],
            'keywords': ['акт', 'арматура'],
        })
        result = analyze_document('Акт', 'текст', client=FakeClient(answer))
        self.assertEqual(result['doc_type'], 'акт')
        self.assertEqual(result['key_facts'][0], {'label': 'Дата', 'value': '10.11.2026'})
        self.assertEqual(result['key_facts'][1], {'label': '', 'value': 'Вид работ: армирование'})
        self.assertEqual(result['participants'], ['Иванов А. С., прораб'])
        self.assertEqual(result['action_items'], [])

    @override_settings(MEDIA_ROOT='/tmp/build_doc_test_media')
    def test_project_summary_returns_new_fields(self):
        answer = json.dumps({
            'overview': 'Дом.', 'current_status': 'Фундамент армирован.',
            'key_facts': [{'label': 'Этажность', 'value': '5', 'source': 'Записка'}],
            'deadlines': [{'what': 'Заключение экспертизы', 'when': 'до 20.11.2027'}],
            'participants': ['Заказчик ООО «Ромашка»'],
            'documents': [], 'stages_covered': ['Проектирование'], 'missing_documents': [],
            'open_issues': ['Класс бетона в записке и смете разный'],
            'next_steps': ['Передать акт на подпись'],
        })
        user = User.objects.create_user(username='sumfields', email='sf@example.com', password='pass-12345')
        project = Project.objects.create(owner=user, name='Тест')
        f = UserFile.objects.create(owner=user, title='Записка', stage='design',
                                    file=SimpleUploadedFile('z.txt', 'Пять этажей.'.encode('utf-8')))
        ProjectFile.objects.create(project=project, file=f)
        result = summarize_project(project, client=FakeClient(answer))
        self.assertEqual(result['current_status'], 'Фундамент армирован.')
        self.assertEqual(result['key_facts'][0]['source'], 'Записка')
        self.assertEqual(result['deadlines'][0], {'what': 'Заключение экспертизы', 'when': 'до 20.11.2027'})
        self.assertEqual(result['open_issues'], ['Класс бетона в записке и смете разный'])
        self.assertEqual(result['next_steps'], ['Передать акт на подпись'])
        self.assertNotIn('notes', result)
