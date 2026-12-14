"""
Roda o detector de LT travada (olt/lt_travada.py) uma vez, só mostrando o resultado -
não envia alerta nem grava nada. Usa os limites do admin, mesmo com o detector desligado.

Serve para calibrar os limites contra um evento passado:

    python manage.py verificar_lt_travada --agora "2026-12-13 08:03-03"
"""
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from olt.lt_travada import avaliar, contar_por_lt, texto_alerta
from olt.models import LtTravadaConfig, Olt


class Command(BaseCommand):
    help = 'Mostra o que o detector de LT travada veria num instante (sem enviar alerta)'

    def add_arguments(self, parser):
        parser.add_argument('--agora', help='Instante a simular, ex.: "2026-12-13 08:03-03" (padrão: agora)')

    def handle(self, *args, **options):
        agora = timezone.now()
        if options.get('agora'):
            agora = parse_datetime(options['agora'])
            if agora is None:
                raise CommandError('Data inválida. Use, por exemplo: "2026-12-13 08:03-03"')
            if timezone.is_naive(agora):
                agora = timezone.make_aware(agora)

        config = LtTravadaConfig.load()
        self.stdout.write(f"Detector {'ligado' if config.enabled else 'desligado'} no admin - "
                          f"janela {config.janela_minutos} min até {timezone.localtime(agora):%d/%m %H:%M}")

        inicio = agora - timedelta(minutes=config.janela_minutos)
        nomes = dict(Olt.objects.values_list('id', 'name'))
        for olt_id, lts in sorted(contar_por_lt(inicio, agora).items()):
            for lt, c in sorted(lts.items()):
                self.stdout.write(f"  {nomes.get(olt_id, olt_id)} LT{lt}: dying gasp {c['up']}, voltaram {c['cl']}")

        travadas = avaliar(config, agora)
        if not travadas:
            self.stdout.write(self.style.SUCCESS("Nenhuma LT travada"))
        for t in travadas:
            self.stdout.write(self.style.WARNING(texto_alerta(t)))
