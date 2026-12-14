"""
Análise de desconexões (tela "Desconexões"):
    GET /api/desconexoes/recorrentes/?olt=&janela=14&min_dias=10
    GET /api/desconexoes/offline-ativos/?olt=&dias_offline=5&incluir_sem_contrato=0
    GET /api/desconexoes/massivas/?olt=&horas=48&janela_min=5&min_onus=20
    POST /api/olt/onus/reset-lote/          reset de várias ONUs (ver olt/reset_lote.py)
    GET  /api/olt/onus/reset-lote/<job_id>/
"""
import logging

from django_rq import get_queue
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rq.exceptions import NoSuchJobError
from rq.job import Job

from . import reset_lote
from .security import get_client_ip, olt_operator_required

from .desconexoes import (
    DIAS_OFFLINE_PADRAO, HORAS_MASSIVA_PADRAO, JANELA_MASSIVA_PADRAO, JANELA_PADRAO, MIN_DIAS_PADRAO,
    MIN_ONUS_MASSIVA_PADRAO, massivas, offline_ativos, recorrentes,
)

audit_logger = logging.getLogger('olt.user_activity')


def _int(request, nome, padrao, minimo, maximo):
    try:
        valor = int(request.GET.get(nome, padrao))
    except (TypeError, ValueError):
        return padrao
    return max(minimo, min(maximo, valor))


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def desconexoes_recorrentes(request):
    janela = _int(request, 'janela', JANELA_PADRAO, 3, 30)
    min_dias = _int(request, 'min_dias', MIN_DIAS_PADRAO, 2, janela)
    return Response(recorrentes(request.GET.get('olt') or None, janela, min_dias))


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def desconexoes_offline_ativos(request):
    dias = _int(request, 'dias_offline', DIAS_OFFLINE_PADRAO, 1, 365)
    sem_contrato = request.GET.get('incluir_sem_contrato') in ('1', 'true', 'True')
    return Response(offline_ativos(request.GET.get('olt') or None, dias, sem_contrato))


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def desconexoes_massivas(request):
    horas = _int(request, 'horas', HORAS_MASSIVA_PADRAO, 1, 24 * 30)
    janela = _int(request, 'janela_min', JANELA_MASSIVA_PADRAO, 1, 60)
    min_onus = _int(request, 'min_onus', MIN_ONUS_MASSIVA_PADRAO, 3, 5000)
    return Response(massivas(request.GET.get('olt') or None, horas, janela, min_onus))


# --- Reset em lote (olt/reset_lote.py) -------------------------------------------------------------

@api_view(['POST'])
@permission_classes([IsAuthenticated])
@olt_operator_required
def reset_onus_lote(request):
    """POST /api/olt/onus/reset-lote/ {"onus": [{"olt_id", "pon", "position"}]} -> 202 {job_id}."""
    try:
        alvos, ignoradas = reset_lote.validar(request.data.get('onus'))
    except ValueError as e:
        return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
    if not alvos:
        return Response({'error': 'Nenhuma ONU válida para reiniciar.', 'ignoradas': ignoradas},
                        status=status.HTTP_400_BAD_REQUEST)

    user = request.user.username
    job = get_queue('default').enqueue(reset_lote.reset_lote_task, alvos, user=user, job_timeout=1800)
    audit_logger.info(
        f"AUDIT: acao=reiniciar_onu_lote_pedido total={len(alvos)} ignoradas={len(ignoradas)} job={job.id} "
        f"user={user} user_id={request.user.pk} ip={get_client_ip(request)}"
    )
    return Response({'job_id': job.id, 'total': len(alvos), 'ignoradas': ignoradas},
                    status=status.HTTP_202_ACCEPTED)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
@olt_operator_required
def reset_onus_lote_status(request, job_id):
    """GET /api/olt/onus/reset-lote/<job_id>/ -> progresso e resultado de cada ONU."""
    try:
        job = Job.fetch(job_id, connection=get_queue('default').connection)
    except NoSuchJobError:
        return Response({'error': 'Job não encontrado (expirado?)'}, status=status.HTTP_404_NOT_FOUND)
    if job.func_name != 'olt.reset_lote.reset_lote_task':
        return Response({'error': 'Job não encontrado'}, status=status.HTTP_404_NOT_FOUND)
    return Response(reset_lote.status_do_job(job))
