from django.urls import path

from .views import get_voice_manifest

urlpatterns = [
    path('manifest/', get_voice_manifest, name='voice-manifest'),
]
