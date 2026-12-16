import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ArrowDown, Pause, Play, Repeat, Stethoscope } from 'lucide-react'
import { api } from '@/lib/api'
import { cn } from '@/lib/utils'
import { PageHeader } from '@/components/PageHeader'
import { SelectFilter } from '@/components/SelectFilter'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import type { EventoPppoe, Gravidade, NivelAchado, PaginaEventos, Reincidentes, ResumoPppoe } from '@/types/pppoe'
import { AnaliseClienteDrawer } from './AnaliseClienteDrawer'

// Log PPPoE do NE8000 (conexões, desconexões e falhas de login) no estilo da janela de Log do Winbox: lista densa, mais novo embaixo,
// rolagem automática enquanto você está no fim; rolou para cima, ela pausa e mostra "↓ N novas".
const INTERVALO_MS = 3000
const MAX_LINHAS = 3000 // memória do navegador: descarta as mais antigas da tela (continuam no banco)

const CATEGORIAS = [
  { value: 'conectou', label: 'Conectou' },
  { value: 'cliente_encerrou', label: 'Roteador do cliente encerrou' },
  { value: 'perda_link', label: 'Perdeu contato com o cliente' },
  { value: 'redisca', label: 'Roteador reconectou sem encerrar' },
  { value: 'ipv6', label: 'IPv6 não negociado' },
  { value: 'autenticacao', label: 'Login recusado' },
  { value: 'radius', label: 'RADIUS não respondeu' },
  { value: 'limite', label: 'Limite de sessões' },
  { value: 'pool_ip', label: 'Sem IP disponível' },
  { value: 'negociacao_ppp', label: 'Falha na negociação PPP' },
  { value: 'derrubado', label: 'Derrubado pelo sistema' },
  { value: 'tempo', label: 'Tempo de sessão/ociosidade' },
  { value: 'interface', label: 'Porta/interface caiu' },
  { value: 'outro', label: 'Outro motivo' },
  { value: 'gerencia', label: 'Sessões de gerência (não é cliente)' },
]

// Mesma grade no cabeçalho e nas linhas (classe literal para o Tailwind enxergar).
const COR_NIVEL: Record<NivelAchado, string> = {
  critico: 'border-red-500/50 text-red-700 dark:text-red-300',
  aviso: 'border-amber-500/50 text-amber-800 dark:text-amber-300',
  info: 'border-border',
  ok: 'border-border',
}

const TIPOS: Record<EventoPppoe['tipo'], { rotulo: string; cor: string }> = {
  conexao: { rotulo: 'conectou', cor: 'text-emerald-600 dark:text-emerald-400' },
  desconexao: { rotulo: 'desconectou', cor: '' },
  falha: { rotulo: 'falha login', cor: 'text-amber-600 dark:text-amber-400' },
}

const COLUNAS =
  'grid grid-cols-[7.25rem_5.5rem_12rem_minmax(9rem,1.2fr)_7rem_6.75rem_3rem_3.75rem_minmax(6rem,2fr)_6.25rem] items-center gap-x-3 px-3 text-xs'

const COR_GRAVIDADE: Record<Gravidade, string> = {
  ok: 'text-emerald-600 dark:text-emerald-400',
  info: 'text-muted-foreground',
  aviso: 'text-amber-600 dark:text-amber-400',
  erro: 'text-red-600 dark:text-red-400',
  critico: 'font-semibold text-red-600 dark:text-red-400',
}

const FUNDO_GRAVIDADE: Record<Gravidade, string> = {
  ok: '',
  info: '',
  aviso: '',
  erro: 'bg-red-500/5',
  critico: 'bg-red-500/10',
}

function hora(iso: string) {
  return new Date(iso).toLocaleString('pt-BR', {
    day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit',
  })
}

function duracao(s: number | null) {
  if (s == null) return ''
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m${String(s % 60).padStart(2, '0')}s`
  const h = Math.floor(s / 3600)
  return h < 48 ? `${h}h${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}m` : `${Math.floor(h / 24)}d`
}

function useDebounce<T>(valor: T, ms: number) {
  const [v, setV] = useState(valor)
  useEffect(() => {
    const t = setTimeout(() => setV(valor), ms)
    return () => clearTimeout(t)
  }, [valor, ms])
  return v
}

export function PppoeLogPage() {
  const [busca, setBusca] = useState('')
  const [tipo, setTipo] = useState('')
  const [categoria, setCategoria] = useState('')
  const [pausado, setPausado] = useState(false)
  const [itens, setItens] = useState<EventoPppoe[]>([])
  const [maiorId, setMaiorId] = useState<number | null>(null)
  const [menorId, setMenorId] = useState<number | null>(null)
  const [semMaisAntigos, setSemMaisAntigos] = useState(false)
  // Chave do filtro já carregado (ou que falhou): "carregando" = filtro atual ainda não respondeu.
  const [carregado, setCarregado] = useState<{ chave: string; erro: string } | null>(null)
  const [novas, setNovas] = useState(0)
  const [aberto, setAberto] = useState<number | null>(null)
  const [analisando, setAnalisando] = useState<string | null>(null)

  const q = useDebounce(busca.trim(), 400)
  const caixa = useRef<HTMLDivElement>(null)
  const noFim = useRef(true)
  const geracao = useRef(0) // descarta respostas de filtros antigos
  const ajusteTopo = useRef<number | null>(null)
  const carregandoAntigos = useRef(false)

  const params = useCallback(
    (extra: Record<string, string | number>) => {
      const p: Record<string, string | number> = { ...extra }
      if (q) p.q = q
      if (tipo) p.tipo = tipo
      if (categoria) p.categoria = categoria
      return p
    },
    [q, tipo, categoria],
  )

  const chaveFiltro = JSON.stringify(params({}))
  const carregando = carregado?.chave !== chaveFiltro
  const erro = carregando ? '' : (carregado?.erro ?? '')

  // Carga inicial (e a cada troca de filtro): os mais recentes.
  useEffect(() => {
    const g = ++geracao.current
    const chave = JSON.stringify(params({}))
    api
      .get<PaginaEventos>('/pppoe/eventos/', { params: params({ limit: 300 }) })
      .then(({ data }) => {
        if (g !== geracao.current) return
        noFim.current = true
        setItens(data.itens)
        setMaiorId(data.maior_id ?? 0)
        setMenorId(data.menor_id)
        setSemMaisAntigos(data.itens.length < 300)
        setNovas(0)
        setCarregado({ chave, erro: '' })
      })
      .catch(() => {
        if (g === geracao.current) setCarregado({ chave, erro: 'Não foi possível carregar o log.' })
      })
  }, [params])

  // Tail: busca só o que chegou depois do maior id.
  useEffect(() => {
    if (pausado || maiorId === null) return
    const g = geracao.current
    const t = setInterval(() => {
      api
        .get<PaginaEventos>('/pppoe/eventos/', { params: params({ apos_id: maiorId }) })
        .then(({ data }) => {
          if (g !== geracao.current || data.itens.length === 0) return
          setItens((atual) => [...atual, ...data.itens].slice(-MAX_LINHAS))
          setMaiorId(data.maior_id)
          if (!noFim.current) setNovas((n) => n + data.itens.length)
        })
        .catch(() => undefined)
    }, INTERVALO_MS)
    return () => clearInterval(t)
  }, [pausado, maiorId, params])

  // Mantém no fim quando chegam linhas novas (se o usuário estava no fim) e segura a
  // posição quando linhas antigas entram em cima.
  useLayoutEffect(() => {
    const el = caixa.current
    if (!el) return
    if (ajusteTopo.current !== null) {
      el.scrollTop = el.scrollHeight - ajusteTopo.current
      ajusteTopo.current = null
    } else if (noFim.current) {
      el.scrollTop = el.scrollHeight
    }
  }, [itens])

  function carregarAntigos() {
    if (carregandoAntigos.current || semMaisAntigos || menorId == null) return
    carregandoAntigos.current = true
    const g = geracao.current
    api
      .get<PaginaEventos>('/pppoe/eventos/', { params: params({ antes_id: menorId, limit: 300 }) })
      .then(({ data }) => {
        if (g !== geracao.current) return
        if (data.itens.length < 300) setSemMaisAntigos(true)
        if (data.itens.length === 0) return
        ajusteTopo.current = caixa.current ? caixa.current.scrollHeight - caixa.current.scrollTop : null
        setItens((atual) => [...data.itens, ...atual])
        setMenorId(data.menor_id)
      })
      .finally(() => {
        carregandoAntigos.current = false
      })
  }

  function aoRolar() {
    const el = caixa.current
    if (!el) return
    noFim.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40
    if (noFim.current) setNovas(0)
    if (el.scrollTop < 60) carregarAntigos()
  }

  function irProFim() {
    const el = caixa.current
    if (el) el.scrollTop = el.scrollHeight
    noFim.current = true
    setNovas(0)
  }

  const resumo = useQuery({
    queryKey: ['pppoe-resumo'],
    queryFn: async () => (await api.get<ResumoPppoe>('/pppoe/resumo/', { params: { minutos: 15 } })).data,
    refetchInterval: 15000,
  })
  const r = resumo.data
  const reincidentes = useQuery({
    queryKey: ['pppoe-reincidentes'],
    queryFn: async () => (await api.get<Reincidentes>('/pppoe/reincidentes/')).data,
    refetchInterval: 30000,
  })
  const semColeta = r && !r.concentradores.some((c) => c.coleta_ativa)
  const comErro = r?.concentradores.filter((c) => c.coleta_ativa && c.ultimo_resultado.startsWith('Erro'))

  return (
    <div className="flex h-[calc(100vh-7rem)] flex-col">
      <PageHeader
        title="Log PPPoE"
        description="Conexões, desconexões e falhas de login lidas do NE8000, com o motivo traduzido. Novas linhas entram embaixo sozinhas."
      />

      {semColeta && (
        <p className="mb-3 rounded-md border border-amber-500/40 bg-amber-500/5 px-3 py-2 text-sm">
          Nenhum concentrador com a coleta ligada. Cadastre o NE8000 em Admin › Concentradores PPPoE e ligue a coleta.
        </p>
      )}
      {comErro?.map((c) => (
        <p key={c.id} className="mb-3 rounded-md border border-red-500/40 bg-red-500/5 px-3 py-2 text-sm">
          {c.nome}: {c.ultimo_resultado}
        </p>
      ))}

      {/* Resumo dos últimos 15 min: clicar filtra */}
      {r && (
        <div className="mb-3 flex flex-wrap items-center gap-2 text-xs">
          <span className="text-muted-foreground">
            Últimos {r.minutos} min: <span className="font-data text-emerald-600">{r.conexoes}</span> conexões ·{' '}
            <span className="font-data text-foreground">{r.desconexoes}</span> desconexões ·{' '}
            <span className="font-data text-foreground">{r.falhas}</span> falhas de login
          </span>
          {r.por_categoria.map((c) => (
            <button
              key={c.categoria}
              onClick={() => setCategoria(categoria === c.categoria ? '' : c.categoria)}
              title={c.acao}
              className={cn(
                'rounded-full border px-2 py-0.5',
                COR_GRAVIDADE[c.gravidade],
                categoria === c.categoria ? 'border-primary bg-accent' : 'border-border',
              )}
            >
              {c.rotulo} <span className="font-data">{c.quantidade}</span>
            </button>
          ))}
          {r.em_loop.length > 0 && (
            <span className="ml-auto flex flex-wrap items-center gap-1">
              <Repeat className="size-3.5 text-amber-600" />
              <span className="text-muted-foreground">Em loop ({r.loop_janela_min} min):</span>
              {r.em_loop.slice(0, 8).map((l) => (
                <button
                  key={`${l.username}-${l.tipo}`}
                  className={cn(
                    'rounded border px-1.5 font-data',
                    l.tipo === 'falha'
                      ? 'border-red-500/40 text-red-600 dark:text-red-400'
                      : 'border-amber-500/40 text-amber-700 dark:text-amber-400',
                  )}
                  title={`${l.cliente ? l.cliente + ' - ' : ''}${l.tipo === 'falha' ? 'login falhou' : 'caiu'} ${l.quedas}× em ${r.loop_janela_min} min`}
                  onClick={() => setAnalisando(l.username)}
                >
                  {l.username} ×{l.quedas}
                  {l.tipo === 'falha' && ' falhas'}
                </button>
              ))}
            </span>
          )}
        </div>
      )}

      {reincidentes.data && reincidentes.data.itens.length > 0 && (
        <div className="mb-3 rounded-md border border-border p-2">
          <p className="mb-1.5 flex items-center gap-1.5 text-xs font-medium">
            <Stethoscope className="size-3.5" /> Reincidentes (mais de {reincidentes.data.reincidente_min - 1} quedas ou
            falhas em {reincidentes.data.minutos} min) - segunda análise:
          </p>
          <div className="flex flex-wrap gap-1.5">
            {reincidentes.data.itens.map((i) => (
              <button
                key={i.login}
                onClick={() => setAnalisando(i.login)}
                className={cn('rounded-md border px-2 py-1 text-left text-xs hover:bg-accent', COR_NIVEL[i.nivel])}
                title={i.cliente}
              >
                <span className="font-data font-semibold">{i.login}</span>{' '}
                <span className="text-muted-foreground">
                  {i.desconexoes ? `${i.desconexoes} quedas` : ''}
                  {i.desconexoes && i.falhas ? ' · ' : ''}
                  {i.falhas ? `${i.falhas} falhas` : ''}
                </span>
                <span className="block">{i.conclusao}</span>
              </button>
            ))}
          </div>
        </div>
      )}

      <div className="mb-2 flex flex-wrap items-center gap-2">
        <Input
          value={busca}
          onChange={(e) => setBusca(e.target.value)}
          placeholder="Login, cliente, IP, MAC ou VLAN"
          className="h-9 w-72"
        />
        <SelectFilter
          label="Tipo"
          value={tipo}
          onChange={setTipo}
          options={[
            { value: 'conexao', label: 'Conexões' },
            { value: 'desconexao', label: 'Desconexões' },
            { value: 'falha', label: 'Falhas de login' },
          ]}
        />
        <SelectFilter label="Motivo" value={categoria} onChange={setCategoria} options={CATEGORIAS} />
        <Button size="sm" variant="outline" onClick={() => setPausado((p) => !p)}>
          {pausado ? <Play className="size-4" /> : <Pause className="size-4" />}
          {pausado ? 'Continuar' : 'Pausar'}
        </Button>
        <span className="text-xs text-muted-foreground">
          {pausado ? 'pausado' : 'ao vivo'} · {itens.length} linhas
        </span>
      </div>

      {/* Janela de log */}
      <div className="relative min-h-0 flex-1 overflow-hidden rounded-md border border-border bg-card">
        <div className={cn(COLUNAS, 'border-b border-border bg-muted/50 py-1.5 font-medium text-muted-foreground')}>
          <span>Hora</span>
          <span>Tipo</span>
          <span>Motivo</span>
          <span>Login / cliente</span>
          <span>IP</span>
          <span>MAC</span>
          <span>VLAN</span>
          <span>Sessão</span>
          <span className="truncate">Mensagem do NE8000</span>
          <span />
        </div>
        <div ref={caixa} onScroll={aoRolar} className="h-[calc(100%-2rem)] overflow-auto font-data text-xs">
          {!semMaisAntigos && itens.length > 0 && (
            <p className="py-1 text-center text-muted-foreground">role para cima para ver mais antigos…</p>
          )}
          {carregando && <p className="p-4 text-center text-muted-foreground">Carregando…</p>}
          {erro && <p className="p-4 text-center text-destructive">{erro}</p>}
          {!carregando && !erro && itens.length === 0 && (
            <p className="p-4 text-center text-muted-foreground">Nenhum evento com esses filtros.</p>
          )}
          {!carregando && itens.map((e) => (
            <div key={e.id} className={cn('border-b border-border/50', FUNDO_GRAVIDADE[e.gravidade])}>
              <div
                onClick={() => setAberto(aberto === e.id ? null : e.id)}
                className={cn(COLUNAS, 'cursor-pointer py-0.5 hover:bg-accent/50')}
              >
                <span className="text-muted-foreground">{hora(e.ocorrido_em)}</span>
                <span className={TIPOS[e.tipo].cor}>{TIPOS[e.tipo].rotulo}</span>
                <span className={cn('truncate', COR_GRAVIDADE[e.gravidade])} title={e.acao}>
                  {e.rotulo}
                </span>
                <span className="flex min-w-0 items-center gap-1 whitespace-nowrap" title={e.cliente}>
                  <button
                    className="shrink-0 font-semibold hover:underline"
                    onClick={(ev) => {
                      ev.stopPropagation()
                      setBusca(e.username)
                    }}
                  >
                    {e.username}
                  </button>
                  {e.em_loop >= 3 && (
                    <span
                      className={cn('shrink-0', e.tipo === 'falha' ? 'text-red-600' : 'text-amber-600')}
                      title={`${e.tipo === 'falha' ? 'Login falhou' : 'Caiu'} ${e.em_loop}× em 30 min`}
                    >
                      🔁×{e.em_loop}
                    </span>
                  )}
                  {e.cliente && <span className="min-w-0 truncate font-sans text-muted-foreground">{e.cliente}</span>}
                </span>
                <span>{e.ip}</span>
                <span className="text-muted-foreground">{e.mac}</span>
                <span>{e.vlan}</span>
                <span className={cn(e.duracao_s != null && e.duracao_s < 600 && 'text-amber-600')}>
                  {duracao(e.duracao_s)}
                </span>
                <span className="truncate text-muted-foreground" title={e.motivo}>
                  {e.motivo}
                </span>
                <button
                  className="my-0.5 inline-flex items-center justify-center gap-1 rounded-md bg-primary px-2 py-1 font-sans text-[11px] font-semibold text-primary-foreground shadow-sm hover:opacity-90"
                  title={`Analisar ${e.username}: IXC, sinal, eventos da ONU e ações`}
                  onClick={(ev) => {
                    ev.stopPropagation()
                    setAnalisando(e.username)
                  }}
                >
                  <Stethoscope className="size-3.5" /> Analisar
                </button>
              </div>
              {aberto === e.id && (
                <div className="grid gap-1 bg-muted/40 px-3 py-2 font-sans text-xs sm:grid-cols-2">
                  <p className="sm:col-span-2">
                    <span className={cn('font-medium', COR_GRAVIDADE[e.gravidade])}>{e.rotulo}:</span> {e.acao}
                    <button
                      className="ml-2 inline-flex items-center gap-1 rounded bg-primary px-2 py-0.5 font-medium text-primary-foreground hover:opacity-90"
                      onClick={() => setAnalisando(e.username)}
                    >
                      <Stethoscope className="size-3.5" /> Analisar {e.username}
                    </button>
                  </p>
                  <p>
                    <span className="text-muted-foreground">NE8000:</span> <span className="font-data">{e.motivo}</span>
                  </p>
                  <p>
                    <span className="text-muted-foreground">Interface:</span>{' '}
                    <span className="font-data">
                      {e.interface} ({e.concentrador}{e.tipo_acesso ? `, ${e.tipo_acesso}` : ''})
                    </span>
                  </p>
                  {e.login_em && (
                    <p>
                      <span className="text-muted-foreground">Conectou em:</span>{' '}
                      <span className="font-data">{hora(e.login_em)}</span>
                    </p>
                  )}
                  {(e.ipv6_pd || e.ipv6_prefixo) && (
                    <p>
                      <span className="text-muted-foreground">IPv6:</span>{' '}
                      <span className="font-data">{e.ipv6_pd ? `PD ${e.ipv6_pd}` : `ND ${e.ipv6_prefixo}`}</span>
                    </p>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
        {analisando && (
          <AnaliseClienteDrawer
            login={analisando}
            onClose={() => setAnalisando(null)}
            onFiltrar={(login) => {
              setBusca(login)
              setAnalisando(null)
            }}
          />
        )}
        {novas > 0 && (
          <button
            onClick={irProFim}
            className="absolute bottom-3 left-1/2 flex -translate-x-1/2 items-center gap-1 rounded-full bg-primary px-3 py-1 text-xs text-primary-foreground shadow"
          >
            <ArrowDown className="size-3.5" /> {novas} novas
          </button>
        )}
      </div>
    </div>
  )
}
