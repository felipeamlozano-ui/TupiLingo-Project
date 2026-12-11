import os
import sys
import json
import urllib.request

SUPABASE_URL = "https://pcquxppvheodcrdkwqhh.supabase.co"


def _get_service_key() -> str:
    service_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not service_key:
        raise RuntimeError(
            "Variável de ambiente SUPABASE_SERVICE_ROLE_KEY ausente. "
            "Defina SUPABASE_SERVICE_ROLE_KEY antes de executar publish_tunnel.py."
        )
    return service_key


def publish_tunnel(url: str):
    service_key = _get_service_key()
    url = url.strip().rstrip('/')
    if not url.startswith('http'):
        print(f"[!] URL invalida: {url}")
        return False

    payload = json.dumps({"url": url}).encode('utf-8')
    endpoint = f"{SUPABASE_URL}/storage/v1/object/public-config/tunnel_url.json"
    
    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={
            "apikey": service_key,
            "Authorization": f"Bearer {service_key}",
            "Content-Type": "application/json",
            "x-upsert": "true"
        },
        method="POST"
    )
    
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status in (200, 201):
                print(f"[OK] URL do Cloudflare Tunnel publicada com sucesso no Supabase: {url}")
                return True
            else:
                print(f"[!] Resposta inesperada do Supabase: {resp.status}")
                return False
    except Exception as e:
        print(f"[!] Falha ao sincronizar com Supabase: {e}")
        return False

if __name__ == '__main__':
    if len(sys.argv) < 2:
        print("Uso: python publish_tunnel.py <CLOUDFLARE_URL>")
        sys.exit(1)
    success = publish_tunnel(sys.argv[1])
    sys.exit(0 if success else 1)
