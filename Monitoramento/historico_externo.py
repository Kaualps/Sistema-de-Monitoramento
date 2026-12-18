"""
Histórico independente do app.py.

Lê o /api/dados do sistema que já está rodando (porta 5000), grava o
histórico no historico.db e serve a página de histórico em outra porta
(5000 por padrão):

    http://127.0.0.1:5000/dashboard

Como usar: deixe o sistema normal rodando e, em OUTRO terminal, na mesma
pasta, rode:   python historico_externo.py

Limites: as "atendidas" são deduzidas das ligações em andamento (não há
o tempo de espera) e os alertas só entram depois de enviados.
"""
import json
import re
import threading
import time
from contextlib import closing
from datetime import datetime
from urllib.request import urlopen

from flask import Flask, jsonify, redirect, render_template, request

import historico

try:
    import config
except Exception:
    config = None

PORTA_SISTEMA = int(getattr(config, "PORT", 5000))
PORTA_HISTORICO = int(getattr(config, "PORT_HISTORICO", 5000))
URL_DADOS = f"http://127.0.0.1:{PORTA_SISTEMA}/api/dados"
INTERVALO = 2.0
TOLERANCIA_FIM = 10.0      # s sem ver a ligação = ligação encerrada
NOVA_LIGACAO_MAX_S = 60    # na 1ª leitura, só conta quem acabou de começar

ORIGEM_TIPO = {
    "Ligação em fila": "ALERTA_FILA",
    "Ligação excedida": "ALERTA_LIGACAO",
    "Pausa excedida": "ALERTA_PAUSA",
}

app = Flask(__name__)
ativas = {}                # (ramal, telefone) -> último instante visto
primeira_leitura = True


def _preparar_tabela_vistos():
    with closing(historico._conectar()) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS vistos (chave TEXT PRIMARY KEY)"
        )
        conn.commit()


def _ja_visto(chave):
    """True se já foi gravado antes; senão marca como visto."""
    with historico._lock, closing(historico._conectar()) as conn:
        try:
            conn.execute("INSERT INTO vistos (chave) VALUES (?)", (chave,))
            conn.commit()
            return False
        except Exception:
            return True


def _campo(mensagem, nome):
    achado = re.search(
        rf"^{re.escape(nome)}:\s*(.+)$", mensagem, re.MULTILINE
    )
    return achado.group(1).strip() if achado else ""


def _segundos(texto):
    try:
        partes = [int(x) for x in str(texto).split(":")]
    except ValueError:
        return None
    if len(partes) == 3:
        return partes[0] * 3600 + partes[1] * 60 + partes[2]
    if len(partes) == 2:
        return partes[0] * 60 + partes[1]
    return None


def processar(dados):
    global primeira_leitura

    # --- alertas enviados ---
    for alerta in dados.get("alertas", []):
        tipo = ORIGEM_TIPO.get(alerta.get("origem"))

        if not tipo:
            continue

        chave = "A|" + alerta.get("data_hora", "") + "|" + \
            alerta.get("mensagem", "")

        if _ja_visto(chave):
            continue

        msg = alerta.get("mensagem", "")

        try:
            quando = datetime.strptime(
                alerta["data_hora"], "%d/%m/%Y %H:%M:%S"
            )
        except (KeyError, ValueError):
            quando = None

        tempo = (
            _campo(msg, "Tempo de espera")
            or _campo(msg, "Tempo de ligação")
        )

        historico.registrar(
            tipo,
            fila=alerta.get("fila", ""),
            ramal=_campo(msg, "Ramal"),
            operador=_campo(msg, "Operador"),
            telefone=_campo(msg, "Telefone"),
            valor_seg=_segundos(tempo),
            detalhe=tempo,
            quando=quando,
        )

    # --- ligações atendidas (deduzidas das ligações em andamento) ---
    agora = time.monotonic()
    presentes = set()

    for l in dados.get("ligacoes", []):
        chave = (str(l.get("ramal")), str(l.get("telefone")))
        presentes.add(chave)

        if chave in ativas:
            ativas[chave] = agora
            continue

        ativas[chave] = agora
        iniciou_agora = (l.get("tempo_segundos") or 0) <= NOVA_LIGACAO_MAX_S

        if primeira_leitura and not iniciou_agora:
            continue  # já estava em andamento antes de começarmos

        historico.registrar(
            "ATENDIDA",
            fila=l.get("fila_origem") or "(fila não identificada)",
            ramal=l.get("ramal", ""),
            operador=l.get("operador", ""),
            telefone=l.get("telefone", ""),
        )

    for chave in list(ativas):
        if chave not in presentes and agora - ativas[chave] > TOLERANCIA_FIM:
            del ativas[chave]

    primeira_leitura = False


def _loop():
    while True:
        try:
            with urlopen(URL_DADOS, timeout=5) as r:
                processar(json.loads(r.read().decode("utf-8")))
        except Exception as erro:
            print(f"[HISTORICO] não consegui ler {URL_DADOS}: {erro}",
                  flush=True)
            time.sleep(8)
        time.sleep(INTERVALO)


@app.route("/")
def raiz():
    return redirect("/dashboard")


@app.route("/dashboard")
def dashboard():
    return render_template("dashboard.html")


@app.route("/api/historico")
def api_historico():
    return jsonify(historico.resumo(
        inicio=request.args.get("inicio"),
        fim=request.args.get("fim"),
        tipo=request.args.get("tipo") or None,
    ))


if __name__ == "__main__":
    historico.iniciar()
    _preparar_tabela_vistos()
    threading.Thread(target=_loop, daemon=True).start()
    print(f"[HISTORICO] lendo {URL_DADOS}", flush=True)
    print(f"[HISTORICO] abra http://127.0.0.1:{PORTA_HISTORICO}/dashboard",
          flush=True)
    app.run(host="127.0.0.1", port=PORTA_HISTORICO, debug=False,
            use_reloader=False)
