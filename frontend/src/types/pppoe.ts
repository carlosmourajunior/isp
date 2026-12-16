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

export type NivelAchado = 'critico' | 'aviso' | 'info' | 'ok'

export interface AnaliseCliente {
  login: string
  minutos: number
  reincidente: boolean
  reincidente_min: number
  conclusao: string
  achados: { nivel: NivelAchado; titulo: string; detalhe: string }[]
  quedas: {
    desconexoes: number
    conexoes: number
    falhas: number
    sessao_mediana_s: number | null
    por_motivo: { categoria: string; rotulo: string; gravidade: Gravidade; quantidade: number }[]
    ultimo_ip: string
    ultimo_mac: string
  }
  cliente: { nome: string; id_contrato: string; situacao: string } | null
  onu: {
    id: number
    olt_id: number | null
    olt: string
    pon: string
    position: number
    serial: string
    estado: string
    sinal_onu: number | null
    sinal_olt: number | null
    sinal_onu_lido_em: string | null
    sinal_olt_lido_em: string | null
    eventos: { los: number; dying_gasp: number }
  } | null
}

export interface Reincidentes {
  minutos: number
  reincidente_min: number
  itens: { login: string; cliente: string; desconexoes: number; falhas: number; conclusao: string; nivel: NivelAchado }[]
}
