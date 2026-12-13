from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .ai import AIServiceError, analyze_document, extract_text, get_ai_client
from .models import UserFile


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
