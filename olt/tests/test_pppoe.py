"""
Log PPPoE do NE8000 (olt/pppoe.py + olt/pppoe_views.py). As saídas abaixo são do NE8000 real
da VIA01 (Borda da Mata), 14/12/2026. O SSH é simulado.
"""
from datetime import datetime, timedelta, timezone as dt_tz
from unittest import mock
from zoneinfo import ZoneInfo

from django.contrib.auth.models import Permission, User
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from olt import pppoe
from olt.models import ClienteFibraIxc, Concentrador, PppoeEvento

UTC = dt_tz.utc

OFFLINE = """<PPPE_HW_VIA01_BDM>display aaa offline-record time 20:40:00 21:40:00 nop
  --------------------------------------------
  User name          : brazcandido
  Domain name        : via01
  User MAC           : 74fe-ceff-5f7b
  User access type   : PPPoE
  User access interface: Eth-Trunk1.2013
  User access PeVlan/CeVlan    : 2013/-
  User IP address    : 10.66.1.58
  User ID            : 11274
  User authen state  : Authened
  User acct state    : AcctStopWait
  User author state  : AuthorIdle
  User login time    : 2026-12-14 20:47:22
  User offline time  : 2026-12-14 20:50:23
  User offline reason: Receive LCP terminate request from user after IPCP negotiation.
  --------------------------------------------
  User name          : cristhianosilva
  Domain name        : via01
  User MAC           : e01f-ed0d-a4f2
  User access type   : PPPoE
  User access interface: Eth-Trunk1.209
  User access PeVlan/CeVlan    : 209/-
  User IP address    : 100.85.9.36
  User IPv6 NDRA Prefix: 2804:80D4:1::/64
  User IPv6 PD Prefix: 2804:80D4:82:2200::/56
  User ID            : 11275
  User authen state  : Authened
  User acct state    : AcctStopWait
  User author state  : AuthorIdle
  User login time    : 2026-12-14 20:48:02
  User offline time  : 2026-12-14 20:50:23
  User offline reason: PPP with echo fail
  --------------------------------------------
<PPPE_HW_VIA01_BDM>"""

FALHA = """  -------------------------------------------------------------------
  User name          : simoneferreira
  Domain name        : via01
  User MAC           : 9800-74d4-d0fe
  Stack type flag    : IPv6(NA)
  User access type   : PPPoE
  User interface     : Eth-Trunk1.200
  User access PeVlan/CeVlan    : 200/-
  User IP address    : 100.85.5.227
  User IPv6 NDRA Prefix: 2804:80D4:1::/64
  User ID            : 5125
  User authen state  : Authened
  User acct state    : Accting
  User author state  : AuthorIdle
  User login time    : 2026-12-14 20:49:50
  Online fail reason : IPv6 user managed flag error
  -------------------------------------------------------------------
<PPPE_HW_VIA01_BDM>"""

COM_PERGUNTA = """  --------------------------------------------
  User name          : brazcandido
  User MAC           : 74fe-ceff-5f7b
  User login time    : 2026-12-14 20:47:22
  User offline time  : 2026-12-14 20:50:23
  User offline reason: Receive LCP terminate request from user after IPCP negotiation.
  --------------------------------------------
  Are you sure to display some information? [Y/N]:"""


class ParserTests(TestCase):

    def test_desconexoes(self):
        r = pppoe.parse_registros(OFFLINE)
        self.assertEqual([x['username'] for x in r], ['brazcandido', 'cristhianosilva'])
        self.assertEqual(r[0]['interface'], 'Eth-Trunk1.2013')
        self.assertEqual(r[0]['vlan'], '2013/-')
        self.assertEqual(r[1]['ipv6_pd'], '2804:80D4:82:2200::/56')
        self.assertEqual(r[1]['offline_em'], '2026-12-14 20:50:23')
        self.assertEqual(r[1]['motivo'], 'PPP with echo fail')

    def test_falha_de_login(self):
        r = pppoe.parse_registros(FALHA)
        self.assertEqual(len(r), 1)
        self.assertEqual((r[0]['interface'], r[0]['motivo']), ('Eth-Trunk1.200', 'IPv6 user managed flag error'))

    def test_saida_vazia(self):
        self.assertEqual(pppoe.parse_registros('<PPPE_HW_VIA01_BDM>'), [])

    def test_motivos_novos_do_ne8000(self):
        self.assertEqual(pppoe.classificar('Receive PADR packet from user while user online'), 'redisca')
        self.assertEqual(pppoe.classificar('DHCPV6 repeat solicit'), 'ipv6')
        self.assertEqual(pppoe.classificar('RADIUS authentication reject'), 'autenticacao')
        # O usuário do IXC no NE8000 (Telnet/SSH) não é cliente.
        self.assertEqual(pppoe.classificar('Client disconnect', 'Telnet'), 'gerencia')
        self.assertEqual(pppoe.classificar('PPP with echo fail', 'PPPoE'), 'perda_link')

    def test_tipo_de_acesso(self):
        self.assertEqual(pppoe.parse_registros(OFFLINE)[0]['tipo_acesso'], 'PPPoE')

    def test_classificacao_dos_motivos_reais(self):
        self.assertEqual(pppoe.classificar('Receive LCP terminate request from user after IPCP negotiation.'),
                         'cliente_encerrou')
        self.assertEqual(pppoe.classificar('PPP with echo fail'), 'perda_link')
        self.assertEqual(pppoe.classificar('IPv6 user managed flag error'), 'ipv6')
        self.assertEqual(pppoe.classificar('motivo novo qualquer'), 'outro')

    def test_janelas_quebram_na_meia_noite(self):
        utc = ZoneInfo('UTC')
        self.assertEqual(
            pppoe.janelas(datetime(2026, 12, 14, 23, 58, tzinfo=utc), datetime(2026, 12, 15, 0, 1, tzinfo=utc), utc),
            [('23:58:00', '23:59:59'), ('00:00:00', '00:01:00')],
        )
        self.assertEqual(
            pppoe.janelas(datetime(2026, 12, 14, 20, 40, tzinfo=utc), datetime(2026, 12, 14, 20, 41, tzinfo=utc), utc),
            [('20:40:00', '20:41:00')],
        )


def verbose(usuario, mac, ip, vlan, inicio, indice):
    """Um usuário do `display access-user time N verbose` (recorte do NE8000 real)."""
    return f"""  -------------------------------------------------------------------
Basic:
  User access index             : {indice}
  State                         : Used
  User name                     : {usuario}
  Domain name                   : via01
  User access interface         : Eth-Trunk1.{vlan}
  User access physical interface: 25GE0/5/22
  User access PeVlan/CeVlan     : {vlan}/-
  User MAC                      : {mac}
  User IP address               : {ip}
  User access type              : PPPoE
  User authentication type      : PPP authentication
  Access start time             : {inicio}

AAA:
  Authen result                 : Success
  Accounting start time         : {inicio}
  Online time (h:min:sec)       : 00:01:52
  Calling-station-id            : 8c:90:2d:05:cc:32

Dslam information :
  Circuit ID                       :-
  Access loop encapsulation        :0x000000
  -------------------------------------------------------------------
"""


CONEXOES = [
    verbose('waldirsantos', '8c90-2d05-cc32', '10.66.1.40', '200', '2026-12-14 20:49:43', 54274),
    verbose('brazcandido', '74fe-ceff-5f7b', '10.66.1.125', '2013', '2026-12-14 20:50:30', 54278),
]

PERGUNTA = "Are you sure to display some information? [Y/N]:"


class ConexaoFalsa:
    """Como o NE8000 da VIA01: recusa `nop` junto com `time` e pergunta [Y/N] entre os
    registros - cada 'y' devolve o próximo bloco."""

    def __init__(self, offline=OFFLINE, falha=FALHA, conexoes=None):
        self.comandos = []
        self.paginas = []
        self.respostas = {'offline-record': self._paginar(offline), 'online-fail-record': self._paginar(falha),
                          'access-user': list(CONEXOES if conexoes is None else conexoes)}

    @staticmethod
    def _paginar(saida):
        blocos = [b for b in saida.split('  --------------------------------------------\n') if 'User name' in b]
        return ['  --------------------------------------------\n' + b.split('<PPPE')[0] for b in blocos]

    def send_command(self, comando, **kwargs):
        self.comandos.append(comando)
        if comando.endswith(' nop'):
            return "                     ^\nError: Too many parameters found at '^' position."
        if comando == 'y':
            pagina = self.paginas.pop(0)
        else:
            chave = next(c for c in self.respostas if c in comando)
            self.paginas = list(self.respostas[chave])
            if not self.paginas:
                return '<PPPE_HW_VIA01_BDM>'
            pagina = self.paginas.pop(0)
        return pagina + (PERGUNTA if self.paginas else '<PPPE_HW_VIA01_BDM>')

    def disconnect(self):
        pass


class ColetaTests(TestCase):

    def setUp(self):
        self.c = Concentrador.objects.create(name='NE8000 Borda', host='10.0.0.9', username='leitura', password='x')
        self.agora = datetime(2026, 12, 14, 20, 52, tzinfo=UTC)

    def test_primeira_coleta_grava_e_classifica(self):
        conexao = ConexaoFalsa(conexoes=[])
        novos, lidos = pppoe.coletar(self.c, self.agora, conexao=conexao)
        self.assertEqual((novos, lidos), (3, 3))
        self.assertIn('display aaa offline-record time 20:37:00 20:52:00', conexao.comandos)
        self.assertNotIn(' nop', ' '.join(conexao.comandos))
        self.assertEqual(conexao.comandos.count('y'), 1)  # 2 desconexões = 1 pergunta [Y/N]
        self.assertIn('display access-user time 960 verbose', conexao.comandos)  # 15 min + 1 min de folga
        e = PppoeEvento.objects.get(username='cristhianosilva')
        self.assertEqual((e.tipo, e.categoria, e.vlan), (PppoeEvento.TIPO_DESCONEXAO, 'perda_link', '209'))
        self.assertEqual(e.ocorrido_em, datetime(2026, 12, 14, 20, 50, 23, tzinfo=UTC))
        falha = PppoeEvento.objects.get(username='simoneferreira')
        self.assertEqual((falha.tipo, falha.categoria), (PppoeEvento.TIPO_FALHA, 'ipv6'))
        self.assertEqual(self.c.ultima_coleta_ate, self.agora)

    def test_janelas_sobrepostas_nao_duplicam(self):
        pppoe.coletar(self.c, self.agora, conexao=ConexaoFalsa())
        novos, lidos = pppoe.coletar(self.c, self.agora + timedelta(minutes=1), conexao=ConexaoFalsa())
        self.assertEqual((novos, lidos), (0, 5))
        self.assertEqual(PppoeEvento.objects.count(), 5)

    def test_conexoes_com_horario_exato(self):
        conexao = ConexaoFalsa()
        pppoe.coletar(self.c, self.agora, conexao=conexao)
        c = PppoeEvento.objects.get(tipo=PppoeEvento.TIPO_CONEXAO, username='waldirsantos')
        self.assertEqual(c.ocorrido_em, datetime(2026, 12, 14, 20, 49, 43, tzinfo=UTC))
        self.assertEqual((c.categoria, c.vlan, c.ip, c.mac, c.tipo_acesso),
                         ('conectou', '200', '10.66.1.40', '8c90-2d05-cc32', 'PPPoE'))
        self.assertEqual(PppoeEvento.objects.filter(tipo=PppoeEvento.TIPO_CONEXAO).count(), 2)
        # A pergunta [Y/N] entre os dois usuários foi respondida.
        self.assertGreaterEqual(conexao.comandos.count('y'), 2)

    def test_comando_de_conexoes_respeita_o_limite_do_ne8000(self):
        fim = self.agora
        self.assertEqual(pppoe.comando_conexoes(fim - timedelta(minutes=6), fim), 'display access-user time 420 verbose')
        self.assertEqual(pppoe.comando_conexoes(fim - timedelta(hours=5), fim), 'display access-user time 7200 verbose')

    def test_mesmo_horario_de_outro_dia_e_descartado(self):
        # `time` só olha a hora: no dia seguinte, os registros de ontem nesse horário também vêm.
        novos, _ = pppoe.coletar(self.c, self.agora + timedelta(days=1), conexao=ConexaoFalsa())
        self.assertEqual(novos, 0)

    def test_pergunta_sem_resposta_nao_e_recusa(self):
        self.assertFalse(pppoe._recusou("Error: Please choose 'YES' or 'NO' first before pressing 'Enter'. [Y/N]:"))
        self.assertTrue(pppoe._recusou("Error: Too many parameters found at '^' position."))

    def test_comando_recusado_vira_erro(self):
        conexao = ConexaoFalsa()
        conexao.send_command = lambda *a, **k: "Error: Unrecognized command found at '^' position."
        with self.assertRaises(pppoe.ErroColeta):
            pppoe.coletar(self.c, self.agora, conexao=conexao)

    def test_task_grava_erro_claro_sem_detalhe_interno(self):
        from netmiko.exceptions import NetmikoAuthenticationException

        with mock.patch.object(pppoe, 'conectar', side_effect=NetmikoAuthenticationException('detalhe interno 10.0.0.9')):
            pppoe.coletar_task(self.c.id)
        self.c.refresh_from_db()
        self.assertIn('autenticação SSH', self.c.ultimo_resultado)
        self.assertNotIn('10.0.0.9', self.c.ultimo_resultado)
        self.assertIsNotNone(self.c.ultima_coleta_em)

        with mock.patch.object(pppoe, 'conectar', side_effect=ValueError('stack trace')):
            pppoe.coletar_task(self.c.id)
        self.c.refresh_from_db()
        self.assertEqual(self.c.ultimo_resultado, 'Erro: Erro interno na coleta: ver o log do rq_worker')

    def test_tick_so_para_coleta_ligada_e_sem_empilhar(self):
        fila = mock.Mock()
        fila.enqueue.return_value.id = 'job-1'
        with mock.patch('django_rq.get_queue', return_value=fila):
            self.assertEqual(pppoe.tick(), 0)
            self.c.coleta_ativa = True
            self.c.save()
            self.assertEqual(pppoe.tick(), 1)
            with mock.patch('olt.auto_update.pending_job_ids', return_value=['job-1']):
                self.assertEqual(pppoe.tick(), 0)
        self.assertEqual(fila.enqueue.call_count, 1)


class EndpointTests(APITestCase):

    def setUp(self):
        self.user = User.objects.create_user('carlos', password='x')
        self.c = Concentrador.objects.create(name='NE8000 Borda', host='10.0.0.9', username='leitura', password='x')
        ClienteFibraIxc.objects.create(mac='', nome='Braz Candido', login='brazcandido')
        base = datetime.now(UTC) - timedelta(minutes=20)
        # brazcandido em loop: sessões de 3 min, 4 vezes.
        for i in range(4):
            PppoeEvento.objects.create(
                concentrador=self.c, tipo='desconexao', username='brazcandido', mac='74fe-ceff-5f7b', ip='10.66.1.58',
                vlan='2013', login_em=base + timedelta(minutes=4 * i), ocorrido_em=base + timedelta(minutes=4 * i + 3),
                motivo='Receive LCP terminate request from user after IPCP negotiation.', categoria='cliente_encerrou')
        PppoeEvento.objects.create(
            concentrador=self.c, tipo='falha', username='simoneferreira', mac='9800-74d4-d0fe', ip='100.85.5.227',
            vlan='200', login_em=base, ocorrido_em=base + timedelta(minutes=19),
            motivo='IPv6 user managed flag error', categoria='ipv6')
        self.client.force_authenticate(self.user)

    def _get(self, nome, **params):
        return self.client.get(reverse(f'api:{nome}'), params).data

    def test_exige_login(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(reverse('api:pppoe_eventos')).status_code, 401)

    def test_lista_em_ordem_cronologica_com_traducao(self):
        d = self._get('pppoe_eventos')
        self.assertEqual(len(d['itens']), 5)
        primeiro = d['itens'][0]
        self.assertEqual((primeiro['cliente'], primeiro['duracao_s'], primeiro['em_loop']), ('Braz Candido', 180, 4))
        self.assertEqual(primeiro['rotulo'], 'Roteador do cliente encerrou')
        self.assertEqual(d['itens'][-1]['gravidade'], 'aviso')

    def test_tail_so_traz_novos(self):
        d = self._get('pppoe_eventos')
        self.assertEqual(self._get('pppoe_eventos', apos_id=d['maior_id'])['itens'], [])
        novo = PppoeEvento.objects.create(concentrador=self.c, tipo='desconexao', username='x', ocorrido_em=datetime.now(UTC),
                                          motivo='PPP with echo fail', categoria='perda_link')
        self.assertEqual([i['id'] for i in self._get('pppoe_eventos', apos_id=d['maior_id'])['itens']], [novo.id])

    def test_pagina_anterior(self):
        d = self._get('pppoe_eventos', limit=2)
        self.assertEqual(len(d['itens']), 2)
        antes = self._get('pppoe_eventos', antes_id=d['menor_id'], limit=10)
        self.assertEqual(len(antes['itens']), 3)

    def test_busca_por_mac_em_outro_formato_e_por_nome(self):
        self.assertEqual({i['username'] for i in self._get('pppoe_eventos', q='98:00:74:d4')['itens']}, {'simoneferreira'})
        self.assertEqual({i['username'] for i in self._get('pppoe_eventos', q='candido')['itens']}, {'brazcandido'})

    def test_filtros(self):
        self.assertEqual(len(self._get('pppoe_eventos', tipo='falha')['itens']), 1)
        self.assertEqual(len(self._get('pppoe_eventos', categoria='cliente_encerrou')['itens']), 4)

    def test_gerencia_escondida_por_padrao(self):
        PppoeEvento.objects.create(concentrador=self.c, tipo='desconexao', username='ixcsoft', ip='172.31.255.5',
                                   tipo_acesso='Telnet', ocorrido_em=datetime.now(UTC),
                                   motivo='Client disconnect', categoria='gerencia')
        self.assertNotIn('ixcsoft', {i['username'] for i in self._get('pppoe_eventos')['itens']})
        self.assertEqual([i['username'] for i in self._get('pppoe_eventos', categoria='gerencia')['itens']], ['ixcsoft'])
        self.assertEqual(self._get('pppoe_resumo', minutos=30)['total'], 5)

    def test_conexoes_no_log_e_fora_do_loop(self):
        agora = datetime.now(UTC)
        for i in range(4):
            PppoeEvento.objects.create(concentrador=self.c, tipo='conexao', username='brazcandido', mac='m', vlan='2013',
                                       login_em=agora - timedelta(minutes=i), ocorrido_em=agora - timedelta(minutes=i),
                                       categoria='conectou')
        conexoes = self._get('pppoe_eventos', tipo='conexao')['itens']
        self.assertEqual(len(conexoes), 4)
        self.assertEqual((conexoes[0]['rotulo'], conexoes[0]['gravidade'], conexoes[0]['em_loop']), ('Conectou', 'ok', 0))
        resumo = self._get('pppoe_resumo', minutos=30)
        self.assertEqual(resumo['conexoes'], 4)
        self.assertEqual([(l['username'], l['tipo']) for l in resumo['em_loop']], [('brazcandido', 'desconexao')])

    def test_falhas_repetidas_contam_como_loop(self):
        agora = datetime.now(UTC)
        for i in range(5):
            PppoeEvento.objects.create(concentrador=self.c, tipo='falha', username='anamaria', mac='m', vlan='2014',
                                       login_em=agora - timedelta(seconds=20 * i), ocorrido_em=agora - timedelta(seconds=20 * i),
                                       motivo='RADIUS authentication reject', categoria='autenticacao')
        loop = {(l['username'], l['tipo']): l['quedas'] for l in self._get('pppoe_resumo', minutos=30)['em_loop']}
        self.assertEqual(loop[('anamaria', 'falha')], 5)
        falha = [i for i in self._get('pppoe_eventos', tipo='falha')['itens'] if i['username'] == 'anamaria'][0]
        self.assertEqual(falha['em_loop'], 5)

    def test_resumo(self):
        d = self._get('pppoe_resumo', minutos=30)
        self.assertEqual((d['total'], d['falhas'], d['desconexoes']), (5, 1, 4))
        self.assertEqual(d['em_loop'], [{'username': 'brazcandido', 'tipo': 'desconexao', 'cliente': 'Braz Candido', 'quedas': 4}])
        self.assertEqual(d['por_categoria'][0]['categoria'], 'cliente_encerrou')


class PeriodoDaColetaTests(TestCase):

    def test_respeita_1_2_e_5_minutos(self):
        c = Concentrador.objects.create(name='NE', host='h', username='u', password='x', coleta_ativa=True,
                                        intervalo_minutos=2)
        agora = datetime(2026, 12, 15, 13, 0, tzinfo=UTC)
        fila = mock.Mock()
        fila.enqueue.return_value.id = ''
        with mock.patch('django_rq.get_queue', return_value=fila):
            c.ultima_coleta_em = agora - timedelta(minutes=1)
            c.save()
            self.assertEqual(pppoe.tick(agora), 0)          # 1 min < 2 min
            c.ultima_coleta_em = agora - timedelta(minutes=2)
            c.save()
            self.assertEqual(pppoe.tick(agora), 1)
            c.refresh_from_db()
            c.intervalo_minutos, c.ultima_coleta_em = 5, agora - timedelta(minutes=3)
            c.save()
            self.assertEqual(pppoe.tick(agora), 0)
            c.coleta_ativa, c.ultima_coleta_em = False, None
            c.save()
            self.assertEqual(pppoe.tick(agora), 0)          # desligada


class AnaliseTests(APITestCase):
    """Segunda análise dos reincidentes: IXC, sinal, eventos da ONU e padrão das quedas."""

    def setUp(self):
        from olt.models import ONU, OntEvent, Olt

        self.user = User.objects.create_user('carlos', password='x')
        self.client.force_authenticate(self.user)
        self.c = Concentrador.objects.create(name='NE', host='h', username='u', password='x')
        self.olt = Olt.objects.create(name='OLT Borda da Mata', host='10.0.0.1', username='u', password='p')
        self.onu = ONU.objects.create(olt=self.olt, pon='1/1/1/12', position=5, serial='ALCLB1', mac='m',
                                      oper_state='up', desc1='', desc2='', ont_rx_sig=-20.5)
        self.cliente = ClienteFibraIxc.objects.create(mac='ALCLB1', nome='Braz Candido', login='brazcandido',
                                                      vinculado=True, status_contrato='A', status_internet='A')
        self.agora = datetime.now(UTC)
        self.OntEvent = OntEvent
        # Por padrão o IXC "não responde": estes testes cobrem o fallback pela última sincronização.
        # O IXC ao vivo está em IxcAoVivoTests.
        patcher = mock.patch('olt.ixc_situacao.situacao_login', side_effect=RuntimeError('IXC fora'))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _quedas(self, n, categoria='cliente_encerrou', motivo='Receive LCP terminate request from user after IPCP negotiation.',
                duracao_s=204, tipo='desconexao', login='brazcandido'):
        for i in range(n):
            fim = self.agora - timedelta(minutes=3.5 * i)
            PppoeEvento.objects.create(concentrador=self.c, tipo=tipo, username=login, mac='74fe-ceff-5f7b',
                                       ip=f'10.66.1.{i}', vlan='2013', login_em=fim - timedelta(seconds=duracao_s),
                                       ocorrido_em=fim, motivo=motivo, categoria=categoria)

    def _analise(self, login='brazcandido'):
        return self.client.get(reverse('api:pppoe_cliente', kwargs={'login': login})).data

    def test_roteador_em_loop_com_ixc_e_sinal_ok(self):
        self._quedas(8)
        a = self._analise()
        self.assertTrue(a['reincidente'])
        self.assertEqual(a['conclusao'], 'Roteador reconectando sozinho')
        self.assertIn('3m24s', a['achados'][0]['detalhe'])
        self.assertIn('Sinal bom: -20.50 dBm', [x['titulo'] for x in a['achados']])
        self.assertEqual((a['onu']['pon'], a['onu']['position']), ('1/1/1/12', 5))
        self.assertEqual(a['cliente']['nome'], 'Braz Candido')

    def test_bloqueio_no_ixc_vem_primeiro(self):
        self.cliente.status_internet = 'FA'
        self.cliente.save()
        self._quedas(6)
        a = self._analise()
        self.assertEqual(a['achados'][0]['nivel'], 'critico')
        self.assertEqual(a['conclusao'], 'Bloqueado no IXC: Financeiro em atraso')

    def test_sinal_critico(self):
        self.onu.ont_rx_sig = -30.1
        self.onu.save()
        self._quedas(6, categoria='perda_link', motivo='PPP with echo fail')
        self.assertEqual(self._analise()['conclusao'], 'Sinal crítico: -30.10 dBm')

    def test_los_e_dying_gasp_da_onu(self):
        for tipo in (self.OntEvent.TYPE_LOS, self.OntEvent.TYPE_LOS, self.OntEvent.TYPE_DYING_GASP):
            self.OntEvent.objects.create(olt=self.olt, pon='1/1/1/12', position=5, serial='ALCLB1',
                                         event_type=tipo, alarm_type='x', occurred_at=self.agora - timedelta(minutes=2))
        self._quedas(6, categoria='perda_link', motivo='PPP with echo fail')
        a = self._analise()
        titulos = [x['titulo'] for x in a['achados']]
        self.assertEqual(a['conclusao'], 'A ONU perdeu o sinal óptico 2×')
        self.assertIn('A ONU desligou por falta de energia 1×', titulos)
        self.assertEqual(a['onu']['eventos'], {'los': 2, 'dying_gasp': 1})

    def test_perda_de_contato_sem_queda_da_onu(self):
        self._quedas(6, categoria='perda_link', motivo='PPP with echo fail')
        self.assertEqual(self._analise()['conclusao'], 'Perda de contato sem queda da ONU')

    def test_login_fora_do_ixc(self):
        self._quedas(6, login='desconhecido')
        a = self._analise('desconhecido')
        self.assertIsNone(a['onu'])
        self.assertEqual(a['achados'][0]['titulo'], 'Login não encontrado nos clientes fibra do IXC')

    def test_falhas_de_login_repetidas(self):
        self._quedas(7, tipo='falha', categoria='autenticacao', motivo='RADIUS authentication reject')
        a = self._analise()
        self.assertTrue(a['reincidente'])
        self.assertEqual(a['conclusao'], 'Login recusado pelo RADIUS 7×')

    def test_lista_de_reincidentes_so_acima_de_5(self):
        self._quedas(6)
        self._quedas(5, login='outro')
        d = self.client.get(reverse('api:pppoe_reincidentes')).data
        self.assertEqual([i['login'] for i in d['itens']], ['brazcandido'])
        self.assertEqual(d['itens'][0]['conclusao'], 'Roteador reconectando sozinho')


CACHES_TESTE = {
    'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'padrao'},
    'throttle': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'pppoe'},
}


def ixc_responde(ativo='S', status='A', status_internet='A', existe=True):
    """_ixc_buscar falso: radusuarios (login) e cliente_contrato (contrato)."""
    def buscar(recurso, campo, valor):
        if recurso == 'radusuarios':
            return [{'id': '4296', 'login': valor, 'ativo': ativo, 'id_contrato': '4412', 'senha': 'x'}] if existe else []
        if recurso == 'cliente_contrato':
            return [{'id': '4412', 'status': status, 'status_internet': status_internet}]
        return []
    return mock.patch('olt.ixc_situacao._ixc_buscar', side_effect=buscar)


@override_settings(CACHES=CACHES_TESTE)
class IxcAoVivoTests(APITestCase):
    """O IXC consultado na hora pelo login manda na conclusão - mesmo com a cópia local dizendo 'ativo'."""

    def setUp(self):
        from django.core.cache import caches
        from olt.models import ONU, Olt

        caches['throttle'].clear()
        self.user = User.objects.create_user('carlos', password='x')
        self.client.force_authenticate(self.user)
        self.c = Concentrador.objects.create(name='NE', host='h', username='u', password='x')
        self.olt = Olt.objects.create(name='OLT Borda da Mata', host='10.0.0.1', username='u', password='p')
        self.onu = ONU.objects.create(olt=self.olt, pon='1/1/1/12', position=5, serial='TPLGCEFF5F78', mac='m',
                                      oper_state='up', desc1='', desc2='', ont_rx_sig=-20.5)
        # Cópia local DESATUALIZADA: ainda ativo.
        ClienteFibraIxc.objects.create(mac='TPLGCEFF5F78', nome='Braz Candido', login='brazcandido',
                                       vinculado=True, status_contrato='A', status_internet='A')
        agora = datetime.now(UTC)
        for i in range(9):  # sessões de 3m24s, o roteador encerrando (o caso real)
            fim = agora - timedelta(minutes=3.4 * i)
            PppoeEvento.objects.create(concentrador=self.c, tipo='desconexao', username='brazcandido', mac='74fe-ceff-5f7b',
                                       ip='10.66.1.150', vlan='2013', login_em=fim - timedelta(seconds=204), ocorrido_em=fim,
                                       motivo='Receive LCP terminate request from user after IPCP negotiation.',
                                       categoria='cliente_encerrou')

    def _analise(self):
        return self.client.get(reverse('api:pppoe_cliente', kwargs={'login': 'brazcandido'})).data

    def test_bloqueio_no_ixc_explica_o_loop(self):
        with ixc_responde(status_internet='FA'):
            a = self._analise()
        self.assertEqual(a['conclusao'], 'Bloqueado no IXC: Financeiro em atraso')
        self.assertIn('consequência do bloqueio', a['achados'][0]['detalhe'])
        # Com o bloqueio explicando, não sugere "roteador reconectando sozinho".
        self.assertNotIn('Roteador reconectando sozinho', [x['titulo'] for x in a['achados']])
        self.assertEqual(a['cliente']['situacao'], 'Financeiro em atraso')

    def test_login_desativado(self):
        with ixc_responde(ativo='N'):
            self.assertEqual(self._analise()['conclusao'], 'IXC: Login desativado no IXC')

    def test_login_inexistente(self):
        with ixc_responde(existe=False):
            self.assertEqual(self._analise()['conclusao'], 'IXC: Login não existe no IXC')

    def test_ativo_no_ixc_segue_para_o_roteador(self):
        with ixc_responde():
            a = self._analise()
        self.assertEqual(a['conclusao'], 'Roteador reconectando sozinho')
        self.assertTrue(any(x['titulo'] == 'IXC: contrato e internet ativos' and 'Consultado no IXC' in x['detalhe']
                            for x in a['achados']))

    def test_ixc_fora_usa_a_sincronizacao_e_avisa(self):
        with mock.patch('olt.ixc_situacao._ixc_buscar', side_effect=OSError('timeout')):
            a = self._analise()
        titulos = [x['titulo'] for x in a['achados']]
        self.assertIn('O IXC não respondeu agora', titulos)
        self.assertIn('IXC: contrato e internet ativos', titulos)

    def test_cache_e_consultar_agora(self):
        with ixc_responde() as buscar:
            self._analise()
            self._analise()
            self.assertEqual(buscar.call_count, 2)  # 1 login + 1 contrato; a 2ª análise veio do cache
        with ixc_responde(status_internet='CM'):
            self.assertEqual(self._analise()['conclusao'], 'Roteador reconectando sozinho')  # ainda o cache
            r = self.client.post(reverse('api:pppoe_consultar_ixc', kwargs={'login': 'brazcandido'}))
        self.assertEqual(r.data['conclusao'], 'Bloqueado no IXC: Bloqueio manual')

    def test_ler_sinal_exige_operador_e_nao_depende_de_ip_interno(self):
        url = reverse('api:pppoe_ler_sinal', kwargs={'login': 'brazcandido'})
        with mock.patch('olt.onu_atualizar_views._da_olt', return_value=(self.onu, ['Status lido da OLT'])) as da_olt, \
                mock.patch('olt.utils.olt_connector') as conector, ixc_responde():
            conector.return_value.optica_da_onu.return_value = (-19.8, 2.1)
            self.assertEqual(self.client.post(url).status_code, 403)
            da_olt.assert_not_called()
            self.user.user_permissions.add(Permission.objects.get(codename='operar_olt'))
            self.user = User.objects.get(pk=self.user.pk)
            self.client.force_authenticate(self.user)
            # IP liberado na lista de IPs, mas externo (acesso pelo subdomínio).
            with mock.patch('isp.middleware.IPWhitelistMiddleware.is_ip_allowed', return_value=True):
                r = self.client.post(url, REMOTE_ADDR='200.200.200.200')
                # O endpoint antigo, com @frontend_only, recusa esse mesmo acesso - era o erro da tela.
                antigo = self.client.post(reverse('api:onu_atualizar', kwargs={'pk': self.onu.pk}), {'fonte': 'ixc'},
                                          REMOTE_ADDR='200.200.200.200')
        self.assertEqual(antigo.status_code, 403)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['mensagens'], ['Status lido da OLT', 'Sinal na ONU agora: -19.8 dBm (TX 2.1 dBm).'])
        conector.return_value.optica_da_onu.assert_called_once_with('1/1/1/12', 5)
        self.assertEqual(r.data['analise']['onu']['serial'], 'TPLGCEFF5F78')

    def test_ler_sinal_sem_onu(self):
        self.user.user_permissions.add(Permission.objects.get(codename='operar_olt'))
        self.client.force_authenticate(User.objects.get(pk=self.user.pk))
        r = self.client.post(reverse('api:pppoe_ler_sinal', kwargs={'login': 'ninguem'}))
        self.assertEqual(r.status_code, 404)


class HorarioDoSinalTests(APITestCase):
    """A análise mostra quando cada sinal foi lido (pedido em 16/12/2026)."""

    def setUp(self):
        from olt.models import ONU, OntSnapshot, Olt

        self.client.force_authenticate(User.objects.create_user('carlos', password='x'))
        self.olt = Olt.objects.create(name='OLT Borda da Mata', host='10.0.0.1', username='u', password='p')
        self.agora = datetime.now(UTC)
        self.onu = ONU.objects.create(olt=self.olt, pon='1/1/2/10', position=2, serial='TPLG0D738E58', mac='m',
                                      oper_state='up', desc1='', desc2='', ont_rx_sig=-25.23, olt_rx_sig=-22.5,
                                      sinal_lido_em=self.agora - timedelta(hours=5))
        OntSnapshot.objects.create(olt=self.olt, taken_at=self.agora - timedelta(minutes=12), pon='1/1/2/10',
                                   position=2, serial='TPLG0D738E58', olt_rx_sig=-22.5)
        ClienteFibraIxc.objects.create(mac='TPLG0D738E58', nome='Borda Lar Ltda', login='bordalida', vinculado=True,
                                       status_contrato='A', status_internet='A')
        p = mock.patch('olt.ixc_situacao.situacao_login', side_effect=RuntimeError('IXC fora'))
        p.start()
        self.addCleanup(p.stop)

    def _analise(self):
        return self.client.get(reverse('api:pppoe_cliente', kwargs={'login': 'bordalida'})).data

    def test_horario_das_duas_leituras(self):
        a = self._analise()
        self.assertEqual(datetime.fromisoformat(a['onu']['sinal_onu_lido_em']), self.onu.sinal_lido_em)
        self.assertEqual(datetime.fromisoformat(a['onu']['sinal_olt_lido_em']), self.agora - timedelta(minutes=12))

    def test_leitura_antiga_avisa(self):
        sinal = next(x for x in self._analise()['achados'] if x['titulo'].startswith('Sinal bom'))
        self.assertIn('(há 5 h)', sinal['detalhe'])
        self.assertIn('Leitura antiga', sinal['detalhe'])

    def test_leitura_recente_nao_avisa(self):
        self.onu.sinal_lido_em = self.agora - timedelta(minutes=3)
        self.onu.save()
        sinal = next(x for x in self._analise()['achados'] if x['titulo'].startswith('Sinal bom'))
        self.assertIn('(há 3 min)', sinal['detalhe'])
        self.assertNotIn('Leitura antiga', sinal['detalhe'])


class OpticaDeUmaOnuTests(TestCase):

    def test_le_grava_e_marca_o_horario(self):
        from olt.models import ONU, Olt
        from olt.utils import olt_connector

        olt = Olt.objects.create(name='OLT', host='10.0.0.1', username='u', password='p')
        ONU.objects.create(olt=olt, pon='1/1/2/10', position=2, serial='S', mac='m', oper_state='up',
                           desc1='', desc2='', ont_rx_sig=-25.0)
        conexao = mock.Mock()
        conexao.send_command.return_value = (
            "ont-idx            rx-signal-level  tx-signal-level  ont-voltage  olt-rx-sig-level\n"
            "1/1/2/10/2         -19.870          2.150            3280         -21.4\n")
        rx, tx = olt_connector(olt).optica_da_onu('1/1/2/10', 2, net_connect=conexao)
        self.assertEqual((rx, tx), (-19.87, 2.15))
        conexao.send_command.assert_called_once_with('show equipment ont optics 1/1/2/10/2', read_timeout=40)
        onu = ONU.objects.get()
        self.assertEqual(onu.ont_rx_sig, -19.87)
        self.assertIsNotNone(onu.sinal_lido_em)


class OnuOfflineTests(APITestCase):

    def test_onu_offline_vira_a_causa_principal(self):
        from olt.models import ONU, Olt

        self.client.force_authenticate(User.objects.create_user('carlos', password='x'))
        olt = Olt.objects.create(name='OLT Borda da Mata', host='10.0.0.1', username='u', password='p')
        ONU.objects.create(olt=olt, pon='1/1/2/10', position=2, serial='TPLG0D738E58', mac='', oper_state='down',
                           desc1='', desc2='', ont_rx_sig=None)
        ClienteFibraIxc.objects.create(mac='TPLG0D738E58', nome='Borda Lar Ltda', login='bordalida', vinculado=True,
                                       status_contrato='A', status_internet='A')
        with mock.patch('olt.ixc_situacao.situacao_login', side_effect=RuntimeError('IXC fora')):
            a = self.client.get(reverse('api:pppoe_cliente', kwargs={'login': 'bordalida'})).data
        self.assertEqual(a['conclusao'], 'ONU offline agora')
        self.assertIn('acabou de ser reiniciada', a['achados'][0]['detalhe'])
