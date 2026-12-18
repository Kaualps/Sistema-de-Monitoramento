from flask import Flask, render_template, jsonify, request
from datetime import datetime, timedelta
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

import json
import os
import re
import threading
import time
import unicodedata
import logging

import config
import historico
from coletor import coletor, PAUSAS_COM_LIMITE


app = Flask(__name__)

historico.iniciar()

logging.getLogger("werkzeug").setLevel(logging.ERROR)


WEBHOOKS_TEAMS = {
    "SESDF": os.getenv("TEAMS_WEBHOOK_SESDF", "").strip(),
    "PRODESP": os.getenv("TEAMS_WEBHOOK_PRODESP", "").strip(),
    "SECTI": os.getenv("TEAMS_WEBHOOK_SECTI", "").strip(),
    "TJRO": os.getenv("TEAMS_WEBHOOK_TJRO", "").strip(),
    "ANA": os.getenv("TEAMS_WEBHOOK_ANA", "").strip(),
    "TRE-CE": os.getenv("TEAMS_WEBHOOK_TRE_CE", "").strip(),
    "MCTI": os.getenv("TEAMS_WEBHOOK_MCTI", "").strip(),
    "OPERACIONAL": os.getenv("TEAMS_WEBHOOK_OPERACIONAL", "").strip()
}

# Canal do Teams que recebe os alertas de pausa.
DESTINO_PAUSAS = "OPERACIONAL"


lock_alertas = threading.Lock()

alertas_ligacoes_enviados = set()
alertas_fila_enviados = set()

# id_pausa -> instante (monotonic) em que o alerta foi enviado
alertas_pausas_enviados = {}
pausas_historico_ativas = {}
pausas_excedidas_registradas = set()
operadores_ultimos_registrados = {}

ultimo_tempo_ligacao = {}
ultimo_tempo_fila = {}

visto_ligacao = {}
visto_fila = {}

ultima_tentativa = {}

telefone_do_ramal = {}
fila_da_chamada = {}

historico_alertas = []
MAX_ALERTAS_HISTORICO = 200


LIMITE_FILA_SEGUNDOS = 30

TEMPO_ESQUECER_SEGUNDOS = 180

INTERVALO_NOVA_TENTATIVA_SEGUNDOS = 30

# Pausas TREINAMENTO / FEEDBACK / PORTAL: alerta ao passar de 20 s.
LIMITE_PAUSA_SEGUNDOS = int(
    getattr(config, "LIMITE_PAUSA_SEGUNDOS", 20)
)

LIMITE_LIGACOES_SEGUNDOS = int(
    getattr(config, "LIMITE_LIGACOES_SEGUNDOS", 300)
)

# Por quanto tempo guardar o registro de "alerta já enviado" da pausa.
RETER_ALERTA_PAUSA_SEGUNDOS = 6 * 3600


LIMITES_LIGACOES = {
    "SESDF": LIMITE_LIGACOES_SEGUNDOS,
    "E-CNH SP": LIMITE_LIGACOES_SEGUNDOS,
    "CPTM": LIMITE_LIGACOES_SEGUNDOS
}


DESTINOS_FILAS = {
    "SESDF": "SESDF",
    "E-CNH SP": "PRODESP",
    "CPTM": "PRODESP",
    "SGG-HELP-DESK": "SECTI",
    "SGG-HELP-DESK-TRANSBORDO": "SECTI",
    "TJRO": "TJRO",
    "ANA": "ANA",
    "ANA TRANSBORDO": "ANA",
    "TRE-CE": "TRE-CE",
    "TRE-CE TRANSBORDO": "TRE-CE",
    "MCTI": "MCTI"
}


def log_cmd(tipo, fila="", detalhe=""):
    coletor.log(
        tipo,
        fila=fila,
        detalhe=detalhe
    )


def normalizar(texto):
    texto = unicodedata.normalize(
        "NFKD",
        str(texto or "")
    )

    texto = "".join(
        caractere
        for caractere in texto
        if not unicodedata.combining(caractere)
    )

    texto = texto.upper()
    texto = re.sub(r"[^A-Z0-9]+", " ", texto)

    return " ".join(texto.split())


def identificar_fila(texto_fila):
    fila_normalizada = normalizar(texto_fila)
    texto_completo = f" {fila_normalizada} "

    filas = sorted(
        DESTINOS_FILAS.keys(),
        key=lambda fila: len(normalizar(fila)),
        reverse=True
    )

    for fila in filas:
        nome_normalizado = normalizar(fila)

        if f" {nome_normalizado} " in texto_completo:
            return fila

    return None


def so_digitos(valor):
    return re.sub(r"\D", "", str(valor or ""))


def enviar_teams(destino, mensagem):
    webhook = WEBHOOKS_TEAMS.get(destino, "")

    if not webhook:
        log_cmd(
            "TEAMS",
            destino,
            "webhook não configurado"
        )
        return False

    dados = json.dumps(
        {"text": mensagem},
        ensure_ascii=False
    ).encode("utf-8")

    requisicao = Request(
        webhook,
        data=dados,
        headers={
            "Content-Type": "application/json"
        },
        method="POST"
    )

    try:
        with urlopen(requisicao, timeout=20) as resposta:
            log_cmd(
                "TEAMS",
                destino,
                f"HTTP {resposta.status}"
            )

            return 200 <= resposta.status < 300

    except HTTPError as erro:
        corpo = erro.read().decode(
            "utf-8",
            errors="replace"
        )

        log_cmd(
            "TEAMS",
            destino,
            f"erro HTTP {erro.code}: {corpo[:120]}"
        )

        return False

    except URLError as erro:
        log_cmd(
            "TEAMS",
            destino,
            f"erro de conexão: {erro}"
        )
        return False

    except Exception as erro:
        log_cmd(
            "TEAMS",
            destino,
            f"erro: {erro}"
        )
        return False


def disparar_teams(destino, mensagem, ao_sucesso):
    def tarefa():
        if enviar_teams(destino, mensagem):
            ao_sucesso()

    threading.Thread(
        target=tarefa,
        daemon=True
    ).start()


def registrar_alerta(mensagem, origem, fila):
    alerta = {
        "mensagem": mensagem,
        "origem": origem,
        "fila": fila,
        "data_hora": datetime.now().strftime(
            "%d/%m/%Y %H:%M:%S"
        )
    }

    with lock_alertas:
        historico_alertas.append(alerta)

        if len(historico_alertas) > MAX_ALERTAS_HISTORICO:
            del historico_alertas[
                :len(historico_alertas) - MAX_ALERTAS_HISTORICO
            ]


def converter_tempo_segundos(tempo):
    if tempo is None:
        return None

    try:
        partes = [
            int(parte)
            for parte in str(tempo).strip().split(":")
        ]

        if len(partes) == 3:
            return (
                partes[0] * 3600
                + partes[1] * 60
                + partes[2]
            )

        if len(partes) == 2:
            return partes[0] * 60 + partes[1]

    except (ValueError, TypeError):
        return None

    return None


def obter_tempo_segundos(item):
    tempo = item.get("tempo_segundos")

    if tempo is None:
        tempo = converter_tempo_segundos(
            item.get("tempo_atual")
        )

    return tempo


def atualizar_cronometro(
    ultimos,
    vistos,
    enviados,
    chave,
    tempo,
    agora
):
    with lock_alertas:
        anterior = ultimos.get(chave)

        ultimos[chave] = tempo
        vistos[chave] = agora

        if anterior is not None and tempo < anterior:
            enviados.discard(chave)
            return True

    return False


def esquecer_antigos(ultimos, vistos, enviados, agora):
    with lock_alertas:
        for chave in list(vistos):
            if agora - vistos[chave] > TEMPO_ESQUECER_SEGUNDOS:
                vistos.pop(chave, None)
                ultimos.pop(chave, None)
                enviados.discard(chave)

        for chave in list(ultima_tentativa):
            if agora - ultima_tentativa[chave] > TEMPO_ESQUECER_SEGUNDOS:
                del ultima_tentativa[chave]


def pode_tentar(chave, agora):
    with lock_alertas:
        ultima = ultima_tentativa.get(chave)

        if (
            ultima is not None
            and agora - ultima < INTERVALO_NOVA_TENTATIVA_SEGUNDOS
        ):
            return False

        ultima_tentativa[chave] = agora
        return True


def verificar_alertas_ligacoes(ligacoes):
    agora = time.monotonic()

    if ligacoes is not None:
        for ligacao in ligacoes:
            ramal = str(
                ligacao.get("ramal", "")
            ).strip()

            if not ramal:
                continue

            nome = ligacao.get(
                "operador",
                ligacao.get("nome", "Não identificado")
            )

            tempo = obter_tempo_segundos(ligacao)

            if tempo is None:
                continue

            telefone_lido = so_digitos(
                ligacao.get("telefone")
            )

            reiniciou = atualizar_cronometro(
                ultimo_tempo_ligacao,
                visto_ligacao,
                alertas_ligacoes_enviados,
                ramal,
                tempo,
                agora
            )

            with lock_alertas:
                if reiniciou:
                    telefone_do_ramal.pop(ramal, None)
                    fila_da_chamada.pop(ramal, None)

                    ultima_tentativa.pop(
                        ("ligacao", ramal),
                        None
                    )

                telefone_anterior = telefone_do_ramal.get(ramal)

                if (
                    telefone_lido
                    and telefone_anterior
                    and telefone_lido != telefone_anterior
                ):
                    alertas_ligacoes_enviados.discard(ramal)
                    fila_da_chamada.pop(ramal, None)

                    ultima_tentativa.pop(
                        ("ligacao", ramal),
                        None
                    )

                if telefone_lido:
                    telefone_do_ramal[ramal] = telefone_lido

                telefone = telefone_do_ramal.get(ramal)

                fila = fila_da_chamada.get(ramal)

            # Usa a fila identificada pelo coletor.
            # Isso inclui a fila encontrada pela coluna Filas
            # quando o telefone não apareceu na tabela de espera.
            fila_confirmada = identificar_fila(
                ligacao.get("fila_origem")
            )

            if fila_confirmada in LIMITES_LIGACOES:
                with lock_alertas:
                    fila_anterior = fila_da_chamada.get(ramal)
                    fila_da_chamada[ramal] = fila_confirmada

                fila = fila_confirmada

                if fila_anterior != fila_confirmada:
                    log_cmd(
                        "MONITORAR",
                        fila,
                        f"Ramal {ramal} atendeu "
                        f"{telefone or 'telefone não informado'}"
                    )

            if not fila:
                continue

            limite_ligacao = LIMITES_LIGACOES.get(
                fila,
                LIMITE_LIGACOES_SEGUNDOS
            )

            if tempo <= limite_ligacao:
                continue

            with lock_alertas:
                if ramal in alertas_ligacoes_enviados:
                    continue

            chave_tentativa = ("ligacao", ramal)

            if not pode_tentar(chave_tentativa, agora):
                continue

            tempo_texto = ligacao.get("tempo_atual", "")

            mensagem = (
                "🚨 ALERTA DE LIGAÇÃO EXCEDIDA\n\n"
                f"Telefone: {telefone or 'Não identificado'}\n"
                f"Ramal: {ramal}\n"
                f"Operador: {nome}\n"
                f"Tempo de ligação: {tempo_texto}"
            )

            def ao_sucesso(
                ramal=ramal,
                mensagem=mensagem,
                fila=fila,
                nome=nome,
                tempo_texto=tempo_texto,
                telefone=telefone,
                tempo=tempo
            ):
                with lock_alertas:
                    alertas_ligacoes_enviados.add(ramal)

                registrar_alerta(
                    mensagem,
                    "Ligação excedida",
                    fila
                )

                historico.registrar(
                    "ALERTA_LIGACAO",
                    fila=fila,
                    ramal=ramal,
                    operador=nome,
                    telefone=telefone,
                    valor_seg=tempo,
                    detalhe=tempo_texto
                )

                log_cmd(
                    "ALERTA",
                    fila,
                    f"ligação excedida | {nome} | "
                    f"Ramal {ramal} | {tempo_texto}"
                )

            disparar_teams(
                DESTINOS_FILAS.get(fila, "OPERACIONAL"),
                mensagem,
                ao_sucesso
            )

    esquecer_antigos(
        ultimo_tempo_ligacao,
        visto_ligacao,
        alertas_ligacoes_enviados,
        agora
    )

    with lock_alertas:
        for ramal in list(telefone_do_ramal):
            if ramal not in visto_ligacao:
                del telefone_do_ramal[ramal]

        for ramal in list(fila_da_chamada):
            if ramal not in visto_ligacao:
                del fila_da_chamada[ramal]


def verificar_alertas_fila(ligacoes_fila):
    agora = time.monotonic()

    if ligacoes_fila is not None:
        for ligacao in ligacoes_fila:
            fila = identificar_fila(
                str(ligacao.get("fila", "")).strip()
            )

            if not fila:
                continue

            telefone = so_digitos(
                ligacao.get("telefone")
            )

            if not telefone:
                continue

            tempo = obter_tempo_segundos(ligacao)

            if tempo is None:
                continue

            chave = (
                fila,
                telefone
            )

            atualizar_cronometro(
                ultimo_tempo_fila,
                visto_fila,
                alertas_fila_enviados,
                chave,
                tempo,
                agora
            )

            if tempo <= LIMITE_FILA_SEGUNDOS:
                continue

            with lock_alertas:
                if chave in alertas_fila_enviados:
                    continue

            chave_tentativa = (
                "fila",
                fila,
                telefone
            )

            if not pode_tentar(chave_tentativa, agora):
                continue

            tempo_texto = ligacao.get("tempo_atual", "")

            mensagem = (
                "🚨 ALERTA DE LIGAÇÃO EM FILA\n\n"
                f"Fila: {fila}\n"
                f"Tempo de espera: {tempo_texto}\n"
                f"Telefone: {telefone}"
            )

            def ao_sucesso(
                chave=chave,
                mensagem=mensagem,
                fila=fila,
                telefone=telefone,
                tempo_texto=tempo_texto,
                tempo=tempo
            ):
                with lock_alertas:
                    alertas_fila_enviados.add(chave)

                registrar_alerta(
                    mensagem,
                    "Ligação em fila",
                    fila
                )

                historico.registrar(
                    "ALERTA_FILA",
                    fila=fila,
                    telefone=telefone,
                    valor_seg=tempo,
                    detalhe=tempo_texto
                )

                log_cmd(
                    "ALERTA",
                    fila,
                    f"em fila há {tempo_texto} | {telefone}"
                )

            disparar_teams(
                DESTINOS_FILAS[fila],
                mensagem,
                ao_sucesso
            )

    # Só esquece alertas antigos quando a tabela de fila foi lida.
    # Com a navegação entre páginas, a fila fica oculta por vários
    # minutos; esquecer nesse intervalo repetiria alertas já enviados.
    if ligacoes_fila is not None:
        esquecer_antigos(
            ultimo_tempo_fila,
            visto_fila,
            alertas_fila_enviados,
            agora
        )


def verificar_alertas_pausas(pausas):
    """
    Regra 1: TREINAMENTO / FEEDBACK / PORTAL -> alerta ao passar
             de LIMITE_PAUSA_SEGUNDOS (não espera o relógio ficar
             vermelho).
    Regra 2: demais pausas -> alerta quando o relógio ficar vermelho.

    Cada pausa recebe um id_pausa único do coletor. Um alerta por id:
    se o operador sai da pausa e entra em outra, o id muda e um novo
    alerta é permitido.
    """
    # None = tabela de pausas não visível agora; nada a avaliar.
    if pausas is None:
        return

    agora = time.monotonic()

    with lock_alertas:
        for id_pausa in list(alertas_pausas_enviados):
            enviado_em = alertas_pausas_enviados[id_pausa]

            if agora - enviado_em > RETER_ALERTA_PAUSA_SEGUNDOS:
                del alertas_pausas_enviados[id_pausa]

    for pausa in pausas:
        id_pausa = pausa.get("id_pausa")

        if not id_pausa:
            continue

        tempo = obter_tempo_segundos(pausa)

        if tempo is None:
            continue

        tipo = pausa.get("tipo_pausa")
        motivo_pausa = pausa.get("motivo_pausa")
        limite_pausa = pausa.get("limite_pausa")
        vermelho = bool(pausa.get("vermelho"))

        if tipo in PAUSAS_COM_LIMITE:
            if tempo <= LIMITE_PAUSA_SEGUNDOS:
                continue

            motivo = (
                f"limite de {LIMITE_PAUSA_SEGUNDOS} segundos excedido"
            )
            nome_pausa = motivo_pausa or tipo

        else:
            # Pausa "OUTRA" (ou tipo ainda não identificado):
            # só alerta quando o relógio ficar vermelho.
            if not vermelho:
                continue

            motivo = "relógio vermelho no Advance Telecom"
            # Sem identificação do tipo: não mostra o nome da pausa.
            nome_pausa = motivo_pausa or (
                "Outra pausa" if tipo == "OUTRA" else None
            )

        if id_pausa not in pausas_excedidas_registradas:
            historico.marcar_pausa_excedida(id_pausa)
            pausas_excedidas_registradas.add(id_pausa)

        with lock_alertas:
            if id_pausa in alertas_pausas_enviados:
                continue

        if not pode_tentar(("pausa", id_pausa), agora):
            continue

        nome = pausa.get("nome") or "Não identificado"
        ramal = pausa.get("ramal", "")
        tempo_texto = pausa.get("tempo_atual", "")

        mensagem = (
            "🚨 ALERTA DE PAUSA EXCEDIDA\n\n"
            f"Operador: {nome}\n"
            f"Ramal: {ramal}\n"
            f"Pausa: {nome_pausa or 'Não identificada'}\n"
            f"Limite da pausa: {limite_pausa or 'Não identificado'}"
        )
    

        def ao_sucesso(
            id_pausa=id_pausa,
            mensagem=mensagem,
            nome=nome,
            ramal=ramal,
            nome_pausa=nome_pausa,
            tempo_texto=tempo_texto
        ):
            with lock_alertas:
                alertas_pausas_enviados[id_pausa] = time.monotonic()

            registrar_alerta(
                mensagem,
                "Pausa excedida",
                nome_pausa or "Pausa"
            )

            historico.registrar(
                "ALERTA_PAUSA",
                fila=nome_pausa or "Pausa",
                ramal=ramal,
                operador=nome,
                valor_seg=converter_tempo_segundos(tempo_texto),
                detalhe=tempo_texto
            )

            log_cmd(
                "ALERTA",
                "PAUSA",
                f"pausa excedida | {nome} | Ramal {ramal} | "
                f"{nome_pausa or 'relógio vermelho'} | {tempo_texto}"
            )

        disparar_teams(
            DESTINO_PAUSAS,
            mensagem,
            ao_sucesso
        )


def registrar_ligacao_finalizada(atendimento):
    """Grava uma ligação concluída para os indicadores individuais."""
    duracao = atendimento.get("duracao") or atendimento.get("tempo_atual") or ""
    historico.registrar(
        "ATENDIDA",
        fila=atendimento.get("fila", ""),
        ramal=atendimento.get("ramal", ""),
        operador=atendimento.get("operador", ""),
        telefone=atendimento.get("telefone", ""),
        valor_seg=converter_tempo_segundos(duracao),
        detalhe=f"Duração {duracao}" if duracao else "Duração não registrada"
    )


def registrar_historico_pausas(pausas):
    """
    Registra início, atualização e fim das pausas.
    None significa que a tela de pausas está oculta; nesse caso,
    não encerra nenhuma sessão.
    """
    if pausas is None:
        return

    presentes = set()
    agora = datetime.now()

    for pausa in pausas:
        id_pausa = str(pausa.get("id_pausa") or "").strip()
        if not id_pausa:
            continue

        presentes.add(id_pausa)
        ramal = str(pausa.get("ramal") or "").strip()
        operador = str(pausa.get("nome") or "").strip()
        tipo = (
            pausa.get("motivo_pausa")
            or pausa.get("tipo_pausa")
            or "Não identificada"
        )
        tempo_seg = obter_tempo_segundos(pausa)

        if id_pausa not in pausas_historico_ativas:
            inicio_estimado = agora - timedelta(seconds=max(0, tempo_seg or 0))
            historico.iniciar_pausa(
                id_pausa,
                tipo=tipo,
                operador=operador,
                ramal=ramal,
                quando=inicio_estimado
            )
            pausas_historico_ativas[id_pausa] = {
                "ramal": ramal,
                "operador": operador,
                "tipo": tipo,
                "duracao_seg": tempo_seg
            }
        else:
            registro = pausas_historico_ativas[id_pausa]
            registro["duracao_seg"] = tempo_seg

            # Complementa o histórico quando o coletor consegue identificar
            # o tipo da pausa alguns ciclos depois do início.
            if (
                (tipo and tipo != registro.get("tipo"))
                or (operador and operador != registro.get("operador"))
                or (ramal and ramal != registro.get("ramal"))
            ):
                historico.iniciar_pausa(
                    id_pausa,
                    tipo=tipo,
                    operador=operador,
                    ramal=ramal
                )
                registro["tipo"] = tipo
                registro["operador"] = operador or registro.get("operador", "")
                registro["ramal"] = ramal or registro.get("ramal", "")

        # Marca a excedência no banco mesmo que o Teams esteja indisponível.
        tipo_normalizado = normalizar(tipo)
        excedeu = (
            tipo_normalizado in {
                normalizar(item) for item in PAUSAS_COM_LIMITE
            }
            and (tempo_seg or 0) > LIMITE_PAUSA_SEGUNDOS
        ) or (
            tipo_normalizado not in {
                normalizar(item) for item in PAUSAS_COM_LIMITE
            }
            and bool(pausa.get("vermelho"))
        )

        if excedeu and id_pausa not in pausas_excedidas_registradas:
            historico.marcar_pausa_excedida(id_pausa)
            pausas_excedidas_registradas.add(id_pausa)

    # A lista vazia só é recebida quando a tabela de pausas foi lida
    # e está sem operadores. Assim, podemos finalizar os que saíram.
    for id_pausa in list(pausas_historico_ativas):
        if id_pausa in presentes:
            continue

        registro = pausas_historico_ativas.pop(id_pausa)
        historico.finalizar_pausa(
            id_pausa,
            duracao_seg=registro.get("duracao_seg")
        )
        pausas_excedidas_registradas.discard(id_pausa)


def processar_alertas_coletor(
    operadores,
    ligacoes,
    ligacoes_fila,
    pausas=None
):
    if operadores is not None:
        lista_atual = {}
        for item in operadores:
            ramal = str(item.get("ramal") or "").strip()
            nome = str(item.get("nome") or "").strip()
            if ramal and nome:
                lista_atual[ramal] = nome

        if lista_atual and lista_atual != operadores_ultimos_registrados:
            historico.registrar_operadores([
                {"ramal": ramal, "nome": nome}
                for ramal, nome in lista_atual.items()
            ])
            operadores_ultimos_registrados.clear()
            operadores_ultimos_registrados.update(lista_atual)

    registrar_historico_pausas(pausas)
    verificar_alertas_fila(ligacoes_fila)
    verificar_alertas_ligacoes(ligacoes)
    verificar_alertas_pausas(pausas)


def pendencias_pagina(pagina, pausas, ligacoes_fila):
    """
    Usada pelo coletor para decidir quando pode clicar em Alternar.
    Retorna True enquanto ainda há alerta a enviar na página atual.

    PAUSAS: qualquer operador em pausa ainda não alertado.
    FILA:   qualquer ligação que já passou do limite e ainda não
            foi alertada (as que estão dentro do limite não seguram
            a troca de página).
    """
    if pagina == "PAUSAS":
        with lock_alertas:
            return any(
                pausa.get("id_pausa")
                and pausa["id_pausa"] not in alertas_pausas_enviados
                for pausa in (pausas or [])
            )

    if pagina == "FILA":
        for ligacao in (ligacoes_fila or []):
            fila = identificar_fila(
                str(ligacao.get("fila", "")).strip()
            )

            telefone = so_digitos(ligacao.get("telefone"))
            tempo = obter_tempo_segundos(ligacao)

            if not fila or not telefone or tempo is None:
                continue

            if tempo <= LIMITE_FILA_SEGUNDOS:
                continue

            with lock_alertas:
                if (fila, telefone) not in alertas_fila_enviados:
                    return True

    return False


coletor.definir_callback_alertas(
    processar_alertas_coletor
)

coletor.definir_callback_ligacao_finalizada(
    registrar_ligacao_finalizada
)

coletor.definir_verificador_pendencias(
    pendencias_pagina
)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/historico")
def pagina_historico():
    return render_template("dashboard.html")


@app.route("/api/historico")
def api_historico():
    dados = historico.resumo(
        inicio=request.args.get("inicio"),
        fim=request.args.get("fim"),
        tipo_pausa=request.args.get("tipo_pausa") or None
    )
    return jsonify(dados)


@app.route("/api/dados")
def api_dados():
    estado = coletor.obter_estado()

    with lock_alertas:
        alertas = list(reversed(historico_alertas))

    return jsonify({
        "ligacoes": estado.get("ligacoes", []),
        "ligacoes_fila": estado.get("ligacoes_fila", []),
        "pausas": estado.get("pausas", []),
        "alertas": alertas,
        "conectado": estado.get("conectado", False),
        "erro": estado.get("erro"),
        "ultima_atualizacao": estado.get("ultima_atualizacao")
    })


@app.route("/api/alertas")
def api_alertas():
    with lock_alertas:
        alertas = list(reversed(historico_alertas))

    return jsonify({
        "alertas": alertas
    })


@app.route("/api/status")
def api_status():
    estado = coletor.obter_estado()

    return jsonify({
        "conectado": estado.get("conectado", False),
        "erro": estado.get("erro"),
        "ultima_atualizacao": estado.get("ultima_atualizacao")
    })


if __name__ == "__main__":
    coletor.iniciar()

    app.run(
        host=getattr(config, "HOST", "127.0.0.1"),
        port=getattr(config, "PORT", 5000),
        debug=False,
        use_reloader=False
    )