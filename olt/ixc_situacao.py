"""
Situação de um login PPPoE no IXC consultada na hora (só leitura), pelo próprio login:
radusuarios (login ativo? qual contrato?) -> cliente_contrato (status e status da internet).

Usada na segunda análise dos reincidentes (olt/pppoe_analise.py). A cópia local
(ClienteFibraIxc) depende da última sincronização e do vínculo pelo serial da ONU - um cliente
bloqueado depois do último sync, ou com o vínculo incompleto, aparecia como "ativo". Aqui a
fonte é o IXC. A faixa de IP do cliente NÃO é usada para deduzir bloqueio: só o IXC decide.

Cache de 5 min (Redis, compartilhado entre processos): a tela atualiza os reincidentes a cada
30 s e não pode virar uma rajada de chamadas ao IXC.
"""
import logging
from types import SimpleNamespace

from django.core.cache import caches
from django.utils import timezone

from .client_utils import _ixc_buscar
from .contrato import STATUS_INTERNET, situacao_contrato

logger = logging.getLogger(__name__)

CACHE_S = 300


def _cache():
    return caches['throttle']


def situacao_login(login):
    """-> {'codigo', 'rotulo', 'login_ativo', 'id_contrato', 'status_contrato', 'status_internet',
    'consultado_em'}. Erro de rede/permissão sobe (quem chama decide o fallback)."""
    chave = f'ixc_situacao:{login}'
    guardado = _cache().get(chave)
    if guardado is not None:
        return guardado

    logins = _ixc_buscar('radusuarios', 'login', login)
    if not logins:
        resultado = {'codigo': 'sem_login', 'rotulo': 'Login não existe no IXC', 'login_ativo': False,
                     'id_contrato': '', 'status_contrato': '', 'status_internet': ''}
    else:
        registro = logins[0]
        id_contrato = str(registro.get('id_contrato') or '')
        contrato = {}
        if id_contrato not in ('', '0'):
            contratos = _ixc_buscar('cliente_contrato', 'id', id_contrato)
            contrato = contratos[0] if contratos else {}
        alvo = SimpleNamespace(vinculado=bool(contrato), status_contrato=contrato.get('status') or '',
                               status_internet=contrato.get('status_internet') or '')
        codigo, rotulo = situacao_contrato(alvo)
        if str(registro.get('ativo') or '').upper() == 'N':
            codigo, rotulo = 'inativo', 'Login desativado no IXC'
        resultado = {'codigo': codigo, 'rotulo': rotulo, 'login_ativo': str(registro.get('ativo')).upper() != 'N',
                     'id_contrato': id_contrato, 'status_contrato': alvo.status_contrato,
                     'status_internet': alvo.status_internet}
    resultado['consultado_em'] = timezone.now().isoformat()
    resultado['status_internet_rotulo'] = STATUS_INTERNET.get(resultado['status_internet'].upper(), '')
    _cache().set(chave, resultado, CACHE_S)
    return resultado


def limpar_cache(login):
    _cache().delete(f'ixc_situacao:{login}')
