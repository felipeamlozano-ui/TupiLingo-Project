"""Views read-only para entrega do manifesto do voice pack RC2."""

import logging

from rest_framework import status
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
    throttle_classes,
)
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle

from .manifest_schema import load_active_manifest

logger = logging.getLogger(__name__)


class VoiceManifestAnonThrottle(AnonRateThrottle):
    """Throttle explícito e autocontido para endpoint público read-only."""

    rate = '60/min'

    def get_rate(self):
        return self.rate


@api_view(['GET'])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([VoiceManifestAnonThrottle])
def get_voice_manifest(request):
    """Retorna o manifesto ativo validado para download do modelo de voz RC2."""
    try:
        manifest = load_active_manifest()
    except (OSError, ValueError) as exc:
        logger.error("Falha ao carregar manifesto de voz ativo: %s", exc)
        return Response(
            {"detail": "Manifesto de voz indisponível."},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    response = Response(manifest, status=status.HTTP_200_OK)
    response['Cache-Control'] = 'public, max-age=300'
    return response
