export type Gravidade = 'ok' | 'info' | 'aviso' | 'erro' | 'critico'

export interface EventoPppoe {
  id: number
  tipo: 'conexao' | 'desconexao' | 'falha'
  ocorrido_em: string
  login_em: string | null
  duracao_s: number | null
  username: string
  cliente: string
  dominio: string
  tipo_acesso: string
  mac: string
  ip: string
  ipv6_prefixo: string
  ipv6_pd: string
  interface: string
  vlan: string
  motivo: string
  concentrador: string
  em_loop: number
  categoria: string
  rotulo: string
  gravidade: Gravidade
  acao: string
}

export interface PaginaEventos {
  itens: EventoPppoe[]
  maior_id: number | null
  menor_id: number | null
}

export interface ResumoPppoe {
  minutos: number
  total: number
  falhas: number
  desconexoes: number
  conexoes: number
  por_categoria: { categoria: string; rotulo: string; gravidade: Gravidade; acao: string; quantidade: number }[]
  em_loop: { username: string; tipo: 'desconexao' | 'falha'; cliente: string; quedas: number }[]
  loop_janela_min: number
  concentradores: {
    id: number
    nome: string
    coleta_ativa: boolean
    ultima_coleta_em: string | null
    ultimo_resultado: string
  }[]
}
