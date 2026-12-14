"""
Bot de comandos do Telegram: recebe cliques nos botões dos alertas e alguns comandos de texto.

Roda no container `telegram_bot` (manage.py run_telegram_bot) por long polling (getUpdates):
só conexão de saída, sem webhook nem porta aberta. Liga/desliga em Admin > Bot do Telegram.

Quem pode comandar: usuário vinculado (TelegramUsuario) com a permissão
'olt.comandar_pelo_telegram' dada explicitamente - superuser sem a permissão não passa.
Só atende o grupo do TELEGRAM_CHAT_ID; mensagens de outros chats são ignoradas.

Ações (callback_data dos botões, máx. 64 bytes):
    v                 verificar de novo as LTs travadas (só lê o Postgres)
    t:<olt>:<lt>      pede confirmação do teste da placa
    ok:<token>        confirma -> enfileira no RQ o comando de leitura na OLT
    no:<token>        cancela
O teste roda `show equipment slot lt:1/1/<lt>` (só leitura): serve para validar o caminho
inteiro (botão -> confirmação -> fila -> SSH -> resposta) antes de existir o reset da placa.
"""
import html
import logging
import os
import secrets
from zoneinfo import ZoneInfo

import django_rq
import requests
from django.contrib.auth.models import Permission
from django.core.cache import caches
from django.db.models import Q
from django.utils import timezone

from isp.alertas import teclado

from . import lt_travada
from .models import LtTravadaConfig, Olt, TelegramBotConfig, TelegramUsuario

logger = logging.getLogger(__name__)
audit_logger = logging.getLogger('olt.user_activity')

TZ = ZoneInfo('America/Sao_Paulo')
CONFIRMACAO_TTL_S = 300        # botão "Confirmar" vale 5 min
INTERVALO_TESTE_S = 60         # no máximo 1 teste por placa por minuto
MENSAGEM_ANTIGA_S = 600        # comandos de texto mais velhos que isso (bot estava parado) são ignorados
LIMITE_TEXTO = 3500            # o Telegram corta em 4096
PREFIXO_CACHE = 'tg:'

AJUDA = (
    "Comandos:\n"
    "/meuid - mostra seu ID do Telegram (para vincular no admin)\n"
    "/verificar - roda agora o detector de LT travada\n"
    "/teste [LT] [OLT] - manda um alerta SIMULADO de LT travada, com os botões, para testar o fluxo "
    "(ex.: /teste 1 Borda)\n"
    "/ajuda - esta mensagem\n\n"
    "Nos alertas de LT travada: 🔄 verifica de novo, 🧪 testa a placa na OLT (só leitura, pede confirmação)."
)


# --- Telegram API -----------------------------------------------------------------------------

def api(metodo, http_timeout=15, **params):
    """Chama a API do Telegram. Devolve o 'result' ou None (e loga) em caso de erro.
    `http_timeout` é o da conexão; `timeout` em params é o do long polling do getUpdates."""
    token = os.getenv('TELEGRAM_BOT_TOKEN')
    try:
        r = requests.post(f'https://api.telegram.org/bot{token}/{metodo}', json=params, timeout=http_timeout)
        dados = r.json()
        if not dados.get('ok'):
            logger.error(f"Telegram {metodo} recusou: {str(dados)[:200]}")
            return None
        return dados.get('result')
    except Exception as e:
        logger.error(f"Telegram {metodo} falhou: {e}")
        return None


def responder(chat_id, texto, reply_to=None, botoes=None, html_mode=False):
    params = {'chat_id': chat_id, 'text': texto[:4000], 'disable_web_page_preview': True}
    if reply_to:
        params['reply_to_message_id'] = reply_to
        params['allow_sending_without_reply'] = True
    if botoes:
        params['reply_markup'] = teclado(botoes)
    if html_mode:
        params['parse_mode'] = 'HTML'
    return api('sendMessage', **params)


def _cache():
    return caches['throttle']


# --- Autorização --------------------------------------------------------------------------------

def usuario_autorizado(telegram_user_id):
    """User do sistema autorizado para esse ID do Telegram, ou None."""
    vinculo = TelegramUsuario.objects.select_related('user').filter(telegram_user_id=telegram_user_id).first()
    if not vinculo or not vinculo.user.is_active:
        return None
    # Explícita no usuário ou num grupo dele: user.has_perm() devolveria True para qualquer superuser.
    tem = Permission.objects.filter(
        content_type__app_label='olt', codename=TelegramBotConfig.PERMISSAO,
    ).filter(Q(user=vinculo.user) | Q(group__user=vinculo.user)).exists()
    return vinculo.user if tem else None


def _nome(de):
    return de.get('username') or de.get('first_name') or str(de.get('id'))


def _audit(acao, de, user=None, **extra):
    detalhes = ' '.join(f"{k}={v}" for k, v in extra.items())
    audit_logger.info(
        f"AUDIT: acao={acao} canal=telegram telegram_id={de.get('id')} telegram_nome={_nome(de)} "
        f"user={user.username if user else '-'} {detalhes}".strip()
    )


# --- Ações ---------------------------------------------------------------------------------------

def texto_verificacao(agora=None):
    """Resultado do detector agora, pronto para o chat."""
    agora = agora or timezone.now()
    config = LtTravadaConfig.load()
    travadas = lt_travada.avaliar(config, agora)
    hora = f"{agora.astimezone(TZ):%d/%m %H:%M}"
    if not travadas:
        return f"✅ {hora}: nenhuma LT travada (janela de {config.janela_minutos} min)."
    return f"🕐 {hora}\n\n" + "\n\n".join(lt_travada.texto_alerta(t) for t in travadas)


def alerta_simulado(args):
    """'/teste [lt] [olt]' -> (texto, botoes) de um alerta igual ao real, marcado como simulação,
    ou (mensagem de erro, None). OLT por id ou parte do nome; sem OLT, a primeira ativa."""
    lt = args[0] if args else '1'
    if not lt.isdigit():
        return "Uso: /teste [LT] [OLT] - ex.: /teste 1 Borda", None
    olts = Olt.objects.filter(is_active=True).order_by('id')
    if len(args) > 1:
        busca = ' '.join(args[1:])
        olts = olts.filter(id=int(busca)) if busca.isdigit() else olts.filter(name__icontains=busca)
    olt = olts.first()
    if not olt:
        return "OLT não encontrada. Use o id ou parte do nome (ex.: /teste 1 Borda).", None
    texto = (
        "🧪 SIMULAÇÃO - nenhuma placa travou de verdade.\n\n⚠️ " +
        lt_travada.texto_alerta({
            'olt_nome': olt.name, 'lt': lt, 'up': 85, 'cl': 0, 'minutos': 6,
            'recuperadas': {'2' if lt != '2' else '1': (117, 117)},
        })
    )
    return texto, [[('🔄 Verificar de novo', 'v'), (f'🧪 Testar LT{lt}', f't:{olt.id}:{lt}')]]


def comando_teste_placa(lt):
    return f"show equipment slot lt:1/1/{lt}"


def pedir_confirmacao(chat_id, reply_to, de, olt_id, lt):
    olt = Olt.objects.filter(id=olt_id).first()
    if not olt:
        return responder(chat_id, "OLT não encontrada.", reply_to)
    token = secrets.token_urlsafe(8)
    _cache().set(PREFIXO_CACHE + 'conf:' + token,
                 {'acao': 'teste_placa', 'olt_id': olt.id, 'lt': lt, 'telegram_id': de['id']},
                 CONFIRMACAO_TTL_S)
    return responder(
        chat_id,
        f"🧪 Testar a LT{lt} da {olt.name}?\n"
        f"Roda na OLT, só leitura: {comando_teste_placa(lt)}\n"
        f"O botão vale {CONFIRMACAO_TTL_S // 60} min e só para {_nome(de)}.",
        reply_to,
        botoes=[[('✅ Confirmar', f'ok:{token}'), ('Cancelar', f'no:{token}')]],
    )


def confirmar(chat_id, reply_to, de, user, token):
    """Devolve o texto do aviso do callback (popup) - a resposta de verdade vai para o chat."""
    chave = PREFIXO_CACHE + 'conf:' + token
    pedido = _cache().get(chave)
    if not pedido:
        return "Confirmação expirada ou já usada."
    if pedido['telegram_id'] != de['id']:
        return "Só quem pediu pode confirmar."
    # Uso único: dois cliques rápidos no mesmo botão não enfileiram duas vezes.
    if not _cache().add(PREFIXO_CACHE + 'usado:' + token, 1, CONFIRMACAO_TTL_S):
        return "Confirmação já usada."
    _cache().delete(chave)

    if not TelegramBotConfig.load().comandos_olt:
        _audit('telegram_teste_placa', de, user, resultado='bloqueado_no_admin')
        responder(chat_id, "⛔ Comandos na OLT pelo Telegram estão desligados no admin.", reply_to)
        return "Bloqueado no admin."

    olt_id, lt = pedido['olt_id'], pedido['lt']
    if not _cache().add(f"{PREFIXO_CACHE}intervalo:{olt_id}:{lt}", 1, INTERVALO_TESTE_S):
        return f"Essa placa já foi testada há menos de {INTERVALO_TESTE_S}s."

    django_rq.get_queue('default').enqueue(
        teste_placa_task, olt_id=olt_id, lt=lt, chat_id=chat_id, reply_to=reply_to,
        solicitante=_nome(de), job_timeout=180,
    )
    _audit('telegram_teste_placa', de, user, resultado='enfileirado', olt_id=olt_id, lt=lt)
    responder(chat_id, f"⏳ Teste da LT{lt} enfileirado por {_nome(de)}. A resposta chega aqui.", reply_to)
    return "Enfileirado."


def teste_placa_task(olt_id, lt, chat_id, reply_to=None, solicitante=''):
    """RQ: roda o comando de leitura na OLT e manda a saída para o chat."""
    from .utils import olt_connector

    olt = Olt.objects.get(id=olt_id)
    comando = comando_teste_placa(lt)
    try:
        conector = olt_connector(olt)
        conexao = conector.connect()
        try:
            saida = conexao.send_command(comando)
        finally:
            conector.disconnect(conexao)
    except Exception as e:
        audit_logger.info(f"AUDIT: acao=telegram_teste_placa canal=telegram resultado=erro olt_id={olt_id} lt={lt} "
                          f"solicitante={solicitante} erro={e}")
        responder(chat_id, f"❌ Teste da LT{lt} da {olt.name} falhou: {e}", reply_to)
        return 'erro'

    saida = (saida or '').strip() or '(sem saída)'
    if len(saida) > LIMITE_TEXTO:
        saida = saida[:LIMITE_TEXTO] + '\n... (cortado)'
    audit_logger.info(f"AUDIT: acao=telegram_teste_placa canal=telegram resultado=ok olt_id={olt_id} lt={lt} "
                      f"solicitante={solicitante}")
    responder(
        chat_id,
        f"✅ {html.escape(olt.name)} LT{lt} - <code>{html.escape(comando)}</code>\n"
        f"<pre>{html.escape(saida)}</pre>",
        reply_to, html_mode=True,
    )
    return 'ok'


# --- Roteamento ----------------------------------------------------------------------------------

def _chat_permitido(chat_id):
    return str(chat_id) == str(os.getenv('TELEGRAM_CHAT_ID', '')).strip()


def tratar_mensagem(msg, agora=None):
    agora = agora or timezone.now()
    texto = (msg.get('text') or '').strip()
    if not texto.startswith('/'):
        return
    chat_id = msg['chat']['id']
    if not _chat_permitido(chat_id):
        return
    if agora.timestamp() - msg.get('date', 0) > MENSAGEM_ANTIGA_S:
        return  # o bot estava parado: não executa comando velho
    de = msg.get('from', {})
    # "/verificar@NomeDoBot" -> "/verificar"
    comando = texto.split()[0].split('@')[0].lower()
    reply_to = msg.get('message_id')

    if comando == '/meuid':
        user = usuario_autorizado(de.get('id'))
        situacao = (f"vinculado a {user.username}, com permissão" if user
                    else "sem permissão (vincule em Admin > Usuários do Telegram e dê a permissão)")
        responder(chat_id, f"Seu ID do Telegram: {de.get('id')}\nSituação: {situacao}", reply_to)
    elif comando in ('/ajuda', '/start', '/help'):
        responder(chat_id, AJUDA, reply_to)
    elif comando == '/verificar':
        user = usuario_autorizado(de.get('id'))
        if not user:
            responder(chat_id, "Sem permissão para comandos.", reply_to)
            return
        _audit('telegram_verificar', de, user)
        responder(chat_id, texto_verificacao(agora), reply_to)
    elif comando == '/teste':
        user = usuario_autorizado(de.get('id'))
        if not user:
            responder(chat_id, "Sem permissão para comandos.", reply_to)
            return
        simulado, botoes = alerta_simulado(texto.split()[1:])
        if botoes:
            _audit('telegram_teste_simulado', de, user)
        responder(chat_id, simulado, reply_to, botoes=botoes)


def tratar_callback(cb, agora=None):
    de = cb.get('from', {})
    msg = cb.get('message') or {}
    chat_id = (msg.get('chat') or {}).get('id')
    dados = cb.get('data') or ''
    aviso = ''
    try:
        if not chat_id or not _chat_permitido(chat_id):
            aviso = "Chat não autorizado."
            return
        user = usuario_autorizado(de.get('id'))
        if not user:
            aviso = "Sem permissão para comandos."
            _audit('telegram_negado', de, None, dados=dados)
            return
        reply_to = msg.get('message_id')
        if dados == 'v':
            _audit('telegram_verificar', de, user)
            responder(chat_id, texto_verificacao(agora), reply_to)
            aviso = "Verificado."
        elif dados.startswith('t:'):
            _, olt_id, lt = dados.split(':')
            pedir_confirmacao(chat_id, reply_to, de, int(olt_id), lt)
        elif dados.startswith('ok:'):
            aviso = confirmar(chat_id, reply_to, de, user, dados[3:])
        elif dados.startswith('no:'):
            _cache().delete(PREFIXO_CACHE + 'conf:' + dados[3:])
            responder(chat_id, f"Cancelado por {_nome(de)}.", reply_to)
            aviso = "Cancelado."
    except Exception as e:
        logger.error(f"Telegram: falha tratando o botão {dados!r}: {e}")
        aviso = "Erro ao processar."
    finally:
        # Sem isso o botão fica "carregando" no app.
        api('answerCallbackQuery', callback_query_id=cb.get('id'), text=aviso[:190])


def tratar_update(update, agora=None):
    if 'callback_query' in update:
        tratar_callback(update['callback_query'], agora)
    elif 'message' in update:
        tratar_mensagem(update['message'], agora)


def botoes_alerta_lt(olt_id, lt):
    """Botões do alerta de LT travada - só com o bot ligado (senão ninguém trata o clique)."""
    try:
        if not TelegramBotConfig.load().enabled:
            return None
    except Exception:
        return None
    return [[('🔄 Verificar de novo', 'v'), (f'🧪 Testar LT{lt}', f't:{olt_id}:{lt}')]]
