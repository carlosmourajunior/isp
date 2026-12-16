"""
Endpoints da tela "Log PPPoE" (estilo log do Winbox). Só leem o Postgres - a coleta no NE8000
é feita pelo scheduler/RQ (olt/pppoe.py).

    GET /api/pppoe/eventos/?apos_id=&antes_id=&q=&tipo=conexao|desconexao|falha&categoria=&concentrador=&limit=
        apos_id   -> só eventos novos (o "tail": a tela chama a cada poucos segundos)
        antes_id  -> página anterior (rolar para cima carrega mais antigos)
        sem os dois -> os `limit` mais recentes
        Resposta: {"itens": [...] em ordem cronológica, "maior_id", "menor_id"}
    GET /api/pppoe/resumo/?minutos=15
        Contagem por categoria na janela, logins reconectando em loop e situação da coleta.
    GET /api/pppoe/reincidentes/?minutos=30
        Logins que caíram (ou falharam) mais de 5 vezes, já com a segunda análise (olt/pppoe_analise.py).
    GET /api/pppoe/cliente/<login>/?minutos=30
        Segunda análise de um login: IXC, sinal da ONU, eventos da ONU na OLT e padrão das quedas.
    POST /api/pppoe/cliente/<login>/zerar-mac/
        Apaga o MAC vinculado ao login no IXC (olt/ixc_login.py). Escrita no IXC: desligada por
        padrão (IXC_PERMITIR_ESCRITA), só staff/superuser ou permissão 'olt.zerar_mac_ixc'.
        -> 200 {status: ok|alerta, mensagem, mac_antes} | 403 sem permissão/escrita desligada
           | 502 {status: erro, mensagem}
    POST /api/pppoe/cliente/<login>/consultar-ixc/
        Refaz a análise consultando o IXC agora (ignora o cache de 5 min). Só leitura.
    POST /api/pppoe/cliente/<login>/ler-sinal/
        Relê na OLT a PON da ONU do cliente (status, sinal na OLT, MAC) e a óptica da ONU (sinal
        que a ONU recebe, com o horário) e refaz a análise. Toca a OLT:
        operador da OLT (olt_operator_required), sem a trava de IP interno do onus/<id>/atualizar/ -
        a tela é usada pelo subdomínio, de fora da rede.
"""
import logging
import re
from collections import Counter
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from . import ixc_login, ixc_situacao, pppoe_analise
from .models import ClienteFibraIxc, Concentrador, PppoeEvento
from .pppoe import CATEGORIAS, descricao_categoria
from .security import get_client_ip, olt_operator_required

audit_logger = logging.getLogger('olt.user_activity')

LIMITE_PADRAO = 300
LIMITE_MAXIMO = 1000
LOOP_JANELA_MIN = 30   # "em loop": mesmo login caindo (ou falhando) N vezes nesse intervalo
LOOP_MIN_QUEDAS = 3


def _int(valor, padrao=None):
    try:
        return int(valor)
    except (TypeError, ValueError):
        return padrao


def cliente_busca(busca):
    """Busca pelo nome do cliente no IXC -> filtro por login."""
    logins = list(ClienteFibraIxc.objects.filter(nome__icontains=busca).exclude(login='')
                  .values_list('login', flat=True)[:200]) if len(busca) >= 3 else []
    return Q(username__in=logins)


def _clientes(usernames):
    return dict(
        ClienteFibraIxc.objects.filter(login__in=usernames)
        .exclude(login='').values_list('login', 'nome')
    )


def logins_em_loop(agora=None, concentrador_id=None):
    """{(login, tipo): vezes} de quem caiu - ou teve o login recusado - LOOP_MIN_QUEDAS+ vezes
    nos últimos LOOP_JANELA_MIN minutos (roteador reconectando sem parar, ou tentando de novo e
    de novo com senha errada)."""
    agora = agora or timezone.now()
    qs = (PppoeEvento.objects.filter(ocorrido_em__gte=agora - timedelta(minutes=LOOP_JANELA_MIN))
          .exclude(categoria='gerencia').exclude(tipo=PppoeEvento.TIPO_CONEXAO))
    if concentrador_id:
        qs = qs.filter(concentrador_id=concentrador_id)
    return {
        (u, t): n for u, t, n in
        qs.values('username', 'tipo').annotate(n=Count('id')).filter(n__gte=LOOP_MIN_QUEDAS)
        .values_list('username', 'tipo', 'n')
    }


def _serializar(e, clientes, loop):
    duracao = None
    if e.tipo == PppoeEvento.TIPO_DESCONEXAO and e.login_em:
        duracao = int((e.ocorrido_em - e.login_em).total_seconds())
    return {
        'id': e.id,
        'tipo': e.tipo,
        'ocorrido_em': e.ocorrido_em.isoformat(),
        'login_em': e.login_em.isoformat() if e.login_em else None,
        'duracao_s': duracao,
        'username': e.username,
        'cliente': clientes.get(e.username, ''),
        'dominio': e.dominio,
        'mac': e.mac,
        'ip': e.ip,
        'ipv6_prefixo': e.ipv6_prefixo,
        'ipv6_pd': e.ipv6_pd,
        'interface': e.interface,
        'vlan': e.vlan,
        'motivo': e.motivo,
        'concentrador': e.concentrador.name,
        'tipo_acesso': e.tipo_acesso,
        'em_loop': loop.get((e.username, e.tipo), 0),
        **descricao_categoria(e.categoria),
    }


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def pppoe_eventos(request):
    p = request.query_params
    limite = min(max(_int(p.get('limit'), LIMITE_PADRAO), 1), LIMITE_MAXIMO)
    qs = PppoeEvento.objects.select_related('concentrador')

    if p.get('concentrador'):
        qs = qs.filter(concentrador_id=_int(p.get('concentrador'), 0))
    if p.get('tipo') in (PppoeEvento.TIPO_CONEXAO, PppoeEvento.TIPO_DESCONEXAO, PppoeEvento.TIPO_FALHA):
        qs = qs.filter(tipo=p['tipo'])
    if p.get('categoria') in CATEGORIAS:
        qs = qs.filter(categoria=p['categoria'])
    else:
        # Sessões administrativas no NE8000 (ex.: o IXC) só aparecem quando pedidas.
        qs = qs.exclude(categoria='gerencia')
    busca = (p.get('q') or '').strip()
    if busca:
        filtro = Q(username__icontains=busca) | Q(ip__startswith=busca) | Q(vlan=busca) | cliente_busca(busca)
        # MAC em qualquer formato (74:fe:ce, 74fece) contra o do NE8000 (74fe-ceff-5f7b).
        hexa = re.sub(r'[:.\-]', '', busca).lower()
        if len(hexa) >= 4 and re.fullmatch(r'[0-9a-f]+', hexa):
            filtro |= Q(mac__iregex='-?'.join(hexa))
        qs = qs.filter(filtro)

    apos, antes = _int(p.get('apos_id')), _int(p.get('antes_id'))
    if apos is not None:
        # Tail: os novos em ordem de chegada (id). Limite alto o bastante para um apagão inteiro.
        eventos = list(qs.filter(id__gt=apos).order_by('id')[:LIMITE_MAXIMO])
    else:
        if antes is not None:
            qs = qs.filter(id__lt=antes)
        eventos = list(qs.order_by('-id')[:limite])[::-1]

    clientes = _clientes({e.username for e in eventos})
    loop = logins_em_loop() if eventos else {}
    return Response({
        'itens': [_serializar(e, clientes, loop) for e in eventos],
        'maior_id': max((e.id for e in eventos), default=apos),
        'menor_id': min((e.id for e in eventos), default=antes),
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def pppoe_resumo(request):
    minutos = min(max(_int(request.query_params.get('minutos'), 15), 1), 24 * 60)
    agora = timezone.now()
    recentes = (PppoeEvento.objects.filter(ocorrido_em__gte=agora - timedelta(minutes=minutos))
                .exclude(categoria='gerencia'))
    por_categoria = Counter(dict(recentes.values('categoria').annotate(n=Count('id')).values_list('categoria', 'n')))
    loop = logins_em_loop(agora)
    clientes = _clientes({u for u, _ in loop})
    return Response({
        'minutos': minutos,
        'total': sum(por_categoria.values()),
        'falhas': recentes.filter(tipo=PppoeEvento.TIPO_FALHA).count(),
        'conexoes': recentes.filter(tipo=PppoeEvento.TIPO_CONEXAO).count(),
        'desconexoes': recentes.filter(tipo=PppoeEvento.TIPO_DESCONEXAO).count(),
        'por_categoria': [
            {**descricao_categoria(c), 'quantidade': n}
            for c, n in por_categoria.most_common()
        ],
        'em_loop': [
            {'username': u, 'tipo': t, 'cliente': clientes.get(u, ''), 'quedas': n}
            for (u, t), n in sorted(loop.items(), key=lambda x: -x[1])
        ],
        'loop_janela_min': LOOP_JANELA_MIN,
        'concentradores': [
            {
                'id': c.id, 'nome': c.name, 'coleta_ativa': c.coleta_ativa,
                'ultima_coleta_em': c.ultima_coleta_em.isoformat() if c.ultima_coleta_em else None,
                'ultimo_resultado': c.ultimo_resultado,
            }
            for c in Concentrador.objects.all()
        ],
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def pppoe_cliente(request, login):
    minutos = min(max(_int(request.query_params.get('minutos'), pppoe_analise.JANELA_PADRAO_MIN), 5), 24 * 60)
    return Response(pppoe_analise.analisar(login, minutos))


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def pppoe_reincidentes(request):
    minutos = min(max(_int(request.query_params.get('minutos'), pppoe_analise.JANELA_PADRAO_MIN), 5), 24 * 60)
    desde = timezone.now() - timedelta(minutes=minutos)
    logins = (
        PppoeEvento.objects.filter(ocorrido_em__gte=desde,
                                   tipo__in=[PppoeEvento.TIPO_DESCONEXAO, PppoeEvento.TIPO_FALHA])
        .exclude(categoria='gerencia')
        .values('username', 'tipo').annotate(n=Count('id')).filter(n__gte=pppoe_analise.REINCIDENTE_MIN)
        .values_list('username', flat=True)
    )
    itens = []
    for login in sorted(set(logins))[:50]:  # limite de sanidade: cada análise faz algumas consultas
        a = pppoe_analise.analisar(login, minutos)
        itens.append({
            'login': login,
            'cliente': a['cliente']['nome'] if a['cliente'] else '',
            'desconexoes': a['quedas']['desconexoes'],
            'falhas': a['quedas']['falhas'],
            'conclusao': a['conclusao'],
            'nivel': a['achados'][0]['nivel'] if a['achados'] else 'info',
        })
    itens.sort(key=lambda i: (pppoe_analise.ORDEM_NIVEL.get(i['nivel'], 9), -(i['desconexoes'] + i['falhas'])))
    return Response({'minutos': minutos, 'reincidente_min': pppoe_analise.REINCIDENTE_MIN, 'itens': itens})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def pppoe_zerar_mac(request, login):
    user = request.user
    if not (user.is_staff or user.is_superuser or user.has_perm('olt.zerar_mac_ixc')):
        return Response({'error': 'Sem permissão para zerar MAC no IXC (permissão "Pode zerar o MAC...").'},
                        status=status.HTTP_403_FORBIDDEN)
    try:
        alteracao = ixc_login.zerar_mac(login, user.username)
    except ixc_login.EscritaDesligada:
        audit_logger.warning(
            f"AUDIT: acao=zerar_mac_ixc_bloqueado login={login} "
            f"user={user.username} user_id={user.pk} ip={get_client_ip(request)} motivo=escrita_desligada"
        )
        return Response({'error': 'Operação não permitida no momento.'}, status=status.HTTP_403_FORBIDDEN)
    audit_logger.info(
        f"AUDIT: acao=zerar_mac_ixc login={login} mac_antes={alteracao.valor_antes or '-'} "
        f"resultado={alteracao.status} user={user.username} user_id={user.pk} ip={get_client_ip(request)}"
    )
    codigo = status.HTTP_502_BAD_GATEWAY if alteracao.status == 'erro' else status.HTTP_200_OK
    return Response({'status': alteracao.status, 'mensagem': alteracao.mensagem, 'mac_antes': alteracao.valor_antes},
                    status=codigo)
def _minutos(request):
    return min(max(_int(request.query_params.get('minutos'), pppoe_analise.JANELA_PADRAO_MIN), 5), 24 * 60)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def pppoe_consultar_ixc(request, login):
    ixc_situacao.limpar_cache(login)
    return Response(pppoe_analise.analisar(login, _minutos(request)))


@api_view(['POST'])
@permission_classes([IsAuthenticated])
@olt_operator_required
def pppoe_ler_sinal(request, login):
    from .onu_atualizar_views import _da_olt

    onu = pppoe_analise.onu_do_login(login)
    if onu is None or onu.olt is None:
        return Response({'error': 'Não achei a ONU deste login (ou ela está sem OLT).'}, status=status.HTTP_404_NOT_FOUND)
    try:
        atual, mensagens = _da_olt(onu)
        if atual is not None:
            # _da_olt relê a PON (status e sinal que a OLT recebe); a potência que a ONU recebe
            # vem de outro comando - sem ele a tela continuava mostrando a leitura da última
            # atualização geral.
            from .utils import olt_connector

            rx, tx = olt_connector(atual.olt).optica_da_onu(atual.pon, atual.position)
            mensagens.append(f"Sinal na ONU agora: {rx} dBm (TX {tx} dBm)." if rx is not None
                             else "A OLT não devolveu a óptica da ONU (offline?).")
    except Exception:
        logging.getLogger('olt.connector').exception(f"PPPoE: leitura da ONU {onu.pon}/{onu.position} de {login} falhou")
        return Response({'error': 'Não foi possível ler a OLT agora.'}, status=status.HTTP_502_BAD_GATEWAY)
    audit_logger.info(f"AUDIT: acao=ler_sinal_onu login={login} pon={onu.pon}/{onu.position} olt_id={onu.olt_id} "
                      f"user={request.user.username} ip={get_client_ip(request)}")
    return Response({'mensagens': mensagens, 'analise': pppoe_analise.analisar(login, _minutos(request))})
