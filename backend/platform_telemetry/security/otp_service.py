import hashlib
import hmac
import logging
import secrets
import threading
import time
from http import cookiejar
from typing import Dict, Any, Tuple, Optional
import requests
from django.core.mail import send_mail
from django.conf import settings
from app.ai.ping_race import get_redis_client

logger = logging.getLogger('platform_telemetry.security')

def _get_allowed_dev_email() -> str:
    import os
    return (getattr(settings, 'DEV_ALLOWED_EMAIL', None) or os.environ.get('DEV_ALLOWED_EMAIL', '')).strip().lower()
MAX_FAILED_ATTEMPTS = 5
RATE_LIMIT_PER_MINUTE = 5
COOLDOWN_SECONDS = 60
OTP_TTL_SECONDS = 300  # 5 minutos

# Fallback em memória atômico para ambientes sem Redis ativo
_memory_store = {}


class _NoCookiePolicy(cookiejar.DefaultCookiePolicy):
    def set_ok(self, cookie, request):
        return False

    def return_ok(self, cookie, request):
        return False


_ORIG_REQUESTS_POST = requests.post
_http_session: Optional[requests.Session] = None
_http_session_lock = threading.Lock()


def _get_http_session() -> requests.Session:
    """Retorna Session apenas para pool TLS/TCP, sem armazenar ou compartilhar cookies."""
    global _http_session
    if _http_session is None:
        with _http_session_lock:
            if _http_session is None:
                sess = requests.Session()
                sess.cookies.set_policy(_NoCookiePolicy())
                _http_session = sess
    return _http_session


def _http_post(url: str, *, headers: dict, json: dict, timeout: int | float):
    """Executa POST usando pool TLS/TCP, respeitando mocks de requests.post em testes."""
    if requests.post is not _ORIG_REQUESTS_POST:
        return requests.post(url, headers=headers, json=json, timeout=timeout)
    return _get_http_session().post(url, headers=headers, json=json, timeout=timeout)


def _get_ip_hash(ip_address: str) -> str:
    """Gera hash SHA-256 anônimo do IP para rate limiting estrito Zero-PII."""
    salt = getattr(settings, 'SECRET_KEY', 'tupilingo_security_salt')[:16]
    return hashlib.sha256(f"{salt}:{ip_address}".encode('utf-8')).hexdigest()[:16]


def request_otp(email: str, client_ip: str, passcode: str = "") -> Tuple[bool, str, int, Optional[str]]:
    """
    Método OTP por e-mail desativado. Use o desafio criptográfico do Enclave.
    """
    return False, "Método OTP por e-mail desativado. Use o desafio criptográfico do Enclave.", 410, None
    import os
    email = (email or "").strip().lower()
    expected_passcode = getattr(settings, 'DEV_MASTER_PASSCODE', None) or os.environ.get('DEV_MASTER_PASSCODE', '')
    if not expected_passcode:
        logger.error("[OTP Security] DEV_MASTER_PASSCODE não configurado no ambiente do servidor.")
        return False, "Configuração de segurança incompleta no servidor.", 500, None

    if not passcode or not hmac.compare_digest(passcode.strip(), expected_passcode.strip()):
        logger.warning(f"[OTP Security] Master Passcode ausente ou incorreto para {email}")
        return False, "Master Passcode ausente ou incorreto.", 401, None

    email = (email or "").strip().lower()
    allowed_email = _get_allowed_dev_email()
    if not allowed_email or email != allowed_email:
        logger.warning(f"[OTP Security] Tentativa de emissão de OTP para email não autorizado: {email}")
        return False, "Acesso negado: email não autorizado para funções de desenvolvedor.", 403, None

    r = get_redis_client()
    ip_hash = _get_ip_hash(client_ip)

    # 1. Throttling por IP (máx 5 req/min)
    if r:
        ip_req_key = f"otp:ratelimit:ip:{ip_hash}"
        current_reqs = r.incr(ip_req_key)
        if current_reqs == 1:
            r.expire(ip_req_key, 60)
        if current_reqs > RATE_LIMIT_PER_MINUTE:
            return False, "Taxa limite de requisições excedida. Aguarde 60 segundos.", 429, None

        # 2. Cooldown de reenvio (60 segundos)
        cooldown_key = f"otp:cooldown:{email}"
        if r.exists(cooldown_key):
            ttl = r.ttl(cooldown_key)
            return False, f"Aguarde o cooldown de reenvio ({ttl}s restantes).", 429, None
    else:
        # Fallback memória
        now = time.time()
        cooldown_time = _memory_store.get(f"cooldown:{email}", 0)
        if now < cooldown_time:
            return False, f"Aguarde o cooldown de reenvio ({int(cooldown_time - now)}s).", 429, None

    # 3. Geração de código de 6 dígitos criptograficamente seguro
    code = f"{secrets.randbelow(900000) + 100000}"

    # 4. Gravação atômica no Redis
    if r:
        pipe = r.pipeline()
        pipe.set(f"otp:code:{email}", code, ex=OTP_TTL_SECONDS)
        pipe.set(f"otp:attempts:{email}", 0, ex=OTP_TTL_SECONDS)
        pipe.set(f"otp:cooldown:{email}", "1", ex=COOLDOWN_SECONDS)
        pipe.execute()
    else:
        now = time.time()
        _memory_store[f"code:{email}"] = code
        _memory_store[f"attempts:{email}"] = 0
        _memory_store[f"cooldown:{email}"] = now + COOLDOWN_SECONDS
        _memory_store[f"expires:{email}"] = now + OTP_TTL_SECONDS

    # 5. Envio de OTP por e-mail desativado (Enclave v2 usa Challenge-Response + TOTP)
    supabase_sent = _send_supabase_otp(email)
    smtp_sent = False

    if not supabase_sent:
        email_user = getattr(settings, 'EMAIL_HOST_USER', '')
        if email_user:
            try:
                subject = "TupiLingo — Código de Autorização Developer Console (OTP)"
                message = (
                    f"Olá, Felipe!\n\n"
                    f"Seu código OTP de autorização para o Developer Console é: {code}\n\n"
                    f"Este código expira em 5 minutos (300 segundos). Máximo de 5 tentativas incorretas.\n"
                    f"Se você não solicitou este acesso, ignore esta mensagem."
                )
                send_mail(
                    subject=subject,
                    message=message,
                    from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', email_user),
                    recipient_list=[email],
                    fail_silently=False,
                )
                smtp_sent = True
                logger.info(f"[OTP Security] Código OTP despachado com sucesso via SMTP para {email}.")
            except Exception as e:
                logger.warning(f"[OTP Security] Falha ao enviar via SMTP ({e}).")
        else:
            logger.info("[OTP Security] Provedor de email não configurado. Código OTP gerado internamente.")

    msg = "Código OTP enviado com sucesso para o seu e-mail. Digite o código de 6 dígitos para validar o acesso."
    return True, msg, 200, None


def _send_supabase_otp(email: str) -> bool:
    """
    Dispara código OTP numérico de 6 dígitos via rota de verificação de cadastro/nivelamento do Supabase.
    Garante que o template com o código numérico de 6 dígitos ({{ .Token }}) seja enviado,
    eliminando qualquer envio indesejado de Magic Links.
    """
    email = (email or "").strip().lower()
    supabase_url = getattr(settings, 'SUPABASE_URL', '')
    service_key = getattr(settings, 'SUPABASE_SERVICE_ROLE_KEY', '')
    if not supabase_url or not service_key:
        return False

    # 1. Reseta email_confirmed_at para NULL no banco de dados auth.users se conexão direta configurada
    try:
        import psycopg2
        db_conf = getattr(settings, 'DATABASES', {}).get('default', {})
        host = db_conf.get('HOST')
        user = db_conf.get('USER')
        password = db_conf.get('PASSWORD')
        if host and user and password:
            conn = psycopg2.connect(
                host=host,
                port=db_conf.get('PORT', '5432'),
                user=user,
                password=password,
                dbname=db_conf.get('NAME', 'postgres'),
                connect_timeout=3
            )
            with conn.cursor() as cur:
                cur.execute("UPDATE auth.users SET email_confirmed_at = NULL WHERE email = %s;", [email])
            conn.commit()
            conn.close()
    except Exception as e:
        logger.warning(f"[OTP Security] Falha ao resetar email_confirmed_at diretamente: {e}")

    # 2. Chama a rota de envio de OTP de 6 dígitos (mesma do nivelamento: /auth/v1/resend com type: signup)
    try:
        url = f"{supabase_url.rstrip('/')}/auth/v1/resend"
        headers = {
            'apikey': service_key,
            'Authorization': f"Bearer {service_key}",
            'Content-Type': 'application/json',
        }
        res = _http_post(url, headers=headers, json={'type': 'signup', 'email': email}, timeout=6)
        if res.status_code == 200:
            logger.info(f"[OTP Security] Supabase OTP (signup verification) despachado com sucesso para {email}.")
            return True

        # Fallback para recover caso signup retorne status diferente
        url_rec = f"{supabase_url.rstrip('/')}/auth/v1/recover"
        res_rec = _http_post(url_rec, headers=headers, json={'email': email}, timeout=6)
        if res_rec.status_code == 200:
            logger.info(f"[OTP Security] Supabase OTP (recovery verification) despachado com sucesso para {email}.")
            return True

        logger.warning(f"[OTP Security] Supabase resend status: {res.status_code} - {res.text}")
        return False
    except Exception as e:
        logger.warning(f"[OTP Security] Falha ao despachar OTP via Supabase: {e}")
        return False


def _verify_supabase_otp(email: str, code: str) -> bool:
    """Valida o código OTP numérico de 6 dígitos no Supabase GoTrue Auth (signup ou recovery)."""
    email = (email or "").strip().lower()
    supabase_url = getattr(settings, 'SUPABASE_URL', '')
    service_key = getattr(settings, 'SUPABASE_SERVICE_ROLE_KEY', '')
    if not supabase_url or not service_key:
        return False
    try:
        url = f"{supabase_url.rstrip('/')}/auth/v1/verify"
        headers = {
            'apikey': service_key,
            'Authorization': f"Bearer {service_key}",
            'Content-Type': 'application/json',
        }
        for otp_type in ['signup', 'recovery', 'email']:
            res = _http_post(
                url,
                headers=headers,
                json={'type': otp_type, 'email': email, 'token': code.strip()},
                timeout=5
            )
            if res.status_code == 200:
                logger.info(f"[OTP Security] Supabase OTP ({otp_type}) verificado com sucesso para {email}.")
                return True
        return False
    except Exception as e:
        logger.warning(f"[OTP Security] Erro ao validar OTP no Supabase: {e}")
        return False


def verify_otp(email: str, code: str, client_ip: str) -> Tuple[bool, str, int, Optional[str]]:
    """
    Método OTP por e-mail desativado. Use o desafio criptográfico do Enclave.
    """
    return False, "Método OTP por e-mail desativado. Use o desafio criptográfico do Enclave.", 410, None
    email = (email or "").strip().lower()
    allowed_email = _get_allowed_dev_email()
    if not allowed_email or email != allowed_email:
        return False, "Email não autorizado.", 403, None

    r = get_redis_client()
    ip_hash = _get_ip_hash(client_ip)

    # 1. Throttling por IP (máx 5 req/min)
    if r:
        ip_req_key = f"otp:ratelimit:ip:{ip_hash}"
        current_reqs = r.incr(ip_req_key)
        if current_reqs == 1:
            r.expire(ip_req_key, 60)
        if current_reqs > RATE_LIMIT_PER_MINUTE:
            return False, "Taxa limite de requisições excedida. Aguarde 60 segundos.", 429, None

        # 2. Obter código atual e contador de tentativas
        expected_code = r.get(f"otp:code:{email}")
        attempts = int(r.get(f"otp:attempts:{email}") or 0)
    else:
        now = time.time()
        if now > _memory_store.get(f"expires:{email}", 0):
            expected_code = None
        else:
            expected_code = _memory_store.get(f"code:{email}")
        attempts = _memory_store.get(f"attempts:{email}", 0)

    # 3. Validação do código: verifica primeiro via Supabase GoTrue, depois fallback Redis/memória
    is_valid = _verify_supabase_otp(email, code)
    if not is_valid and expected_code and code.strip() == expected_code.strip():
        is_valid = True

    if not is_valid:
        new_attempts = attempts + 1
        if r:
            r.incr(f"otp:attempts:{email}")
        else:
            _memory_store[f"attempts:{email}"] = new_attempts

        # Se atingir 5 tentativas: destruição imediata do código
        if new_attempts >= MAX_FAILED_ATTEMPTS:
            if r:
                r.delete(f"otp:code:{email}")
                r.delete(f"otp:attempts:{email}")
            else:
                _memory_store.pop(f"code:{email}", None)
                _memory_store.pop(f"attempts:{email}", None)

            logger.critical(f"[OTP Security] Força bruta detectada para {email}! Código destruído no Redis.")
            return False, "Limite de 5 tentativas incorretas excedido! Código cancelado por segurança.", 403, None

        remaining = MAX_FAILED_ATTEMPTS - new_attempts
        return False, f"Código incorreto. Você tem mais {remaining} tentativa(s).", 401, None

    # 4. Código correto! Destruição atômica do OTP consumido
    if r:
        r.delete(f"otp:code:{email}")
        r.delete(f"otp:attempts:{email}")
    else:
        _memory_store.pop(f"code:{email}", None)
        _memory_store.pop(f"attempts:{email}", None)

    # 5. Emissão de token de sessão de desenvolvedor (30 minutos)
    session_token = secrets.token_hex(32)

    if r:
        r.set(f"dev_session:{session_token}", email, ex=1800)
    else:
        _memory_store[f"dev_session:{session_token}"] = time.time() + 1800

    logger.info(f"[OTP Security] Sessão de desenvolvedor liberada com sucesso para {email}.")
    return True, "Autenticação multifator validada com sucesso.", 200, session_token


def _get_enclave_session_key() -> bytes:
    secret = getattr(settings, 'SECRET_KEY', '') or ''
    if not secret:
        raise RuntimeError("settings.SECRET_KEY não configurado.")
    return hashlib.sha256(f"tupilingo_enclave_session_v2:{secret}".encode('utf-8')).digest()


def _sign_session_token(token_id: str, user_sub: str, exp_ts: int, ip_hash: str) -> str:
    msg = f"{token_id}:{user_sub}:{exp_ts}:{ip_hash}".encode('utf-8')
    return hmac.new(_get_enclave_session_key(), msg, hashlib.sha512).hexdigest()


def verify_totp(secret_b32: str, code: str, user_sub: str) -> bool:
    """Valida TOTP RFC 6238 (janela +-1 step de 30s) com bloqueio anti-replay."""
    import base64
    import struct
    code = (code or '').strip()
    if len(code) != 6 or not code.isdigit() or not secret_b32:
        return False
    try:
        padded = secret_b32.strip().upper() + '=' * ((8 - len(secret_b32.strip()) % 8) % 8)
        key = base64.b32decode(padded, casefold=True)
    except Exception:
        return False

    current_step = int(time.time() // 30)
    r = get_redis_client()
    for offset in (-1, 0, 1):
        step = current_step + offset
        msg = struct.pack('>Q', step)
        digest = hmac.new(key, msg, hashlib.sha1).digest()
        pos = digest[-1] & 0x0F
        truncated = struct.unpack('>I', digest[pos:pos + 4])[0] & 0x7FFFFFFF
        expected = f"{truncated % 1000000:06d}"
        if hmac.compare_digest(expected, code):
            replay_key = f"totp:used:{user_sub}:{step}"
            if r:
                if not r.set(replay_key, '1', nx=True, ex=90):
                    return False
            else:
                now = time.time()
                exp = _memory_store.get(replay_key, 0)
                if now < exp:
                    return False
                _memory_store[replay_key] = now + 90
            return True
    return False


def issue_dev_challenge(user_sub: str, client_ip: str) -> Tuple[str, int, bool]:
    """Emite desafio criptográfico (nonce 32 bytes + timestamp) vinculado a (user_sub, ip_hash) com TTL 120s."""
    import os
    nonce = secrets.token_hex(32)
    ts = int(time.time())
    ip_hash = _get_ip_hash(client_ip)
    challenge_key = f"enclave:challenge:{user_sub}:{nonce}"
    payload = f"{ts}:{ip_hash}"
    r = get_redis_client()
    if r:
        r.set(challenge_key, payload, ex=120)
    else:
        _memory_store[challenge_key] = (payload, time.time() + 120)
    totp_secret = getattr(settings, 'DEV_TOTP_SECRET', None) or os.environ.get('DEV_TOTP_SECRET', '')
    return nonce, ts, bool(totp_secret.strip())


def verify_dev_challenge(
    user_sub: str,
    challenge_nonce: str,
    proof_hex: str,
    client_ip: str,
    totp_code: str = "",
) -> Tuple[bool, str, int, Optional[str]]:
    """Valida Fator 1 (PBKDF2-HMAC-SHA256 + HMAC-SHA512) e Fator 2 (TOTP RFC 6238) emitindo X-Dev-Session assinado."""
    import os
    if not user_sub or not challenge_nonce or not proof_hex:
        return False, "Parâmetros de desafio ausentes.", 400, None

    r = get_redis_client()
    ip_hash = _get_ip_hash(client_ip)

    # Rate limit por IP (5 req/min)
    if r:
        ip_req_key = f"enclave:ratelimit:ip:{ip_hash}"
        reqs = r.incr(ip_req_key)
        if reqs == 1:
            r.expire(ip_req_key, 60)
        if reqs > RATE_LIMIT_PER_MINUTE:
            return False, "Taxa limite de requisições excedida.", 429, None
    else:
        now = time.time()
        rl_key = f"enclave:ratelimit:ip:{ip_hash}"
        count, exp = _memory_store.get(rl_key, (0, now + 60))
        if now >= exp:
            count, exp = 0, now + 60
        count += 1
        _memory_store[rl_key] = (count, exp)
        if count > RATE_LIMIT_PER_MINUTE:
            return False, "Taxa limite de requisições excedida.", 429, None

    # Recupera e queima o nonce imediatamente (anti-replay)
    challenge_key = f"enclave:challenge:{user_sub}:{challenge_nonce}"
    if r:
        raw_val = r.get(challenge_key)
        r.delete(challenge_key)
    else:
        entry = _memory_store.pop(challenge_key, None)
        raw_val = entry[0] if entry and time.time() < entry[1] else None

    if not raw_val or ':' not in raw_val:
        return False, "Desafio inválido ou expirado.", 401, None

    ts_str, stored_ip_hash = raw_val.split(':', 1)
    if not hmac.compare_digest(stored_ip_hash, ip_hash):
        return False, "Origem do desafio incompatível.", 401, None

    # Deriva chave Fator 1
    master_key_hex = getattr(settings, 'DEV_MASTER_KEY_HEX', None) or os.environ.get('DEV_MASTER_KEY_HEX', '')
    if master_key_hex.strip():
        derived_key = bytes.fromhex(master_key_hex.strip())
    else:
        expected_passcode = getattr(settings, 'DEV_MASTER_PASSCODE', None) or os.environ.get('DEV_MASTER_PASSCODE', '')
        if not expected_passcode:
            return False, "Configuração de segurança incompleta no servidor.", 500, None
        derived_key = hashlib.pbkdf2_hmac(
            'sha256',
            expected_passcode.strip().encode('utf-8'),
            f"tupilingo-enclave-v2:{user_sub}".encode('utf-8'),
            100000,
            dklen=32,
        )

    expected_proof = hmac.new(
        derived_key,
        f"{challenge_nonce}:{ts_str}:{user_sub}".encode('utf-8'),
        hashlib.sha512,
    ).hexdigest()

    if not hmac.compare_digest(expected_proof, proof_hex.strip().lower()):
        return False, "Prova criptográfica inválida.", 401, None

    # Fator 2: TOTP obrigatório se DEV_TOTP_SECRET configurado
    totp_secret = (getattr(settings, 'DEV_TOTP_SECRET', None) or os.environ.get('DEV_TOTP_SECRET', '')).strip()
    if totp_secret:
        if not verify_totp(totp_secret, totp_code, user_sub):
            return False, "Código TOTP inválido ou já utilizado.", 401, None

    # Emite token de sessão assinado e vinculado
    token_id = secrets.token_hex(16)
    exp_ts = int(time.time()) + 1800
    sig = _sign_session_token(token_id, user_sub, exp_ts, ip_hash)
    session_token = f"{token_id}.{exp_ts}.{sig}"
    sess_key = f"dev_session:{token_id}"
    sess_val = f"{user_sub}:{ip_hash}:{exp_ts}"
    if r:
        r.set(sess_key, sess_val, ex=1800)
    else:
        _memory_store[sess_key] = (sess_val, exp_ts)

    return True, "Autenticação criptográfica do Enclave validada.", 200, session_token


def is_dev_session_valid(session_token: str, expected_user_sub: Optional[str] = None) -> bool:
    """Verifica se a sessão de desenvolvedor ainda está ativa."""
    valid, _ = check_dev_session(session_token, expected_user_sub=expected_user_sub)
    return valid


def check_dev_session(session_token: str, expected_user_sub: Optional[str] = None) -> Tuple[bool, int]:
    """
    Verifica assinatura HMAC, expiração, existência no Redis/memória e user_sub da sessão do Enclave.
    """
    if not session_token or session_token.count('.') != 2:
        return False, 0
    token_id, exp_str, sig = session_token.split('.', 2)
    try:
        exp_ts = int(exp_str)
    except ValueError:
        return False, 0

    now = int(time.time())
    if now >= exp_ts:
        return False, 0

    r = get_redis_client()
    sess_key = f"dev_session:{token_id}"
    if r:
        raw = r.get(sess_key)
    else:
        entry = _memory_store.get(sess_key)
        raw = entry[0] if entry and now < entry[1] else None

    if not raw or raw.count(':') != 2:
        return False, 0
    stored_sub, stored_ip_hash, _ = raw.split(':', 2)

    if expected_user_sub and not hmac.compare_digest(stored_sub, expected_user_sub):
        return False, 0

    expected_sig = _sign_session_token(token_id, stored_sub, exp_ts, stored_ip_hash)
    if not hmac.compare_digest(expected_sig, sig):
        return False, 0

    return True, exp_ts - now


def revoke_dev_session(session_token: str) -> bool:
    """Revoga de forma atômica a sessão do Enclave."""
    if not session_token:
        return False
    token_id = session_token.split('.', 1)[0]
    r = get_redis_client()
    if r:
        r.delete(f"dev_session:{token_id}")
    else:
        _memory_store.pop(f"dev_session:{token_id}", None)
    logger.info(f"[OTP Security] Sessão {token_id[:8]}... revogada.")
    return True


# ─── Monitor de Presença Anônima (Zero-PII) ────────────────────────────────────

def record_anonymous_presence(session_id: str, country_code: str = 'BR', country_name: str = 'Brasil') -> None:
    """
    Registra batimento cardíaco de presença anônima com TTL de 180 segundos.
    Não armazena IP, UID ou qualquer dado pessoal.
    """
    r = get_redis_client()
    key = f"presence:session:{session_id}"
    country_data = f"{country_code}:{country_name}"
    if r:
        r.set(key, country_data, ex=180)
    else:
        _memory_store[key] = (country_data, time.time() + 180)


def get_online_presence_summary() -> Dict[str, Any]:
    """
    Retorna a contagem agregada de usuários online por país.
    """
    r = get_redis_client()
    countries_count: Dict[str, Dict[str, Any]] = {}
    total_online = 0

    if r:
        # Busca todas as sessões ativas
        cursor = 0
        while True:
            cursor, keys = r.scan(cursor=cursor, match="presence:session:*", count=100)
            for k in keys:
                val = r.get(k)
                if val and ":" in val:
                    parts = val.split(":")
                    code = parts[0]
                    name = parts[1] if len(parts) > 1 else code
                    if code not in countries_count:
                        countries_count[code] = {"country_code": code, "country_name": name, "online_count": 0}
                    countries_count[code]["online_count"] += 1
                    total_online += 1
            if cursor == 0:
                break
    else:
        now = time.time()
        for k, v in list(_memory_store.items()):
            if k.startswith("presence:session:"):
                country_data, exp = v
                if now < exp:
                    parts = country_data.split(":")
                    code = parts[0]
                    name = parts[1] if len(parts) > 1 else code
                    if code not in countries_count:
                        countries_count[code] = {"country_code": code, "country_name": name, "online_count": 0}
                    countries_count[code]["online_count"] += 1
                    total_online += 1
                else:
                    _memory_store.pop(k, None)

    # Se nenhum batimento ainda, retorna 1 ativo padrão para o cliente atual
    if total_online == 0:
        countries_count["BR"] = {"country_code": "BR", "country_name": "Brasil", "online_count": 1}
        total_online = 1

    return {
        "total_online": total_online,
        "countries": list(countries_count.values()),
    }
