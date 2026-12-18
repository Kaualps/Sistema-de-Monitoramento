import os
import re
import shutil
import threading
import time
import unicodedata
from collections import deque
from datetime import datetime

from playwright.sync_api import sync_playwright

import config


print(
    f"[COLETOR] Arquivo carregado: {os.path.abspath(__file__)}",
    flush=True
)


SPEC_TABELAS = {
    "fila": {
        "obrigatorias": {
            "telefone": ["telefone", "numero"],
            "fila": ["fila"]
        },
        "opcionais": {
            "tempo": ["em espera", "espera", "tempo", "tempo em espera"]
        }
    },
    "operadores": {
        "obrigatorias": {
            "nome": ["nome"],
            "ramal": ["ramal"],
            "ligacao": ["ligacao"]
        },
        "opcionais": {
            "filas": ["filas", "fila"]
        }
    }
}


FILAS_RECONHECIDAS = [
    "SGG-HELP-DESK-TRANSBORDO",
    "SGG-HELP-DESK",
    "TRE-CE-TRANSBORDO",
    "TRE-CE",
    "ANA TRANSBORDO",
    "ANA",
    "E-CNH SP",
    "CPTM",
    "SESDF",
    "TJRO",
    "MCTI"
]


# Pausas que possuem limite próprio (20 segundos).
# Qualquer outra pausa é monitorada pela cor do relógio.
PAUSAS_COM_LIMITE = [
    "TREINAMENTO",
    "FEEDBACK",
    "PORTAL"
]


JS_LER_TABELAS = r"""
(specs) => {
    const normalizar = texto =>
        (texto || "")
        .normalize("NFD")
        .replace(/[\u0300-\u036f]/g, "")
        .toLowerCase()
        .replace(/click\s+to\s+sort\s+(ascending|descending)/gi, " ")
        .replace(/click\s+to\s+clear\s+sorting/gi, " ")
        .replace(/sort\s+(ascending|descending)/gi, " ")
        .replace(/clear\s+sorting/gi, " ")
        .replace(/[^a-z0-9]+/g, " ")
        .trim();

    const tabelas = Array.from(document.querySelectorAll("table"))
        .filter(t => t.getClientRects().length > 0)
        .map(tabela => {
            const cab = Array.from(tabela.rows).find(
                tr => tr.querySelector("th")
            );

            if (!cab) return null;

            return {
                tabela,
                cabecalhos: Array.from(cab.children).map(
                    c => normalizar(c.innerText || c.textContent)
                )
            };
        });

    const ler = spec => {
        let vazia = false;

        for (const item of tabelas) {
            if (!item) continue;

            const posicoes = {};
            let completa = true;

            for (const [campo, aceitos] of Object.entries(spec.obrigatorias)) {
                const i = item.cabecalhos.findIndex(
                    c => aceitos.includes(c)
                );

                if (i < 0) {
                    completa = false;
                    break;
                }

                posicoes[campo] = i;
            }

            if (!completa) continue;

            for (const [campo, aceitos] of Object.entries(spec.opcionais)) {
                const i = item.cabecalhos.findIndex(
                    c => aceitos.includes(c)
                );

                if (i >= 0) {
                    posicoes[campo] = i;
                }
            }

            const linhas = Array.from(item.tabela.rows).filter(tr =>
                tr.querySelector("td") &&
                tr.getClientRects().length > 0
            );

            if (!linhas.length) {
                vazia = true;
                continue;
            }

            return linhas.map(tr => {
                const dados = {};

                for (const [campo, i] of Object.entries(posicoes)) {
                    const celula = tr.children[i];

                    dados[campo] = celula
                        ? (celula.innerText || "").trim()
                        : "";
                }

                return dados;
            });
        }

        return vazia ? [] : null;
    };

    const resultado = {
        fila: ler(specs.fila),
        operadores: ler(specs.operadores)
    };

    resultado.aviso_fila_vazia =
        resultado.fila === null &&
        /n.o h. chamadas em fila/i.test(
            document.body ? document.body.textContent : ""
        );

    return resultado;
}
"""


# ----------------------------------------------------------------------
# JavaScript do monitoramento de pausas
# ----------------------------------------------------------------------
# Trecho comum: localiza a tabela "Operadores em pausa" pelos cabeçalhos
# Nome / Ramal / Tempo em Pausa (Atual) / Detalhes.
JS_BASE_PAUSAS = r"""
    const normalizar = texto =>
        (texto || "")
        .normalize("NFD")
        .replace(/[\u0300-\u036f]/g, "")
        .toLowerCase()
        .replace(/click\s+to\s+sort\s+(ascending|descending)/gi, " ")
        .replace(/click\s+to\s+clear\s+sorting/gi, " ")
        .replace(/sort\s+(ascending|descending)/gi, " ")
        .replace(/clear\s+sorting/gi, " ")
        .replace(/[^a-z0-9]+/g, " ")
        .trim();

    const acharTabelaPausas = () => {
        for (const tabela of document.querySelectorAll("table")) {
            if (tabela.getClientRects().length === 0) continue;

            const cab = Array.from(tabela.rows).find(
                tr => tr.querySelector("th")
            );

            if (!cab) continue;

            const cabs = Array.from(cab.children).map(
                c => normalizar(c.innerText || c.textContent)
            );

            const idx = {
                nome: cabs.findIndex(c => c === "nome"),
                ramal: cabs.findIndex(c => c === "ramal"),
                atual: cabs.findIndex(
                    c => c.includes("pausa")
                        && c.includes("atual")
                        && !c.includes("total")
                ),
                total: cabs.findIndex(
                    c => c.includes("pausa")
                        && (c.includes("total") || c.includes("hoje"))
                ),
                detalhes: cabs.findIndex(c => c === "detalhes")
            };

            if (
                idx.nome < 0 || idx.ramal < 0
                || idx.atual < 0 || idx.detalhes < 0
            ) continue;

            const maior = Math.max(...Object.values(idx));

            const linhas = Array.from(tabela.rows).filter(tr =>
                tr.querySelector("td")
                && tr.getClientRects().length > 0
                && tr.children.length > maior
            );

            return { tabela, idx, linhas };
        }

        return null;
    };
"""


JS_LER_PAUSAS = (
    "() => {\n"
    + JS_BASE_PAUSAS
    + r"""
    const ehVermelho = cor => {
        const m = (cor || "").match(
            /rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)(?:[,\s/]+([\d.]+))?\s*\)/
        );

        if (!m) return false;

        const r = +m[1], g = +m[2], b = +m[3];
        const a = m[4] === undefined ? 1 : +m[4];

        return a > 0.3 && r >= 170 && g <= 100 && b <= 100;
    };

    const classeVermelha = el =>
        /(danger|vermelh|(^|[\s_-])red([\s_-]|$)|critic|excedid)/i.test(
            el.getAttribute("class") || ""
        );

    const achado = acharTabelaPausas();

    if (!achado) {
        // Sem ninguém em pausa o sistema não desenha a tabela: mostra
        // o aviso "Não há operadores em pausa". Leitura válida e vazia.
        const aviso = Array.from(document.querySelectorAll(".alert")).find(
            e => e.getClientRects().length > 0
                && normalizar(e.innerText || "").includes(
                    "nao ha operadores em pausa"
                )
        );

        return aviso ? [] : null;
    }

    const { idx, linhas } = achado;

    return linhas.map(tr => {
        const celula = tr.children[idx.atual];
        const elementos = [celula, ...celula.querySelectorAll("*")];

        let vermelho = false;
        const cores = [];

        for (const el of elementos) {
            const estilo = getComputedStyle(el);

            for (const cor of [
                estilo.color,
                estilo.backgroundColor,
                estilo.fill
            ]) {
                if (cor && !cores.includes(cor)) cores.push(cor);
                if (ehVermelho(cor)) vermelho = true;
            }

            if (classeVermelha(el)) vermelho = true;
        }

        const det = tr.children[idx.detalhes];

        return {
            nome: (tr.children[idx.nome].innerText || "").trim(),
            ramal: (tr.children[idx.ramal].innerText || "").trim(),
            tempo_atual: (celula.innerText || "").trim(),
            tempo_total: idx.total >= 0
                ? (tr.children[idx.total].innerText || "").trim()
                : "",
            vermelho,
            cores: cores.slice(0, 8),
            tem_olho: !!det && (
                !!det.querySelector(
                    "a, button, i, svg, img, span, div, " +
                    "[onclick], [role='button'], [tabindex]"
                )
            )
        };
    });
}
"""
)


# Marca o ícone de olho da linha do ramal para o Playwright clicar.
JS_MARCAR_OLHO = (
    "(ramal) => {\n"
    + JS_BASE_PAUSAS
    + r"""
    const achado = acharTabelaPausas();

    if (!achado) return false;

    document.querySelectorAll("[data-coletor-alvo]").forEach(
        e => e.removeAttribute("data-coletor-alvo")
    );

    for (const tr of achado.linhas) {
        const r = (
            tr.children[achado.idx.ramal].innerText || ""
        ).trim();

        if (r !== ramal) continue;

        const celula = tr.children[achado.idx.detalhes];

        if (!celula) return false;

        const seletores = [
            "a",
            "button",
            "[role='button']",
            "[onclick]",
            "[tabindex]",
            "i",
            "svg",
            "img",
            "span",
            "div"
        ];

        const elementos = Array.from(
            celula.querySelectorAll(seletores.join(","))
        );

        const clicaveis = elementos.filter(el => {
            if (el.getClientRects().length === 0) return false;

            const estilo = getComputedStyle(el);
            const atributos = [
                el.getAttribute("aria-label"),
                el.getAttribute("title"),
                el.getAttribute("class")
            ].join(" ").toLowerCase();

            return (
                el.matches(
                    "a, button, [role='button'], [onclick], [tabindex]"
                ) ||
                /eye|olho|visibility|view|detalhe|fa-eye|icon-eye/.test(
                    atributos
                ) ||
                estilo.cursor === "pointer"
            );
        });

        const alvo = clicaveis.find(el =>
            el.matches("a, button, [role='button'], [onclick], [tabindex]")
        ) || clicaveis[0];

        if (!alvo) return false;

        alvo.setAttribute("data-coletor-alvo", "1");

        return true;
    }

    return false;
}
"""
)

# Marca o botão "Alternar" (azul). No sistema ele é um
# <div class="badge change-icon"> dentro de #right-panel, e NÃO um <button>.
JS_MARCAR_ALTERNAR = r"""
() => {
    const norm = t =>
        (t || "")
        .normalize("NFD")
        .replace(/[\u0300-\u036f]/g, "")
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, " ")
        .trim();

    document.querySelectorAll("[data-coletor-alvo]").forEach(
        e => e.removeAttribute("data-coletor-alvo")
    );

    const preferido = document.querySelector(
        "#right-panel .queue-table-title .change-icon"
    );

    if (preferido && preferido.getClientRects().length > 0) {
        preferido.setAttribute("data-coletor-alvo", "1");
        return true;
    }

    const alvo = Array.from(document.querySelectorAll(
        "button, a, .btn, .badge, [role='button'], "
        + "input[type='button'], div, span"
    )).find(e =>
        e.getClientRects().length > 0
        && norm(e.innerText || e.value || e.textContent) === "alternar"
    );

    if (!alvo) return false;

    alvo.setAttribute("data-coletor-alvo", "1");
    return true;
}
"""


# O painel da direita vem em modo "Auto" (troca sozinho a cada ~13 s).
# O robô precisa dele em "Fixo", senão a página muda fora de hora.
JS_MARCAR_MODO_FIXO = r"""
() => {
    const norm = t =>
        (t || "")
        .normalize("NFD")
        .replace(/[\u0300-\u036f]/g, "")
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, " ")
        .trim();

    document.querySelectorAll("[data-coletor-alvo]").forEach(
        e => e.removeAttribute("data-coletor-alvo")
    );

    const botao = document.querySelector(
        "#right-panel .queue-table-title .mode-icon"
    );

    if (!botao || botao.getClientRects().length === 0) return false;

    if (norm(botao.innerText || botao.textContent) !== "auto") {
        return false;
    }

    botao.setAttribute("data-coletor-alvo", "1");
    return true;
}
"""


JS_LIMPAR_MARCA = r"""
() => {
    document.querySelectorAll("[data-coletor-alvo]").forEach(
        e => e.removeAttribute("data-coletor-alvo")
    );
}
"""

JS_MARCAR_EXPANSAO_LIGACOES = r"""
() => {
    document.querySelectorAll("[data-coletor-alvo]").forEach(
        e => e.removeAttribute("data-coletor-alvo")
    );

    const candidatos = Array.from(
        document.querySelectorAll("button, a, [role='button'], [tabindex], span, div")
    ).filter(e => {
        if (e.getClientRects().length === 0) return false;
        const texto = (e.innerText || e.textContent || "").trim();
        return /^\+\d+(?:\s+(?:fil|liga|outra|item|mais))?/i.test(texto);
    });

    if (!candidatos.length) return false;

    const alvo = candidatos.find(e =>
        e.matches("button, a, [role='button'], [tabindex]")
    ) || candidatos.find(e => getComputedStyle(e).cursor === "pointer");

    if (!alvo) return false;

    alvo.setAttribute("data-coletor-alvo", "1");
    return true;
}
"""


# Lê o título visível do painel da direita (muda a cada "Alternar").
JS_PAGINA_PAINEL = r"""
() => {
    const norm = t =>
        (t || "")
        .normalize("NFD")
        .replace(/[\u0300-\u036f]/g, "")
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, " ")
        .trim();

    const titulos = [
        ["ligacoes em fila", "FILA"],
        ["operadores em pausa", "PAUSAS"],
        ["avisos ativos na ura", "URA"]
    ];

    if (!document.body) return null;

    const walker = document.createTreeWalker(
        document.body,
        NodeFilter.SHOW_TEXT
    );

    let no;

    while ((no = walker.nextNode())) {
        const texto = norm(no.nodeValue);

        if (!texto || texto.length > 60) continue;

        for (const [titulo, pagina] of titulos) {
            if (!texto.startsWith(titulo)) continue;

            const el = no.parentElement;

            if (el && el.getClientRects().length > 0) {
                return pagina;
            }
        }
    }

    return null;
}
"""


# Lê o modal de detalhes da pausa (PauseDetails.vue do sistema):
#   div.custom-modal-backdrop > section.custom-modal
#     .custom-modal-header (.user-info "Nome (ramal)" + div.close-button)
#     .custom-modal-body: .table-header (div.header-cell: Fila, Motivo,
#       Tempo Máximo de Pausa, Duração) + .table-body > table > tr > td
# O cabeçalho NÃO usa <th>; por isso a leitura é pelas classes do sistema.
JS_LER_MODAL_PAUSA = r"""
() => {
    const norm = t =>
        (t || "")
        .normalize("NFD")
        .replace(/[\u0300-\u036f]/g, "")
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, " ")
        .trim();

    const modal = Array.from(
        document.querySelectorAll(".custom-modal")
    ).find(e => e.getClientRects().length > 0);

    if (!modal) return null;

    const texto = (modal.innerText || "").trim();

    const info = modal.querySelector(".user-info");
    const titulo = info ? (info.innerText || "").trim() : "";

    const cabs = Array.from(
        modal.querySelectorAll(".table-header .header-cell")
    ).map(c => norm(c.innerText || c.textContent));

    const iMotivo = cabs.findIndex(c => c === "motivo");
    const iMaximo = cabs.findIndex(c => c.includes("tempo maximo"));

    const motivos = [];
    const maximos = [];

    for (const tr of modal.querySelectorAll(".table-body tr")) {
        if (iMotivo >= 0 && tr.children[iMotivo]) {
            const valor = (
                tr.children[iMotivo].innerText
                || tr.children[iMotivo].textContent
                || ""
            ).trim();

            if (valor && valor !== "-") motivos.push(valor);
        }

        if (iMaximo >= 0 && tr.children[iMaximo]) {
            const valor = (
                tr.children[iMaximo].innerText
                || tr.children[iMaximo].textContent
                || ""
            ).trim();

            if (valor && valor !== "-") maximos.push(valor);
        }
    }

    return { titulo, texto, motivos, maximos };
}
"""


# True enquanto o modal de detalhes da pausa estiver aberto.
JS_MODAL_ABERTO = r"""
() => Array.from(
    document.querySelectorAll(".custom-modal, .custom-modal-backdrop")
).some(e => e.getClientRects().length > 0)
"""


# Marca o "X" do modal: <div class="close-button"><i class="fas fa-times">.
JS_MARCAR_FECHAR_CLOSE_BUTTON = r"""
() => {
    document.querySelectorAll("[data-coletor-alvo]").forEach(
        e => e.removeAttribute("data-coletor-alvo")
    );

    const alvo = Array.from(
        document.querySelectorAll(".custom-modal .close-button")
    ).find(e => e.getClientRects().length > 0);

    if (!alvo) return false;

    alvo.setAttribute("data-coletor-alvo", "1");
    return true;
}
"""


# Último recurso: clique direto (JavaScript) no X do modal.
JS_FECHAR_MODAL = r"""
() => {
    const alvo = Array.from(
        document.querySelectorAll(".custom-modal .close-button")
    ).find(e => e.getClientRects().length > 0);

    if (!alvo) return false;

    alvo.click();
    return true;
}
"""


class ColetorLigacoes:
    def __init__(self):
        self.estado = {
            "ligacoes": [],
            "ligacoes_fila": [],
            "pausas": [],
            "conectado": False,
            "erro": None,
            "ultima_atualizacao": None
        }

        self.lock = threading.Lock()
        self.thread = None
        self.executando = False
        self.callback_alertas = None
        self.callback_ligacao_finalizada = None

        self.playwright = None
        self.browser = None
        self.page = None

        self.telefones_em_fila = {}
        self.telefones_pendentes = {}
        self.atendimentos_identificados = {}

        self.tempo_maximo_pendente = 120
        self.tempo_tolerancia_ativo = 5

        # --- Pausas ---
        # ramal -> registro da pausa atual (id, tipo, último tempo...)
        self.pausas_ativas = {}
        self.seq_pausa = 0
        self.instancia_id = str(int(time.time() * 1000))
        self.frame_pausas = None
        self.modal_preso = False
        self._ultimo_modo = 0.0
        self._ultima_expansao_ligacoes = 0.0

        # Identificação do tipo da pausa (clique no olho + leitura do
        # modal). LIGADA por padrão. Para desligar (só relógio vermelho):
        # IDENTIFICAR_TIPO_PAUSA = False no config.py.
        self.identificar_tipo_pausa = bool(
            getattr(config, "IDENTIFICAR_TIPO_PAUSA", True)
        )

        # Tolerância (s) na comparação do cronômetro para detectar
        # que se trata de uma NOVA pausa do mesmo ramal.
        self.tolerancia_pausa = 10

        # Se a tabela de pausas ficar oculta (troca de página), o
        # operador só é esquecido depois deste tempo sem ser visto.
        self.tempo_esquecer_pausa = float(
            getattr(config, "TEMPO_ESQUECER_PAUSA", 900)
        )

        # Se o tipo da pausa não puder ser lido, tenta de novo após
        # este intervalo (s).
        self.intervalo_reconsulta_tipo = 10

        # --- Navegação entre páginas (botão "Alternar") ---
        # Ciclo: Operadores em pausa -> Avisos Ativos na URA
        #        -> Ligações em fila -> (volta ao início)
        self.navegacao_ativa = bool(
            getattr(config, "NAVEGACAO_AUTOMATICA", True)
        )

                # Tempo de permanência em cada página: 2 minutos.
        self.tempo_maximo_pagina = 120
        
        # Tempo mínimo na página (deixa a tela carregar após o clique).
        self.espera_minima_pagina = float(
            getattr(config, "ESPERA_MINIMA_PAGINA_SEGUNDOS", 2)
        )

        self.pagina_atual = None
        self.pagina_entrada = time.monotonic()
        self.navegacao_liberada = False
        self.aviso_tabela_emitido = False
        self.bloqueio_troca_ate = 0.0

        # Função do app.py: informa se ainda há alerta a enviar
        # na página atual.
        self.verificador_pendencias = None

        self.modo_cmd = str(
            getattr(config, "MODO_CMD", "painel")
        ).lower()

        self.intervalo_cmd = float(
            getattr(config, "INTERVALO_CMD", 1)
        )

        self.eventos_recentes = deque(maxlen=50)
        self._ultimo_desenho = 0

        self.ultimo_atendimento_cmd = None

        self.ms_leitura = 0.0
        self._ultimo_diag = 0

        print(
            f"[COLETOR] Modo de exibição carregado: {self.modo_cmd}",
            flush=True
        )

    # ------------------------------------------------------------------
    # Log / CMD
    # ------------------------------------------------------------------
    def log(self, tipo, telefone="", fila="", detalhe=""):
        hora = datetime.now().strftime("%H:%M:%S")
        partes = [f"[{hora}] {tipo:<11}"]

        for campo in (telefone, fila, detalhe):
            if campo:
                partes.append(str(campo))

        linha = " | ".join(partes)
        self.eventos_recentes.append(linha)

        if self.modo_cmd != "painel":
            print(linha, flush=True)

    def mostrar_ligacao_atendida(self, telefone, fila, ramal, operador):
        atendimento = {
            "telefone": telefone,
            "fila": fila,
            "ramal": ramal,
            "operador": operador,
            "horario": datetime.now().strftime("%H:%M:%S")
        }

        self.ultimo_atendimento_cmd = atendimento

        if self.modo_cmd != "painel":
            largura = 58

            print(flush=True)
            print("=" * largura, flush=True)
            print("LIGACAO ATENDIDA".center(largura), flush=True)
            print("=" * largura, flush=True)
            print(f"Telefone:          {telefone}", flush=True)
            print(f"Fila:              {fila}", flush=True)
            print(f"Ramal que atendeu: {ramal}", flush=True)
            print(f"Operador:          {operador}", flush=True)
            print(f"Horario:           {atendimento['horario']}", flush=True)
            print("=" * largura, flush=True)
            print(flush=True)

    @staticmethod
    def _cortar(texto, tamanho):
        texto = str(texto or "")

        if len(texto) <= tamanho:
            return texto.ljust(tamanho)

        return texto[:tamanho - 1] + "…"

    def desenhar_painel(self):
        estado = self.estado

        ligacoes = estado.get("ligacoes", [])
        ligacoes_fila = estado.get("ligacoes_fila", [])
        pausas = estado.get("pausas", [])

        def formatar_tempo(valor):
            return str(valor or "00:00:00")

        def limitar_texto(valor, tamanho):
            valor = str(valor or "-")
            if len(valor) > tamanho:
                return valor[:tamanho - 1] + "…"
            return valor

        ligacoes = sorted(
            ligacoes,
            key=lambda item: item.get("tempo_segundos", 0),
            reverse=True
        )

        ligacoes_fila = sorted(
            ligacoes_fila,
            key=lambda item: item.get("tempo_segundos", 0),
            reverse=True
        )

        pausas = sorted(
            pausas,
            key=lambda item: item.get("tempo_segundos") or 0,
            reverse=True
        )

        os.system("cls")
        print("-" * 110)
        print(f" RAMAIS EM LIGAÇÃO ({len(ligacoes)})")
        print(
            f"   {'Ramal':<6} "
            f"{'Operador':<26} "
            f"{'Fila atendida':<18} "
            f"{'Telefone':<15} "
            f"Tempo"
        )

        for ligacao in ligacoes:
            ramal = str(ligacao.get("ramal", "-"))
            operador = limitar_texto(ligacao.get("operador", "-"), 26)
            fila = limitar_texto(ligacao.get("fila_origem", "-"), 18)
            telefone = str(ligacao.get("telefone", "-"))
            tempo = formatar_tempo(ligacao.get("tempo_atual"))

            print(
                f"   {ramal:<6} "
                f"{operador:<26} "
                f"{fila:<18} "
                f"{telefone:<15} "
                f"{tempo}"
            )

        print()
        print("=" * 47)
        print(
            f"Ligações em andamento: {len(ligacoes)}"
            f"    Ligações em fila: {len(ligacoes_fila)}"
        )
        print("=" * 47)
        print()

        print(f" AGUARDANDO NA FILA ({len(ligacoes_fila)})")
        print(
            f"   {'Telefone':<15} "
            f"{'Fila':<22} "
            f"Espera"
        )

        for ligacao in ligacoes_fila:
            telefone = str(ligacao.get("telefone", "-"))
            fila = str(ligacao.get("fila", "-"))
            espera = formatar_tempo(ligacao.get("tempo_atual"))

            print(
                f"   {telefone:<15} "
                f"{fila:<22} "
                f"{espera}"
            )

        print()
        print(f" OPERADORES EM PAUSA ({len(pausas)})")
        print(
            f"   {'Ramal':<6} "
            f"{'Operador':<26} "
            f"{'Tipo de pausa':<18} "
            f"{'Relógio':<9} "
            f"{'Tempo atual':<12} "
            f"Limite"
        )

        for pausa in pausas:
            ramal = str(pausa.get("ramal", "-"))
            operador = limitar_texto(pausa.get("nome", "-"), 26)
            tipo = limitar_texto(
                pausa.get("motivo_pausa")
                or pausa.get("tipo_pausa")
                or "Identificando...",
                18
            )
            relogio = "VERMELHO" if pausa.get("vermelho") else "normal"
            tempo = formatar_tempo(pausa.get("tempo_atual"))
            limite = str(pausa.get("limite_pausa") or "-")

            print(
                f"   {ramal:<6} "
                f"{operador:<26} "
                f"{tipo:<18} "
                f"{relogio:<9} "
                f"{tempo:<12} "
                f"{limite}"
            )

        # ------------------------------------------------------------------
        # Controle da thread
        # ------------------------------------------------------------------

    def definir_callback_alertas(self, callback):
        self.callback_alertas = callback

    def definir_callback_ligacao_finalizada(self, callback):
        self.callback_ligacao_finalizada = callback

    def iniciar(self):
        if self.executando:
            return

        self.executando = True

        if self.modo_cmd == "painel":
            os.system("cls")

        self.thread = threading.Thread(
            target=self._executar,
            daemon=True
        )

        self.thread.start()

    def parar(self):
        self.executando = False

    def obter_estado(self):
        with self.lock:
            return {
                "ligacoes": list(self.estado["ligacoes"]),
                "ligacoes_fila": list(self.estado["ligacoes_fila"]),
                "pausas": list(self.estado.get("pausas", [])),
                "conectado": self.estado["conectado"],
                "erro": self.estado["erro"],
                "ultima_atualizacao": self.estado["ultima_atualizacao"]
            }

    def atualizar_estado(
        self,
        ligacoes,
        ligacoes_fila,
        conectado=True,
        erro=None,
        pausas=None
    ):
        with self.lock:
            self.estado = {
                "ligacoes": ligacoes,
                "ligacoes_fila": ligacoes_fila,
                "pausas": (
                    pausas
                    if pausas is not None
                    else self.estado.get("pausas", [])
                ),
                "conectado": conectado,
                "erro": erro,
                "ultima_atualizacao": datetime.now().strftime("%H:%M:%S")
            }

    def _executar(self):
        intervalo = max(
            0.02,
            float(
                getattr(config, "INTERVALO_ATUALIZACAO", 0.10)
            )
        )

        site_url = getattr(config, "SITE_URL", "")

        try:
            self.playwright = sync_playwright().start()

            self.browser = self.playwright.chromium.launch(
                headless=False,
                args=[
                    "--disable-background-timer-throttling",
                    "--disable-renderer-backgrounding",
                    "--disable-backgrounding-occluded-windows"
                ]
            )

            self.page = self.browser.new_page()

            if site_url:
                self.page.goto(
                    site_url,
                    wait_until="domcontentloaded",
                    timeout=60000
                )

            self.log(
                "INICIADO",
                detalhe="Faça o login no Advance Telecom."
            )

            self.pagina_atual = None
            self.pagina_entrada = time.monotonic()

            while self.executando:
                inicio = time.monotonic()

                try:
                    dados = self.ler_tabelas()

                    self.detectar_pagina(dados)
                    self.garantir_modo_fixo()
                    self.expandir_filtros_ligacoes()

                    ligacoes_fila = self.coletar_ligacoes_fila(dados)
                    ligacoes = self.coletar_ligacoes(dados)
                    pausas = self.coletar_pausas(dados)

                    anterior = self.obter_estado()

                    if (
                        ligacoes is None
                        and ligacoes_fila is None
                        and pausas is None
                    ):
                        self.atualizar_estado(
                            anterior["ligacoes"],
                            anterior["ligacoes_fila"],
                            conectado=False,
                            erro=(
                                "Tabelas não encontradas. "
                                "Verifique o login e a página."
                            ),
                            pausas=anterior["pausas"]
                        )
                    else:
                        self.atualizar_estado(
                            (
                                ligacoes
                                if ligacoes is not None
                                else anterior["ligacoes"]
                            ),
                            (
                                ligacoes_fila
                                if ligacoes_fila is not None
                                else anterior["ligacoes_fila"]
                            ),
                            conectado=True,
                            pausas=(
                                pausas
                                if pausas is not None
                                else anterior["pausas"]
                            )
                        )

                    if self.callback_alertas:
                        self.callback_alertas(
                            dados.get("operadores"),
                            ligacoes,
                            ligacoes_fila,
                            pausas
                        )

                    self.avaliar_troca_pagina(ligacoes_fila, pausas)

                except Exception as erro:
                    estado = self.obter_estado()

                    self.atualizar_estado(
                        estado["ligacoes"],
                        estado["ligacoes_fila"],
                        conectado=False,
                        erro=str(erro),
                        pausas=estado["pausas"]
                    )

                    self.log(
                        "ERRO",
                        detalhe=f"Erro na coleta: {erro}"
                    )

                duracao = time.monotonic() - inicio

                self.ms_leitura = (
                    duracao * 1000
                    if self.ms_leitura == 0
                    else self.ms_leitura * 0.9 + duracao * 1000 * 0.1
                )

                if (
                    self.modo_cmd == "painel"
                    and time.monotonic() - self._ultimo_desenho
                    >= self.intervalo_cmd
                ):
                    self._ultimo_desenho = time.monotonic()

                    try:
                        self.desenhar_painel()
                    except Exception:
                        pass

                restante = intervalo - duracao

                if restante > 0:
                    time.sleep(restante)

        except Exception as erro:
            self.atualizar_estado(
                [],
                [],
                conectado=False,
                erro=str(erro)
            )

            self.log(
                "ERRO",
                detalhe=f"Erro ao iniciar navegador: {erro}"
            )

        finally:
            self.executando = False

            if self.browser:
                self.browser.close()

            if self.playwright:
                self.playwright.stop()

    # ------------------------------------------------------------------
    # Utilitários
    # ------------------------------------------------------------------
    def converter_tempo(self, tempo):
        if not tempo:
            return None

        try:
            partes = [
                int(p)
                for p in str(tempo).strip().split(":")
            ]

            if len(partes) == 3:
                horas, minutos, segundos = partes
                return horas * 3600 + minutos * 60 + segundos

            if len(partes) == 2:
                minutos, segundos = partes
                return minutos * 60 + segundos

        except (ValueError, TypeError):
            return None

        return None

    def extrair_tempo(self, texto):
        if not texto:
            return None

        encontrados = re.findall(
            r"(?<!\d)(?:\d{1,2}:)?\d{1,2}:\d{2}(?!\d)",
            str(texto)
        )

        return encontrados[-1] if encontrados else None

    def extrair_telefone(self, texto):
        if not texto:
            return None

        texto = re.sub(
            r"(?<!\d)(?:\d{1,2}:)?\d{1,2}:\d{2}(?!\d)",
            " | ",
            str(texto)
        )

        for padrao in (
            r"\+?\d[\d().\-]{6,}\d",
            r"\+?\d[\d().\-\s]{6,}\d"
        ):
            for candidato in re.findall(padrao, texto):
                digitos = re.sub(r"\D", "", candidato)

                if 8 <= len(digitos) <= 15:
                    return digitos

        return None

    def normalizar(self, texto):
        texto = unicodedata.normalize(
            "NFKD",
            str(texto or "")
        )

        texto = "".join(
            c for c in texto
            if not unicodedata.combining(c)
        )

        texto = texto.lower()
        texto = re.sub(r"[^a-z0-9]+", " ", texto)

        return " ".join(texto.split())

    def normalizar_telefone(self, telefone):
        return re.sub(r"\D", "", str(telefone or ""))

    # ------------------------------------------------------------------
    # Identificação alternativa da fila do operador
    # ------------------------------------------------------------------
    def identificar_fila_operador(self, texto_fila):
        texto = self.normalizar(texto_fila)
        encontradas = []

        for fila in FILAS_RECONHECIDAS:
            nome = self.normalizar(fila)

            padrao = (
                r"(?<![a-z0-9])"
                + re.escape(nome)
                + r"(?![a-z0-9])"
            )

            if re.search(padrao, texto):
                encontradas.append(fila)

        if len(encontradas) == 1:
            return encontradas[0]

        return None

    # ------------------------------------------------------------------
    # Leitura das colunas
    # ------------------------------------------------------------------
    def ler_tabelas(self):
        resultado = {
            "fila": None,
            "operadores": None,
            "pausas": None,
            "pagina_titulo": None,
            "aviso_fila_vazia": False
        }

        frame_pausas = None

        for frame in self.page.frames:
            try:
                dados = frame.evaluate(
                    JS_LER_TABELAS,
                    SPEC_TABELAS
                )
            except Exception:
                continue

            if resultado["pagina_titulo"] is None:
                try:
                    resultado["pagina_titulo"] = frame.evaluate(
                        JS_PAGINA_PAINEL
                    )
                except Exception:
                    pass

            if dados["fila"] is not None and resultado["fila"] is None:
                resultado["fila"] = dados["fila"]

            if (
                dados["operadores"] is not None
                and resultado["operadores"] is None
            ):
                resultado["operadores"] = dados["operadores"]

            if dados.get("aviso_fila_vazia"):
                resultado["aviso_fila_vazia"] = True

            if resultado["pausas"] is None:
                try:
                    pausas = frame.evaluate(JS_LER_PAUSAS)
                except Exception:
                    pausas = None

                if pausas is not None:
                    resultado["pausas"] = pausas
                    frame_pausas = frame

            if (
                resultado["fila"] is not None
                and resultado["operadores"] is not None
                and resultado["pausas"] is not None
            ):
                break

        self.frame_pausas = frame_pausas

        return resultado

    def diagnosticar_fila(self):
        agora = time.monotonic()

        if agora - self._ultimo_diag < 30:
            return

        # Com a navegação entre páginas, é normal a tabela de fila
        # não estar visível. Só diagnostica se a página não for
        # reconhecida há mais de 15 s.
        if (
            self.navegacao_ativa
            and (
                self.pagina_atual != "OUTRA"
                or agora - self.pagina_entrada < 15
            )
        ):
            return

        self._ultimo_diag = agora

        try:
            cabecalhos = []

            for frame in self.page.frames:
                tabelas = frame.locator("table:visible")

                for i in range(tabelas.count()):
                    textos = (
                        tabelas.nth(i)
                        .locator("tr:has(th)")
                        .first
                        .locator("th")
                        .all_inner_texts()
                    )

                    cabecalhos.append(
                        " / ".join(
                            self.normalizar(t)
                            for t in textos
                        )
                    )

            self.log(
                "DIAGNOSTICO",
                detalhe=(
                    "não achei a tabela com as colunas "
                    "Telefone e Fila"
                )
            )

            if not cabecalhos:
                self.log(
                    "DIAGNOSTICO",
                    detalhe="nenhuma tabela visível na página"
                )

            for indice, texto in enumerate(cabecalhos, start=1):
                self.log(
                    "DIAGNOSTICO",
                    detalhe=f"tabela {indice}: {texto or '(sem cabeçalho)'}"
                )

        except Exception as erro:
            self.log(
                "DIAGNOSTICO",
                detalhe=f"falha no diagnóstico: {erro}"
            )

    # ------------------------------------------------------------------
    # Cruzamento dos telefones
    # ------------------------------------------------------------------
    def localizar_telefone(self, telefone, origem, nome_origem):
        telefone = self.normalizar_telefone(telefone)

        if not telefone:
            return None

        if telefone in origem:
            return telefone, origem[telefone]

        encontrados = []

        for chave, dados in origem.items():
            candidato = self.normalizar_telefone(chave)

            if (
                not candidato
                or min(len(telefone), len(candidato)) < 8
            ):
                continue

            if (
                telefone.endswith(candidato)
                or candidato.endswith(telefone)
            ):
                encontrados.append((chave, dados))

        if len(encontrados) == 1:
            return encontrados[0]

        if len(encontrados) > 1:
            self.log(
                "AMBIGUO",
                telefone,
                detalhe=(
                    f"mais de uma correspondência em "
                    f"{nome_origem}; ignorado"
                )
            )

        return None

    def localizar_origem_do_telefone(self, telefone):
        resultado = self.localizar_telefone(
            telefone,
            self.telefones_em_fila,
            "fila atual"
        )

        if resultado:
            chave, dados = resultado
            return chave, dados, "fila atual"

        resultado = self.localizar_telefone(
            telefone,
            self.telefones_pendentes,
            "pendentes"
        )

        if resultado:
            chave, dados = resultado
            return chave, dados, "pendente"

        return None

    # ------------------------------------------------------------------
    # Passo 1: Ligações em fila
    # ------------------------------------------------------------------
    def coletar_ligacoes_fila(self, dados):
        try:
            linhas = dados["fila"]

            if linhas is None:
                if dados["aviso_fila_vazia"]:
                    linhas = []
                else:
                    self.diagnosticar_fila()
                    return None

            ligacoes_fila = []
            telefones_atuais = {}

            for linha in linhas:
                telefone = self.normalizar_telefone(
                    self.extrair_telefone(linha["telefone"])
                )

                fila = str(linha.get("fila", "")).strip()

                if not telefone or not fila:
                    continue

                tempo_atual = (
                    self.extrair_tempo(linha.get("tempo", ""))
                    or "00:00:00"
                )

                telefones_atuais[telefone] = {
                    "fila": fila,
                    "telefone": telefone,
                    "tempo_atual": tempo_atual
                }

                ligacoes_fila.append({
                    "fila": fila,
                    "telefone": telefone,
                    "tempo_atual": tempo_atual,
                    "tempo_segundos": self.converter_tempo(
                        tempo_atual
                    )
                })

            agora = time.monotonic()

            for telefone, item in telefones_atuais.items():
                if (
                    telefone not in self.telefones_em_fila
                    and telefone not in self.atendimentos_identificados
                ):
                    self.log(
                        "NA FILA",
                        telefone,
                        item["fila"],
                        "telefone identificado na tabela de fila"
                    )

            for telefone in list(telefones_atuais):
                if telefone in self.telefones_pendentes:
                    item_antigo = self.telefones_pendentes.pop(
                        telefone
                    )

                    self.log(
                        "REENTROU",
                        telefone,
                        item_antigo["fila"],
                        "telefone voltou para a fila"
                    )

            for telefone, item in self.telefones_em_fila.items():
                if (
                    telefone not in telefones_atuais
                    and telefone not in self.telefones_pendentes
                    and telefone not in self.atendimentos_identificados
                ):
                    self.telefones_pendentes[telefone] = {
                        "fila": item["fila"],
                        "espera": item["tempo_atual"],
                        "detectado_em": agora
                    }

                    self.log(
                        "SAIU FILA",
                        telefone,
                        item["fila"],
                        (
                            f"saiu da fila após {item['tempo_atual']}; "
                            "aguardando identificação do ramal"
                        )
                    )

            self.telefones_em_fila = telefones_atuais

            for telefone in list(self.telefones_pendentes):
                dados_pendente = self.telefones_pendentes[telefone]

                if (
                    agora - dados_pendente["detectado_em"]
                    > self.tempo_maximo_pendente
                ):
                    item = self.telefones_pendentes.pop(telefone)

                    self.log(
                        "SEM RAMAL",
                        telefone,
                        item["fila"],
                        "não foi encontrado na coluna Ligação"
                    )

            return ligacoes_fila

        except Exception as erro:
            self.log(
                "ERRO",
                detalhe=f"Erro ao coletar ligações em fila: {erro}"
            )

            return None

    # ------------------------------------------------------------------
    # Passo 2: Identificar o ramal pela coluna Ligação
    # ------------------------------------------------------------------
    def coletar_ligacoes(self, dados):
        linhas = dados["operadores"]

        if linhas is None:
            return None

        ligacoes = []
        agora = time.monotonic()
        telefones_ativos = set()

        for linha in linhas:
            nome = str(linha.get("nome", "")).strip()
            ramal = str(linha.get("ramal", "")).strip()
            texto_ligacao = str(linha.get("ligacao", ""))
            texto_fila = str(linha.get("filas", "")).strip()

            telefone = self.normalizar_telefone(
                self.extrair_telefone(texto_ligacao)
            )

            if not telefone or not nome or not ramal:
                continue

            telefones_ativos.add(telefone)

            tempo_atual = self.extrair_tempo(texto_ligacao)

            atendimento = self.atendimentos_identificados.get(
                telefone
            )

            if atendimento is None:
                origem = self.localizar_origem_do_telefone(
                    telefone
                )

                # A coluna Filas só é consultada quando o operador
                # está em ligação e o telefone não foi localizado
                # na fila atual nem nos telefones pendentes.
                if origem is None:
                    fila_alternativa = (
                        self.identificar_fila_operador(texto_fila)
                    )

                    if fila_alternativa:
                        origem = (
                            telefone,
                            {
                                "telefone": telefone,
                                "fila": fila_alternativa,
                                "tempo_atual": "",
                                "espera": ""
                            },
                            "filas_operador"
                        )

                        self.log(
                            "FILA RESERVA",
                            telefone,
                            fila_alternativa,
                            f"identificada pela coluna Filas do operador {nome}"
                        )

                if origem:
                    chave_origem, dados_origem, tipo_origem = origem

                    espera = (
                        dados_origem.get("espera")
                        or dados_origem.get("tempo_atual", "")
                    )

                    atendimento = {
                        "telefone": telefone,
                        "fila": dados_origem["fila"],
                        "espera": espera,
                        "operador": nome,
                        "ramal": ramal,
                        "tempo_atual": tempo_atual or "",
                        "identificado_em": agora,
                        "ultimo_visto": agora
                    }

                    self.atendimentos_identificados[telefone] = (
                        atendimento
                    )

                    if tipo_origem == "pendente":
                        self.telefones_pendentes.pop(
                            chave_origem,
                            None
                        )

                    self.log(
                        "ATENDIDA",
                        telefone,
                        atendimento["fila"],
                        (
                            f"Ramal {ramal} - {nome}"
                            + (
                                f" | esperou {espera}"
                                if espera
                                else ""
                            )
                        )
                    )

                    self.mostrar_ligacao_atendida(
                        telefone=telefone,
                        fila=atendimento["fila"],
                        ramal=ramal,
                        operador=nome
                    )

            else:
                # Atualiza operador e ramal sem imprimir TRANSFERIDA.
                atendimento["operador"] = nome
                atendimento["ramal"] = ramal
                atendimento["ultimo_visto"] = agora

                if tempo_atual:
                    atendimento["tempo_atual"] = tempo_atual

            fila_origem = (
                atendimento["fila"]
                if atendimento
                else ""
            )

            ligacoes.append({
                "operador": nome,
                "ramal": ramal,
                "estado": "Em ligação",
                "fila": texto_fila,
                "fila_origem": fila_origem,
                "telefone": telefone,
                "tempo_atual": tempo_atual or "",
                "tempo_segundos": self.converter_tempo(
                    tempo_atual
                )
            })

        for telefone in list(self.atendimentos_identificados):
            if telefone in telefones_ativos:
                continue

            atendimento = self.atendimentos_identificados[telefone]

            ultimo_visto = atendimento.get(
                "ultimo_visto",
                atendimento["identificado_em"]
            )

            if (
                agora - ultimo_visto
                > self.tempo_tolerancia_ativo
            ):
                del self.atendimentos_identificados[telefone]

                duracao = atendimento.get("tempo_atual", "")

                if self.callback_ligacao_finalizada:
                    try:
                        registro_finalizado = dict(atendimento)
                        registro_finalizado["duracao"] = duracao
                        self.callback_ligacao_finalizada(
                            registro_finalizado
                        )
                    except Exception as erro:
                        self.log(
                            "ERRO HISTORICO",
                            detalhe=(
                                "falha ao registrar ligação finalizada: "
                                f"{erro}"
                            )
                        )

                self.log(
                    "FINALIZADA",
                    telefone,
                    atendimento["fila"],
                    (
                        f"Ramal {atendimento['ramal']} - "
                        f"{atendimento['operador']}"
                    )
                    + (
                        f" | duração {duracao}"
                        if duracao
                        else ""
                    )
                )

        return ligacoes

    # ------------------------------------------------------------------
    # Passo 3: Operadores em pausa
    # ------------------------------------------------------------------
    def classificar_pausa(self, texto):
        """
        Procura TREINAMENTO / FEEDBACK / PORTAL no texto do modal.
        Retorna o tipo encontrado ou "OUTRA" (usa a regra do relógio).
        """
        normalizado = self.normalizar(texto)
        achadas = []

        for tipo in PAUSAS_COM_LIMITE:
            padrao = (
                r"(?<![a-z0-9])"
                + re.escape(self.normalizar(tipo))
                + r"(?![a-z0-9])"
            )

            encontrado = re.search(padrao, normalizado)

            if encontrado:
                achadas.append((encontrado.start(), tipo))

        if not achadas:
            return "OUTRA"

        achadas.sort()

        if len(achadas) > 1:
            self.log(
                "AMBIGUO",
                detalhe=(
                    "mais de um tipo de pausa no detalhe: "
                    + ", ".join(tipo for _, tipo in achadas)
                    + f"; usando {achadas[0][1]}"
                )
            )

        return achadas[0][1]

    def _clicar_marcado(
        self,
        frame,
        js_marcar,
        argumento=None,
        via_js=False
    ):
        """
        Marca o elemento por JavaScript e faz o clique real
        com o Playwright.
        """
        try:
            if argumento is None:
                marcou = frame.evaluate(js_marcar)
            else:
                marcou = frame.evaluate(js_marcar, argumento)

            if not marcou:
                return False

            if via_js:
                return bool(frame.evaluate(
                    "() => {"
                    " const e = document.querySelector("
                    "'[data-coletor-alvo]');"
                    " if (!e) return false;"
                    " e.click();"
                    " return true; }"
                ))

            frame.locator("[data-coletor-alvo]").first.click(
                timeout=3000
            )

            return True

        finally:
            try:
                frame.evaluate(JS_LIMPAR_MARCA)
            except Exception:
                pass

    def _esperar_modal(self, frame, limite=4.0):
        """
        Espera o modal abrir e a tabela (Fila / Motivo / ...) carregar.
        Retorna {titulo, texto, motivos, maximos} ou None.
        """
        fim = time.monotonic() + limite
        dados = None

        while time.monotonic() < fim:
            dados = frame.evaluate(JS_LER_MODAL_PAUSA)

            if dados and dados.get("motivos"):
                break

            time.sleep(0.1)

        if not dados:
            return None

        # Aguarda o conteúdo estabilizar e lê de novo.
        time.sleep(0.3)

        try:
            segundo = frame.evaluate(JS_LER_MODAL_PAUSA)
        except Exception:
            segundo = None

        return segundo or dados

    def _modal_aberto(self, frame):
        try:
            return bool(frame.evaluate(JS_MODAL_ABERTO))
        except Exception:
            return False

    def _aguardar_fechar(self, frame, limite=3.0):
        fim = time.monotonic() + limite

        while time.monotonic() < fim:
            try:
                aberto = self._modal_aberto(frame)

                if not aberto:
                    # Aguarda um pouco para a animação terminar.
                    time.sleep(0.3)

                    if not self._modal_aberto(frame):
                        return True

            except Exception:
                pass

            time.sleep(0.1)

        return not self._modal_aberto(frame)

    def _fechar_modal(self, frame):
        """
        Fecha o painel de detalhes pelo X (div.close-button).
        Confirma que o cabeçalho Motivo deixou de estar visível.
        O X gira ao passar o mouse; por isso o clique usa force=True.
        Não clica em botões de confirmação.
        """

        if not self._modal_aberto(frame):
            return True

        tentativas = [
            ("X close-button", JS_MARCAR_FECHAR_CLOSE_BUTTON, False),
            ("X close-button JavaScript", JS_MARCAR_FECHAR_CLOSE_BUTTON, True)
        ]

        for nome, js, via_js in tentativas:
            if not self._modal_aberto(frame):
                return True

            try:
                marcou = frame.evaluate(js)

                if marcou:
                    if via_js:
                        frame.evaluate("""
                            () => {
                                const el = document.querySelector(
                                    '[data-coletor-alvo]'
                                );

                                if (el) el.click();
                            }
                        """)
                    else:
                        frame.locator(
                            "[data-coletor-alvo]"
                        ).first.click(force=True, timeout=3000)

                    if self._aguardar_fechar(frame, 3.0):
                        return True

            except Exception as erro:
                self.log(
                    "DIAGNOSTICO",
                    detalhe=f"falha ao fechar modal ({nome}): {erro}"
                )

            finally:
                try:
                    frame.evaluate(JS_LIMPAR_MARCA)
                except Exception:
                    pass

        # Última tentativa: tecla Escape.
        try:
            self.page.keyboard.press("Escape")

            if self._aguardar_fechar(frame, 2.0):
                return True

        except Exception as erro:
            self.log(
                "DIAGNOSTICO",
                detalhe=f"falha ao fechar modal com Escape: {erro}"
            )

        # Última tentativa: somente seletores explícitos de fechamento.
        try:
            frame.evaluate(JS_FECHAR_MODAL)

            if self._aguardar_fechar(frame, 3.0):
                return True

        except Exception as erro:
            self.log(
                "DIAGNOSTICO",
                detalhe=f"falha no fechamento final: {erro}"
            )

        self.log(
            "ERRO",
            detalhe=(
                "o painel de detalhes da pausa continua aberto; "
                "não foi encontrado um botão X seguro"
            )
        )

        return False

    def consultar_tipo_pausa(self, ramal):
        """
        Clica no olho do ramal, lê a coluna Motivo do modal e fecha
        no X. Retorna (tipo, motivo, limite_da_pausa) ou None.
        tipo = TREINAMENTO / FEEDBACK / PORTAL / OUTRA.
        """
        frame = self.frame_pausas

        if frame is None:
            return None

        # Se um modal ficou aberto antes, fecha antes de continuar.
        if self.modal_preso or self._modal_aberto(frame):
            if self._fechar_modal(frame):
                self.modal_preso = False
            else:
                return None

        try:
            if not self._clicar_marcado(frame, JS_MARCAR_OLHO, ramal):
                return None

            modal = self._esperar_modal(frame)

            if not modal:
                self.log(
                    "TIPO PAUSA",
                    detalhe=(
                        f"Ramal {ramal} | nenhum modal apareceu "
                        "após clicar no olho"
                    )
                )
                return None

            texto = modal.get("texto", "")

            # Confere se o modal é mesmo do operador clicado.
            if f"({ramal})" not in texto:
                self.log(
                    "TIPO PAUSA",
                    detalhe=(
                        f"Ramal {ramal} | modal de outro operador: "
                        f"{modal.get('titulo', '')}"
                    )
                )
                return None

            motivos = [
                m.strip() for m in modal.get("motivos", []) if m.strip()
            ]

            if not motivos:
                self.log(
                    "TIPO PAUSA",
                    detalhe=(
                        f"Ramal {ramal} | coluna Motivo não encontrada; "
                        "usando o texto todo do modal"
                    )
                )

            tipo = self.classificar_pausa(
                " | ".join(motivos) if motivos else texto
            )

            distintos = []

            for motivo in motivos:
                if motivo not in distintos:
                    distintos.append(motivo)

            limites = []

            for maximo in modal.get("maximos", []):
                if maximo and maximo not in limites:
                    limites.append(maximo)

            motivo_txt = ", ".join(distintos) if distintos else None
            limite_txt = ", ".join(limites) if limites else None

            self.log(
                "TIPO PAUSA",
                detalhe=(
                    f"Ramal {ramal} | {tipo} | "
                    f"motivo: {motivo_txt or '?'} | "
                    f"limite: {limite_txt or '?'}"
                )
            )

            return tipo, motivo_txt, limite_txt

        except Exception as erro:
            self.log(
                "ERRO",
                detalhe=(
                    f"Erro ao consultar pausa do ramal {ramal}: {erro}"
                )
            )
            return None

        finally:
            # O modal SEMPRE é fechado (X) antes de seguir.
            self.modal_preso = not self._fechar_modal(frame)

    def expandir_filtros_ligacoes(self):
        """Expande o filtro \"+24\" para carregar as ligações adicionais."""
        if not self.navegacao_ativa or self.page is None:
            return

        agora = time.monotonic()

        if agora - self._ultima_expansao_ligacoes < 30:
            return

        self._ultima_expansao_ligacoes = agora

        for frame in self.page.frames:
            try:
                if self._clicar_marcado(
                    frame,
                    JS_MARCAR_EXPANSAO_LIGACOES,
                    via_js=True
                ):
                    self.log(
                        "EXPANDIR",
                        detalhe="filtro de ligações adicionais expandido"
                    )
                    return
            except Exception:
                pass

    def garantir_modo_fixo(self):
        """
        O painel da direita troca sozinho (modo Auto, ~13 s). Se estiver
        em Auto, clica uma vez no botão de modo para deixá-lo em Fixo.
        """
        if not self.navegacao_ativa or self.page is None:
            return

        agora = time.monotonic()

        if agora - self._ultimo_modo < 5:
            return

        self._ultimo_modo = agora

        for frame in self.page.frames:
            try:
                if self._clicar_marcado(frame, JS_MARCAR_MODO_FIXO):
                    self.log(
                        "MODO FIXO",
                        detalhe="painel estava em Auto; alterado para Fixo"
                    )
                    return
            except Exception:
                pass

    def definir_verificador_pendencias(self, funcao):
        self.verificador_pendencias = funcao

    def detectar_pagina(self, dados):
        """
        PAUSAS = tabela Operadores em pausa visível
        FILA   = tabela (ou aviso) de Ligações em fila
        OUTRA  = qualquer outra aba (ex.: Avisos Ativos na URA)
        """
        titulo = dados.get("pagina_titulo")

        # O título do painel da direita é o mais confiável; as
        # tabelas servem de reserva se o título não for encontrado.
        if titulo:
            pagina = titulo
        elif dados.get("pausas") is not None:
            pagina = "PAUSAS"
        elif (
            dados.get("fila") is not None
            or dados.get("aviso_fila_vazia")
        ):
            pagina = "FILA"
        else:
            pagina = "OUTRA"

        agora = time.monotonic()

        if pagina != self.pagina_atual:
            self.pagina_atual = pagina
            self.pagina_entrada = agora
            self.aviso_tabela_emitido = False

            nomes = {
                "PAUSAS": "Operadores em pausa",
                "FILA": "Ligações em fila",
                "URA": "Avisos Ativos na URA",
                "OUTRA": "página não reconhecida"
            }

            self.log("PAGINA", detalhe=nomes[pagina])

            if pagina in ("PAUSAS", "FILA", "URA"):
                self.navegacao_liberada = True

        # Título visível, mas a tabela não foi reconhecida: avisa uma
        # vez, pois o robô passaria pela página sem enviar alertas.
        if (
            not self.aviso_tabela_emitido
            and agora - self.pagina_entrada > 5
        ):
            if pagina == "PAUSAS" and dados.get("pausas") is None:
                self.aviso_tabela_emitido = True
                self.log(
                    "DIAGNOSTICO",
                    detalhe=(
                        "título 'Operadores em pausa' visível, mas a "
                        "tabela não foi reconhecida"
                    )
                )

            elif (
                pagina == "FILA"
                and dados.get("fila") is None
                and not dados.get("aviso_fila_vazia")
            ):
                self.aviso_tabela_emitido = True
                self.log(
                    "DIAGNOSTICO",
                    detalhe=(
                        "título 'Ligações em fila' visível, mas a "
                        "tabela não foi reconhecida"
                    )
                )

        return pagina

    def avaliar_troca_pagina(self, ligacoes_fila, pausas):
        """
        Mantém 2 minutos em cada página monitorada:
        - FILA: 120 segundos.
        - PAUSAS: 120 segundos.
        - URA: pula automaticamente, sem permanecer nela.

        Os alertas continuam sendo processados durante a coleta.
        A troca de página não depende da existência de alertas pendentes.
        """

        if not self.navegacao_ativa or not self.navegacao_liberada:
            return

        agora = time.monotonic()

        if agora < self.bloqueio_troca_ate:
            return

        pagina = self.pagina_atual
        permanencia = agora - self.pagina_entrada

        if permanencia < self.espera_minima_pagina:
            return

        # A página URA não faz parte do monitoramento.
        # Pula para a próxima página imediatamente.
        if pagina in ("OUTRA", "URA"):
            motivo = "pular página não monitorada"

        # Só troca FILA e PAUSAS depois de 2 minutos.
        elif pagina in ("FILA", "PAUSAS"):
            if permanencia < self.tempo_maximo_pagina:
                return

            motivo = "permanência de 2 minutos concluída"

        else:
            return

        self.log(
            "TROCA PAG",
            detalhe=f"{pagina}: {motivo}"
        )

        # Evita cliques em sequência enquanto a tela troca.
        self.pagina_entrada = agora

        if not self.alternar_pagina():
            self.bloqueio_troca_ate = agora + 30

    def alternar_pagina(self):
        """Clica no botão Alternar (azul) para trocar de página."""
        for frame in self.page.frames:
            try:
                if self._clicar_marcado(frame, JS_MARCAR_ALTERNAR):
                    self.log(
                        "ALTERNAR",
                        detalhe="botão Alternar clicado"
                    )
                    return True

            except Exception as erro:
                self.log(
                    "ERRO",
                    detalhe=f"Falha ao clicar em Alternar: {erro}"
                )

        self.log(
            "ALTERNAR",
            detalhe="botão Alternar não encontrado"
        )

        return False

    def coletar_pausas(self, dados):
        try:
            linhas = dados.get("pausas")

            # Tabela de pausas não está visível (outra página):
            # não altera nada.
            if linhas is None:
                return None

            agora = time.monotonic()
            pausas = []
            presentes = set()
            consultas = 0

            for linha in linhas:
                nome = str(linha.get("nome", "")).strip()
                ramal = str(linha.get("ramal", "")).strip()

                tempo_texto = self.extrair_tempo(
                    linha.get("tempo_atual", "")
                )

                tempo = self.converter_tempo(tempo_texto)

                if not ramal or tempo is None:
                    continue

                presentes.add(ramal)

                registro = self.pausas_ativas.get(ramal)

                # Se o cronômetro não é compatível com a mesma pausa
                # continuando, trata-se de uma nova pausa.
                if registro is not None:
                    esperado = (
                        registro["ultimo_tempo"]
                        + (agora - registro["ultimo_visto"])
                    )

                    if tempo < esperado - self.tolerancia_pausa:
                        self.log(
                            "NOVA PAUSA",
                            detalhe=f"Ramal {ramal} - {nome}"
                        )
                        registro = None

                if registro is None:
                    self.seq_pausa += 1

                    registro = {
                        "id": f"{self.instancia_id}-{ramal}-{self.seq_pausa}",
                        "tipo": None,
                        "motivo": None,
                        "limite": None,
                        "ultima_consulta": None,
                        "ultimo_tempo": tempo,
                        "ultimo_visto": agora,
                        "vermelho_logado": False
                    }

                    self.pausas_ativas[ramal] = registro

                    cores = ", ".join(linha.get("cores", [])[:4])

                    self.log(
                        "EM PAUSA",
                        detalhe=(
                            f"Ramal {ramal} - {nome} | "
                            f"{tempo_texto} | cores: {cores}"
                        )
                    )

                registro["ultimo_tempo"] = tempo
                registro["ultimo_visto"] = agora

                vermelho = bool(linha.get("vermelho"))

                if vermelho and not registro["vermelho_logado"]:
                    registro["vermelho_logado"] = True

                    self.log(
                        "RELOGIO",
                        detalhe=(
                            f"Ramal {ramal} - {nome} | "
                            f"relógio vermelho em {tempo_texto}"
                        )
                    )

                # Consulta o tipo da pausa (no máximo uma por ciclo
                # para não travar o monitoramento das ligações).
                if (
                    self.identificar_tipo_pausa
                    and registro["tipo"] is None
                    and linha.get("tem_olho")
                    and consultas < 1
                    and (
                        registro["ultima_consulta"] is None
                        or agora - registro["ultima_consulta"]
                        >= self.intervalo_reconsulta_tipo
                    )
                ):
                    consultas += 1
                    registro["ultima_consulta"] = agora
                    resultado_tipo = self.consultar_tipo_pausa(ramal)

                    if resultado_tipo:
                        (
                            registro["tipo"],
                            registro["motivo"],
                            registro["limite"]
                        ) = resultado_tipo

                pausas.append({
                    "nome": nome,
                    "ramal": ramal,
                    "id_pausa": registro["id"],
                    "tipo_pausa": registro["tipo"],
                    "motivo_pausa": registro["motivo"],
                    "limite_pausa": registro["limite"],
                    "tempo_atual": tempo_texto,
                    "tempo_segundos": tempo,
                    "tempo_total": linha.get("tempo_total", ""),
                    "vermelho": vermelho
                })

            # Esquece operadores que não aparecem há muito tempo.
            for ramal in list(self.pausas_ativas):
                if ramal in presentes:
                    continue

                registro = self.pausas_ativas[ramal]

                if (
                    agora - registro["ultimo_visto"]
                    > self.tempo_esquecer_pausa
                ):
                    del self.pausas_ativas[ramal]

                    self.log(
                        "FIM PAUSA",
                        detalhe=f"Ramal {ramal} saiu da pausa"
                    )

            return pausas

        except Exception as erro:
            self.log(
                "ERRO",
                detalhe=f"Erro ao coletar pausas: {erro}"
            )

            return None


coletor = ColetorLigacoes()