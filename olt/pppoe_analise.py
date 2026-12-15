"""
Segunda análise de um login PPPoE reincidente (caiu ou falhou mais de 5 vezes na janela).

Cruza, sem consultar nenhuma API (só o que já está no Postgres):
  - IXC (última sincronização): contrato/internet bloqueado ou inativo;
  - sinal da ONU do cliente (última leitura da OLT): crítico, no limite ou forte demais;
  - syslog da OLT para essa ONU na janela: dying gasp (energia) e LOS (fibra);
  - o padrão das próprias quedas no NE8000 (quem encerra, duração das sessões).
Dado fresco é sob demanda pela tela: "atualizar da OLT / do IXC" usa o endpoint que já existe
(POST /api/onus/<id>/atualizar/), e o reset da ONU usa o reset em lote (olt/reset_lote.py).

    GET /api/pppoe/cliente/<login>/?minutos=30
"""
from collections import Counter
from datetime import timedelta
from statistics import median

from django.utils import timezone

from .contrato import situacao_contrato
from .models import ONU, ClienteFibraIxc, OntEvent, PppoeEvento
from .pppoe import descricao_categoria
from .sinal import ALERTA, CRITICO

JANELA_PADRAO_MIN = 30
REINCIDENTE_MIN = 6      # "mais de 5" quedas (ou falhas) na janela
SINAL_FORTE = -8.0       # acima disso a ONU pode saturar

ORDEM_NIVEL = {'critico': 0, 'aviso': 1, 'info': 2, 'ok': 3}


def _achado(nivel, titulo, detalhe=''):
    return {'nivel': nivel, 'titulo': titulo, 'detalhe': detalhe}


def _fmt_duracao(s):
    if s is None:
        return ''
    return f"{s // 60}m{s % 60:02d}s" if s < 3600 else f"{s // 3600}h{(s % 3600) // 60:02d}m"


def cliente_do_login(login):
    return (ClienteFibraIxc.objects.filter(login=login, is_active=True).order_by('-id').first()
            or ClienteFibraIxc.objects.filter(login=login).order_by('-id').first())


def analisar(login, minutos=JANELA_PADRAO_MIN, agora=None):
    agora = agora or timezone.now()
    desde = agora - timedelta(minutes=minutos)
    eventos = list(PppoeEvento.objects.filter(username=login, ocorrido_em__gte=desde)
                   .exclude(categoria='gerencia').order_by('ocorrido_em'))
    desconexoes = [e for e in eventos if e.tipo == PppoeEvento.TIPO_DESCONEXAO]
    falhas = [e for e in eventos if e.tipo == PppoeEvento.TIPO_FALHA]
    conexoes = [e for e in eventos if e.tipo == PppoeEvento.TIPO_CONEXAO]
    duracoes = [int((e.ocorrido_em - e.login_em).total_seconds()) for e in desconexoes if e.login_em]

    cliente = cliente_do_login(login)
    onu = None
    if cliente and cliente.mac:
        onu = ONU.objects.select_related('olt').filter(serial=cliente.mac).order_by('-id').first()

    achados = []

    # 1) IXC
    if cliente is None:
        achados.append(_achado('aviso', 'Login não encontrado nos clientes fibra do IXC',
                               'Pode ser cliente de rádio, login novo ainda não sincronizado ou cadastro sem ONU.'))
    else:
        codigo, rotulo = situacao_contrato(cliente)
        if codigo == 'bloqueado':
            achados.append(_achado('critico', f'Bloqueado no IXC: {rotulo}',
                                   'Com bloqueio, o IXC recusa ou derruba a conexão. Ver financeiro/desbloqueio.'))
        elif codigo == 'inativo':
            achados.append(_achado('critico', f'IXC: {rotulo}',
                                   'Contrato ou internet não ativos: o RADIUS não deve liberar o acesso.'))
        elif codigo == 'sem_contrato':
            achados.append(_achado('aviso', 'IXC: login sem contrato vinculado',
                                   'Conferir o cadastro do cliente no IXC.'))
        else:
            achados.append(_achado('ok', 'IXC: contrato e internet ativos', 'Segundo a última sincronização.'))

    # 2) Sinal da ONU
    if onu is None:
        if cliente is not None:
            achados.append(_achado('aviso', 'ONU do cliente não encontrada',
                                   f'O IXC aponta o serial "{cliente.mac or "-"}", que não está nas ONUs sincronizadas.'))
    else:
        rx = onu.ont_rx_sig
        if rx is None:
            achados.append(_achado('info', 'Sem leitura de sinal da ONU', 'Use "Atualizar da OLT" para ler agora.'))
        elif rx < CRITICO:
            achados.append(_achado('critico', f'Sinal crítico: {rx:.2f} dBm',
                                   f'Abaixo de {CRITICO:.0f} dBm a ONU perde sincronismo e derruba a conexão. '
                                   'Ver fibra, conectores e a caixa (CTO).'))
        elif rx <= ALERTA:
            achados.append(_achado('aviso', f'Sinal no limite: {rx:.2f} dBm',
                                   f'Entre {ALERTA:.0f} e {CRITICO:.0f} dBm: pode oscilar e causar quedas.'))
        elif rx > SINAL_FORTE:
            achados.append(_achado('aviso', f'Sinal forte demais: {rx:.2f} dBm',
                                   'Acima de -8 dBm a ONU pode saturar. Conferir atenuação/splitter.'))
        else:
            achados.append(_achado('ok', f'Sinal bom: {rx:.2f} dBm', 'Na última leitura da OLT.'))

    # 3) O que a OLT viu dessa ONU na janela
    eventos_onu = Counter()
    if onu is not None and onu.olt_id:
        eventos_onu = Counter(
            OntEvent.objects.filter(olt_id=onu.olt_id, pon=onu.pon, position=onu.position,
                                    occurred_at__gte=desde, is_clear=False)
            .values_list('event_type', flat=True)
        )
        if eventos_onu[OntEvent.TYPE_LOS]:
            achados.append(_achado('critico', f'A ONU perdeu o sinal óptico {eventos_onu[OntEvent.TYPE_LOS]}×',
                                   'LOS no syslog da OLT: fibra, conector ou drop com problema.'))
        if eventos_onu[OntEvent.TYPE_DYING_GASP]:
            achados.append(_achado('aviso', f'A ONU desligou por falta de energia {eventos_onu[OntEvent.TYPE_DYING_GASP]}×',
                                   'Dying gasp: energia instável na casa do cliente (tomada, fonte, estabilizador).'))

    # 4) Padrão das quedas no NE8000
    por_categoria = Counter(e.categoria for e in desconexoes)
    principal = por_categoria.most_common(1)[0][0] if por_categoria else None
    if principal == 'cliente_encerrou':
        texto = 'O próprio roteador encerra a sessão.'
        if len(duracoes) >= 3 and max(duracoes) - min(duracoes) <= 60:
            texto += (f' As sessões duram quase sempre {_fmt_duracao(int(median(duracoes)))}: padrão regular, '
                      'típico de um temporizador do roteador (firmware, teste de conexão ou IPv6).')
        if not eventos_onu:
            achados.append(_achado('aviso', 'Roteador reconectando sozinho', texto + ' A ONU não registrou queda.'))
        else:
            achados.append(_achado('info', 'Roteador encerra a sessão', texto))
    elif principal == 'perda_link' and onu is not None and not eventos_onu:
        achados.append(_achado('aviso', 'Perda de contato sem queda da ONU',
                               'O NE8000 perde o cliente mas a ONU não registrou queda: problema entre a ONU e o '
                               'roteador (cabo de rede, roteador travando) ou na própria ONU (modo bridge/roteador).'))
    elif principal == 'redisca':
        achados.append(_achado('aviso', 'Roteador reinicia sem encerrar a sessão',
                               'Reinício abrupto do roteador, ou dois equipamentos usando o mesmo login.'))
    elif principal == 'ipv6' or any(e.categoria == 'ipv6' for e in falhas):
        achados.append(_achado('aviso', 'Problema de IPv6', 'Ver o modo IPv6 do roteador (SLAAC/PD).'))
    falhas_auth = sum(1 for e in falhas if e.categoria == 'autenticacao')
    if falhas_auth:
        achados.append(_achado('critico' if not desconexoes else 'aviso', f'Login recusado pelo RADIUS {falhas_auth}×',
                               'Senha errada no roteador, ou bloqueio/cadastro no IXC.'))

    achados.sort(key=lambda a: ORDEM_NIVEL[a['nivel']])
    problema = next((a for a in achados if a['nivel'] in ('critico', 'aviso')), None)
    conclusao = problema['titulo'] if problema else 'Sem causa aparente no IXC nem na fibra: provável roteador do cliente'

    return {
        'login': login,
        'minutos': minutos,
        'reincidente': len(desconexoes) >= REINCIDENTE_MIN or len(falhas) >= REINCIDENTE_MIN,
        'reincidente_min': REINCIDENTE_MIN,
        'conclusao': conclusao,
        'achados': achados,
        'quedas': {
            'desconexoes': len(desconexoes),
            'conexoes': len(conexoes),
            'falhas': len(falhas),
            'sessao_mediana_s': int(median(duracoes)) if duracoes else None,
            'por_motivo': [{**descricao_categoria(c), 'quantidade': n} for c, n in por_categoria.most_common()],
            'ultimo_ip': next((e.ip for e in reversed(eventos) if e.ip), ''),
            'ultimo_mac': next((e.mac for e in reversed(eventos) if e.mac), ''),
        },
        'cliente': None if cliente is None else {
            'nome': cliente.nome,
            'id_contrato': cliente.id_contrato,
            'situacao': situacao_contrato(cliente)[1],
        },
        'onu': None if onu is None else {
            'id': onu.id,
            'olt_id': onu.olt_id,
            'olt': onu.olt.name if onu.olt else '',
            'pon': onu.pon,
            'position': onu.position,
            'serial': onu.serial,
            'estado': onu.oper_state,
            'sinal_onu': onu.ont_rx_sig,
            'sinal_olt': onu.olt_rx_sig,
            'eventos': {'los': eventos_onu[OntEvent.TYPE_LOS], 'dying_gasp': eventos_onu[OntEvent.TYPE_DYING_GASP]},
        },
    }
