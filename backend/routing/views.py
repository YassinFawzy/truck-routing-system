from django.http import JsonResponse


def health(request):
    """Liveness probe used by the frontend and the hosting platform."""
    return JsonResponse({'status': 'ok', 'service': 'truck-routing-backend'})
