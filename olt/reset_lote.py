"""
Reset de várias ONUs de uma vez (tela Desconexões > Quedas em massa).

    POST /api/olt/onus/reset-lote/          {"onus": [{"olt_id", "pon", "position"}, ...]}
        -> 202 {"job_id", "total", "ignoradas": [...]}
    GET  /api/olt/onus/reset-lote/<job_id>/ -> {"status", "feitas", "total", "ok", "erros", "resultados"}

Diferente do reset unitário (/olt/onus/<slot>/<port>/<pos>/reset/), cada ONU vem com a OLT
dela - Borda e Ouro Fino repetem as mesmas PONs, então só PON/posição não basta. E cada item
é conferido na tabela ONU daquela OLT antes de virar comando: nada do request entra no
comando da OLT sem bater com uma ONU cadastrada.

Roda no RQ (uma sessão SSH por OLT, ONUs em sequência - o reset de todas ao mesmo tempo
faria todas registrarem juntas na placa, como na volta de energia) e grava o resultado de cada
ONU no job.meta, que o frontend acompanha pelo GET.
"""
import logging
import re
from collections import defaultdict

import rq
from django.db.models import Q

from .models import ONU, Olt

logger = logging.getLogger(__name__)
audit_logger = logging.getLogger('olt.user_activity')

MAX_ONUS = 300
# Qualquer prompt do ISAM: na raiz (typ:isadmin>#) ou num contexto (typ:isadmin>admin>equipment#).
PROMPT_RE = r'[>#]\s*$'
PON_RE = re.compile(r'^\d+/\d+/\d+/\d+$')
# Erro da CLI do ISAM: "Error : instance does not exist", "invalid token"...
ERRO_CLI_RE = re.compile(r'^\s*(error|invalid)\b', re.IGNORECASE | re.MULTILINE)


def comando_reset(pon, position):
    # Mesmo comando do reset unitário (olt_connector.reset_onu).
    return f"admin equipment ont interface {pon}/{position} reboot with-active-image"


def validar(onus):
    """Lista do request -> (alvos válidos, ignoradas com motivo). Levanta ValueError se o
    formato geral estiver errado."""
    if not isinstance(onus, list) or not onus:
        raise ValueError("Envie 'onus' com pelo menos uma ONU.")
    if len(onus) > MAX_ONUS:
        raise ValueError(f"No máximo {MAX_ONUS} ONUs por vez.")

    pedidos, ignoradas, vistos = [], [], set()
    for item in onus:
        try:
            olt_id, pon, position = int(item['olt_id']), str(item['pon']).strip(), int(item['position'])
        except (KeyError, TypeError, ValueError):
            ignoradas.append({'item': item, 'motivo': 'formato inválido'})
            continue
        if not PON_RE.match(pon):
            ignoradas.append({'item': item, 'motivo': 'PON inválida'})
            continue
        if (olt_id, pon, position) in vistos:
            continue
        vistos.add((olt_id, pon, position))
        pedidos.append((olt_id, pon, position))

    if not pedidos:
        return [], ignoradas

    filtro = Q()
    for olt_id, pon, position in pedidos:
        filtro |= Q(olt_id=olt_id, pon=pon, position=position)
    existentes = {
        (o.olt_id, o.pon, o.position): o
        for o in ONU.objects.filter(filtro, olt__is_active=True).select_related('olt')
    }

    alvos = []
    for chave in pedidos:
        onu = existentes.get(chave)
        if onu is None:
            ignoradas.append({'olt_id': chave[0], 'pon': chave[1], 'position': chave[2],
                              'motivo': 'ONU não cadastrada nessa OLT'})
            continue
        alvos.append({'olt_id': onu.olt_id, 'olt_nome': onu.olt.name, 'pon': onu.pon,
                      'position': onu.position, 'serial': onu.serial})
    return alvos, ignoradas


def _salvar_progresso(job, resultados, total):
    if job is None:
        return
    job.meta['total'] = total
    job.meta['feitas'] = len(resultados)
    job.meta['resultados'] = resultados
    job.meta['current_step'] = f"Reiniciando ONUs: {len(resultados)}/{total}"
    job.save_meta()


def _audit(user, alvo, resultado):
    audit_logger.info(
        f"AUDIT: acao=reiniciar_onu_lote pon={alvo['pon']}/{alvo['position']} olt_id={alvo['olt_id']} "
        f"serial={alvo['serial']} resultado={resultado} user={user}"
    )


def abrir_sessao(conector):
    """Conecta e desliga os alarmes NESTA sessão: a OLT imprime alarmes no próprio terminal e o
    reset gera alarme da ONU na hora - a saída embaralhava e o netmiko não achava o prompt
    ("Pattern not detected: 'typ:isadmin>\\#'"). A coleta de MAC já faz o mesmo."""
    conexao = conector.connect()
    try:
        conexao.send_command_timing('environment inhibit-alarms', read_timeout=10)
    except Exception:
        logger.warning("Reset em lote: não consegui desligar os alarmes da sessão - seguindo")
    return conexao


def reiniciar(conexao, pon, position):
    """Manda o reset e volta para a raiz da CLI. -> (ok, erro)."""
    from netmiko.exceptions import ReadTimeout

    try:
        saida = conexao.send_command(comando_reset(pon, position), expect_string=PROMPT_RE, read_timeout=30)
    except ReadTimeout:
        return None, 'A OLT não confirmou a tempo: o reset pode ter sido aplicado - confira se a ONU reiniciou.'
    try:
        # Se o comando deixou a CLI num contexto (prompt ...>admin>...#), volta para a raiz.
        conexao.send_command('exit all', expect_string=PROMPT_RE, read_timeout=10)
    except Exception:
        pass
    erro = ERRO_CLI_RE.search(saida or '')
    if erro:
        linha = next((l.strip() for l in (saida or '').splitlines() if ERRO_CLI_RE.search(l)), 'erro')
        return False, linha[:200]
    return True, ''


def reset_lote_task(alvos, user=''):
    """RQ: reinicia as ONUs em sequência, uma sessão SSH por OLT. Devolve os resultados."""
    from .utils import olt_connector

    job = rq.get_current_job()
    if job is not None:
        job.meta['user'] = user
        job.meta['menu_item'] = f"Reset em lote ({len(alvos)} ONUs)"
    total = len(alvos)
    resultados = []
    _salvar_progresso(job, resultados, total)

    por_olt = defaultdict(list)
    for alvo in alvos:
        por_olt[alvo['olt_id']].append(alvo)

    for olt_id, lista in por_olt.items():
        olt = Olt.objects.get(id=olt_id)
        conector = olt_connector(olt)
        conexao = None
        for alvo in lista:
            res = {k: alvo[k] for k in ('olt_id', 'pon', 'position', 'serial')}
            try:
                # Reabre a sessão se a anterior caiu no meio do lote.
                if conexao is None or not conexao.is_alive():
                    conexao = abrir_sessao(conector)
                ok, erro = reiniciar(conexao, alvo['pon'], alvo['position'])
                if ok is None:
                    # Sem confirmação: a sessão pode ter ficado num estado estranho - abre outra.
                    res.update(ok=False, erro=erro, sem_confirmacao=True)
                    conexao = None
                else:
                    res.update(ok=ok, **({'erro': erro} if erro else {}))
            except Exception:
                logger.exception(f"Reset em lote: falha na ONU {alvo['pon']}/{alvo['position']} (OLT {olt_id})")
                res.update(ok=False, erro='Falha na conexão com a OLT (ver o log do rq_worker).')
                conexao = None
            _audit(user, alvo, 'ok' if res['ok'] else f"erro: {res['erro']}")
            resultados.append(res)
            _salvar_progresso(job, resultados, total)
        if conexao is not None:
            try:
                conector.disconnect(conexao)
            except Exception:
                pass

    return resultados


def status_do_job(job):
    """Job RQ -> resposta do GET de acompanhamento."""
    status = job.get_status(refresh=True)
    status = getattr(status, 'value', status)
    resultados = job.meta.get('resultados', [])
    return {
        'job_id': job.id,
        'status': status,
        'total': job.meta.get('total', 0),
        'feitas': job.meta.get('feitas', 0),
        'ok': sum(1 for r in resultados if r.get('ok')),
        'erros': sum(1 for r in resultados if not r.get('ok')),
        'resultados': resultados,
        'erro_job': (job.exc_info or '').strip().splitlines()[-1][:300] if status == 'failed' and job.exc_info else None,
    }
