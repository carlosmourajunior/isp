"""
Processo do bot de comandos do Telegram (container `telegram_bot`). Ver olt/telegram_bot.py.

Long polling: pergunta ao Telegram por mensagens novas (getUpdates com espera de até 25s).
Só conexão de saída - não precisa de webhook, domínio nem porta aberta. Desligado no admin,
o processo continua vivo (mandando sinal) mas não lê nada.
"""
import logging
import os
import signal
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from olt import telegram_bot
from olt.models import TelegramBotConfig

logger = logging.getLogger(__name__)

ESPERA_TELEGRAM_S = 25
ESPERA_DESLIGADO_S = 30
ESPERA_ERRO_S = 10


class Command(BaseCommand):
    help = 'Bot de comandos do Telegram (liga/desliga em Admin > Bot do Telegram)'

    def handle(self, *args, **options):
        stopping = {'flag': False}

        def _stop(signum, frame):
            stopping['flag'] = True

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

        if not (os.getenv('TELEGRAM_BOT_TOKEN') and os.getenv('TELEGRAM_CHAT_ID')):
            self.stdout.write("TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID ausentes no .env - bot parado")
        self.stdout.write("Bot do Telegram iniciado - liga/desliga em Admin > Bot do Telegram")

        ultimo_estado = None
        while not stopping['flag']:
            close_old_connections()
            config = TelegramBotConfig.load()
            config.heartbeat_at = timezone.now()
            config.save(update_fields=['heartbeat_at'])

            ativo = config.enabled and bool(os.getenv('TELEGRAM_BOT_TOKEN') and os.getenv('TELEGRAM_CHAT_ID'))
            if ativo != ultimo_estado:
                self.stdout.write(f"bot do telegram: {'ligado' if ativo else 'desligado'}")
                ultimo_estado = ativo
            if not ativo:
                self._dormir(ESPERA_DESLIGADO_S, stopping)
                continue

            updates = telegram_bot.api(
                'getUpdates', http_timeout=ESPERA_TELEGRAM_S + 10,
                offset=config.ultimo_update_id + 1, timeout=ESPERA_TELEGRAM_S,
                allowed_updates=['message', 'callback_query'],
            )
            if updates is None:
                self._dormir(ESPERA_ERRO_S, stopping)
                continue

            for update in updates:
                try:
                    telegram_bot.tratar_update(update)
                except Exception as e:
                    logger.error(f"Bot do Telegram: falha no update {update.get('update_id')}: {e}")
                # Avança mesmo com erro: um update quebrado não pode travar o bot em loop.
                config.ultimo_update_id = update['update_id']
                config.save(update_fields=['ultimo_update_id'])

        self.stdout.write("Bot do Telegram finalizado")

    @staticmethod
    def _dormir(segundos, stopping):
        for _ in range(segundos):
            if stopping['flag']:
                break
            time.sleep(1)
