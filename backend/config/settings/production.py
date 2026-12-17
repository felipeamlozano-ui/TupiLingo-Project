"""
Production settings

NOTA DOCKER: SECURE_SSL_REDIRECT está desativado propositalmente.
O TLS é terminado no Nginx (proxy reverso), que se comunica com o Gunicorn
via HTTP interno. Reativar isso causaria redirect loops infinitos.
"""
from django.core.exceptions import ImproperlyConfigured
from .base import *

DEBUG = config('DEBUG', default=False, cast=bool)

_INSECURE_SECRET_KEYS = {
    '',
    'django-insecure-tupilingo-dev-key-change-in-prod-2026',
}
_INSECURE_JWT_SECRETS = {
    '',
    'super_secret_jwt_tupilingo_key_2026_dev',
}

SECRET_KEY = config('SECRET_KEY', default='').strip()
if SECRET_KEY in _INSECURE_SECRET_KEYS or SECRET_KEY.startswith('django-insecure-'):
    raise ImproperlyConfigured(
        'SECRET_KEY must be set to a secure non-default value in production.'
    )

SUPABASE_JWT_SECRET = config('SUPABASE_JWT_SECRET', default='').strip()
if SUPABASE_JWT_SECRET in _INSECURE_JWT_SECRETS:
    raise ImproperlyConfigured(
        'SUPABASE_JWT_SECRET must be set to a secure non-default value in production.'
    )

import re

# Hosts permitidos em produção: aceita domínios configurados no .env
_allowed_hosts_raw = config('ALLOWED_HOSTS', default='')
if _allowed_hosts_raw == '*':
    ALLOWED_HOSTS = ['127.0.0.1', 'localhost']
else:
    ALLOWED_HOSTS = [s.strip() for s in _allowed_hosts_raw.split(',') if s.strip()]

# Garante que 127.0.0.1, localhost e tupilingo-backend.vercel.app estejam presentes sem wildcards amplos
for _h in ('127.0.0.1', 'localhost', 'tupilingo-backend.vercel.app'):
    if _h not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(_h)

for _vercel_env_host in (os.environ.get('VERCEL_URL', ''), os.environ.get('VERCEL_PROJECT_PRODUCTION_URL', '')):
    _clean_vh = _vercel_env_host.replace('https://', '').replace('http://', '').strip('/')
    if _clean_vh and _clean_vh not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(_clean_vh)

# Adiciona host específico de Cloudflare Tunnel apenas se configurado explicitamente no ambiente
CLOUDFLARE_TUNNEL_DOMAIN = config('CLOUDFLARE_TUNNEL_DOMAIN', default='').strip()
if CLOUDFLARE_TUNNEL_DOMAIN:
    cf_host = CLOUDFLARE_TUNNEL_DOMAIN.replace('https://', '').replace('http://', '').strip('/')
    if cf_host and cf_host not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(cf_host)

# Informa ao Django que está atrás de proxy reverso / túnel com terminação TLS
# O Cloudflared envia o cabeçalho 'X-Forwarded-Proto: https'
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# Origens confiáveis para validação CSRF
CSRF_TRUSTED_ORIGINS = config(
    'CSRF_TRUSTED_ORIGINS',
    default='',
    cast=lambda v: [s.strip() for s in v.split(',') if s.strip()],
)
if 'https://felipeamlozano-ui.github.io' not in CSRF_TRUSTED_ORIGINS:
    CSRF_TRUSTED_ORIGINS.append('https://felipeamlozano-ui.github.io')
if 'https://tupilingo-backend.vercel.app' not in CSRF_TRUSTED_ORIGINS:
    CSRF_TRUSTED_ORIGINS.append('https://tupilingo-backend.vercel.app')
for _vercel_env_host in (os.environ.get('VERCEL_URL', ''), os.environ.get('VERCEL_PROJECT_PRODUCTION_URL', '')):
    _clean_vh = _vercel_env_host.replace('https://', '').replace('http://', '').strip('/')
    if _clean_vh:
        _vercel_origin = f'https://{_clean_vh}'
        if _vercel_origin not in CSRF_TRUSTED_ORIGINS:
            CSRF_TRUSTED_ORIGINS.append(_vercel_origin)
if CLOUDFLARE_TUNNEL_DOMAIN:
    cf_origin = f"https://{CLOUDFLARE_TUNNEL_DOMAIN.replace('https://', '').replace('http://', '').strip('/')}"
    if cf_origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(cf_origin)

# CORS estrito para produção (sem wildcards de localhost, vercel.app genérico ou github.io genérico)
CORS_ALLOWED_ORIGINS = [
    o for o in globals().get('CORS_ALLOWED_ORIGINS', [])
    if not o.startswith('http://localhost') and not o.startswith('https://localhost')
]
CORS_ALLOWED_ORIGIN_REGEXES = [
    r'^https:\/\/felipeamlozano-ui\.github\.io$',
    r'^https:\/\/tupilingo-backend\.vercel\.app$',
]
for _vercel_env_host in (os.environ.get('VERCEL_URL', ''), os.environ.get('VERCEL_PROJECT_PRODUCTION_URL', '')):
    _clean_vh = _vercel_env_host.replace('https://', '').replace('http://', '').strip('/')
    if _clean_vh:
        CORS_ALLOWED_ORIGIN_REGEXES.append(rf'^https:\/\/{re.escape(_clean_vh)}$')
if CLOUDFLARE_TUNNEL_DOMAIN:
    cf_clean = CLOUDFLARE_TUNNEL_DOMAIN.replace('https://', '').replace('http://', '').strip('/')
    if cf_clean:
        CORS_ALLOWED_ORIGIN_REGEXES.append(rf'^https:\/\/{re.escape(cf_clean)}$')

# Headers de Segurança HTTP — SETTINGS-005
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
# SECURE_SSL_REDIRECT = True  # Desativado: TLS é terminado no túnel/Nginx, não no Django
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True

LOGGING['loggers']['nivelamento']['level'] = 'INFO'
LOGGING['loggers']['users.views']['level'] = 'INFO'

