"""
Escrita no IXC: zerar o MAC de um login PPPoE (radusuarios.mac) - o mesmo que o botão
"zerar MAC" do IXC faz. Usado quando o cliente troca de roteador e o login está preso ao MAC
antigo.

Segue o padrão de olt/ixc_escrita.py (combinado com o usuário em 15/12/2026):
- desligada por padrão: só com IXC_PERMITIR_ESCRITA=true;
- só staff/superuser ou quem tem a permissão 'olt.zerar_mac_ixc';
- lê o registro inteiro, devolve INTEIRO com só o `mac` vazio (PUT radusuarios/<id>), relê e
  compara; outro campo mudando vira 'alerta';
- grava AlteracaoLoginIxc com antes/depois.
Diferenças em relação à CTO:
- o registro de login traz a senha PPPoE do cliente: ela só trafega no PUT e é MASCARADA
  em tudo que fica salvo;
- campos de sessão (online, IP, contadores...) mudam sozinhos a todo instante e não contam
  como "mudança indevida" na conferência.
"""
import json
import logging
import re

import requests

from .ixc_escrita import EscritaDesligada, _headers, escrita_permitida
from .models import AlteracaoLoginIxc

logger = logging.getLogger('olt.connector')

RECURSO = 'radusuarios'
SENSIVEL_RE = re.compile(r'senha|password|passwd|secret|token|psk|chave', re.IGNORECASE)
# Mudam com a sessão do cliente (ou o próprio IXC atualiza) - não são efeito da nossa alteração.
CAMPOS_AUTOMATICOS = {
    'mac', 'ultima_atualizacao', 'online', 'ip', 'ip_aviso', 'acct_session_id', 'ultima_conexao_inicial',
    'ultima_conexao_final', 'tempo_conectado', 'tempo_conexao', 'count_desconexao', 'motivo_desconexao',
    'upload_atual', 'download_atual', 'conexao', 'concentrador', 'id_concentrador', 'interface',
    'franquia_consumo', 'franquia_consumo_up', 'franquia_atingida', 'onu_mac', 'pd_ipv6', 'framed_pd_ipv6',
    'interface_transmissao',
}

__all__ = ['EscritaDesligada', 'escrita_permitida', 'zerar_mac', 'mascarar']


def _url(sufixo=''):
    import os

    return f"https://{os.getenv('IXC_HOST')}/webservice/v1/{RECURSO}{sufixo}"


def buscar(campo, valor):
    payload = {'qtype': f'{RECURSO}.{campo}', 'query': str(valor), 'oper': '=', 'page': '1', 'rp': '20',
               'sortname': f'{RECURSO}.id', 'sortorder': 'asc'}
    r = requests.post(_url(), data=json.dumps(payload), headers=_headers('listar'), timeout=30)
    r.raise_for_status()
    return r.json().get('registros') or []


def mascarar(registro):
    """Cópia do registro com qualquer campo de senha/segredo trocado por '***'."""
    return {k: ('***' if SENSIVEL_RE.search(k) and v not in (None, '') else v) for k, v in (registro or {}).items()}


def _falhar(log, mensagem):
    log.status, log.mensagem = 'erro', mensagem
    log.save()
    logger.error(f"IXC: zerar MAC do login {log.login} falhou: {mensagem}")
    return log


def zerar_mac(login, usuario):
    """Apaga o MAC vinculado ao login no IXC. Devolve o AlteracaoLoginIxc (status ok/alerta/erro)."""
    if not escrita_permitida():
        raise EscritaDesligada("Escrita no IXC desligada (IXC_PERMITIR_ESCRITA)")
    log = AlteracaoLoginIxc(login=login, campo='mac', valor_depois='', usuario=usuario)

    try:
        registros = buscar('login', login)
    except requests.RequestException:
        logger.exception(f"IXC: leitura do login {login} falhou")
        return _falhar(log, "Não foi possível ler o login no IXC (rede ou permissão do token).")
    if len(registros) != 1:
        return _falhar(log, f"Esperava 1 login '{login}' no IXC, achei {len(registros)}. Nada alterado.")

    antes = registros[0]
    log.ixc_registro_id = str(antes.get('id', ''))
    log.valor_antes = str(antes.get('mac') or '')
    log.registro_antes = mascarar(antes)
    if not log.valor_antes:
        log.status, log.mensagem = 'ok', 'O login já estava sem MAC no IXC - nada alterado.'
        log.save()
        return log

    novo = dict(antes)
    novo['mac'] = ''
    try:
        r = requests.put(_url(f"/{log.ixc_registro_id}"), data=json.dumps(novo), headers=_headers(), timeout=30)
        resposta = r.json() if r.content else {}
    except (requests.RequestException, ValueError):
        logger.exception(f"IXC: envio do zerar MAC de {login} falhou")
        return _falhar(log, "Erro ao enviar a alteração ao IXC.")
    if r.status_code != 200 or resposta.get('type') == 'error':
        return _falhar(log, f"O IXC recusou a alteração (HTTP {r.status_code}): "
                            f"{str(resposta.get('message') or '')[:200] or 'sem mensagem'}")

    try:
        depois_lista = buscar('id', log.ixc_registro_id)
    except requests.RequestException:
        depois_lista = []
        logger.warning(f"IXC: não consegui reler o login {login} após zerar o MAC")
    depois = depois_lista[0] if depois_lista else {}
    log.registro_depois = mascarar(depois)

    if not depois:
        log.status, log.mensagem = 'alerta', 'Enviado, mas não foi possível reler o login para conferir.'
    elif str(depois.get('mac') or ''):
        return _falhar(log, f"O IXC respondeu sucesso, mas o login continua com o MAC {depois.get('mac')}.")
    else:
        mudaram = sorted(k for k in set(antes) | set(depois)
                         if k not in CAMPOS_AUTOMATICOS and str(antes.get(k)) != str(depois.get(k)))
        log.outros_campos_alterados = mudaram
        if mudaram:
            log.status = 'alerta'
            log.mensagem = (f"MAC zerado, mas estes campos também mudaram no IXC: {', '.join(mudaram)}. "
                            f"O registro anterior (sem as senhas) está salvo nesta alteração.")
        else:
            log.status = 'ok'
            log.mensagem = (f"MAC {log.valor_antes} removido do login. O próximo equipamento que conectar "
                            f"fica vinculado.")
    log.save()
    logger.info(f"IXC: MAC do login {login} zerado ({log.valor_antes} -> vazio) por {usuario} ({log.status})")
    return log
