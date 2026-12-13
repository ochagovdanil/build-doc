from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .ai import AIServiceError, analyze_document, extract_text, get_ai_client, summarize_project
from .ai_qa import answer_question
from .models import Project, UserFile


class FileAiAnalysisView(APIView):
    """POST /api/files/ai/analyze/<pk>/ — краткое содержание и предложение этапа через Ollama."""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            user_file = UserFile.objects.get(pk=pk)
        except UserFile.DoesNotExist:
            return Response({'error': 'Файл не найден'}, status=status.HTTP_404_NOT_FOUND)

        text = extract_text(user_file)
        if not text:
            return Response(
                {'error': 'Из этого файла не удалось извлечь текст. Поддерживаются TXT, PDF, DOCX и IFC.'},
                status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            )

        try:
            result = analyze_document(user_file.title, text, client=get_ai_client())
        except AIServiceError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        return Response({'file_id': user_file.id, **result})


class AiStatusView(APIView):
    """GET /api/files/ai/status/ — доступна ли Ollama и какая модель используется."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        client = get_ai_client()
        return Response({
            'available': client.is_available(),
            'model': client.model,
            'base_url': client.base_url,
        })


class ProjectAiSummaryView(APIView):
    """POST /api/files/projects/<id>/ai_summary/ — саммари проекта по всем его документам."""
    permission_classes = [IsAuthenticated]

    def post(self, request, project_id):
        try:
            project = Project.objects.get(pk=project_id, owner=request.user)
        except Project.DoesNotExist:
            return Response({'error': 'Проект не найден'}, status=status.HTTP_404_NOT_FOUND)

        try:
            result = summarize_project(project, client=get_ai_client())
        except AIServiceError as exc:
            code = status.HTTP_422_UNPROCESSABLE_ENTITY if 'нет документов' in str(exc) else status.HTTP_503_SERVICE_UNAVAILABLE
            return Response({'error': str(exc)}, status=code)

        return Response(result)


class ProjectAiAskView(APIView):
    """POST /api/files/projects/<id>/ai_ask/ {"question": "..."} — ответ по документам проекта."""
    permission_classes = [IsAuthenticated]

    def post(self, request, project_id):
        try:
            project = Project.objects.get(pk=project_id, owner=request.user)
        except Project.DoesNotExist:
            return Response({'error': 'Проект не найден'}, status=status.HTTP_404_NOT_FOUND)

        files = [pf.file for pf in project.project_files.select_related('file')]
        if not files:
            return Response({'error': 'В проекте нет документов.'}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)

        try:
            result = answer_question(files, request.data.get('question', ''), client=get_ai_client())
        except AIServiceError as exc:
            code = status.HTTP_400_BAD_REQUEST if 'Вопрос не задан' in str(exc) else status.HTTP_503_SERVICE_UNAVAILABLE
            return Response({'error': str(exc)}, status=code)

        return Response({'project_id': project.id, **result})


class FileAiAskView(APIView):
    """POST /api/files/ai/ask/<pk>/ {"question": "..."} — ответ по одному документу."""
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        try:
            user_file = UserFile.objects.get(pk=pk)
        except UserFile.DoesNotExist:
            return Response({'error': 'Файл не найден'}, status=status.HTTP_404_NOT_FOUND)

        try:
            result = answer_question([user_file], request.data.get('question', ''), client=get_ai_client())
        except AIServiceError as exc:
            code = status.HTTP_400_BAD_REQUEST if 'Вопрос не задан' in str(exc) else status.HTTP_503_SERVICE_UNAVAILABLE
            return Response({'error': str(exc)}, status=code)

        return Response({'file_id': user_file.id, **result})
