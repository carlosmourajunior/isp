import { useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { useToast } from '@/lib/toast'
import { motivoDoErro } from '@/hooks/useOnuActions'

export interface AlvoReset {
  olt_id: number
  pon: string
  position: number
}

export interface ResultadoReset extends AlvoReset {
  serial: string
  ok: boolean
  erro?: string
  /** A OLT não confirmou a tempo: o reset pode ter sido aplicado. */
  sem_confirmacao?: boolean
}

export interface StatusResetLote {
  job_id: string
  status: string
  total: number
  feitas: number
  ok: number
  erros: number
  resultados: ResultadoReset[]
  erro_job: string | null
}

interface RespostaInicio {
  job_id: string
  total: number
  ignoradas: { motivo: string }[]
}

const FINAIS = new Set(['finished', 'failed', 'stopped', 'canceled'])

export const chaveReset = (a: { olt_id: number | null; pon: string; position: number | null }) =>
  `${a.olt_id}-${a.pon}-${a.position}`

/** Reset de várias ONUs: enfileira no backend (POST) e acompanha o job até terminar (GET a cada 2s). */
export function useResetLote() {
  const toast = useToast()
  const [jobId, setJobId] = useState<string | null>(null)

  const iniciar = useMutation({
    mutationFn: async (onus: AlvoReset[]) =>
      (await api.post<RespostaInicio>('/olt/onus/reset-lote/', { onus })).data,
    onSuccess: (d) => {
      setJobId(d.job_id)
      if (d.ignoradas.length > 0) {
        toast.error(`${d.ignoradas.length} ONU(s) ignorada(s)`, 'Não estão mais cadastradas na OLT indicada.')
      }
    },
    onError: (err) => toast.error('Erro ao enviar o reset em lote', motivoDoErro(err)),
  })

  const status = useQuery({
    queryKey: ['reset-lote', jobId],
    enabled: jobId !== null,
    queryFn: async () => (await api.get<StatusResetLote>(`/olt/onus/reset-lote/${jobId}/`)).data,
    refetchInterval: (q) => (q.state.data && FINAIS.has(q.state.data.status) ? false : 2000),
  })

  const dados = status.data
  return {
    iniciar,
    status: dados,
    emAndamento: iniciar.isPending || (jobId !== null && !(dados && FINAIS.has(dados.status))),
    concluido: !!dados && FINAIS.has(dados.status),
    limpar: () => setJobId(null),
  }
}
