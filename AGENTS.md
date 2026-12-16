# AGENTS.md — Sistema ISP (Gestão de OLT/Fibra)

Guia de referência para agentes de IA (e humanos) trabalhando neste repositório.

## Regra obrigatória: mudanças na API

**Alterar um endpoint que já existe exige aprovação prévia do usuário.** Isso inclui
qualquer mudança de contrato de um endpoint existente (rota em `olt/api_urls.py`, view em
`olt/api_views.py`, serializer): request/response, campo novo/removido/renomeado, status
code, autenticação, permissões ou o significado de um valor retornado.

Antes de alterar um endpoint existente, o agente deve:
1. Descrever claramente o que vai mudar: endpoint(s) afetado(s), comportamento atual vs.
   novo, impacto no contrato (o frontend ou outros consumidores quebram?), e por quê.
2. Esperar a aprovação explícita do usuário.
3. Só então implementar.

Isso vale mesmo quando a mudança parece pequena ou for um "efeito colateral" de outra
tarefa (ex.: corrigir um bug em `olt/utils.py` que muda o formato de um campo retornado
por um endpoint existente). Na dúvida se algo conta como alteração de endpoint existente,
tratar como se contasse e descrever antes de agir.

**Endpoints novos não precisam de aprovação prévia**, desde que não mudem o comportamento
dos existentes. Seguir os padrões do projeto (rota em `olt/api_urls.py` com `name=`,
`IsAuthenticated`, decorators de segurança quando tocar a OLT) e documentar o contrato.

## O que é este projeto

Sistema de gestão de rede de fibra óptica (ISP) para monitorar e operar OLTs Nokia/Alcatel
(via SSH/netmiko), cruzar dados com clientes cadastrados no ERP IXC, e expor tudo isso via
API para um frontend React. Cobre: ONUs conectadas, ocupação de portas, temperatura/SFP de
slots, alertas de sinal, disparo de sincronizações (RQ background jobs) e cadastro multi-OLT.

## Stack

- **Backend**: Django 4.x + Django REST Framework (não é FastAPI — sem async/Pydantic;
  ORM, migrations e admin vêm do próprio Django).
- **Auth**: JWT via `djangorestframework-simplejwt` (access 60 min, refresh 7 dias, rotação
  com blacklist).
- **Banco**: PostgreSQL 13.
- **Fila/cache**: Redis + `django-rq` (RQ) para jobs assíncronos que tocam a OLT via SSH
  (operações lentas/bloqueantes não podem rodar na request-response).
- **Atualização automática**: container próprio `scheduler` (`manage.py run_scheduler` +
  [olt/auto_update.py](olt/auto_update.py)) — processo **único**. Liga/desliga e intervalo
  ficam no admin ("Atualização automática", model `SchedulerConfig`), desligada por padrão.
- **Escrita no IXC** (única): a tela de vistoria corrige a CTO do cliente fibra
  (`radpop_radio_cliente_fibra.id_caixa_ftth`) via [olt/ixc_escrita.py](olt/ixc_escrita.py).
  Desligada por padrão (`IXC_PERMITIR_ESCRITA=true` para ligar), só staff, lê o registro
  inteiro e devolve inteiro com um campo trocado, relê e compara, e grava tudo em
  `CorrecaoIxc` (registro antes/depois). Qualquer outra escrita no IXC deve seguir o mesmo
  padrão e ser combinada com o usuário antes.
- **Zerar MAC do login PPPoE no IXC** (segunda escrita, combinada em 15/12/2026):
  [olt/ixc_login.py](olt/ixc_login.py), `POST /api/pppoe/cliente/<login>/zerar-mac/`. Mesmo
  padrão (IXC_PERMITIR_ESCRITA, lê inteiro, troca só `radusuarios.mac` por vazio, relê e
  compara), mas só staff/superuser ou a permissão `olt.zerar_mac_ixc`; o registro do login traz
  a senha PPPoE do cliente, então antes/depois são gravados em `AlteracaoLoginIxc` **com as
  senhas mascaradas** (a senha só trafega no PUT), e campos de sessão (online, IP,
  contadores...) não contam como mudança indevida.
- **Syslog das OLTs**: container `syslog_collector` (`manage.py run_syslog_collector`), UDP
  5140 — grava `OltSyslogMessage` e `OntEvent` (base da inferência de ocupação de CTO).
- **Detector de LT travada**: [olt/lt_travada.py](olt/lt_travada.py), roda a cada minuto no
  mesmo container `scheduler`. Depois de queda de energia (dying gasp em massa), avisa no
  Telegram (`isp/alertas.py`) a LT que não recuperou as ONUs enquanto outra LT da mesma OLT
  já voltou. Só lê o Postgres. Liga/desliga e limites no admin ("Detector de LT travada",
  model `LtTravadaConfig`), desligado por padrão. Calibrar com
  `manage.py verificar_lt_travada --agora "AAAA-MM-DD HH:MM-03"` (não envia nada).
- **Bot de comandos do Telegram**: container `telegram_bot` (`manage.py run_telegram_bot`,
  [olt/telegram_bot.py](olt/telegram_bot.py)), long polling (só saída, sem webhook). Trata os
  botões dos alertas (🔄 verificar de novo, 🧪 testar a placa) e `/meuid`, `/verificar`, `/teste` (alerta simulado com os botões, para testar o fluxo),
  `/ajuda`. Só atende o chat do `TELEGRAM_CHAT_ID` e só obedece quem está vinculado em
  `TelegramUsuario` **e** tem a permissão `olt.comandar_pelo_telegram` dada explicitamente
  (superuser sem ela não passa). Ação na OLT sempre pede confirmação (uso único, 5 min, só
  quem pediu), vai pela fila RQ e grava `AUDIT:` em `logs/user_activity.log`. Dois
  interruptores no admin ("Bot do Telegram"), ambos desligados por padrão: o bot e os
  comandos na OLT. Hoje a única ação na OLT é de leitura (`show equipment slot lt:1/1/<lt>`);
  o reset da placa entra no mesmo fluxo depois de combinado com o usuário.
- **Log PPPoE do NE8000** (conexões, desconexões e falhas de login): [olt/pppoe.py](olt/pppoe.py). O concentrador (BRAS Huawei NE8000,
  model `Concentrador`, senha criptografada) é lido por SSH, **só leitura**, a cada minuto quando
  "Coleta ligada" (desligada por padrão): `display aaa offline-record` e
  `display aaa online-fail-record` com `time HH:MM:SS HH:MM:SS`, e as conexões com
  `display access-user time <segundos> verbose` ("Access start time" exato; até 7200 s) (só hora, no relógio do
  equipamento, em UTC na VIA01; janela que cruza a meia-noite vira duas consultas; o NE8000 não
  aceita `nop` junto com `time`, então a coleta responde `y` a cada `[Y/N]`). Sessões de gerência
  (ex.: usuário do IXC por Telnet) ficam na categoria `gerencia`, escondida por padrão. O scheduler
  só enfileira (`pppoe.tick()`); o SSH roda no `rq_worker`. Cada registro vira `PppoeEvento`
  com o motivo traduzido (`CATEGORIAS`/`REGRAS`); janelas sobrepostas caem na constraint única.
  Tela `/pppoe` (estilo log do Winbox, rolagem automática) via `GET /api/pppoe/eventos/` e
  `/api/pppoe/resumo/`. Testar sem gravar: `manage.py testar_concentrador "<nome>" --bruto`.
  Período da coleta por concentrador no admin (1, 2 ou 5 min; "Coleta ligada" desliga).
  **Segunda análise** dos reincidentes (mais de 5 quedas ou falhas em 30 min,
  [olt/pppoe_analise.py](olt/pppoe_analise.py)): a situação do IXC é consultada **na hora pelo
  login** ([olt/ixc_situacao.py](olt/ixc_situacao.py): radusuarios -> cliente_contrato, cache de
  5 min no Redis; se o IXC não responder, usa a última sincronização e avisa) - nunca pela faixa
  de IP. Cruza com o sinal da ONU, LOS/dying gasp da ONU no syslog da OLT e o padrão das quedas
  (com bloqueio no IXC, o loop do roteador é consequência). `GET /api/pppoe/reincidentes/`,
  `/api/pppoe/cliente/<login>/`, `POST .../consultar-ixc/` (ignora o cache) e `.../ler-sinal/`
  (relê a ONU na OLT; `olt_operator_required`, sem `frontend_only` - a tela é usada pelo
  subdomínio) - este relê também a óptica da ONU (`show equipment ont optics <pon>/<pos>`) e
  grava `ONU.sinal_lido_em`; a análise mostra a idade das duas leituras (sinal na ONU:
  `sinal_lido_em`; sinal na OLT: último `OntSnapshot`). Reset da ONU pelo
  `POST /api/olt/onus/reset-lote/`: a sessão roda `environment inhibit-alarms` antes (a OLT
  imprime alarmes no terminal e o reset gera alarme da ONU na hora, o que quebrava a detecção do
  prompt) e aceita o prompt em qualquer contexto do ISAM.
- **SSH para OLT**: `netmiko` (device_type `alcatel_aos`, definido por OLT cadastrada).
- **Frontend**: React 19 + Vite + TypeScript, TanStack Query + TanStack Table, Tailwind 4,
  React Router 7, axios com interceptor de refresh de JWT.
- **Infra**: Docker Compose (`db`, `redis`, `web`, `rq_worker`, `syslog_collector`, `scheduler`, `telegram_bot`, `frontend`),
  gunicorn servindo o Django, Nginx servindo o build estático do React.

## Como subir o projeto

Pré-requisito: Docker Desktop rodando.

```bash
# primeira vez / configuração completa
make dev-setup        # build + start + migrate + createsuperuser + health check

# uso normal
make start             # docker compose up -d + health check
make stop              # docker compose down
make restart           # stop + start
make status            # docker compose ps
make logs              # logs de tudo, follow
make log               # logs só do container web
make sh                # shell dentro do container web
make manage ARGS="..." # atalho pra manage.py (ex: make manage ARGS="showmigrations")
make migrate
make test              # manage.py test dentro do container web
```

Sem `make`, equivalente direto:
```bash
docker compose up -d
docker compose exec web python manage.py migrate
docker compose exec web python manage.py test
```

URLs depois de subir:
- Frontend: http://localhost:3000
- API: http://localhost:8000/api/
- Admin Django: http://localhost:8000/admin/
- Health check: http://localhost:8000/api/health/

O container `web` roda [entrypoint.sh](entrypoint.sh), que **na subida** espera
db/redis ficarem disponíveis, roda `migrate`, `collectstatic` e garante um superuser
(`admin` / `admin123` se nenhum existir — **trocar em produção**). Isso só acontece
quando o comando do container é `gunicorn` ou `runserver` (não roda no `rq_worker`).

Variáveis de ambiente: copiar `.env.example` para `.env` e preencher. Pontos que exigem
atenção real (não são só placeholder de dev):
- `OLT_CREDENTIALS_KEY`: chave Fernet que criptografa a senha SSH das OLTs salvas no banco
  (model `Olt.password`, ver [olt/fields.py](olt/fields.py)). Gerar com
  `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
  **Nunca trocar depois de ter OLTs cadastradas** sem re-cadastrar as senhas.
- `REDIS_PASSWORD` / `REDIS_URL`: precisam bater entre si — `REDIS_URL` embute a senha.
- `IXC_HOST` / `IXC_TOKEN`: credenciais do ERP IXC usadas em
  [olt/client_utils.py](olt/client_utils.py) para trazer nome/endereço real do cliente.
- `VITE_API_URL`: build arg do frontend — mudar exige rebuild da imagem `frontend`
  (`make frontend-build`), não só restart.

## Arquitetura / fluxo de uma requisição

```
Frontend (axios, JWT no header Authorization: Bearer)
   → isp/urls.py → olt/api_urls.py → view (olt/api_views.py)
       → decorators de segurança (quando aplicável)
       → serializer (olt/serializers.py) ↔ model (olt/models.py) ↔ Postgres
   ← Response JSON
```

Duas famílias de endpoint em `olt/api_views.py`:
1. **Leitura simples** (maioria): `generics.ListAPIView`/`RetrieveAPIView` do DRF ou
   `@api_view` function-based, só consultam o Postgres (dados já coletados antes).
2. **Ações que tocam a OLT ao vivo** ou disparam trabalho pesado: não fazem o trabalho na
   própria request — chamam `.delay()` de uma task RQ (`olt/tasks.py`) e devolvem
   `202 Accepted` com `job_id`; o `rq_worker` (container separado, mesma imagem, comando
   `manage.py rqworker default`) consome a fila Redis e executa (`olt/utils.py`:
   `olt_connector`/`OltSystemCollector`, que abrem sessão SSH via netmiko na OLT).

Endpoint `update_olt_system_data` é a exceção que acessa a OLT **de forma síncrona** dentro
da request — por isso tem os decorators `@frontend_only` + `@olt_admin_required`
([olt/security.py](olt/security.py)) empilhados: só aceita IP interno/Docker e usuário
staff/superuser.

## Camadas de segurança (em ordem de execução, via MIDDLEWARE em isp/settings.py)

1. `CorsMiddleware` — origens permitidas vêm de `FRONTEND_URL`.
2. `IPWhitelistMiddleware` ([isp/middleware.py](isp/middleware.py)) — bloqueia por IP/CIDR
   fora da lista (`ALLOWED_IPS` em settings + tabela `AllowedIp` no banco).
3. `OltSecurityMiddleware` ([olt/security.py](olt/security.py)) — regras específicas de
   acesso a endpoints que tocam a OLT.
4. `MonitoringMiddleware` / `MetricsCollectionMiddleware` — logging de acesso/performance
   (`logs/api_access.log`, `logs/performance.log`).

Em cima disso, por endpoint: `IsAuthenticated` (padrão global do DRF), e quando necessário
`@frontend_only` (só IP interno) e/ou `@olt_admin_required` (staff/superuser).

Remover e reiniciar ONU (`DELETE /api/olt/onus/.../` e `POST .../reset/`) **não** usam
`@frontend_only`: o controle é por usuário via `@olt_operator_required` (staff, superuser ou
permissão `olt.operar_olt` — dá pra conceder a um grupo "Operador OLT" no admin sem liberar
staff), e cada chamada grava `AUDIT: ...` em `logs/user_activity.log`. O login
(`/api/auth/login/`) tem limite de tentativas por IP (`LOGIN_THROTTLE_RATE`, padrão `10/min`,
contador no Redis — alias de cache `throttle`). `onu_atualizar` continua com `@frontend_only`
porque só exige estar autenticado (inclusive contas de parceiro).

Senha de OLT no banco é sempre criptografada em repouso (`EncryptedCharField`), nunca texto
puro — mesmo em dump/backup do Postgres.

## Padrões usados e por quê

- **Django + DRF, não FastAPI**: o projeto precisa de admin pronto, ORM com migrations
  versionadas, e integração nativa com fila (django-rq) — tudo isso é "bateria inclusa" no
  Django. FastAPI exigiria montar cada peça (ORM, migrations, admin) à parte.
- **Fila RQ/Redis para tudo que toca SSH na OLT**: operações via netmiko podem levar minutos
  (`read_timeout=600` em alguns pontos); rodar isso na thread da request travaria o
  worker do gunicorn. O padrão é: view dispara `.delay()`, devolve `job_id`, frontend faz
  polling em `tasks/` para acompanhar progresso (`job.meta` guarda `current_step`).
  Ver `_enqueue_task()` em [olt/api_views.py](olt/api_views.py) — se a task é "por OLT"
  (`olt_scoped=True`) e nenhuma `olt_id` vier no request, ela enfileira um job por OLT
  ativa, para já funcionar com N OLTs sem o frontend precisar escolher uma.
- **Multi-OLT via model `Olt`**: adicionado recentemente (migrations 0017-0019). Antes só
  existia uma OLT fixa via variáveis de ambiente (`NOKIA_*`, ainda no `.env.example` por
  compat com código legado em `olt/views.py`/`olt/admin.py`). `vendor`/`device_type` no
  model são o ponto de extensão para outros fabricantes além de Nokia/Alcatel.
  `get_default_olt()` (primeira OLT ativa) é o fallback para esse código legado.
  `Olt.slot_count` substitui qualquer número fixo de slots hardcoded.
- **Decorators de segurança em vez de permission_classes genéricas**: `@frontend_only` e
  `@olt_admin_required` existem porque só uma fração dos endpoints acessa a OLT
  diretamente — a maioria só lê o Postgres. Empilhar decorators nesses poucos endpoints
  evita restringir o resto da API por engano.
- **Atualização automática num processo só**: o APScheduler antigo subia em `apps.ready()`,
  ou seja, em todo processo Django (cada worker do gunicorn, rq_worker...) — ligar o job
  horário dele enfileiraria a mesma atualização várias vezes. Hoje só o container
  `scheduler` dispara, relendo `SchedulerConfig` a cada minuto, e não enfileira uma nova
  execução enquanto houver job da anterior na fila. `/api/scheduler/status/` lê o
  `SchedulerConfig` (status `stopped` = desligada, `running` = ligada e processo vivo,
  `not_running` = ligada mas container sem sinal há 3+ min). Disparo manual continua via
  `tasks/trigger-*`.
- **Frontend não fala com a OLT nem com o IXC diretamente**: sempre via API Django, que é
  quem guarda credenciais (criptografadas/env) e aplica os decorators de segurança acima.

## Testes

```bash
make test
# ou
docker compose exec web python manage.py test
docker compose exec web python manage.py test olt.tests.test_api_contract
```

Arquivos em [olt/tests/](olt/tests/):
- `test_api_contract.py` — contrato dos endpoints DRF (status codes, shape de resposta).
- `test_internal_api.py` — endpoints internos/restritos (frontend_only, olt_admin_required).
- `test_olt_crud.py` — CRUD do model `Olt` (multi-OLT).
- `test_parsers.py` — parsing de saída bruta de comandos SSH da OLT (regex em
  [olt/utils.py](olt/utils.py)).
- `test_ixc_client.py` — integração com IXC.
- `test_models.py` — models em geral.

Frontend não tem suite de testes configurada ainda (só `oxlint` para lint):
```bash
cd frontend && npm run lint
cd frontend && npm run build   # tsc -b && vite build — também serve como type-check
```

## Convenções de código observadas (seguir ao editar)

- Comentários no código são em português, curtos, e só explicam o *porquê* de decisões não
  óbvias (ex.: por que um fallback existe, por que um limite é "de sanidade" e não regra de
  negócio real). Não documentar o óbvio.
- Migrations novas devem ser geradas com `make makemigrations` (nunca editar migration já
  commitada) e revisadas antes de aplicar em produção — o projeto já teve uma migration de
  backfill dedicada (`0018_backfill_olt.py`) para popular dados ao migrar de "OLT única via
  .env" para "multi-OLT via tabela".
- Rotas da API ficam centralizadas em [olt/api_urls.py](olt/api_urls.py) com `app_name =
  'api'` — usar `name=` ao adicionar endpoint novo, seguindo o padrão dos existentes.
- Campos ordenáveis/filtráveis do DRF (`ordering_fields`, `filterset_fields`) devem ficar
  sincronizados entre as views que expõem o mesmo conjunto de colunas (ver comentário em
  `ONU_ORDERING_FIELDS` em [olt/api_views.py](olt/api_views.py) — reutilizado por 4 views
  de ONU diferentes).
- Não commitar `.env` (já está fora do controle de versão) nem logar/expor senha de OLT ou
  tokens do IXC/RQ em texto puro.

## Documentação complementar já existente no repo

- [API_DOCUMENTATION.md](API_DOCUMENTATION.md) / [API_README.md](API_README.md) — contrato
  detalhado dos endpoints.
- [OLT_SECURITY_DOCUMENTATION.md](OLT_SECURITY_DOCUMENTATION.md) — detalhes dos decorators
  e regras de acesso à OLT.
- [IP_WHITELIST_SETUP.md](IP_WHITELIST_SETUP.md) — configuração do `IPWhitelistMiddleware`.
- [backup_scripts/README.md](backup_scripts/README.md) — backup/restore do Postgres.

## Problema conhecido (não corrigido ainda)

`/api/health/detailed/` reporta Redis como "unhealthy" mesmo quando o Redis está saudável:
o check em [olt/health_views.py](olt/health_views.py) (`check_redis()`, e também
`get_system_metrics`) conecta em `redis://redis:6379/0` **sem senha**, ignorando
`REDIS_URL`/`REDIS_PASSWORD` usados pelo resto do sistema (RQ funciona normalmente, só o
health check está com a URL errada). Corrigir usando `settings.RQ_QUEUES['default']['URL']`
em vez da URL hardcoded.
