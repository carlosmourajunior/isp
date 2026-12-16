"""
Reset de ONUs em lote (olt/reset_lote.py + endpoints em olt/desconexoes_views.py).
A fila RQ e o SSH são simulados - nada aqui fala com uma OLT de verdade.
"""
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import Permission, User
from django.test import TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from olt import reset_lote
from olt.models import ONU, Olt


def _onu(olt, pon, position, serial):
    return ONU.objects.create(olt=olt, pon=pon, position=position, serial=serial, mac='m',
                              oper_state='down', desc1='', desc2='')


class Base:
    def criar_dados(self):
        self.borda = Olt.objects.create(name='OLT Borda da Mata', host='10.0.0.1', username='u', password='p')
        self.ouro = Olt.objects.create(name='OLT Ouro Fino', host='10.0.0.2', username='u', password='p')
        # Mesma PON/posição nas duas OLTs: o lote tem que respeitar a OLT de cada item.
        _onu(self.borda, '1/1/1/12', 5, 'BORDA5')
        _onu(self.borda, '1/1/1/12', 6, 'BORDA6')
        _onu(self.ouro, '1/1/1/12', 5, 'OURO5')


class ValidarTests(Base, TestCase):

    def setUp(self):
        self.criar_dados()

    def test_resolve_a_onu_da_olt_certa(self):
        alvos, ignoradas = reset_lote.validar([{'olt_id': self.ouro.id, 'pon': '1/1/1/12', 'position': 5}])
        self.assertEqual([a['serial'] for a in alvos], ['OURO5'])
        self.assertEqual(ignoradas, [])

    def test_onu_de_outra_olt_e_ignorada(self):
        alvos, ignoradas = reset_lote.validar([{'olt_id': self.ouro.id, 'pon': '1/1/1/12', 'position': 6}])
        self.assertEqual(alvos, [])
        self.assertEqual(ignoradas[0]['motivo'], 'ONU não cadastrada nessa OLT')

    def test_pon_com_texto_extra_nao_vira_comando(self):
        alvos, ignoradas = reset_lote.validar([
            {'olt_id': self.borda.id, 'pon': '1/1/1/12 ; admin software-mngt shub reboot', 'position': 5},
        ])
        self.assertEqual(alvos, [])
        self.assertEqual(ignoradas[0]['motivo'], 'PON inválida')

    def test_duplicadas_contam_uma_vez(self):
        item = {'olt_id': self.borda.id, 'pon': '1/1/1/12', 'position': 5}
        alvos, _ = reset_lote.validar([item, dict(item)])
        self.assertEqual(len(alvos), 1)

    def test_formato_invalido(self):
        with self.assertRaises(ValueError):
            reset_lote.validar([])
        with self.assertRaises(ValueError):
            reset_lote.validar('x')
        _, ignoradas = reset_lote.validar([{'pon': '1/1/1/12'}])
        self.assertEqual(ignoradas[0]['motivo'], 'formato inválido')

    def test_limite_por_lote(self):
        with self.assertRaises(ValueError):
            reset_lote.validar([{'olt_id': 1, 'pon': '1/1/1/1', 'position': i} for i in range(reset_lote.MAX_ONUS + 1)])


class TaskTests(Base, TestCase):

    def setUp(self):
        self.criar_dados()
        self.alvos, _ = reset_lote.validar([
            {'olt_id': self.borda.id, 'pon': '1/1/1/12', 'position': 5},
            {'olt_id': self.borda.id, 'pon': '1/1/1/12', 'position': 6},
            {'olt_id': self.ouro.id, 'pon': '1/1/1/12', 'position': 5},
        ])

    def _rodar(self, send_command):
        conexoes = {}

        def conector(olt):
            c = MagicMock()
            conexao = MagicMock()
            conexao.is_alive.return_value = True
            conexao.send_command.side_effect = send_command
            c.connect.return_value = conexao
            conexoes[olt.name] = (c, conexao)
            return c

        with patch('olt.utils.olt_connector', side_effect=conector), \
                patch.object(reset_lote.rq, 'get_current_job', return_value=None):
            resultados = reset_lote.reset_lote_task(self.alvos, user='carlos')
        return resultados, conexoes

    def test_uma_sessao_por_olt_e_comando_certo(self):
        resultados, conexoes = self._rodar(lambda cmd, **kwargs: '')
        self.assertTrue(all(r['ok'] for r in resultados))
        c, conexao = conexoes['OLT Borda da Mata']
        c.connect.assert_called_once()
        self.assertEqual(
            [call.args[0] for call in conexao.send_command.call_args_list],
            ['admin equipment ont interface 1/1/1/12/5 reboot with-active-image', 'exit all',
             'admin equipment ont interface 1/1/1/12/6 reboot with-active-image', 'exit all'],
        )
        # Alarmes desligados na sessão antes do reset (eles embaralhavam o prompt).
        conexao.send_command_timing.assert_called_once_with('environment inhibit-alarms', read_timeout=10)
        # Prompt aceito em qualquer contexto do ISAM, com tempo de sobra.
        self.assertEqual(conexao.send_command.call_args_list[0].kwargs,
                         {'expect_string': reset_lote.PROMPT_RE, 'read_timeout': 30})
        c.disconnect.assert_called_once_with(conexao)
        conexoes['OLT Ouro Fino'][0].connect.assert_called_once()

    def test_erro_da_cli_marca_a_onu_como_falha(self):
        def cmd(c, **kwargs):
            return 'Error : instance does not exist' if c.endswith('/6 reboot with-active-image') else ''
        resultados, _ = self._rodar(cmd)
        por_serial = {r['serial']: r for r in resultados}
        self.assertTrue(por_serial['BORDA5']['ok'])
        self.assertFalse(por_serial['BORDA6']['ok'])
        self.assertIn('instance does not exist', por_serial['BORDA6']['erro'])

    def test_olt_sem_confirmar_a_tempo(self):
        from netmiko.exceptions import ReadTimeout

        def cmd(c, **kwargs):
            if c.endswith('/5 reboot with-active-image'):
                raise ReadTimeout("Pattern not detected: 'typ:isadmin>\\#' in output.")
            return ''
        resultados, conexoes = self._rodar(cmd)
        por_serial = {r['serial']: r for r in resultados}
        self.assertFalse(por_serial['BORDA5']['ok'])
        self.assertTrue(por_serial['BORDA5']['sem_confirmacao'])
        self.assertIn('pode ter sido aplicado', por_serial['BORDA5']['erro'])
        self.assertTrue(por_serial['BORDA6']['ok'])
        # Abriu outra sessão depois do timeout.
        self.assertEqual(conexoes['OLT Borda da Mata'][0].connect.call_count, 2)

    def test_falha_de_ssh_numa_onu_nao_para_o_lote(self):
        chamadas = {'n': 0}

        def cmd(c, **kwargs):
            if c == 'exit all':
                return ''
            chamadas['n'] += 1
            if chamadas['n'] == 1:
                raise OSError('socket fechado')
            return ''
        resultados, conexoes = self._rodar(cmd)
        self.assertEqual([r['ok'] for r in resultados], [False, True, True])
        # Reconecta depois da falha.
        self.assertEqual(conexoes['OLT Borda da Mata'][0].connect.call_count, 2)


class EndpointTests(Base, APITestCase):

    def setUp(self):
        self.criar_dados()
        self.operador = User.objects.create_user('operador', password='x')
        self.operador.user_permissions.add(Permission.objects.get(codename='operar_olt'))
        self.comum = User.objects.create_user('comum', password='x')
        self.url = reverse('api:reset_onus_lote')
        self.corpo = {'onus': [
            {'olt_id': self.borda.id, 'pon': '1/1/1/12', 'position': 5},
            {'olt_id': self.ouro.id, 'pon': '1/1/1/12', 'position': 9},
        ]}

    def test_exige_login(self):
        self.assertEqual(self.client.post(self.url, self.corpo, format='json').status_code,
                         status.HTTP_401_UNAUTHORIZED)

    def test_usuario_sem_permissao_recebe_403(self):
        self.client.force_authenticate(self.comum)
        with patch('olt.desconexoes_views.get_queue') as fila:
            resposta = self.client.post(self.url, self.corpo, format='json')
        self.assertEqual(resposta.status_code, status.HTTP_403_FORBIDDEN)
        fila.assert_not_called()

    def test_operador_enfileira_e_recebe_job(self):
        self.client.force_authenticate(self.operador)
        with patch('olt.desconexoes_views.get_queue') as fila:
            fila.return_value.enqueue.return_value.id = 'job-1'
            resposta = self.client.post(self.url, self.corpo, format='json')
        self.assertEqual(resposta.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(resposta.data['job_id'], 'job-1')
        self.assertEqual(resposta.data['total'], 1)
        self.assertEqual(len(resposta.data['ignoradas']), 1)
        alvos = fila.return_value.enqueue.call_args.args[1]
        self.assertEqual([a['serial'] for a in alvos], ['BORDA5'])

    def test_nada_valido_e_400(self):
        self.client.force_authenticate(self.operador)
        with patch('olt.desconexoes_views.get_queue') as fila:
            resposta = self.client.post(self.url, {'onus': [{'olt_id': self.ouro.id, 'pon': '1/1/9/9', 'position': 1}]},
                                        format='json')
        self.assertEqual(resposta.status_code, status.HTTP_400_BAD_REQUEST)
        fila.assert_not_called()

    def test_status_do_job(self):
        self.client.force_authenticate(self.operador)
        job = MagicMock()
        job.id = 'job-1'
        job.func_name = 'olt.reset_lote.reset_lote_task'
        job.get_status.return_value = 'started'
        job.exc_info = None
        job.meta = {'total': 2, 'feitas': 1, 'resultados': [
            {'olt_id': self.borda.id, 'pon': '1/1/1/12', 'position': 5, 'serial': 'BORDA5', 'ok': True}]}
        with patch('olt.desconexoes_views.Job.fetch', return_value=job), patch('olt.desconexoes_views.get_queue'):
            resposta = self.client.get(reverse('api:reset_onus_lote_status', kwargs={'job_id': 'job-1'}))
        self.assertEqual(resposta.status_code, status.HTTP_200_OK)
        self.assertEqual((resposta.data['status'], resposta.data['feitas'], resposta.data['ok']), ('started', 1, 1))

    def test_status_nao_mostra_outros_jobs(self):
        self.client.force_authenticate(self.operador)
        job = MagicMock(func_name='olt.tasks.update_onus_task')
        with patch('olt.desconexoes_views.Job.fetch', return_value=job), patch('olt.desconexoes_views.get_queue'):
            resposta = self.client.get(reverse('api:reset_onus_lote_status', kwargs={'job_id': 'x'}))
        self.assertEqual(resposta.status_code, status.HTTP_404_NOT_FOUND)
