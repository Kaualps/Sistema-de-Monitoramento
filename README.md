# Sistema-de-Monitoramento
O projeto automatiza a coleta de informações da plataforma de atendimento, organiza os dados e disponibiliza indicadores por meio de um painel web, permitindo acompanhar a operação e identificar situações que precisam de atenção.


# Funcionalidades

-Monitoramento em tempo real: acompanhamento das ligações em andamento e em fila.

-Monitoramento de pausas: identificação e acompanhamento das pausas dos operadores.

-Alertas automatizados: notificações sobre situações que ultrapassam os limites definidos.

-Integração com Microsoft Teams: envio de alertas para os canais configurados.

-Histórico de eventos: armazenamento de informações para consultas e análises posteriores.

-Painel web: visualização dos indicadores e informações coletadas.

# Como funciona

-O Playwright acessa a plataforma de atendimento e realiza a coleta automatizada das informações.

-O Python processa os dados coletados.

-O sistema identifica situações que atendem às regras de alerta configuradas.

-Os eventos relevantes são registrados no histórico.

-Os alertas são enviados aos canais configurados no Microsoft Teams.

-O painel web apresenta os indicadores da operação.

# Diferenciais 

-Automação de processos operacionais.

-Monitoramento contínuo de informações.

-Regras personalizadas para identificação de ocorrências.

-Centralização de indicadores.

-Registro histórico para análise de dados.

-Integração entre diferentes tecnologias e plataformas.


# Arquitetura do Sistema

O sistema utiliza uma arquitetura baseada em Python para automatizar a coleta, o processamento, o armazenamento e a visualização de informações operacionais.

O Playwright realiza a interação automatizada com a plataforma de atendimento. Os dados coletados são processados pelo Python, que aplica as regras de monitoramento e direciona as informações aos componentes responsáveis.

As informações históricas são armazenadas no SQLite, enquanto o Flask disponibiliza os dados para o painel web e integrações.

# Fluxo de funcionamento

1. Coleta automatizada de informações.
2. Processamento dos dados pelo Python.
3. Aplicação das regras de monitoramento.
4. Registro dos eventos no banco de dados.
5. Envio de alertas quando necessário.
6. Disponibilização dos indicadores para visualização.

# Tecnologias

- Python
- Playwright
- Flask
- SQLite
- JavaScript
- Microsoft Teams
- Grafana Cloud

O diagrama abaixo representa a arquitetura conceitual e o fluxo de integração dos componentes do sistema.
