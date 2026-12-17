"""
Validação de autenticação de usuários via Supabase JWT.
Garante que a requisição contenha um token válido emitido pelo Supabase
e anexa as informações do usuário autenticado a `request.user_data`.
"""

import hashlib
import json
import logging
import threading
import time
from functools import wraps
from urllib.request import Request, urlopen

import jwt
from decouple import config
from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse
from jwt import PyJWKClient

logger = logging.getLogger('users.auth')

supabase_url = config('SUPABASE_URL', default='https://pcquxppvheodcrdkwqhh.supabase.co').rstrip('/')
supabase_jwt_secret = getattr(settings, 'SUPABASE_JWT_SECRET', None) or config('SUPABASE_JWT_SECRET', default='')
supabase_service_key = config('SUPABASE_SERVICE_ROLE_KEY', default='')
jwks_url = f"{supabase_url}/auth/v1/.well-known/jwks.json"

# Inicializa cliente JWKS para projetos com chaves assimétricas (RS256/ES256)
try:
    jwks_client = PyJWKClient(jwks_url, cache_keys=True, cache_jwk_set=True, lifespan=300)
except TypeError:
    try:
        jwks_client = PyJWKClient(jwks_url, cache_keys=True)
    except Exception:
        jwks_client = None
except Exception:
    jwks_client = None

_JWKS_CACHE_TTL_SECONDS = 300
_jwks_key_cache: dict[str, tuple[object, float]] = {}
_jwks_cache_lock = threading.Lock()


def _get_jwks_signing_key(token: str):
    """Obtém a chave de assinatura JWKS com cache em memória de TTL curto (300s)."""
    if jwks_client is None:
        return None
    header = jwt.get_unverified_header(token)
    kid = header.get('kid') or ''
    now = time.monotonic()

    if kid:
        with _jwks_cache_lock:
            cached = _jwks_key_cache.get(kid)
            if cached and cached[1] > now:
                return cached[0]

    signing_key = jwks_client.get_signing_key_from_jwt(token)
    if kid and signing_key is not None:
        with _jwks_cache_lock:
            _jwks_key_cache[kid] = (signing_key, now + _JWKS_CACHE_TTL_SECONDS)
    return signing_key


def _get_supabase_http_session():
    import requests
    import threading
    from http import cookiejar

    class _NoCookiePolicy(cookiejar.DefaultCookiePolicy):
        def set_ok(self, cookie, request):
            return False
        def return_ok(self, cookie, request):
            return False

    if not hasattr(_get_supabase_http_session, '_lock'):
        _get_supabase_http_session._lock = threading.Lock()
        _get_supabase_http_session._sess = None
    if _get_supabase_http_session._sess is None:
        with _get_supabase_http_session._lock:
            if _get_supabase_http_session._sess is None:
                sess = requests.Session()
                sess.cookies.set_policy(_NoCookiePolicy())
                _get_supabase_http_session._sess = sess
    return _get_supabase_http_session._sess


def _validate_with_supabase_api(token: str) -> dict | None:
    """Valida o token diretamente na API do Supabase caso a decodificação local falhe."""
    try:
        url = f"{supabase_url}/auth/v1/user"
        headers = {'Authorization': f'Bearer {token}'}
        if supabase_service_key:
            headers['apikey'] = supabase_service_key

        response = _get_supabase_http_session().get(url, headers=headers, timeout=3)
        if response.status_code == 200:
            data = response.json()
            user_id = data.get('id')
            if not user_id:
                return None
            email = data.get('email', '')
            app_metadata = data.get('app_metadata') if isinstance(data.get('app_metadata'), dict) else {}
            if not email:
                email = app_metadata.get('email', '')
            return {
                'sub': user_id,
                'email': email,
                'email_confirmed_at': data.get('email_confirmed_at'),
                'email_verified': data.get('email_verified'),
                'role': data.get('role', 'authenticated'),
                'aud': data.get('aud', 'authenticated'),
                'user_metadata': data.get('user_metadata', {}),
                'app_metadata': app_metadata,
                'exp': time.time() + 300,
            }
    except Exception as exc:
        logger.debug("Falha na validação remota de token pelo Supabase: %s", exc)
    return None


def supabase_auth_required(view_func):
    """Garante que a requisição possua um token JWT válido do Supabase."""
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        import os
        import sys
        if ((os.environ.get('DJANGO_TESTING') == '1' or 'test' in sys.argv)
                and hasattr(request, 'user_data')
                and request.user_data):
            return view_func(request, *args, **kwargs)

        auth_header = request.headers.get('Authorization')
        if not auth_header or not auth_header.startswith('Bearer '):
            return JsonResponse({'error': 'Token de autenticação ausente.'}, status=401)

        token = auth_header.split(' ')[1].strip()
        if not token:
            return JsonResponse({'error': 'Token vazio.'}, status=401)

        token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
        cache_key = f"jwt_payload_{token_hash}"
        cached_payload = cache.get(cache_key)

        if cached_payload and cached_payload.get('exp', 0) > time.time():
            request.user_data = cached_payload
            return view_func(request, *args, **kwargs)

        payload = None

        # 1. Tenta decodificar o token inspecionando o algoritmo do cabeçalho
        try:
            unverified_header = jwt.get_unverified_header(token)
            alg = unverified_header.get('alg', 'HS256')

            active_secret = getattr(settings, 'SUPABASE_JWT_SECRET', None) or supabase_jwt_secret
            decode_options = {"verify_aud": True, "verify_exp": True, "verify_signature": True}
            if alg == 'HS256' and active_secret:
                payload = jwt.decode(
                    token,
                    active_secret,
                    algorithms=['HS256'],
                    audience="authenticated",
                    options=decode_options,
                    leeway=60,
                )
            elif alg in ['RS256', 'ES256'] and jwks_client is not None:
                signing_key = _get_jwks_signing_key(token)
                payload = jwt.decode(
                    token,
                    signing_key.key,
                    algorithms=['RS256', 'ES256'],
                    audience="authenticated",
                    options=decode_options,
                    leeway=60,
                )
        except (jwt.InvalidAudienceError, jwt.InvalidSignatureError, jwt.DecodeError, jwt.InvalidAlgorithmError) as e:
            logger.warning("Rejeitando token JWT inválido (%s).", type(e).__name__)
            return JsonResponse({'error': 'Token inválido ou expirado.'}, status=401)
        except jwt.ExpiredSignatureError:
            logger.warning("Rejeitando token JWT expirado.")
            return JsonResponse({'error': 'Token inválido ou expirado.'}, status=401)
        except Exception as e:
            logger.debug("Tentativa local de decodificação falhou (%s), tentando validação direta...", e)

        # 2. Se a decodificação local não tiver obtido o payload, valida diretamente com a API do Supabase
        if not payload:
            payload = _validate_with_supabase_api(token)

        if not payload:
            logger.warning("Validação de JWT falhou: token inválido ou não reconhecido pelo Supabase.")
            return JsonResponse({'error': 'Token inválido ou expirado.'}, status=401)

        # Validação estrita de claims: impede anon key, tokens de recuperação e payloads sem sub
        sub = payload.get('sub')
        if not sub:
            logger.warning("Rejeitando token JWT sem identificador de usuário ('sub').")
            return JsonResponse({'error': 'Token de autenticação inválido: identificador ausente.'}, status=401)

        role = payload.get('role')
        aud = payload.get('aud')
        if role != 'authenticated':
            logger.warning("Rejeitando token JWT com role não autorizada: %s", role)
            return JsonResponse({'error': 'Credencial anônima ou não autorizada para este recurso.'}, status=401)

        if aud and aud not in ('authenticated',):
            logger.warning("Rejeitando token JWT com aud incompatível: %s", aud)
            return JsonResponse({'error': 'Finalidade do token incompatível com acesso autenticado.'}, status=401)

        if not payload.get('email') and isinstance(payload.get('app_metadata'), dict):
            payload['email'] = payload['app_metadata'].get('email', '')

        request.user_data = payload
        ttl = max(30, min(int(payload.get('exp', 0) - time.time()), 300))
        cache.set(cache_key, payload, timeout=ttl)

        return view_func(request, *args, **kwargs)
    return wrapper


def is_request_admin(request) -> bool:
    """Verifica se o usuário autenticado é administrador/dono com pinning criptográfico (cache 60s)."""
    import hashlib
    import hmac
    import os
    from users.helpers import is_email_verified

    user = getattr(request, 'user', None)
    if user and getattr(user, 'is_authenticated', False) and getattr(user, 'is_superuser', False):
        return True

    if not hasattr(request, 'user_data') or not request.user_data:
        return False
    if not is_email_verified(request.user_data):
        return False

    sub = (request.user_data.get('sub') or '').strip()
    email = (request.user_data.get('email') or '').strip().lower()
    if not email:
        return False

    owner_uid = (getattr(settings, 'OWNER_SUPABASE_UID', None) or os.environ.get('OWNER_SUPABASE_UID', '')).strip()
    if owner_uid and (not sub or not hmac.compare_digest(sub, owner_uid)):
        return False

    email_hash = hashlib.sha256(email.encode('utf-8')).hexdigest()
    owner_email_sha256 = (
        getattr(settings, 'OWNER_EMAIL_SHA256', None) or os.environ.get('OWNER_EMAIL_SHA256', '')
    ).strip().lower()
    if owner_email_sha256 and not hmac.compare_digest(email_hash, owner_email_sha256):
        return False

    cache_key = f"is_admin:{sub}:{email_hash}"
    cached = cache.get(cache_key)
    if cached is not None:
        return bool(cached)

    from django.contrib.auth.models import User
    from django.db.models import Q

    # Verifica Django User com is_staff=True ou is_superuser=True por email ou username exato
    is_admin = User.objects.filter(
        Q(email__iexact=email) | Q(username__iexact=email),
        Q(is_staff=True) | Q(is_superuser=True)
    ).exists()
    cache.set(cache_key, is_admin, timeout=60)
    return is_admin


def staff_required(view_func):
    """Decorator que exige autenticação JWT e status de staff/admin no Django."""
    @wraps(view_func)
    @supabase_auth_required
    def wrapper(request, *args, **kwargs):
        import os
        if not is_request_admin(request):
            return JsonResponse({'error': 'Acesso restrito a administradores.'}, status=403)
        enforce_enclave = str(
            getattr(settings, 'ENFORCE_ADMIN_ENCLAVE', os.environ.get('ENFORCE_ADMIN_ENCLAVE', ''))
        ).lower() == 'true'
        if enforce_enclave:
            from platform_telemetry.security import otp_service
            dev_session = request.META.get('HTTP_X_DEV_SESSION') or request.headers.get('X-Dev-Session')
            sub = (getattr(request, 'user_data', {}) or {}).get('sub')
            if not dev_session or not otp_service.is_dev_session_valid(dev_session, expected_user_sub=sub):
                return JsonResponse({'error': 'Sessão do Enclave obrigatória.'}, status=403)
        return view_func(request, *args, **kwargs)
    return wrapper