from django.http import JsonResponse


def not_found(request, exception=None):
    return JsonResponse({"detail": "Not found."}, status=404)


def server_error(request):
    # Details go to the log (django.request), never to the client.
    return JsonResponse({"detail": "Internal server error."}, status=500)