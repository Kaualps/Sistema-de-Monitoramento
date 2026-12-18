"""
Histórico em SQLite (arquivo historico.db, na mesma pasta).
Grava: ligações atendidas e alertas enviados (fila, ligação, pausa).
"""
import os
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from datetime import datetime, timedelta

CAMINHO = os.getenv("HISTORICO_DB_PATH") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "historico.db"
)

TIPOS = ["ATENDIDA", "ALERTA_FILA", "ALERTA_LIGACAO", "ALERTA_PAUSA"]

_lock = threading.Lock()


def _conectar():
    conn = sqlite3.connect(CAMINHO, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def iniciar():
    with _lock, closing(_conectar()) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS eventos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                data_hora TEXT NOT NULL,
                dia TEXT NOT NULL,
                hora INTEGER NOT NULL,
                tipo TEXT NOT NULL,
                fila TEXT DEFAULT '',
                ramal TEXT DEFAULT '',
                operador TEXT DEFAULT '',
                telefone TEXT DEFAULT '',
                valor_seg INTEGER,
                detalhe TEXT DEFAULT '',
                uid TEXT,
                sincronizado INTEGER DEFAULT 0
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS operadores (
                ramal TEXT PRIMARY KEY,
                operador TEXT DEFAULT '',
                atualizado_em TEXT NOT NULL
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS pausas (
                id_pausa TEXT PRIMARY KEY,
                data_inicio TEXT NOT NULL,
                dia TEXT NOT NULL,
                data_fim TEXT DEFAULT '',
                tipo TEXT DEFAULT 'Não identificada',
                operador TEXT DEFAULT '',
                ramal TEXT DEFAULT '',
                duracao_seg INTEGER,
                excedida INTEGER DEFAULT 0
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_pausas_dia_tipo "
            "ON pausas (dia, tipo)"
        )

        # Bancos criados pela versão anterior não têm uid/sincronizado.
        colunas = {
            l["name"]
            for l in conn.execute("PRAGMA table_info(eventos)")
        }

        if "uid" not in colunas:
            conn.execute("ALTER TABLE eventos ADD COLUMN uid TEXT")

        if "sincronizado" not in colunas:
            conn.execute(
                "ALTER TABLE eventos ADD COLUMN sincronizado "
                "INTEGER DEFAULT 0"
            )

        conn.execute(
            "UPDATE eventos SET uid = lower(hex(randomblob(16))) "
            "WHERE uid IS NULL"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_eventos_dia "
            "ON eventos (dia, tipo)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_eventos_sinc "
            "ON eventos (sincronizado)"
        )
        conn.commit()

    iniciar_sincronizacao()


def registrar_operadores(lista):
    """Mantém a lista de operadores identificados pelo coletor."""
    try:
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        registros = []

        for item in lista or []:
            ramal = str(item.get("ramal") or "").strip()
            operador = str(item.get("nome") or "").strip()
            if ramal and operador:
                registros.append((ramal, operador, agora))

        if not registros:
            return

        with _lock, closing(_conectar()) as conn:
            conn.executemany(
                "INSERT INTO operadores (ramal, operador, atualizado_em) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(ramal) DO UPDATE SET "
                "operador = excluded.operador, "
                "atualizado_em = excluded.atualizado_em",
                registros
            )
            conn.commit()
    except Exception as erro:
        print(f"[HISTORICO] erro ao atualizar operadores: {erro}", flush=True)


def registrar(
    tipo, fila="", ramal="", operador="",
    telefone="", valor_seg=None, detalhe="", quando=None
):
    """Nunca levanta erro: falha no histórico não pode derrubar alertas."""
    try:
        agora = quando or datetime.now()

        with _lock, closing(_conectar()) as conn:
            conn.execute(
                "INSERT INTO eventos (data_hora, dia, hora, tipo, fila, "
                "ramal, operador, telefone, valor_seg, detalhe, uid, "
                "sincronizado) VALUES (?,?,?,?,?,?,?,?,?,?,?,0)",
                (
                    agora.strftime("%Y-%m-%d %H:%M:%S"),
                    agora.strftime("%Y-%m-%d"),
                    agora.hour,
                    tipo,
                    str(fila or ""),
                    str(ramal or ""),
                    str(operador or ""),
                    str(telefone or ""),
                    valor_seg,
                    str(detalhe or ""),
                    uuid.uuid4().hex,
                ),
            )
            conn.commit()
    except Exception as erro:
        print(f"[HISTORICO] erro ao gravar: {erro}", flush=True)


def iniciar_pausa(id_pausa, tipo="", operador="", ramal="", quando=None):
    """Cria ou complementa o registro histórico de uma pausa ativa."""
    try:
        agora = quando or datetime.now()
        tipo = str(tipo or "Não identificada").strip()
        with _lock, closing(_conectar()) as conn:
            conn.execute(
                "INSERT INTO pausas (id_pausa, data_inicio, dia, tipo, operador, ramal) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id_pausa) DO UPDATE SET "
                "tipo = CASE WHEN excluded.tipo != 'Não identificada' "
                "THEN excluded.tipo ELSE pausas.tipo END, "
                "operador = CASE WHEN excluded.operador != '' "
                "THEN excluded.operador ELSE pausas.operador END, "
                "ramal = CASE WHEN excluded.ramal != '' "
                "THEN excluded.ramal ELSE pausas.ramal END",
                (
                    str(id_pausa),
                    agora.strftime("%Y-%m-%d %H:%M:%S"),
                    agora.strftime("%Y-%m-%d"),
                    tipo,
                    str(operador or ""),
                    str(ramal or ""),
                ),
            )
            conn.commit()
    except Exception as erro:
        print(f"[HISTORICO] erro ao iniciar pausa: {erro}", flush=True)


def finalizar_pausa(id_pausa, duracao_seg=None, quando=None):
    """Finaliza uma pausa já registrada, sem sobrescrever um fim existente."""
    try:
        agora = quando or datetime.now()
        with _lock, closing(_conectar()) as conn:
            conn.execute(
                "UPDATE pausas SET data_fim = ?, duracao_seg = ? "
                "WHERE id_pausa = ? AND (data_fim = '' OR data_fim IS NULL)",
                (
                    agora.strftime("%Y-%m-%d %H:%M:%S"),
                    duracao_seg,
                    str(id_pausa),
                ),
            )
            conn.commit()
    except Exception as erro:
        print(f"[HISTORICO] erro ao finalizar pausa: {erro}", flush=True)


def marcar_pausa_excedida(id_pausa):
    """Marca a pausa como excedida independentemente do envio ao Teams."""
    try:
        with _lock, closing(_conectar()) as conn:
            conn.execute(
                "UPDATE pausas SET excedida = 1 WHERE id_pausa = ?",
                (str(id_pausa),),
            )
            conn.commit()
    except Exception as erro:
        print(f"[HISTORICO] erro ao marcar pausa excedida: {erro}", flush=True)


def _data_valida(texto, padrao):
    try:
        return datetime.strptime(str(texto), "%Y-%m-%d").strftime(
            "%Y-%m-%d"
        )
    except (ValueError, TypeError):
        return padrao


def resumo(inicio=None, fim=None, tipo=None, limite_eventos=2000, tipo_pausa=None):
    hoje = datetime.now().strftime("%Y-%m-%d")
    inicio = _data_valida(inicio, hoje)
    fim = _data_valida(fim, hoje)

    if inicio > fim:
        inicio, fim = fim, inicio

    with _lock, closing(_conectar()) as conn:
        linhas = conn.execute(
            "SELECT dia, hora, tipo, fila, COUNT(*) AS n "
            "FROM eventos WHERE dia BETWEEN ? AND ? "
            "GROUP BY dia, hora, tipo, fila",
            (inicio, fim),
        ).fetchall()

        consulta = (
            "SELECT data_hora, tipo, fila, ramal, operador, telefone, "
            "valor_seg, detalhe FROM eventos WHERE dia BETWEEN ? AND ?"
        )
        args = [inicio, fim]

        if tipo in TIPOS:
            consulta += " AND tipo = ?"
            args.append(tipo)

        consulta += " ORDER BY id DESC LIMIT ?"
        args.append(int(limite_eventos))
        eventos = [dict(l) for l in conn.execute(consulta, args)]

        consulta_pausas = (
            "SELECT id_pausa, data_inicio, data_fim, dia, tipo, operador, "
            "ramal, duracao_seg, excedida FROM pausas WHERE dia BETWEEN ? AND ?"
        )
        args_pausas = [inicio, fim]
        if tipo_pausa:
            consulta_pausas += " AND tipo = ?"
            args_pausas.append(tipo_pausa)
        consulta_pausas += " ORDER BY data_inicio DESC LIMIT ?"
        args_pausas.append(int(limite_eventos))
        pausas = [dict(l) for l in conn.execute(consulta_pausas, args_pausas)]

        tipos_pausa = [
            l["tipo"] for l in conn.execute(
                "SELECT DISTINCT tipo FROM pausas WHERE dia BETWEEN ? AND ? "
                "ORDER BY tipo", (inicio, fim)
            ).fetchall() if l["tipo"]
        ]

        # Indicadores individuais por ramal. A agregação é feita direto
        # no SQLite, sem depender do limite de linhas exibidas no painel.
        ligacoes_operadores = conn.execute(
            "SELECT ramal, MAX(operador) AS operador, COUNT(*) AS ligacoes, "
            "AVG(valor_seg) AS tempo_medio_seg "
            "FROM eventos WHERE dia BETWEEN ? AND ? AND tipo = 'ATENDIDA' "
            "AND TRIM(ramal) != '' GROUP BY ramal",
            (inicio, fim),
        ).fetchall()

        pausas_operadores = conn.execute(
            "SELECT ramal, MAX(operador) AS operador, COUNT(*) AS pausas, "
            "SUM(CASE WHEN excedida = 1 THEN 1 ELSE 0 END) AS pausas_excedidas "
            "FROM pausas WHERE dia BETWEEN ? AND ? AND TRIM(ramal) != '' "
            "GROUP BY ramal",
            (inicio, fim),
        ).fetchall()

        cadastro_operadores = conn.execute(
            "SELECT ramal, operador FROM operadores ORDER BY operador, ramal"
        ).fetchall()

    totais = {t: 0 for t in TIPOS}
    por_fila = {}
    por_pausa = {}
    por_hora = {h: {"hora": h, "atendidas": 0, "alertas": 0}
                for h in range(24)}
    por_dia = {}

    for l in linhas:
        n, t = l["n"], l["tipo"]
        totais[t] = totais.get(t, 0) + n

        if t == "ALERTA_PAUSA":
            nome = l["fila"] or "Pausa"
            por_pausa[nome] = por_pausa.get(nome, 0) + n
        else:
            reg = por_fila.setdefault(
                l["fila"] or "(sem fila)", {x: 0 for x in TIPOS}
            )
            reg[t] += n

        por_hora[l["hora"]]["atendidas" if t == "ATENDIDA"
                            else "alertas"] += n

        dia = por_dia.setdefault(l["dia"], {x: 0 for x in TIPOS})
        dia[t] += n

    operadores = {str(p["operador"]).strip() for p in pausas if p["operador"]}
    operadores_excedidos = {
        str(p["operador"]).strip() for p in pausas
        if p["operador"] and p["excedida"]
    }
    for pausa in pausas:
        nome = pausa["tipo"] or "Não identificada"
        resumo_tipo = por_pausa.setdefault(
            nome, {"pausas": 0, "excedidas": 0, "pessoas": set(), "pessoas_excedidas": set()}
        )
        resumo_tipo["pausas"] += 1
        if pausa["operador"]:
            resumo_tipo["pessoas"].add(pausa["operador"])
        if pausa["excedida"]:
            resumo_tipo["excedidas"] += 1
            if pausa["operador"]:
                resumo_tipo["pessoas_excedidas"].add(pausa["operador"])

    por_tipo_pausa = [
        {
            "tipo": nome,
            "pausas": dados["pausas"],
            "excedidas": dados["excedidas"],
            "pessoas": len(dados["pessoas"]),
            "pessoas_excedidas": len(dados["pessoas_excedidas"]),
        }
        for nome, dados in sorted(por_pausa.items())
    ]

    operadores_por_ramal = {}

    for linha in ligacoes_operadores:
        ramal = str(linha["ramal"] or "").strip()
        if not ramal:
            continue
        operadores_por_ramal[ramal] = {
            "operador": str(linha["operador"] or "").strip(),
            "ramal": ramal,
            "ligacoes": int(linha["ligacoes"] or 0),
            "pausas": 0,
            "pausas_excedidas": 0,
            "tempo_medio_seg": (
                round(float(linha["tempo_medio_seg"]))
                if linha["tempo_medio_seg"] is not None else None
            ),
        }

    for linha in pausas_operadores:
        ramal = str(linha["ramal"] or "").strip()
        if not ramal:
            continue
        registro = operadores_por_ramal.setdefault(
            ramal,
            {
                "operador": str(linha["operador"] or "").strip(),
                "ramal": ramal,
                "ligacoes": 0,
                "pausas": 0,
                "pausas_excedidas": 0,
                "tempo_medio_seg": None,
            }
        )
        if not registro["operador"]:
            registro["operador"] = str(linha["operador"] or "").strip()
        registro["pausas"] = int(linha["pausas"] or 0)
        registro["pausas_excedidas"] = int(linha["pausas_excedidas"] or 0)

    for linha in cadastro_operadores:
        ramal = str(linha["ramal"] or "").strip()
        if not ramal:
            continue
        registro = operadores_por_ramal.setdefault(
            ramal,
            {
                "operador": str(linha["operador"] or "").strip(),
                "ramal": ramal,
                "ligacoes": 0,
                "pausas": 0,
                "pausas_excedidas": 0,
                "tempo_medio_seg": None,
            }
        )
        if not registro["operador"]:
            registro["operador"] = str(linha["operador"] or "").strip()

    operadores = sorted(
        operadores_por_ramal.values(),
        key=lambda item: (
            item["operador"].casefold(),
            item["ramal"]
        )
    )

    return {
        "inicio": inicio,
        "fim": fim,
        "totais": totais,
        "por_fila": [
            {"fila": f, **v}
            for f, v in sorted(
                por_fila.items(),
                key=lambda kv: -sum(kv[1].values())
            )
        ],
        "por_pausa": [
            {"pausa": p, "alertas": n}
            for p, n in sorted(
                ((nome, dados["excedidas"]) for nome, dados in por_pausa.items()),
                key=lambda kv: -kv[1]
            )
        ],
        "por_tipo_pausa": por_tipo_pausa,
        "pausas_totais": len(pausas),
        "pausas_excedidas": sum(1 for p in pausas if p["excedida"]),
        "pessoas_pausa": len(operadores),
        "pessoas_pausa_excedida": len(operadores_excedidos),
        "tipos_pausa": tipos_pausa,
        "pausas": pausas,
        "por_hora": list(por_hora.values()),
        "por_dia": [
            {"dia": d, **v} for d, v in sorted(por_dia.items())
        ],
        "eventos": eventos,
        "operadores": operadores,
    }


# ----------------------------------------------------------------------
# Sincronização com o PostgreSQL (para o Grafana)
# ----------------------------------------------------------------------
# O SQLite local é sempre gravado primeiro (rápido e à prova de falha de
# rede). Uma thread envia o que ainda não foi sincronizado ao PostgreSQL;
# se o banco estiver fora do ar, tenta de novo depois, sem perder nada.
# Ativação: PG_ATIVO = True no config.py.

SQL_PG_CRIAR = """
CREATE TABLE IF NOT EXISTS eventos (
    id BIGSERIAL PRIMARY KEY,
    uid TEXT UNIQUE NOT NULL,
    data_hora TIMESTAMPTZ NOT NULL,
    tipo TEXT NOT NULL,
    fila TEXT DEFAULT '',
    ramal TEXT DEFAULT '',
    operador TEXT DEFAULT '',
    telefone TEXT DEFAULT '',
    valor_seg INTEGER,
    detalhe TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_eventos_data ON eventos (data_hora, tipo);
"""

LOTE_SINCRONIZACAO = 500
INTERVALO_SINCRONIZACAO = 10

_pg_pronto = False
_thread_sinc = None
_ultimo_erro_pg = {"texto": None, "quando": 0.0}


def _cfg(nome, padrao=None):
    try:
        import config
        return getattr(config, nome, padrao)
    except Exception:
        return padrao


def _pg_conectar():
    import psycopg2

    senha = os.getenv("HISTORICO_PG_PASSWORD") or _cfg("PG_PASSWORD", "")

    return psycopg2.connect(
        host=_cfg("PG_HOST", "127.0.0.1"),
        port=int(_cfg("PG_PORT", 5432)),
        dbname=_cfg("PG_DATABASE", "callcenter"),
        user=_cfg("PG_USER", "monitor"),
        password=senha,
        connect_timeout=5,
    )


def sincronizar_uma_vez():
    """Envia até LOTE_SINCRONIZACAO eventos pendentes. Retorna quantos."""
    global _pg_pronto

    with _lock, closing(_conectar()) as conn:
        linhas = conn.execute(
            "SELECT id, uid, data_hora, tipo, fila, ramal, operador, "
            "telefone, valor_seg, detalhe FROM eventos "
            "WHERE sincronizado = 0 ORDER BY id LIMIT ?",
            (LOTE_SINCRONIZACAO,),
        ).fetchall()

    if not linhas:
        return 0

    registros = []

    for l in linhas:
        # data_hora local (sem fuso) -> com fuso, para o Grafana.
        momento = datetime.strptime(
            l["data_hora"], "%Y-%m-%d %H:%M:%S"
        ).astimezone().isoformat()

        registros.append((
            l["uid"], momento, l["tipo"], l["fila"], l["ramal"],
            l["operador"], l["telefone"], l["valor_seg"], l["detalhe"],
        ))

    pg = _pg_conectar()

    try:
        cur = pg.cursor()

        if not _pg_pronto:
            cur.execute(SQL_PG_CRIAR)
            pg.commit()
            _pg_pronto = True

        cur.executemany(
            "INSERT INTO eventos (uid, data_hora, tipo, fila, ramal, "
            "operador, telefone, valor_seg, detalhe) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (uid) DO NOTHING",
            registros,
        )
        pg.commit()
    finally:
        pg.close()

    with _lock, closing(_conectar()) as conn:
        conn.executemany(
            "UPDATE eventos SET sincronizado = 1 WHERE id = ?",
            [(l["id"],) for l in linhas],
        )
        conn.commit()

    return len(linhas)


def _loop_sincronizacao():
    while True:
        try:
            while sincronizar_uma_vez() >= LOTE_SINCRONIZACAO:
                pass
        except Exception as erro:
            texto = str(erro).strip().splitlines()[0] if str(erro) else "?"
            agora = time.monotonic()

            # Repete a mesma mensagem no máximo a cada 5 minutos.
            if (
                texto != _ultimo_erro_pg["texto"]
                or agora - _ultimo_erro_pg["quando"] > 300
            ):
                print(
                    f"[HISTORICO] PostgreSQL indisponível ({texto}); "
                    "os eventos ficam guardados e serão enviados depois.",
                    flush=True,
                )
                _ultimo_erro_pg["texto"] = texto
                _ultimo_erro_pg["quando"] = agora

        time.sleep(INTERVALO_SINCRONIZACAO)


def iniciar_sincronizacao():
    global _thread_sinc

    if not _cfg("PG_ATIVO", False) or _thread_sinc is not None:
        return

    try:
        import psycopg2  # noqa: F401
    except ImportError:
        print(
            "[HISTORICO] PG_ATIVO=True, mas falta o driver. "
            "Instale com: pip install psycopg2-binary",
            flush=True,
        )
        return

    _thread_sinc = threading.Thread(
        target=_loop_sincronizacao, daemon=True
    )
    _thread_sinc.start()

    print("[HISTORICO] sincronização com o PostgreSQL ativada.", flush=True)
