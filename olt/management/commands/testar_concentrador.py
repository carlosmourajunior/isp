"""
Testa a coleta PPPoE de um concentrador sem gravar nada: conecta por SSH, lê os últimos
N minutos de conexões, desconexões e falhas de login e mostra como cada uma seria interpretada.

    python manage.py testar_concentrador "NE8000 Borda" --minutos 30
    python manage.py testar_concentrador "NE8000 Borda" --bruto   # mostra também a saída crua do NE8000
"""
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from olt import pppoe
from olt.models import Concentrador

TZ = ZoneInfo('America/Sao_Paulo')


class Command(BaseCommand):
    help = 'Lê conexões, desconexões e falhas PPPoE recentes do concentrador e mostra a interpretação (não grava)'

    def add_arguments(self, parser):
        parser.add_argument('nome', help='Nome do concentrador no admin')
        parser.add_argument('--minutos', type=int, default=30)
        parser.add_argument('--bruto', action='store_true', help='Mostra a saída crua dos comandos')

    def handle(self, *args, **opts):
        concentrador = Concentrador.objects.filter(name=opts['nome']).first()
        if not concentrador:
            nomes = ', '.join(Concentrador.objects.values_list('name', flat=True)) or 'nenhum cadastrado'
            raise CommandError(f"Concentrador não encontrado. Cadastrados: {nomes}")

        agora = timezone.now()
        # Cópia em memória com a janela pedida, sem mexer no "coletado até" do cadastro.
        concentrador.ultima_coleta_ate = agora - timedelta(minutes=opts['minutos']) + timedelta(seconds=pppoe.SOBREPOSICAO_S)
        tz = ZoneInfo(concentrador.fuso_horario or 'UTC')
        self.stdout.write(f"Conectando em {concentrador.host} como {concentrador.username}...")
        conexao = pppoe.conectar(concentrador)
        try:
            self.stdout.write(f"Prompt: {conexao.find_prompt()}")
            if opts['bruto']:
                inicio, fim = pppoe.calcular_janela(concentrador, agora)
                for ini, f in pppoe.janelas(inicio, fim, tz):
                    for base in ('display aaa offline-record', 'display aaa online-fail-record'):
                        comando = pppoe.comando(base, ini, f)
                        self.stdout.write(self.style.MIGRATE_HEADING(f"\n>>> {comando}"))
                        self.stdout.write(pppoe.executar(conexao, comando)[:5000])
                comando = pppoe.comando_conexoes(inicio, fim)
                self.stdout.write(self.style.MIGRATE_HEADING(f"\n>>> {comando}"))
                self.stdout.write(pppoe.executar(conexao, comando)[:5000])
            eventos, _ = pppoe.coletar(concentrador, agora, salvar=False, conexao=conexao)
        finally:
            conexao.disconnect()

        self.stdout.write(self.style.MIGRATE_HEADING(f"\n{len(eventos)} evento(s) nos últimos {opts['minutos']} min:"))
        for e in sorted(eventos, key=lambda e: e.ocorrido_em):
            d = pppoe.descricao_categoria(e.categoria)
            linha = (f"{e.ocorrido_em.astimezone(TZ):%d/%m %H:%M:%S}  {e.tipo:<10}  {e.username:<22} "
                     f"{e.ip:<15}  vlan {e.vlan:<5}  {d['rotulo']}  <- {e.motivo}")
            estilo = {'critico': self.style.ERROR, 'erro': self.style.ERROR, 'aviso': self.style.WARNING}.get(d['gravidade'])
            self.stdout.write(estilo(linha) if estilo else linha)
        motivos_novos = {e.motivo for e in eventos if e.categoria == 'outro'}
        if motivos_novos:
            self.stdout.write(self.style.WARNING("\nMotivos ainda não mapeados (mande para incluir na tradução):"))
            for m in sorted(motivos_novos):
                self.stdout.write(f"  - {m}")
