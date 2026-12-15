"""
Log PPPoE do concentrador (Huawei NE8000): conexões, desconexões e falhas de login.

Fonte: o próprio NE8000, por SSH (só leitura), a cada minuto quando a coleta está ligada
(Admin > Concentradores PPPoE). Falhas de login muitas vezes nem chegam ao RADIUS/IXC
(negociação PPP, IPv6, RADIUS sem resposta) - por isso a fonte é o BRAS e não o IXC.

    display aaa offline-record      time HH:MM:SS HH:MM:SS
    display aaa online-fail-record  time HH:MM:SS HH:MM:SS
    display access-user time <segundos> verbose      (conexões: quem entrou nos últimos N s)

A saída são blocos "Campo : Valor" separados por tracejado. `time` só aceita hora (sem data,
no relógio do equipamento): uma janela que cruza a meia-noite vira duas consultas, e registros
repetidos (janelas sobrepostas, ou o mesmo horário de outro dia) caem na constraint única.
O NE8000 da VIA01 não aceita `nop` junto com `time` ("Too many parameters"), então a coleta
responde 'y' a cada [Y/N] que ele pergunta entre os registros.

Conexões: o NE8000 não tem registro de conexões (só offline/online-fail). O `display access-user
time N` lista quem está online há no máximo N segundos (1-7200); o `verbose` traz o "Access start
time" exato. Num apagão, a volta traz centenas de conexões de uma vez - a coleta só demora mais.

Fluxo: scheduler (a cada minuto) -> tick() enfileira coletar_task no RQ -> SSH -> parse ->
classificar -> PppoeEvento. A tela /pppoe lê pelos endpoints em olt/pppoe_views.py.
"""
import logging
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.utils import timezone

logger = logging.getLogger(__name__)

PRIMEIRA_JANELA_MIN = 15   # primeira coleta (ou depois de muito tempo parado) olha só isso
SOBREPOSICAO_S = 300       # cada coleta volta 5 min: falha de login é registrada pela hora do login, às vezes gravada depois
MAX_JANELA_MIN = 60        # coleta parada por horas: pega só a última hora (o NE8000 tem buffer limitado)
MAX_CONFIRMACOES = 5000    # trava de sanidade se o equipamento insistir no [Y/N]
FOLGA_RELOGIO = timedelta(minutes=10)  # diferença tolerada entre o relógio do NE8000 e o do servidor

PROMPT_RE = r'(\[Y/N\]:\s*$|<[^<>\r\n]+>\s*$)'


# --- Parser -----------------------------------------------------------------------------------

CAMPOS = {
    'user name': 'username',
    'domain name': 'dominio',
    'user access type': 'tipo_acesso',
    'access start time': 'inicio_acesso',
    'user mac': 'mac',
    'user interface': 'interface',
    'user access interface': 'interface',
    'user access pevlan/cevlan': 'vlan',
    'user ip address': 'ip',
    'user ipv6 ndra prefix': 'ipv6_prefixo',
    'user ipv6 pd prefix': 'ipv6_pd',
    'user login time': 'login_em',
    'user offline time': 'offline_em',
    'user offline reason': 'motivo',
    'online fail reason': 'motivo',
}


def parse_registros(saida):
    """Texto do display aaa ...-record -> lista de dicts com os campos de CAMPOS."""
    registros, atual = [], {}
    for linha in (saida or '').splitlines():
        texto = linha.strip()
        if re.fullmatch(r'-{5,}', texto) or 'Are you sure' in texto:
            if atual.get('username'):
                registros.append(atual)
            atual = {}
            continue
        # A chave nunca tem ':'; o valor pode ter (hora, IPv6) - separa no primeiro.
        chave, sep, valor = texto.partition(':')
        if not sep:
            continue
        campo = CAMPOS.get(re.sub(r'\s+', ' ', chave).strip().lower())
        if campo:
            atual[campo] = valor.strip()
    if atual.get('username'):
        registros.append(atual)
    return registros


def _data(texto, tz):
    try:
        return datetime.strptime(texto, '%Y-%m-%d %H:%M:%S').replace(tzinfo=tz)
    except (TypeError, ValueError):
        return None


def _vlan(texto):
    # "2013/-" -> "2013"; "200/300" -> "200/300"
    return (texto or '').removesuffix('/-')


# --- Tradução dos motivos ---------------------------------------------------------------------

# (categoria, rótulo, gravidade, o que fazer). Gravidade: ok (conectou), info (normal), aviso, erro,
# critico (afeta muitos).
CATEGORIAS = {
    'conectou': ('Conectou', 'ok', 'Sessão PPPoE estabelecida.'),
    'cliente_encerrou': ('Roteador do cliente encerrou', 'info',
                         'Normal se isolado (reinício, desligamento). Se o mesmo login repete em poucos minutos, '
                         'o roteador está reconectando em loop: firmware, configuração de IPv6 ou teste de conexão do roteador.'),
    'perda_link': ('Perdeu contato com o cliente', 'aviso',
                   'O NE8000 parou de receber resposta ao echo PPP: queda física. Falta de energia, fibra/ONU '
                   'ou roteador travado. Ver o estado da ONU do cliente.'),
    'ipv6': ('IPv6 não negociado', 'aviso',
             'O IPv4 funciona; só o IPv6 falhou. O roteador pede um modo de endereço IPv6 (ex.: DHCPv6 IA_NA) que o '
             'domínio não entrega. Muitos clientes: revisar o IPv6 do domínio no NE8000. Poucos: IPv6 do roteador em SLAAC/PD.'),
    'autenticacao': ('Login recusado', 'erro',
                     'O RADIUS recusou: login/senha errados no roteador ou cadastro bloqueado/desativado no IXC.'),
    'radius': ('RADIUS não respondeu', 'critico',
               'O NE8000 não teve resposta do RADIUS (IXC). Afeta todos que tentam conectar: ver o servidor RADIUS e o caminho até ele.'),
    'derrubado': ('Derrubado pelo sistema', 'info',
                  'Sessão encerrada pelo NE8000 ou pelo RADIUS/IXC (corte, CoA, bloqueio, comando de administrador).'),
    'tempo': ('Tempo de sessão/ociosidade', 'info',
              'Encerrada por tempo máximo de sessão ou ociosidade configurado.'),
    'limite': ('Limite de sessões', 'erro',
               'Já existe sessão ativa com esse login ou foi atingido o limite de acessos. Derrubar a sessão antiga.'),
    'pool_ip': ('Sem IP disponível', 'critico',
                'O pool de endereços está esgotado ou não respondeu. Afeta vários clientes: ver os pools do domínio no NE8000.'),
    'negociacao_ppp': ('Falha na negociação PPP', 'aviso',
                       'A negociação PPP (LCP/autenticação/IPCP) não completou: roteador do cliente, VLAN ou MTU.'),
    'interface': ('Porta/interface caiu', 'critico',
                  'A interface de acesso no NE8000 caiu: afeta todos os clientes daquela VLAN/porta.'),
    'redisca': ('Roteador reconectou sem encerrar', 'aviso',
                'O roteador pediu uma nova conexão (PADR) com a sessão ainda ativa: reiniciou de repente '
                '(travamento, queda rápida de energia só no roteador) ou há dois equipamentos usando o mesmo login.'),
    'gerencia': ('Sessão de gerência (não é cliente)', 'info',
                 'Acesso administrativo ao NE8000 (ex.: o IXC conectando para consultar/derrubar usuários). '
                 'Não é PPPoE de cliente - fica escondido por padrão.'),
    'outro': ('Outro motivo', 'aviso', 'Motivo não mapeado ainda - ver o texto original do NE8000.'),
}

# Ordem importa: a primeira regra que bater vence.
REGRAS = [
    ('ipv6', r'ipv6|dhcpv6|managed flag|\bnd\b'),
    ('radius', r'radius.*(no response|not respond|timeout|time out|down|unreachable)|no response.*radius|server.*(no response|down)'),
    ('autenticacao', r'reject|password|authen\w* (fail|reject)|auth\w* fail|user (is )?(block|disable|not exist)|account.*(block|disable)'),
    ('redisca', r'padr.*online|while user online'),
    ('cliente_encerrou', r'terminate request from user|user request|lcp terminate.*user|padt.*user|user.*padt'),
    ('perda_link', r'echo|keepalive|lost|carrier'),
    ('limite', r'limit|already online|same user|exceed|max.*user'),
    ('pool_ip', r'pool|no (free )?ip|ip address.*(fail|alloc|exhaust)|alloc.*ip'),
    ('derrubado', r'cut|kick|admin|coa|\bdm\b|radius request|nas request|force|reset'),
    ('tempo', r'idle|session.?time|timeout|time out|expire'),
    ('interface', r'port.*down|interface.*down|link.*down|board'),
    ('negociacao_ppp', r'lcp|ipcp|pap|chap|ppp|negotiat'),
]


# Tipos de acesso de cliente; o resto (Telnet, SSH, Admin...) é sessão de gerência no NE8000.
ACESSO_CLIENTE = ('pppoe', 'pppoa', 'ipoe', 'l2tp', 'dhcp')


def classificar(motivo, tipo_acesso=''):
    acesso = (tipo_acesso or '').strip().lower()
    if acesso and not acesso.startswith(ACESSO_CLIENTE):
        return 'gerencia'
    texto = (motivo or '').lower()
    for categoria, padrao in REGRAS:
        if re.search(padrao, texto):
            return categoria
    return 'outro'


def descricao_categoria(categoria):
    rotulo, gravidade, acao = CATEGORIAS.get(categoria, CATEGORIAS['outro'])
    return {'categoria': categoria, 'rotulo': rotulo, 'gravidade': gravidade, 'acao': acao}


def categoria_do(tipo, registro):
    from .models import PppoeEvento

    categoria = classificar(registro.get('motivo'), registro.get('tipo_acesso'))
    if tipo == PppoeEvento.TIPO_CONEXAO and categoria != 'gerencia':
        return 'conectou'
    return categoria


def para_eventos(concentrador, registros, tipo):
    """Registros do parser -> PppoeEvento (não salvos)."""
    from .models import PppoeEvento

    tz = ZoneInfo(concentrador.fuso_horario or 'UTC')
    eventos = []
    for r in registros:
        if tipo == PppoeEvento.TIPO_CONEXAO:
            login_em = ocorrido = _data(r.get('inicio_acesso'), tz)
        else:
            login_em = _data(r.get('login_em'), tz)
            ocorrido = _data(r.get('offline_em'), tz) if tipo == PppoeEvento.TIPO_DESCONEXAO else login_em
        if ocorrido is None:
            continue
        eventos.append(PppoeEvento(
            concentrador=concentrador, tipo=tipo, username=r['username'][:100],
            dominio=r.get('dominio', '')[:50], mac=r.get('mac', '')[:20], interface=r.get('interface', '')[:60],
            vlan=_vlan(r.get('vlan'))[:20], ip=r.get('ip', '')[:45], ipv6_prefixo=r.get('ipv6_prefixo', '')[:60],
            ipv6_pd=r.get('ipv6_pd', '')[:60], login_em=login_em, ocorrido_em=ocorrido,
            tipo_acesso=r.get('tipo_acesso', '')[:20],
            motivo=r.get('motivo', '')[:255], categoria=categoria_do(tipo, r),
        ))
    return eventos


# --- Janela de coleta -------------------------------------------------------------------------

def janelas(inicio, fim, tz):
    """[inicio, fim] (aware) -> lista de ('HH:MM:SS', 'HH:MM:SS') no relógio do equipamento,
    quebrando na meia-noite (o comando `time` não aceita data)."""
    ini, f = inicio.astimezone(tz), fim.astimezone(tz)
    partes = []
    while ini.date() < f.date():
        partes.append((ini.strftime('%H:%M:%S'), '23:59:59'))
        ini = datetime.combine(ini.date() + timedelta(days=1), datetime.min.time(), tzinfo=tz)
    partes.append((ini.strftime('%H:%M:%S'), f.strftime('%H:%M:%S')))
    return partes


def calcular_janela(concentrador, agora):
    if concentrador.ultima_coleta_ate is None or agora - concentrador.ultima_coleta_ate > timedelta(minutes=MAX_JANELA_MIN):
        inicio = agora - timedelta(minutes=PRIMEIRA_JANELA_MIN if concentrador.ultima_coleta_ate is None else MAX_JANELA_MIN)
    else:
        inicio = concentrador.ultima_coleta_ate - timedelta(seconds=SOBREPOSICAO_S)
    return inicio, agora


# --- SSH ----------------------------------------------------------------------------------------

class ErroColeta(Exception):
    """Erro com mensagem própria, segura para mostrar na tela (sem detalhe interno)."""


def mensagem_de_erro(e):
    """Exceção da coleta -> texto curto para o admin/tela, sem expor detalhes internos."""
    from netmiko.exceptions import NetmikoAuthenticationException, NetmikoTimeoutException

    if isinstance(e, ErroColeta):
        return str(e)
    if isinstance(e, NetmikoAuthenticationException):
        return "Falha de autenticação SSH: confira usuário e senha do concentrador"
    if isinstance(e, (NetmikoTimeoutException, TimeoutError)):
        return "O concentrador não respondeu (timeout de SSH): confira IP, porta e acesso de rede"
    if isinstance(e, (ConnectionError, OSError)):
        return "Não foi possível conectar no concentrador: confira IP, porta e acesso de rede"
    return "Erro interno na coleta: ver o log do rq_worker"


def conectar(concentrador):
    from netmiko import ConnectHandler

    conexao = ConnectHandler(
        device_type=concentrador.device_type, host=concentrador.host, username=concentrador.username,
        password=concentrador.password, port=concentrador.ssh_port, ssh_strict=False, fast_cli=False,
    )
    conexao.find_prompt()
    return conexao


def executar(conexao, comando):
    """Roda o display e responde 'y' se o equipamento ainda perguntar [Y/N]."""
    saida = conexao.send_command(comando, expect_string=PROMPT_RE, read_timeout=120)
    partes = [saida]
    for _ in range(MAX_CONFIRMACOES):
        if not re.search(r'\[Y/N\]:\s*$', partes[-1]):
            break
        partes.append(conexao.send_command('y', expect_string=PROMPT_RE, read_timeout=60))
    return '\n'.join(partes)


def comando(base, hora_ini, hora_fim):
    return f'{base} time {hora_ini} {hora_fim}'


MAX_SEGUNDOS_ONLINE = 7200  # limite do `display access-user time`


def comando_conexoes(inicio, fim):
    # Folga de 1 min: o relógio do NE8000 e o do servidor não batem ao segundo.
    segundos = min(MAX_SEGUNDOS_ONLINE, int((fim - inicio).total_seconds()) + 60)
    return f'display access-user time {segundos} verbose'


def _recusou(saida):
    # "Error: Please choose 'YES' or 'NO'" é só a pergunta [Y/N] repetida, não recusa do comando.
    return any(l.strip().startswith('Error:') and "choose 'YES' or 'NO'" not in l for l in saida.splitlines())


def ler_registros(conexao, base, hora_ini, hora_fim):
    saida = executar(conexao, comando(base, hora_ini, hora_fim))
    if _recusou(saida):
        raise ErroColeta(f"O NE8000 recusou o comando '{base} time ...'")
    return parse_registros(saida)


def ler_conexoes(conexao, inicio, fim):
    saida = executar(conexao, comando_conexoes(inicio, fim))
    if _recusou(saida):
        raise ErroColeta("O NE8000 recusou o comando 'display access-user time ... verbose'")
    return parse_registros(saida)


def coletar(concentrador, agora=None, salvar=True, conexao=None):
    """Lê desconexões e falhas da janela desde a última coleta. Devolve (novos, lidos)."""
    from .models import PppoeEvento

    agora = agora or timezone.now()
    inicio, fim = calcular_janela(concentrador, agora)
    tz = ZoneInfo(concentrador.fuso_horario or 'UTC')
    propria = conexao is None
    conexao = conexao or conectar(concentrador)
    eventos = []
    try:
        for hora_ini, hora_fim in janelas(inicio, fim, tz):
            for base, tipo in (('display aaa offline-record', PppoeEvento.TIPO_DESCONEXAO),
                               ('display aaa online-fail-record', PppoeEvento.TIPO_FALHA)):
                eventos += para_eventos(concentrador, ler_registros(conexao, base, hora_ini, hora_fim), tipo)
        conexoes = para_eventos(concentrador, ler_conexoes(conexao, inicio, fim), PppoeEvento.TIPO_CONEXAO)
    finally:
        if propria:
            try:
                conexao.disconnect()
            except Exception:
                pass

    # `time` só olha a hora: registros do mesmo horário em outro dia também vêm. Fica só a janela.
    # As conexões já vêm por "online há no máximo N s": o filtro é só de sanidade, com folga para o
    # relógio do NE8000 não bater ao segundo com o do servidor.
    eventos = [e for e in eventos if inicio - timedelta(seconds=1) <= e.ocorrido_em <= fim + timedelta(seconds=1)]
    eventos += [e for e in conexoes if inicio - FOLGA_RELOGIO <= e.ocorrido_em <= fim + FOLGA_RELOGIO]
    if not salvar:
        return eventos, len(eventos)
    antes = PppoeEvento.objects.filter(concentrador=concentrador).count()
    eventos.sort(key=lambda e: e.ocorrido_em)
    PppoeEvento.objects.bulk_create(eventos, ignore_conflicts=True)
    novos = PppoeEvento.objects.filter(concentrador=concentrador).count() - antes
    concentrador.ultima_coleta_ate = fim
    return novos, len(eventos)


def coletar_task(concentrador_id):
    """RQ: uma coleta de um concentrador. Grava o resultado no próprio cadastro (admin)."""
    from .models import Concentrador

    concentrador = Concentrador.objects.get(id=concentrador_id)
    agora = timezone.now()
    try:
        novos, lidos = coletar(concentrador, agora)
        concentrador.ultimo_resultado = f"OK: {novos} novos de {lidos} lidos"
    except Exception as e:
        logger.exception(f"PPPoE: coleta do {concentrador.name} falhou")
        concentrador.ultimo_resultado = f"Erro: {mensagem_de_erro(e)}"[:255]
    concentrador.ultima_coleta_em = agora
    concentrador.save(update_fields=['ultima_coleta_ate', 'ultima_coleta_em', 'ultimo_resultado'])
    return concentrador.ultimo_resultado


def tick(agora=None):
    """Chamado a cada minuto pelo scheduler: enfileira uma coleta por concentrador ligado, quando
    já passou o período dele (1, 2 ou 5 min) e a anterior terminou (SSH lento não empilha coletas)."""
    from django_rq import get_queue

    from .auto_update import pending_job_ids
    from .models import Concentrador

    fila = get_queue('default')
    enfileirados = 0
    agora = agora or timezone.now()
    for concentrador in Concentrador.objects.filter(coleta_ativa=True):
        if concentrador.ultimo_job_id and pending_job_ids(fila, [concentrador.ultimo_job_id]):
            continue
        # Folga de 15 s: o scheduler acorda a cada ~60 s e não pode "perder" um período por segundos.
        periodo = timedelta(minutes=concentrador.intervalo_minutos or 1) - timedelta(seconds=15)
        if concentrador.ultima_coleta_em and agora - concentrador.ultima_coleta_em < periodo:
            continue
        # Folga para a volta de um apagão: centenas de conexões, cada uma com um [Y/N].
        job = fila.enqueue(coletar_task, concentrador.id, job_timeout=900)
        concentrador.ultimo_job_id = job.id
        concentrador.save(update_fields=['ultimo_job_id'])
        enfileirados += 1
    return enfileirados
