"""
Detector de placa (LT) travada depois de queda de energia na cidade.

Padrão observado na OLT Borda da Mata (13/12/2026): a energia cai, todas as LTs recebem
dying gasp em massa; quando a energia volta, as LTs saudáveis limpam os dying gasps em 1-3
minutos, mas uma LT fica muda (nenhuma ONU volta) até alguém reiniciar a placa.

Regra, por OLT, olhando os OntEvent de dying gasp da janela recente:
  1. queda de energia: pelo menos `min_dg_olt` dying gasps na OLT;
  2. a energia voltou: alguma LT já limpou `recuperacao_ok_pct` dos seus dying gasps;
  3. LT travada: `espera_minutos` depois do primeiro dying gasp, limpou menos que
     `recuperacao_travada_pct` dos seus.
Precisa de outra LT na mesma OLT para comparar - numa OLT de uma LT só a regra não dispara
(não dá para separar "placa travada" de "energia ainda fora").

Só lê o Postgres; liga/desliga e limites ficam no admin (LtTravadaConfig). Roda no
container `scheduler` (manage.py run_scheduler). Para testar contra um evento passado sem
enviar nada: manage.py verificar_lt_travada --agora "2026-12-13 08:03-03".
"""
import logging
from collections import defaultdict
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.utils import timezone

from isp.alertas import alertar

from .models import LtTravadaConfig, Olt, OntEvent

logger = logging.getLogger(__name__)

TZ = ZoneInfo('America/Sao_Paulo')

# Um alerta por LT por hora: a queda costuma durar vários minutos e o detector roda a cada minuto.
ALERTA_JANELA_S = 3600


def lt_do_pon(pon):
    """'1/1/2/11' -> '2' (rack/shelf/slot/porta). '' se o formato for outro."""
    partes = (pon or '').split('/')
    return partes[2] if len(partes) >= 4 else ''


def contar_por_lt(inicio, fim):
    """{olt_id: {lt: {'up', 'cl', 'primeiro'}}} com os dying gasps de [inicio, fim]."""
    eventos = (
        OntEvent.objects
        .filter(event_type=OntEvent.TYPE_DYING_GASP, occurred_at__gt=inicio, occurred_at__lte=fim,
                olt__isnull=False)
        .values_list('olt_id', 'pon', 'is_clear', 'occurred_at')
    )
    por_olt = defaultdict(lambda: defaultdict(lambda: {'up': 0, 'cl': 0, 'primeiro': None}))
    for olt_id, pon, is_clear, quando in eventos:
        lt = lt_do_pon(pon)
        if not lt:
            continue
        c = por_olt[olt_id][lt]
        if is_clear:
            c['cl'] += 1
        else:
            c['up'] += 1
            if c['primeiro'] is None or quando < c['primeiro']:
                c['primeiro'] = quando
    return por_olt


def avaliar(config, agora):
    """Lista de LTs travadas: [{'olt_id', 'olt_nome', 'lt', 'up', 'cl', 'minutos', 'recuperadas'}]."""
    inicio = agora - timedelta(minutes=config.janela_minutos)
    por_olt = contar_por_lt(inicio, agora)
    if not por_olt:
        return []
    nomes = dict(Olt.objects.filter(id__in=por_olt.keys()).values_list('id', 'name'))

    travadas = []
    for olt_id, lts in por_olt.items():
        if sum(c['up'] for c in lts.values()) < config.min_dg_olt:
            continue
        recuperadas = {
            lt: c for lt, c in lts.items()
            if c['up'] >= config.min_dg_lt and c['cl'] * 100 >= config.recuperacao_ok_pct * c['up']
        }
        if not recuperadas:
            continue  # energia ainda fora (ou todas travaram): nada a comparar
        for lt, c in lts.items():
            if c['up'] < config.min_dg_lt or c['primeiro'] is None or lt in recuperadas:
                continue
            if agora - c['primeiro'] < timedelta(minutes=config.espera_minutos):
                continue
            if c['cl'] * 100 >= config.recuperacao_travada_pct * c['up']:
                continue
            travadas.append({
                'olt_id': olt_id,
                'olt_nome': nomes.get(olt_id, f'OLT {olt_id}'),
                'lt': lt,
                'up': c['up'],
                'cl': c['cl'],
                'minutos': int((agora - c['primeiro']).total_seconds() // 60),
                'recuperadas': {k: (v['cl'], v['up']) for k, v in sorted(recuperadas.items())},
            })
    return sorted(travadas, key=lambda t: (t['olt_nome'], t['lt']))


def texto_alerta(t):
    irmas = ', '.join(f"LT{lt} ({cl}/{up})" for lt, (cl, up) in t['recuperadas'].items())
    return (
        f"{t['olt_nome']}: LT{t['lt']} possivelmente TRAVADA após queda de energia.\n"
        f"Há {t['minutos']} min: {t['cl']} de {t['up']} ONUs da LT{t['lt']} voltaram "
        f"(as outras já se recuperaram: {irmas}).\n"
        f"Verificar a placa e reiniciar se continuar assim."
    )


def botoes_alerta_lt(olt_id, lt):
    # Import tardio: telegram_bot importa este módulo.
    from .telegram_bot import botoes_alerta_lt as botoes
    return botoes(olt_id, lt)


def tick(agora=None):
    """Uma verificação (chamada a cada minuto pelo scheduler).
    Devolve 'disabled', 'ok' ou 'alerta'."""
    agora = agora or timezone.now()
    config = LtTravadaConfig.load()
    if not config.enabled:
        return 'disabled'

    travadas = avaliar(config, agora)
    config.last_check_at = agora
    campos = ['last_check_at', 'last_result']
    if not travadas:
        config.last_result = f"Nenhuma LT travada - verificado {agora.astimezone(TZ):%d/%m %H:%M}"
        config.save(update_fields=campos)
        return 'ok'

    enviados = []
    for t in travadas:
        texto = texto_alerta(t)
        if alertar(texto, chave=f"lt_travada:{t['olt_id']}:{t['lt']}", janela=ALERTA_JANELA_S, icone='⚠️',
                   botoes=botoes_alerta_lt(t['olt_id'], t['lt'])):
            enviados.append(texto)
    descricao = ', '.join(f"{t['olt_nome']} LT{t['lt']}" for t in travadas)
    config.last_result = f"LT travada: {descricao} - verificado {agora.astimezone(TZ):%d/%m %H:%M}"[:255]
    if enviados:
        config.last_alert_at = agora
        config.last_alert_summary = '\n\n'.join(enviados)
        campos += ['last_alert_at', 'last_alert_summary']
    config.save(update_fields=campos)
    return 'alerta'
