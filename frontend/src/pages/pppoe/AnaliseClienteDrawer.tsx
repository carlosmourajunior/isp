import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { RefreshCw, RotateCw, Search, X } from 'lucide-react'
import { api } from '@/lib/api'
import { cn } from '@/lib/utils'
import { useToast } from '@/lib/toast'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { Button } from '@/components/ui/button'
import { motivoDoErro } from '@/hooks/useOnuActions'
import { useResetLote } from '@/hooks/useResetLote'
import type { AnaliseCliente, NivelAchado } from '@/types/pppoe'

// Segunda análise de um login PPPoE (olt/pppoe_analise.py) com as ações do técnico:
// ler o sinal na OLT agora, atualizar do IXC agora e reiniciar a ONU.
const COR: Record<NivelAchado, string> = {
  critico: 'border-red-500/50 bg-red-500/10 text-red-700 dark:text-red-300',
  aviso: 'border-amber-500/50 bg-amber-500/10 text-amber-800 dark:text-amber-300',
  info: 'border-border bg-muted/40 text-foreground',
  ok: 'border-emerald-500/40 bg-emerald-500/5 text-emerald-700 dark:text-emerald-300',
}

const ICONE: Record<NivelAchado, string> = { critico: '⛔', aviso: '⚠️', info: 'ℹ️', ok: '✅' }

function sessao(s: number | null) {
  if (s == null) return '-'
  return s < 3600 ? `${Math.floor(s / 60)}m${String(s % 60).padStart(2, '0')}s` : `${Math.floor(s / 3600)}h`
}

export function AnaliseClienteDrawer({
  login,
  onClose,
  onFiltrar,
}: {
  login: string
  onClose: () => void
  onFiltrar: (login: string) => void
}) {
  const toast = useToast()
  const qc = useQueryClient()
  const [confirmarReset, setConfirmarReset] = useState(false)
  const lote = useResetLote()

  const analise = useQuery({
    queryKey: ['pppoe-cliente', login],
    queryFn: async () => (await api.get<AnaliseCliente>(`/pppoe/cliente/${encodeURIComponent(login)}/`)).data,
  })
  const a = analise.data

  const atualizar = useMutation({
    mutationFn: async (fonte: 'olt' | 'ixc') =>
      (await api.post<{ mensagens: string[] }>(`/onus/${a?.onu?.id}/atualizar/`, { fonte })).data,
    onSuccess: (d, fonte) => {
      toast.success(fonte === 'olt' ? 'Sinal lido na OLT' : 'Dados atualizados do IXC', d.mensagens.join(' '))
      qc.invalidateQueries({ queryKey: ['pppoe-cliente', login] })
    },
    onError: (err) => toast.error('Não foi possível atualizar', motivoDoErro(err)),
  })

  const resultadoReset = lote.status?.resultados[0]

  return (
    <div className="fixed inset-0 z-[80] flex justify-end">
      <div className="absolute inset-0 bg-black/40" onClick={onClose} />
      <aside className="relative flex h-full w-full max-w-xl flex-col overflow-y-auto border-l border-border bg-background p-5 shadow-xl">
        <div className="mb-4 flex items-start justify-between gap-3">
          <div>
            <p className="text-xs uppercase tracking-wide text-muted-foreground">Análise do login</p>
            <h2 className="font-data text-lg font-semibold">{login}</h2>
            {a?.cliente && (
              <p className="text-sm text-muted-foreground">
                {a.cliente.nome} · contrato {a.cliente.id_contrato || '-'} · {a.cliente.situacao}
              </p>
            )}
          </div>
          <button onClick={onClose} className="rounded p-1 hover:bg-accent" aria-label="Fechar">
            <X className="size-5" />
          </button>
        </div>

        {analise.isLoading && <p className="text-sm text-muted-foreground">Analisando…</p>}
        {analise.isError && <p className="text-sm text-destructive">Não foi possível carregar a análise.</p>}

        {a && (
          <div className="flex flex-col gap-4 text-sm">
            <div>
              <p className="text-xs text-muted-foreground">
                Últimos {a.minutos} min: {a.quedas.desconexoes} quedas · {a.quedas.conexoes} conexões ·{' '}
                {a.quedas.falhas} falhas de login · sessão típica {sessao(a.quedas.sessao_mediana_s)}
                {a.reincidente && <span className="ml-1 font-medium text-amber-600">(reincidente)</span>}
              </p>
              <p className="mt-1 text-base font-semibold">Provável causa: {a.conclusao}</p>
            </div>

            <ul className="flex flex-col gap-2">
              {a.achados.map((x, i) => (
                <li key={i} className={cn('rounded-md border px-3 py-2', COR[x.nivel])}>
                  <p className="font-medium">
                    {ICONE[x.nivel]} {x.titulo}
                  </p>
                  {x.detalhe && <p className="mt-0.5 text-xs opacity-90">{x.detalhe}</p>}
                </li>
              ))}
            </ul>

            {a.quedas.por_motivo.length > 0 && (
              <div className="flex flex-wrap gap-1.5 text-xs">
                {a.quedas.por_motivo.map((m) => (
                  <span key={m.categoria} className="rounded-full border border-border px-2 py-0.5">
                    {m.rotulo} <span className="font-data">{m.quantidade}</span>
                  </span>
                ))}
              </div>
            )}

            {a.onu ? (
              <div className="rounded-md border border-border p-3">
                <p className="mb-1 font-medium">ONU</p>
                <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
                  <dt className="text-muted-foreground">OLT</dt>
                  <dd>{a.onu.olt}</dd>
                  <dt className="text-muted-foreground">PON / posição</dt>
                  <dd className="font-data">
                    {a.onu.pon}/{a.onu.position}
                  </dd>
                  <dt className="text-muted-foreground">Serial</dt>
                  <dd className="font-data">{a.onu.serial}</dd>
                  <dt className="text-muted-foreground">Estado</dt>
                  <dd>{a.onu.estado}</dd>
                  <dt className="text-muted-foreground">Sinal na ONU / na OLT</dt>
                  <dd className="font-data">
                    {a.onu.sinal_onu ?? '-'} / {a.onu.sinal_olt ?? '-'} dBm
                  </dd>
                  <dt className="text-muted-foreground">Na janela</dt>
                  <dd>
                    {a.onu.eventos.los} LOS · {a.onu.eventos.dying_gasp} dying gasp
                  </dd>
                </dl>
              </div>
            ) : (
              <p className="text-xs text-muted-foreground">Sem ONU vinculada: as ações na OLT ficam indisponíveis.</p>
            )}

            {lote.status && (
              <p
                className={cn(
                  'rounded-md border px-3 py-2 text-xs',
                  resultadoReset?.ok === false ? 'border-red-500/50 text-destructive' : 'border-border',
                )}
              >
                {!lote.concluido
                  ? 'Reiniciando a ONU…'
                  : resultadoReset?.ok
                    ? 'Reset enviado à OLT. A ONU volta em cerca de 1–2 min.'
                    : `O reset falhou: ${resultadoReset?.erro ?? lote.status.erro_job ?? 'erro'}`}
              </p>
            )}

            <div className="flex flex-wrap gap-2 border-t border-border pt-4">
              <Button
                size="sm"
                variant="outline"
                disabled={!a.onu || atualizar.isPending}
                onClick={() => atualizar.mutate('olt')}
                title="Lê agora na OLT o sinal e o estado desta ONU"
              >
                <RefreshCw className="size-4" /> Ler sinal na OLT
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={!a.onu || atualizar.isPending}
                onClick={() => atualizar.mutate('ixc')}
                title="Busca agora no IXC a situação do contrato e da internet"
              >
                <RefreshCw className="size-4" /> Atualizar do IXC
              </Button>
              <Button
                size="sm"
                disabled={!a.onu?.olt_id || lote.emAndamento}
                onClick={() => setConfirmarReset(true)}
              >
                <RotateCw className="size-4" /> Reiniciar ONU
              </Button>
              <Button size="sm" variant="ghost" onClick={() => onFiltrar(login)}>
                <Search className="size-4" /> Ver no log
              </Button>
            </div>
          </div>
        )}
      </aside>

      <ConfirmDialog
        open={confirmarReset}
        title={`Reiniciar a ONU de ${login}?`}
        description={
          a?.onu
            ? `${a.onu.olt} · PON ${a.onu.pon}/${a.onu.position} · ${a.onu.serial}. O cliente fica sem conexão por 1–2 minutos.`
            : ''
        }
        confirmLabel="Reiniciar"
        isLoading={lote.iniciar.isPending}
        onCancel={() => setConfirmarReset(false)}
        onConfirm={() => {
          if (!a?.onu?.olt_id) return
          lote.iniciar.mutate([{ olt_id: a.onu.olt_id, pon: a.onu.pon, position: a.onu.position }], {
            onSettled: () => setConfirmarReset(false),
          })
        }}
      />
    </div>
  )
}
