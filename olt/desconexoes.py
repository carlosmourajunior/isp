"""
Análise de desconexões (tela "Desconexões"). Cruza o IXC (ClienteFibraIxc) com o log da OLT
(OntEvent vindo do syslog e OntSnapshot de cada sync de ONUs), ligados pelo serial da ONU
(ClienteFibraIxc.mac == ONU.serial).

    recorrentes()      clientes que caem quase todo dia (padrão de desconexão diária)
    offline_ativos()   clientes 100% ativos no IXC cuja ONU está offline há mais de N dias
    massivas()         quedas em massa (muitas ONUs caindo juntas, ex.: falta de energia na cidade)
                       e quem caiu nelas e ainda não voltou
"""
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import timedelta
from statistics import median
from zoneinfo import ZoneInfo

from django.db.models import Count, Max, Min
from django.db.models.functions import TruncDate
from django.utils import timezone

from .contrato import STATUS_CONTRATO, STATUS_INTERNET, situacao_contrato
from .models import ONU, ClienteFibraIxc, Olt, OntEvent, OntSnapshot

TZ = ZoneInfo('America/Sao_Paulo')

JANELA_PADRAO = 14
MIN_DIAS_PADRAO = 10
DIAS_OFFLINE_PADRAO = 5

# Tipos que significam "ONT saiu do ar". Os eventos 'other' (RDI, nível de sinal) são ruído.
TIPOS_QUEDA = (OntEvent.TYPE_INATIVA, OntEvent.TYPE_DYING_GASP, OntEvent.TYPE_LOS)

# Padrão "desliga à noite": quedas concentradas entre 22h e 6h (horário local).
NOITE_INICIO, NOITE_FIM = 22, 6
PARTICIPACAO_MINIMA = 0.6

CAUSA_ENERGIA = 'energia'
CAUSA_FIBRA = 'fibra'
CAUSA_MISTO = 'misto'
CAUSA_ROTULOS = {
    CAUSA_ENERGIA: 'Energia / equipamento desligado',
    CAUSA_FIBRA: 'Fibra / sinal',
    CAUSA_MISTO: 'Misto',
}


def _clientes_por_serial(serials):
    """serial -> ClienteFibraIxc ativo no IXC (prefere o registro vinculado a contrato)."""
    out = {}
    qs = ClienteFibraIxc.objects.filter(mac__in=list(serials), is_active=True).order_by('vinculado', 'id')
    for c in qs:
        out[c.mac] = c  # os vinculados vêm por último e prevalecem
    return out


def _cliente_dict(c):
    if c is None:
        return {'cliente_nome': '', 'login': '', 'id_contrato': '', 'situacao': 'sem_cliente',
                'situacao_rotulo': 'Sem cadastro no IXC', 'status_contrato': '', 'status_internet': '',
                'endereco': ''}
    codigo, rotulo = situacao_contrato(c)
    contrato = (c.status_contrato or '').upper()
    internet = (c.status_internet or '').upper()
    return {
        'cliente_nome': c.nome,
        'login': c.login,
        'id_contrato': c.id_contrato,
        'situacao': codigo,
        'situacao_rotulo': rotulo,
        'status_contrato': STATUS_CONTRATO.get(contrato, contrato),
        'status_internet': STATUS_INTERNET.get(internet, internet),
        'endereco': c.endereco or '',
    }


def _iso(dt):
    return dt.isoformat() if dt else None


def _historico_eventos():
    return OntEvent.objects.aggregate(m=Min('occurred_at'))['m']


def _perfil(contagem, horas):
    total = sum(contagem.values()) or 1
    energia = contagem.get(OntEvent.TYPE_DYING_GASP, 0) / total
    fibra = (contagem.get(OntEvent.TYPE_INATIVA, 0) + contagem.get(OntEvent.TYPE_LOS, 0)) / total
    if energia >= PARTICIPACAO_MINIMA:
        causa = CAUSA_ENERGIA
    elif fibra >= PARTICIPACAO_MINIMA:
        causa = CAUSA_FIBRA
    else:
        causa = CAUSA_MISTO
    n_horas = sum(horas.values()) or 1
    noite = sum(n for h, n in horas.items() if h >= NOITE_INICIO or h < NOITE_FIM) / n_horas
    return causa, noite >= PARTICIPACAO_MINIMA


def recorrentes(olt_id=None, janela=JANELA_PADRAO, min_dias=MIN_DIAS_PADRAO):
    """Clientes com queda em pelo menos `min_dias` dos últimos `janela` dias."""
    agora = timezone.now()
    # A janela começa na meia-noite local (hoje conta como um dos dias): assim "dias com queda"
    # nunca passa de `janela`.
    hoje = agora.astimezone(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    inicio = hoje - timedelta(days=janela - 1)

    eventos = OntEvent.objects.filter(occurred_at__gte=inicio, event_type__in=TIPOS_QUEDA).exclude(serial='')
    if olt_id:
        eventos = eventos.filter(olt_id=olt_id)

    candidatos = list(
        eventos.filter(is_clear=False)
        .annotate(dia=TruncDate('occurred_at', tzinfo=TZ))
        .values('olt_id', 'serial')
        .annotate(dias=Count('dia', distinct=True), quedas=Count('id'))
        .filter(dias__gte=min_dias)
        .order_by('-dias', '-quedas')
    )

    historico_inicio = _historico_eventos()
    historico_dias = round((agora - historico_inicio).total_seconds() / 86400, 1) if historico_inicio else 0
    base = {
        'gerado_em': _iso(agora), 'janela': janela, 'min_dias': min_dias,
        'historico_dias': historico_dias,
        'historico_curto': historico_dias < janela,
    }
    if not candidatos:
        return {**base, 'total': 0, 'contagem': {}, 'itens': []}

    serials = {c['serial'] for c in candidatos}
    chaves = {(c['olt_id'], c['serial']) for c in candidatos}

    # início e fim de cada queda, na ordem, para medir duração e horário.
    por_chave = defaultdict(list)
    linhas = (
        eventos.filter(serial__in=serials)
        .order_by('occurred_at')
        .values_list('olt_id', 'serial', 'occurred_at', 'event_type', 'is_clear', 'pon', 'position')
    )
    for olt, serial, quando, tipo, fim, pon, posicao in linhas:
        if (olt, serial) in chaves:
            por_chave[(olt, serial)].append((quando, tipo, fim, pon, posicao))

    clientes = _clientes_por_serial(serials)
    onus_por_posicao, onus_por_serial = {}, {}
    for o in ONU.objects.filter(serial__in=serials).select_related('olt'):
        onus_por_posicao[(o.olt_id, o.serial, o.pon, o.position)] = o
        onus_por_serial.setdefault((o.olt_id, o.serial), o)

    itens = []
    for c in candidatos:
        chave = (c['olt_id'], c['serial'])
        tipos, horas, duracoes, pendente = Counter(), Counter(), [], {}
        ultima, ultima_posicao = None, None
        for quando, tipo, fim, pon, posicao in por_chave[chave]:
            if not fim:
                tipos[tipo] += 1
                horas[quando.astimezone(TZ).hour] += 1
                pendente[tipo] = quando
                ultima, ultima_posicao = quando, (pon, posicao)
            elif tipo in pendente:
                duracoes.append((quando - pendente.pop(tipo)).total_seconds() / 60)
        causa, noturno = _perfil(tipos, horas)
        # Seriais repetidos em mais de uma posição da OLT: mostra a posição que de fato gera os
        # eventos (a outra costuma ser um cadastro fantasma), não a que a tabela devolver primeiro.
        onu = onus_por_posicao.get((c['olt_id'], c['serial'], *ultima_posicao)) if ultima_posicao else None
        onu = onu or onus_por_serial.get(chave)
        itens.append({
            'olt_id': c['olt_id'],
            'olt_nome': onu.olt.name if onu and onu.olt else '',
            'serial': c['serial'],
            'pon': onu.pon if onu else '',
            'position': onu.position if onu else None,
            'estado_atual': onu.oper_state if onu else None,
            **_cliente_dict(clientes.get(c['serial'])),
            'dias_com_queda': c['dias'],
            'quedas': c['quedas'],
            'quedas_por_dia': round(c['quedas'] / c['dias'], 1),
            'tipos': dict(tipos),
            'causa': causa,
            'causa_rotulo': CAUSA_ROTULOS[causa],
            'noturno': noturno,
            'hora_tipica': horas.most_common(1)[0][0] if horas else None,
            'duracao_mediana_min': round(median(duracoes), 1) if duracoes else None,
            'ultima_queda': _iso(ultima),
        })

    contagem = Counter(i['causa'] for i in itens)
    contagem['noturno'] = sum(1 for i in itens if i['noturno'])
    return {**base, 'total': len(itens), 'contagem': dict(contagem), 'itens': itens}


def offline_ativos(olt_id=None, dias_offline=DIAS_OFFLINE_PADRAO, incluir_sem_contrato=False):
    """ONUs offline há mais de `dias_offline` dias cujo cliente está ativo no IXC
    (contrato A e internet A). Com `incluir_sem_contrato`, entram também os registros de
    provisionamento sem contrato vinculado."""
    agora = timezone.now()
    onus = ONU.objects.exclude(oper_state__iexact='up').select_related('olt')
    if olt_id:
        onus = onus.filter(olt_id=olt_id)
    onus = list(onus)

    clientes = _clientes_por_serial({o.serial for o in onus})

    def elegivel(c):
        if c is None:
            return False
        if c.vinculado:
            return (c.status_contrato or '').upper() == 'A' and (c.status_internet or '').upper() == 'A'
        return incluir_sem_contrato

    candidatas = [o for o in onus if elegivel(clientes.get(o.serial))]

    # O mesmo serial pode estar cadastrado em mais de uma posição da OLT (cadastro fantasma de uma
    # ONU trocada de lugar). Se alguma posição está online, o cliente está online: ignora o fantasma.
    online_em_outra_posicao = set(
        ONU.objects.filter(serial__in={o.serial for o in candidatas}, oper_state__iexact='up')
        .values_list('serial', flat=True)
    )
    por_serial = defaultdict(list)
    for o in candidatas:
        if o.serial not in online_em_outra_posicao:
            por_serial[o.serial].append(o)
    serials = set(por_serial)

    historico_inicio = OntSnapshot.objects.aggregate(m=Min('taken_at'))['m']
    ultimo_up, ultimo_retorno, ultimo_evento = {}, {}, {}
    if serials:
        ultimo_up = dict(
            OntSnapshot.objects.filter(serial__in=serials, oper_state__iexact='up')
            .values('serial').annotate(t=Max('taken_at')).values_list('serial', 't')
        )
        # A coleta periódica só vê o estado de tempos em tempos: uma ONU que cai e volta entre
        # duas coletas aparece sempre "down" nela. O evento "ONT voltou" (alarme encerrado) do
        # syslog prova que a ONU esteve online naquele momento.
        ultimo_retorno = dict(
            OntEvent.objects.filter(serial__in=serials, event_type__in=TIPOS_QUEDA, is_clear=True)
            .values('serial').annotate(t=Max('occurred_at')).values_list('serial', 't')
        )
        for serial, quando, tipo, olt, pon, posicao in (
            OntEvent.objects.filter(serial__in=serials, event_type__in=TIPOS_QUEDA, is_clear=False)
            .order_by('serial', '-occurred_at').distinct('serial')
            .values_list('serial', 'occurred_at', 'event_type', 'olt_id', 'pon', 'position')
        ):
            ultimo_evento[serial] = (quando, tipo, olt, pon, posicao)

    itens = []
    for serial, linhas in por_serial.items():
        evento = ultimo_evento.get(serial)
        # Em serial repetido, mostra a posição que gera os eventos.
        o = next((x for x in linhas if evento and (x.olt_id, x.pon, x.position) == evento[2:]), None) \
            or sorted(linhas, key=lambda x: (x.olt_id or 0, x.pon, x.position))[0]
        up, retorno = ultimo_up.get(serial), ultimo_retorno.get(serial)
        ultimo_online = max((t for t in (up, retorno) if t), default=None)
        referencia = ultimo_online or historico_inicio
        if referencia is None:
            continue
        dias = (agora - referencia).total_seconds() / 86400
        if dias < dias_offline:
            continue
        if evento is None:
            causa, causa_rotulo = 'sem_evento', 'Sem evento nos logs (caiu antes do histórico)'
        elif evento[1] == OntEvent.TYPE_DYING_GASP:
            causa, causa_rotulo = CAUSA_ENERGIA, CAUSA_ROTULOS[CAUSA_ENERGIA]
        else:
            causa, causa_rotulo = CAUSA_FIBRA, CAUSA_ROTULOS[CAUSA_FIBRA]
        itens.append({
            'olt_id': o.olt_id,
            'olt_nome': o.olt.name if o.olt else '',
            'serial': o.serial,
            'pon': o.pon,
            'position': o.position,
            'estado_atual': o.oper_state,
            'admin_state': o.admin_state,
            **_cliente_dict(clientes[o.serial]),
            'posicoes_duplicadas': len(linhas) if len(linhas) > 1 else 0,
            'dias_offline': round(dias, 1),
            # Sem nenhum "up" no histórico: os dias são um mínimo (desde o início dos registros).
            'dias_minimo': ultimo_online is None,
            'ultimo_online': _iso(ultimo_online),
            'ultimo_online_origem': None if ultimo_online is None else ('coleta' if ultimo_online == up else 'log'),
            'ultima_queda': _iso(evento[0]) if evento else None,
            'ultima_queda_tipo': evento[1] if evento else None,
            'causa': causa,
            'causa_rotulo': causa_rotulo,
        })

    itens.sort(key=lambda i: -i['dias_offline'])
    return {
        'gerado_em': _iso(agora),
        'dias_offline': dias_offline,
        'incluir_sem_contrato': incluir_sem_contrato,
        'historico_desde': _iso(historico_inicio),
        'onus_offline_total': len(onus),
        'total': len(itens),
        'contagem': dict(Counter(i['causa'] for i in itens)),
        'itens': itens,
    }


HORAS_MASSIVA_PADRAO = 48
JANELA_MASSIVA_PADRAO = 5  # minutos
MIN_ONUS_MASSIVA_PADRAO = 20


def _parte_pon(pon, indice):
    """Slot (2) ou porta (3) de uma PON "1/1/slot/porta" - o que o reset da ONU recebe."""
    partes = (pon or '').split('/')
    return int(partes[indice]) if len(partes) > indice and partes[indice].isdigit() else None


def _causa_massiva(dying_gasp, total, pons):
    if total and dying_gasp / total >= PARTICIPACAO_MINIMA:
        return CAUSA_ENERGIA, 'Falta de energia (dying gasp)'
    # Sem dying gasp e concentrado em poucas PONs: cara de rompimento de fibra/splitter.
    if total and (total - dying_gasp) / total >= PARTICIPACAO_MINIMA:
        if pons <= 2:
            return CAUSA_FIBRA, 'Rompimento de fibra / PON'
        return CAUSA_FIBRA, 'Perda de sinal em várias PONs'
    return CAUSA_MISTO, 'Misto'


def massivas(olt_id=None, horas=HORAS_MASSIVA_PADRAO, janela_min=JANELA_MASSIVA_PADRAO,
             min_onus=MIN_ONUS_MASSIVA_PADRAO):
    """Quedas em massa nas últimas `horas`: trechos em que pelo menos `min_onus` ONUs
    distintas caíram dentro de `janela_min` minutos. Para cada uma, quantas voltaram e a
    lista das que ainda não voltaram (para reiniciar/acionar campo)."""
    agora = timezone.now()
    inicio_busca = agora - timedelta(hours=horas)
    janela = timedelta(minutes=janela_min)

    eventos = OntEvent.objects.filter(occurred_at__gte=inicio_busca, event_type__in=TIPOS_QUEDA).exclude(serial='')
    if olt_id:
        eventos = eventos.filter(olt_id=olt_id)
    quedas = list(
        eventos.filter(is_clear=False).order_by('occurred_at')
        .values_list('occurred_at', 'olt_id', 'serial', 'event_type', 'pon', 'position')
    )
    base = {
        'gerado_em': _iso(agora), 'horas': horas, 'janela_min': janela_min, 'min_onus': min_onus,
        'historico_desde': _iso(_historico_eventos()),
    }

    # Janela deslizante: marca cada trecho [t, t+janela) com min_onus seriais distintos.
    # Os trechos que se sobrepõem viram um incidente só.
    trechos, dentro, j = [], Counter(), 0
    for i, (t, _o, serial, *_r) in enumerate(quedas):
        while j < len(quedas) and quedas[j][0] < t + janela:
            dentro[quedas[j][2]] += 1
            j += 1
        if len(dentro) >= min_onus:
            fim = quedas[j - 1][0]
            if trechos and t <= trechos[-1][1]:
                trechos[-1][1] = max(trechos[-1][1], fim)
            else:
                trechos.append([t, fim])
        dentro[serial] -= 1
        if not dentro[serial]:
            del dentro[serial]

    if not trechos:
        return {**base, 'total': 0, 'incidentes': []}

    # Primeira queda de cada ONU em cada incidente (dying gasp e "ONT inativa" da mesma queda
    # chegam juntos: conta uma vez, mas guarda se houve dying gasp).
    incidentes = []
    k = 0
    for ini, fim in trechos:
        onus = {}
        while k < len(quedas) and quedas[k][0] <= fim:
            t, olt, serial, tipo, pon, posicao = quedas[k]
            if t >= ini:
                chave = (olt, serial)
                if chave not in onus:
                    onus[chave] = {'caiu_em': t, 'olt_id': olt, 'serial': serial, 'pon': pon,
                                   'position': posicao, 'dying_gasp': False}
                onus[chave]['dying_gasp'] |= tipo == OntEvent.TYPE_DYING_GASP
            k += 1
        incidentes.append({'inicio': ini, 'fim': fim, 'onus': onus})

    serials = {s for inc in incidentes for (_o, s) in inc['onus']}
    desde = incidentes[0]['inicio']

    # Prova de retorno: alarme encerrado no syslog ou coleta com a ONU "up" depois da queda.
    retornos = defaultdict(list)
    for serial, quando in (
        eventos.filter(serial__in=serials, is_clear=True, occurred_at__gte=desde).values_list('serial', 'occurred_at')
    ):
        retornos[serial].append(quando)
    for serial, quando in (
        OntSnapshot.objects.filter(serial__in=serials, oper_state__iexact='up', taken_at__gte=desde)
        .values_list('serial', 'taken_at')
    ):
        retornos[serial].append(quando)
    for lista in retornos.values():
        lista.sort()

    # O oper_state da tabela ONU não serve como prova de retorno: pode ser de uma coleta
    # anterior à queda. Só conta retorno com horário (syslog ou snapshot acima).
    onus_atuais = {}
    for o in ONU.objects.filter(serial__in=serials).select_related('olt'):
        onus_atuais[(o.olt_id, o.serial, o.pon, o.position)] = o
    clientes = _clientes_por_serial(serials)
    total_por_pon = Counter(ONU.objects.values_list('olt_id', 'pon'))

    resultado = []
    for inc in incidentes:
        voltas, pendentes, pons = [], [], Counter()
        dg = 0
        for (olt, serial), q in inc['onus'].items():
            pons[(olt, q['pon'])] += 1
            dg += q['dying_gasp']
            lista = retornos.get(serial, [])
            pos = bisect_right(lista, q['caiu_em'])
            if pos < len(lista):
                voltas.append((lista[pos] - q['caiu_em']).total_seconds() / 60)
                continue
            onu = onus_atuais.get((olt, serial, q['pon'], q['position']))
            pendentes.append({
                'olt_id': olt,
                'olt_nome': onu.olt.name if onu and onu.olt else '',
                'serial': serial,
                'pon': q['pon'],
                'position': q['position'],
                'slot': _parte_pon(q['pon'], 2),
                'port': _parte_pon(q['pon'], 3),
                'estado_atual': onu.oper_state if onu else None,
                'admin_state': onu.admin_state if onu else None,
                'cadastrada_na_olt': onu is not None,
                **_cliente_dict(clientes.get(serial)),
                'caiu_em': _iso(q['caiu_em']),
                'minutos_offline': round((agora - q['caiu_em']).total_seconds() / 60),
                'causa': CAUSA_ENERGIA if q['dying_gasp'] else CAUSA_FIBRA,
                'causa_rotulo': CAUSA_ROTULOS[CAUSA_ENERGIA if q['dying_gasp'] else CAUSA_FIBRA],
            })
        total = len(inc['onus'])
        causa, causa_rotulo = _causa_massiva(dg, total, len(pons))
        pendentes.sort(key=lambda p: (p['pon'], p['position']))
        nomes_olt = dict(Olt.objects.filter(id__in={o for o, _p in pons}).values_list('id', 'name'))
        resultado.append({
            'id': inc['inicio'].strftime('%Y%m%d%H%M%S'),
            'inicio': _iso(inc['inicio']),
            'fim': _iso(inc['fim']),
            'duracao_queda_min': round((inc['fim'] - inc['inicio']).total_seconds() / 60, 1),
            'onus': total,
            'dying_gasp': dg,
            'causa': causa,
            'causa_rotulo': causa_rotulo,
            'voltaram': total - len(pendentes),
            'pendentes': len(pendentes),
            'retorno_mediano_min': round(median(voltas), 1) if voltas else None,
            'pons': [
                {'olt_id': o, 'olt_nome': nomes_olt.get(o, ''), 'pon': p, 'caidas': n,
                 'total_na_pon': total_por_pon.get((o, p), 0)}
                for (o, p), n in pons.most_common()
            ],
            'itens': pendentes,
        })

    resultado.reverse()  # mais recente primeiro
    return {**base, 'total': len(resultado), 'incidentes': resultado}
