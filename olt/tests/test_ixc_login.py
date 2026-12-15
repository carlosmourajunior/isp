"""
Zerar MAC de login PPPoE no IXC (olt/ixc_login.py + POST /api/pppoe/cliente/<login>/zerar-mac/).
O registro é um recorte do radusuarios real da VIA01 (15/12/2026) com uma senha falsa: os testes
garantem que a senha vai no PUT mas nunca fica salva. A API do IXC é simulada.
"""
import json
from unittest import mock

from django.contrib.auth.models import Permission, User
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APITestCase

from olt import ixc_login
from olt.models import AlteracaoLoginIxc

REGISTRO = {
    'id': '4296', 'login': 'brazcandido', 'senha': 'SENHA-SECRETA-123', 'ativo': 'S', 'online': 'S',
    'id_contrato': '4412', 'id_cliente': '3856', 'ip': '10.66.1.147', 'mac': '74:FE:CE:FF:5F:7B',
    'relacionar_mac_ao_login': 'H', 'autenticacao_por_mac': 'P', 'acct_session_id': 'PPPE_HW00201201300000d23589AAANDW',
    'ultima_conexao_inicial': '2026-12-15 11:27:25', 'count_desconexao': '203', 'motivo_desconexao': 'User-Request',
    'onu_mac': 'TPLG:CEFF5F78', 'usuario_router1': 'AdminGPON', 'senha_router1': 'roteador-secreto',
    'id_caixa_ftth': '26', 'ultima_atualizacao': '2026-12-15 11:27:25',
}


class Resposta:
    def __init__(self, dados, codigo=200):
        self._dados, self.status_code = dados, codigo
        self.content = json.dumps(dados).encode()
        self.text = self.content.decode()

    def json(self):
        return self._dados

    def raise_for_status(self):
        pass


class IxcFalso:
    """POST = listar (busca por login ou id); PUT = alterar. Guarda o último PUT."""

    def __init__(self, registro=REGISTRO, depois=None, resposta_put=None, registros=None):
        self.registro = dict(registro)
        self.depois = depois
        self.resposta_put = resposta_put or Resposta({'type': 'success', 'message': 'Registro atualizado com sucesso!'})
        self.registros = registros
        self.put_corpo = None

    def post(self, url, data=None, headers=None, timeout=None):
        if self.registros is not None:
            return Resposta({'registros': self.registros})
        atual = self.depois if (self.put_corpo is not None and self.depois is not None) else self.registro
        return Resposta({'registros': [atual]})

    def put(self, url, data=None, headers=None, timeout=None):
        self.put_corpo = json.loads(data)
        self.put_url = url
        if self.depois is None:
            self.depois = {**self.put_corpo, 'ultima_atualizacao': '2026-12-15 11:40:00', 'online': 'N'}
        return self.resposta_put


def _com(ixc):
    return mock.patch.multiple('olt.ixc_login.requests', post=ixc.post, put=ixc.put)


@mock.patch.dict('os.environ', {'IXC_PERMITIR_ESCRITA': 'true', 'IXC_HOST': 'ixc.exemplo', 'IXC_TOKEN': 't'})
class ZerarMacTests(TestCase):

    def test_zera_so_o_mac_e_devolve_o_registro_inteiro(self):
        ixc = IxcFalso()
        with _com(ixc):
            log = ixc_login.zerar_mac('brazcandido', 'carlos')
        self.assertEqual((log.status, log.valor_antes), ('ok', '74:FE:CE:FF:5F:7B'))
        self.assertTrue(ixc.put_url.endswith('/webservice/v1/radusuarios/4296'))
        self.assertEqual(ixc.put_corpo['mac'], '')
        # Registro INTEIRO de volta (inclusive a senha, senão o IXC poderia apagá-la).
        self.assertEqual(ixc.put_corpo['senha'], 'SENHA-SECRETA-123')
        self.assertEqual({k: v for k, v in ixc.put_corpo.items() if k != 'mac'},
                         {k: v for k, v in REGISTRO.items() if k != 'mac'})

    def test_senhas_nunca_ficam_salvas(self):
        with _com(IxcFalso()):
            ixc_login.zerar_mac('brazcandido', 'carlos')
        salvo = json.dumps(list(AlteracaoLoginIxc.objects.values('registro_antes', 'registro_depois', 'mensagem')))
        self.assertNotIn('SENHA-SECRETA-123', salvo)
        self.assertNotIn('roteador-secreto', salvo)
        self.assertEqual(AlteracaoLoginIxc.objects.get().registro_antes['senha'], '***')

    def test_campos_de_sessao_nao_viram_alerta(self):
        # online/ultima_atualizacao mudaram no "depois": é o IXC, não efeito colateral.
        with _com(IxcFalso()):
            self.assertEqual(ixc_login.zerar_mac('brazcandido', 'carlos').status, 'ok')

    def test_outro_campo_mudando_vira_alerta(self):
        depois = {**REGISTRO, 'mac': '', 'id_caixa_ftth': '0'}
        with _com(IxcFalso(depois=depois)):
            log = ixc_login.zerar_mac('brazcandido', 'carlos')
        self.assertEqual((log.status, log.outros_campos_alterados), ('alerta', ['id_caixa_ftth']))

    def test_ixc_diz_sucesso_mas_mac_continua(self):
        with _com(IxcFalso(depois=dict(REGISTRO))):
            self.assertEqual(ixc_login.zerar_mac('brazcandido', 'carlos').status, 'erro')

    def test_ja_sem_mac_nao_altera(self):
        ixc = IxcFalso(registro={**REGISTRO, 'mac': ''})
        with _com(ixc):
            log = ixc_login.zerar_mac('brazcandido', 'carlos')
        self.assertEqual(log.status, 'ok')
        self.assertIsNone(ixc.put_corpo)

    def test_login_ambiguo_ou_inexistente_nao_altera(self):
        for registros in ([], [REGISTRO, {**REGISTRO, 'id': '9'}]):
            ixc = IxcFalso(registros=registros)
            with _com(ixc):
                self.assertEqual(ixc_login.zerar_mac('brazcandido', 'carlos').status, 'erro')
            self.assertIsNone(ixc.put_corpo)

    def test_ixc_recusa(self):
        ixc = IxcFalso(resposta_put=Resposta({'type': 'error', 'message': 'Sem permissão'}, 200))
        with _com(ixc):
            log = ixc_login.zerar_mac('brazcandido', 'carlos')
        self.assertEqual(log.status, 'erro')
        self.assertIn('Sem permissão', log.mensagem)

    @mock.patch.dict('os.environ', {'IXC_PERMITIR_ESCRITA': ''})
    def test_escrita_desligada(self):
        with self.assertRaises(ixc_login.EscritaDesligada):
            ixc_login.zerar_mac('brazcandido', 'carlos')


@mock.patch.dict('os.environ', {'IXC_PERMITIR_ESCRITA': 'true', 'IXC_HOST': 'ixc.exemplo', 'IXC_TOKEN': 't'})
class EndpointZerarMacTests(APITestCase):

    def setUp(self):
        self.url = reverse('api:pppoe_zerar_mac', kwargs={'login': 'brazcandido'})

    def test_sem_permissao(self):
        self.client.force_authenticate(User.objects.create_user('comum', password='x'))
        ixc = IxcFalso()
        with _com(ixc):
            self.assertEqual(self.client.post(self.url).status_code, 403)
        self.assertIsNone(ixc.put_corpo)

    def test_com_a_permissao_especial(self):
        user = User.objects.create_user('tecnico', password='x')
        user.user_permissions.add(Permission.objects.get(codename='zerar_mac_ixc'))
        self.client.force_authenticate(user)
        with _com(IxcFalso()):
            r = self.client.post(self.url)
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.data['status'], r.data['mac_antes']), ('ok', '74:FE:CE:FF:5F:7B'))

    def test_erro_vira_502(self):
        self.client.force_authenticate(User.objects.create_user('chefe', password='x', is_staff=True))
        with _com(IxcFalso(registros=[])):
            r = self.client.post(self.url)
        self.assertEqual((r.status_code, r.data['status']), (502, 'erro'))

    @mock.patch.dict('os.environ', {'IXC_PERMITIR_ESCRITA': ''})
    def test_escrita_desligada_e_403(self):
        self.client.force_authenticate(User.objects.create_user('chefe', password='x', is_staff=True))
        self.assertEqual(self.client.post(self.url).status_code, 403)
