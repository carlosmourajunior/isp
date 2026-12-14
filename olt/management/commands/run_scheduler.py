"""
Processo único da atualização automática (container `scheduler`).

A cada minuto relê a configuração do admin (Atualização automática) e, se
estiver ligada e o intervalo tiver passado, enfileira a atualização
completa de todas as OLTs ativas. Ver olt/auto_update.py. Uma vez por dia
também apaga dados antigos (olt/retencao.py). A cada minuto também roda o
detector de LT travada (olt/lt_travada.py) e enfileira a coleta PPPoE do
NE8000 (olt/pppoe.py), cada um ligado/desligado à parte no admin.
"""
import logging
import signal
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from olt import lt_travada, pppoe
from olt.auto_update import tick
from olt.retencao import limpar_dados_antigos

logger = logging.getLogger(__name__)

TICK_SECONDS = 60
LIMPEZA_INTERVALO_S = 24 * 3600


class Command(BaseCommand):
    help = 'Executa a atualização automática das OLTs (configurada no admin)'

    def handle(self, *args, **options):
        stopping = {'flag': False}

        def _stop(signum, frame):
            stopping['flag'] = True

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

        self.stdout.write("Scheduler iniciado - liga/desliga e intervalo em Admin > Atualização automática")
        last_result = None
        last_lt_result = None
        # Limpeza de retenção 1x por dia (e na subida do processo) - roda mesmo
        # com a atualização automática desligada, porque o syslog grava sempre.
        ultima_limpeza = None
        while not stopping['flag']:
            close_old_connections()
            if ultima_limpeza is None or time.monotonic() - ultima_limpeza >= LIMPEZA_INTERVALO_S:
                try:
                    for descricao, dias, n in limpar_dados_antigos():
                        if n:
                            self.stdout.write(f"limpeza: {descricao} (>{dias} dias): {n} apagados")
                except Exception as e:
                    logger.error(f"Scheduler: falha na limpeza de dados antigos: {e}")
                ultima_limpeza = time.monotonic()
            try:
                result = tick()
                if result != last_result or result == 'enqueued':
                    self.stdout.write(f"scheduler: {result}")
                last_result = result
            except Exception as e:
                logger.error(f"Scheduler: falha na verificação: {e}")
            # Independente da atualização automática: só lê o syslog já gravado.
            try:
                lt_result = lt_travada.tick()
                if lt_result != last_lt_result:
                    self.stdout.write(f"detector de LT travada: {lt_result}")
                last_lt_result = lt_result
            except Exception as e:
                logger.error(f"Scheduler: falha no detector de LT travada: {e}")
            # Coleta PPPoE do NE8000: só enfileira (o SSH roda no rq_worker).
            try:
                pppoe.tick()
            except Exception as e:
                logger.error(f"Scheduler: falha ao enfileirar a coleta PPPoE: {e}")

            # Dorme até a próxima verificação, mas sai rápido num SIGTERM (deploy).
            for _ in range(TICK_SECONDS):
                if stopping['flag']:
                    break
                time.sleep(1)

        self.stdout.write("Scheduler finalizado")
