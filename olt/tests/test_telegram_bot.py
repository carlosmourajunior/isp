"""
Testes do bot de comandos do Telegram (olt/telegram_bot.py). A API do Telegram, a fila RQ e
o SSH são simulados - o foco é quem pode comandar e o fluxo pedir -> confirmar -> enfileirar.
"""
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import Group, Permission, User
from django.core.cache import caches
from django.test import TestCase, override_settings
from django.utils import timezone

from olt import lt_travada, telegram_bot
from olt.models import LtTravadaConfig, Olt, OntEvent, TelegramBotConfig, TelegramUsuario

CACHES_TESTE = {
    'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'padrao'},
    'throttle': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'tg'},
}
CHAT = -1001
ENV = {'TELEGRAM_BOT_TOKEN': 't', 'TELEGRAM_CHAT_ID': str(CHAT)}
CARLOS_TG = 111
OUTRO_TG = 222


def _permissao():
    return Permission.objects.get(content_type__app_label='olt', codename=TelegramBotConfig.PERMISSAO)


@override_settings(CACHES=CACHES_TESTE)
@mock.patch.dict('os.environ', ENV)
class TelegramBotTests(TestCase):

    def setUp(self):
        caches['throttle'].clear()
        self.olt = Olt.objects.create(name='OLT Borda da Mata', host='10.0.0.1', username='u', password='p')
        self.carlos = User.objects.create_user('carlos', password='x')
        self.carlos.user_permissions.add(_permissao())
        TelegramUsuario.objects.create(user=self.carlos, telegram_user_id=CARLOS_TG)
        config = TelegramBotConfig.load()
        config.enabled = True
        config.comandos_olt = True
        config.save()

        api = mock.patch.object(telegram_bot, 'api', return_value={})
        self.api = api.start()
        self.addCleanup(api.stop)
        fila = mock.patch.object(telegram_bot.django_rq, 'get_queue')
        self.fila = fila.start().return_value
        self.addCleanup(fila.stop)

    # --- helpers ---

    def _clique(self, dados, de=CARLOS_TG, chat=CHAT):
        telegram_bot.tratar_update({'update_id': 1, 'callback_query': {
            'id': 'cb', 'data': dados, 'from': {'id': de, 'username': f'u{de}'},
            'message': {'message_id': 10, 'chat': {'id': chat}},
        }})

    def _texto(self, texto, de=CARLOS_TG, chat=CHAT, idade_s=0):
        telegram_bot.tratar_update({'update_id': 1, 'message': {
            'message_id': 5, 'text': texto, 'chat': {'id': chat}, 'from': {'id': de, 'username': f'u{de}'},
            'date': int(timezone.now().timestamp()) - idade_s,
        }})

    def _enviados(self):
        return [c.kwargs.get('text', '') for c in self.api.call_args_list if c.args[0] == 'sendMessage']

    def _popup(self):
        return [c.kwargs.get('text', '') for c in self.api.call_args_list if c.args[0] == 'answerCallbackQuery'][-1]

    def _token_confirmacao(self):
        teclado = [c.kwargs['reply_markup'] for c in self.api.call_args_list
                   if c.args[0] == 'sendMessage' and 'reply_markup' in c.kwargs][-1]
        return teclado['inline_keyboard'][0][0]['callback_data'][3:]

    # --- autorização ---

    def test_autorizado_com_permissao_explicita(self):
        self.assertEqual(telegram_bot.usuario_autorizado(CARLOS_TG), self.carlos)

    def test_superuser_sem_permissao_explicita_nao_comanda(self):
        chefe = User.objects.create_superuser('chefe', password='x')
        TelegramUsuario.objects.create(user=chefe, telegram_user_id=OUTRO_TG)
        self.assertIsNone(telegram_bot.usuario_autorizado(OUTRO_TG))

    def test_permissao_por_grupo_vale(self):
        grupo = Group.objects.create(name='Telegram')
        grupo.permissions.add(_permissao())
        outro = User.objects.create_user('outro', password='x')
        outro.groups.add(grupo)
        TelegramUsuario.objects.create(user=outro, telegram_user_id=OUTRO_TG)
        self.assertEqual(telegram_bot.usuario_autorizado(OUTRO_TG), outro)

    def test_usuario_inativo_nao_comanda(self):
        self.carlos.is_active = False
        self.carlos.save()
        self.assertIsNone(telegram_bot.usuario_autorizado(CARLOS_TG))

    def test_nao_vinculado_e_negado_no_botao(self):
        self._clique('v', de=OUTRO_TG)
        self.assertEqual(self._enviados(), [])
        self.assertIn('Sem permissão', self._popup())

    def test_outro_chat_e_ignorado(self):
        self._clique('v', chat=999)
        self.assertEqual(self._enviados(), [])
        self._texto('/meuid', chat=999)
        self.assertEqual(self._enviados(), [])

    # --- comandos de texto ---

    def test_meuid_responde_para_qualquer_um_no_grupo(self):
        self._texto('/meuid@via01bot', de=OUTRO_TG)
        self.assertIn(str(OUTRO_TG), self._enviados()[0])
        self.assertIn('sem permissão', self._enviados()[0])

    def test_verificar_exige_permissao(self):
        self._texto('/verificar', de=OUTRO_TG)
        self.assertIn('Sem permissão', self._enviados()[0])

    def test_verificar_sem_lt_travada(self):
        self._texto('/verificar')
        self.assertIn('nenhuma LT travada', self._enviados()[0])

    def test_comando_antigo_e_ignorado(self):
        self._texto('/verificar', idade_s=3600)
        self.assertEqual(self._enviados(), [])

    # --- fluxo do teste da placa ---

    def test_pedir_confirmar_e_enfileirar(self):
        self._clique(f't:{self.olt.id}:1')
        self.assertIn('Testar a LT1 da OLT Borda da Mata', self._enviados()[-1])
        self.fila.enqueue.assert_not_called()  # sem confirmação nada roda

        self._clique(f'ok:{self._token_confirmacao()}')
        self.fila.enqueue.assert_called_once()
        kwargs = self.fila.enqueue.call_args.kwargs
        self.assertEqual((kwargs['olt_id'], kwargs['lt']), (self.olt.id, '1'))
        self.assertIn('enfileirado', self._enviados()[-1])

    def test_confirmacao_e_de_uso_unico(self):
        self._clique(f't:{self.olt.id}:1')
        token = self._token_confirmacao()
        self._clique(f'ok:{token}')
        self._clique(f'ok:{token}')
        self.fila.enqueue.assert_called_once()

    def test_so_quem_pediu_confirma(self):
        grupo = Group.objects.create(name='Telegram')
        grupo.permissions.add(_permissao())
        outro = User.objects.create_user('outro', password='x')
        outro.groups.add(grupo)
        TelegramUsuario.objects.create(user=outro, telegram_user_id=OUTRO_TG)

        self._clique(f't:{self.olt.id}:1')
        self._clique(f'ok:{self._token_confirmacao()}', de=OUTRO_TG)
        self.fila.enqueue.assert_not_called()
        self.assertIn('Só quem pediu', self._popup())

    def test_cancelar(self):
        self._clique(f't:{self.olt.id}:1')
        token = self._token_confirmacao()
        self._clique(f'no:{token}')
        self._clique(f'ok:{token}')
        self.fila.enqueue.assert_not_called()

    def test_comandos_olt_desligado_no_admin_bloqueia(self):
        config = TelegramBotConfig.load()
        config.comandos_olt = False
        config.save()
        self._clique(f't:{self.olt.id}:1')
        self._clique(f'ok:{self._token_confirmacao()}')
        self.fila.enqueue.assert_not_called()
        self.assertIn('desligados no admin', self._enviados()[-1])

    def test_intervalo_minimo_por_placa(self):
        for _ in range(2):
            self._clique(f't:{self.olt.id}:1')
            self._clique(f'ok:{self._token_confirmacao()}')
        self.fila.enqueue.assert_called_once()

    # --- task (SSH simulado) ---

    def test_task_manda_saida_da_olt(self):
        conexao = mock.Mock()
        conexao.send_command.return_value = 'lt:1/1/1  fglt-b  yes  enabled'
        with mock.patch('olt.utils.olt_connector') as conector:
            conector.return_value.connect.return_value = conexao
            self.assertEqual(telegram_bot.teste_placa_task(self.olt.id, '1', CHAT, 10, 'carlos'), 'ok')
        conexao.send_command.assert_called_once_with('show equipment slot lt:1/1/1')
        conector.return_value.disconnect.assert_called_once_with(conexao)
        self.assertIn('fglt-b', self._enviados()[-1])

    def test_task_avisa_falha_de_ssh(self):
        with mock.patch('olt.utils.olt_connector') as conector:
            conector.return_value.connect.side_effect = Exception('timeout')
            self.assertEqual(telegram_bot.teste_placa_task(self.olt.id, '1', CHAT), 'erro')
        self.assertIn('falhou', self._enviados()[-1])

    # --- botões no alerta ---

    def test_alerta_de_lt_travada_leva_botoes(self):
        lt_cfg = LtTravadaConfig.load()
        lt_cfg.enabled = True
        lt_cfg.save()
        t0 = timezone.now() - timedelta(minutes=6)
        for lt, n, clear in (('1', 80, False), ('2', 110, False), ('2', 100, True)):
            for i in range(n):
                OntEvent.objects.create(olt=self.olt, pon=f'1/1/{lt}/{i % 16 + 1}', position=i,
                                        event_type=OntEvent.TYPE_DYING_GASP, is_clear=clear,
                                        occurred_at=t0 + timedelta(minutes=2 if clear else 0))
        with mock.patch.object(lt_travada, 'alertar', return_value=True) as alertar:
            lt_travada.tick()
        self.assertEqual(alertar.call_args.kwargs['botoes'],
                         [[('🔄 Verificar de novo', 'v'), ('🧪 Testar LT1', f't:{self.olt.id}:1')]])

    def test_bot_desligado_alerta_sem_botoes(self):
        config = TelegramBotConfig.load()
        config.enabled = False
        config.save()
        self.assertIsNone(telegram_bot.botoes_alerta_lt(self.olt.id, '1'))


@override_settings(CACHES=CACHES_TESTE)
@mock.patch.dict('os.environ', ENV)
class TesteSimuladoTests(TestCase):
    """/teste: alerta simulado com os mesmos botões do real."""

    def setUp(self):
        caches['throttle'].clear()
        self.borda = Olt.objects.create(name='OLT Borda da Mata', host='10.0.0.1', username='u', password='p')
        self.ouro = Olt.objects.create(name='OLT Ouro Fino', host='10.0.0.2', username='u', password='p')
        carlos = User.objects.create_user('carlos', password='x')
        carlos.user_permissions.add(_permissao())
        TelegramUsuario.objects.create(user=carlos, telegram_user_id=CARLOS_TG)
        api = mock.patch.object(telegram_bot, 'api', return_value={})
        self.api = api.start()
        self.addCleanup(api.stop)

    def _enviar(self, texto, de=CARLOS_TG):
        telegram_bot.tratar_update({'update_id': 1, 'message': {
            'message_id': 5, 'text': texto, 'chat': {'id': CHAT}, 'from': {'id': de},
            'date': int(timezone.now().timestamp()),
        }})
        return self.api.call_args.kwargs

    def test_padrao_lt1_na_primeira_olt(self):
        enviado = self._enviar('/teste')
        self.assertIn('SIMULAÇÃO', enviado['text'])
        self.assertIn('OLT Borda da Mata: LT1', enviado['text'])
        botoes = enviado['reply_markup']['inline_keyboard'][0]
        self.assertEqual([b['callback_data'] for b in botoes], ['v', f't:{self.borda.id}:1'])

    def test_escolhe_lt_e_olt_pelo_nome(self):
        enviado = self._enviar('/teste@via01bot 2 ouro')
        self.assertIn('OLT Ouro Fino: LT2', enviado['text'])
        self.assertEqual(enviado['reply_markup']['inline_keyboard'][0][1]['callback_data'], f't:{self.ouro.id}:2')

    def test_olt_inexistente(self):
        enviado = self._enviar('/teste 1 Inconfidentes')
        self.assertIn('OLT não encontrada', enviado['text'])
        self.assertNotIn('reply_markup', enviado)

    def test_lt_invalida(self):
        self.assertIn('Uso:', self._enviar('/teste abc')['text'])

    def test_exige_permissao(self):
        enviado = self._enviar('/teste', de=OUTRO_TG)
        self.assertIn('Sem permissão', enviado['text'])
