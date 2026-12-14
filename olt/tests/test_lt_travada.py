"""
Testes do detector de LT travada (olt/lt_travada.py). Os eventos imitam a queda de energia
de 13/12/2026 na OLT Borda da Mata: as duas LTs recebem dying gasp, a LT2 volta em ~2 min e
a LT1 fica muda até o reboot manual. O envio ao Telegram é simulado.
"""
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from olt import lt_travada
from olt.models import LtTravadaConfig, Olt, OntEvent


class LtTravadaTests(TestCase):

    def setUp(self):
        self.olt = Olt.objects.create(name='OLT Borda da Mata', host='10.0.0.1', username='u', password='p')
        self.t0 = timezone.now() - timedelta(hours=1)  # início da queda de energia
        patcher = mock.patch.object(lt_travada, 'alertar', return_value=True)
        self.alertar = patcher.start()
        self.addCleanup(patcher.stop)

    def _ligar(self, **limites):
        config = LtTravadaConfig.load()
        config.enabled = True
        for campo, valor in limites.items():
            setattr(config, campo, valor)
        config.save()
        return config

    def _dg(self, lt, n, minuto, clear=False, olt=None):
        for i in range(n):
            OntEvent.objects.create(
                olt=olt or self.olt, pon=f'1/1/{lt}/{i % 16 + 1}', position=i,
                event_type=OntEvent.TYPE_DYING_GASP, is_clear=clear,
                occurred_at=self.t0 + timedelta(minutes=minuto, seconds=i % 50),
            )

    def _queda_de_energia(self):
        """LT1 e LT2 caem no minuto 0; só a LT2 volta (minuto 2)."""
        self._dg(1, 80, 0)
        self._dg(2, 110, 0)
        self._dg(2, 100, 2, clear=True)

    def test_desligado_nao_avalia(self):
        self._queda_de_energia()
        self.assertEqual(lt_travada.tick(self.t0 + timedelta(minutes=6)), 'disabled')
        self.alertar.assert_not_called()

    def test_lt_que_nao_volta_gera_alerta(self):
        self._ligar()
        self._queda_de_energia()
        self.assertEqual(lt_travada.tick(self.t0 + timedelta(minutes=6)), 'alerta')
        self.alertar.assert_called_once()
        texto = self.alertar.call_args.args[0]
        self.assertIn('OLT Borda da Mata: LT1', texto)
        self.assertIn('0 de 80', texto)
        self.assertEqual(self.alertar.call_args.kwargs['chave'], f'lt_travada:{self.olt.id}:1')
        config = LtTravadaConfig.load()
        self.assertIn('LT1', config.last_result)
        self.assertIn('LT1', config.last_alert_summary)

    def test_espera_antes_de_julgar(self):
        self._ligar(espera_minutos=4)
        self._queda_de_energia()
        self.assertEqual(lt_travada.tick(self.t0 + timedelta(minutes=3)), 'ok')
        self.alertar.assert_not_called()

    def test_energia_ainda_fora_nao_alerta(self):
        """Nenhuma LT voltou: é falta de energia, não placa travada."""
        self._ligar()
        self._dg(1, 80, 0)
        self._dg(2, 110, 0)
        self.assertEqual(lt_travada.tick(self.t0 + timedelta(minutes=10)), 'ok')
        self.alertar.assert_not_called()

    def test_todas_voltaram_nao_alerta(self):
        self._ligar()
        self._queda_de_energia()
        self._dg(1, 75, 3, clear=True)
        self.assertEqual(lt_travada.tick(self.t0 + timedelta(minutes=6)), 'ok')
        self.alertar.assert_not_called()

    def test_poucos_dying_gasps_nao_e_queda_de_energia(self):
        self._ligar(min_dg_olt=50)
        self._dg(1, 20, 0)
        self._dg(2, 25, 0)
        self._dg(2, 25, 2, clear=True)
        self.assertEqual(lt_travada.tick(self.t0 + timedelta(minutes=6)), 'ok')

    def test_eventos_fora_da_janela_sao_ignorados(self):
        self._ligar(janela_minutos=20)
        self._queda_de_energia()
        self.assertEqual(lt_travada.tick(self.t0 + timedelta(minutes=40)), 'ok')

    def test_outra_olt_nao_serve_de_comparacao(self):
        """A LT2 que voltou é de outra OLT: a OLT da LT1 não tem com quem comparar."""
        self._ligar()
        outra = Olt.objects.create(name='OLT Ouro Fino', host='10.0.0.2', username='u', password='p')
        self._dg(1, 80, 0)
        self._dg(2, 110, 0, olt=outra)
        self._dg(2, 100, 2, clear=True, olt=outra)
        self.assertEqual(lt_travada.tick(self.t0 + timedelta(minutes=6)), 'ok')

    def test_comando_mostra_sem_enviar(self):
        self._queda_de_energia()  # detector desligado: o comando usa os limites mesmo assim
        saida = StringIO()
        call_command('verificar_lt_travada', '--agora', (self.t0 + timedelta(minutes=6)).isoformat(), stdout=saida)
        self.assertIn('LT1 possivelmente TRAVADA', saida.getvalue())
        self.alertar.assert_not_called()


class LtDoPonTests(TestCase):

    def test_formatos(self):
        self.assertEqual(lt_travada.lt_do_pon('1/1/2/11'), '2')
        self.assertEqual(lt_travada.lt_do_pon(''), '')
        self.assertEqual(lt_travada.lt_do_pon('1/1/2'), '')
