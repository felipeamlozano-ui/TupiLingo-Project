import os
import psycopg2

db_password = os.environ.get("DB_PASSWORD", "").strip()
if not db_password:
    raise RuntimeError("Variável de ambiente DB_PASSWORD ausente.")

conn = psycopg2.connect(
    dbname=os.environ.get("DB_NAME", "tupilingo_sec_audit"),
    user=os.environ.get("DB_USER", "postgres"),
    password=db_password,
    host=os.environ.get("DB_HOST", "localhost"),
    port=int(os.environ.get("DB_PORT", "15432")),
)
cur = conn.cursor()

user_tables = [
    'users_userprofile',
    'users_daily_study_log',
    'users_historicoresposta',
    'users_userlesson',
    'trilha_userchestreward',
    'nivelamento_uservariantelevel',
    'nivelamento_testattempt',
    'users_userachievement',
    'users_vocabularyprogress',
    'users_cosmetics',
    'users_cosmetic_purchases',
    'users_filaexerciciousuario',
]

for t in user_tables:
    cur.execute(f"""
        SELECT column_name, data_type 
        FROM information_schema.columns 
        WHERE table_schema = 'public' AND table_name = '{t}';
    """)
    cols = [f"{c[0]}:{c[1]}" for c in cur.fetchall()]
    print(f"{t}: {', '.join(cols)}")

conn.close()
