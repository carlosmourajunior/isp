export type Causa = 'energia' | 'fibra' | 'misto' | 'sem_evento'

interface ItemBase {
  olt_id: number | null
  olt_nome: string
  serial: string
  pon: string
  position: number | null
  estado_atual: string | null
  cliente_nome: string
  login: string
  id_contrato: string
  situacao: string
  situacao_rotulo: string
  status_contrato: string
  status_internet: string
  endereco: string
  causa: Causa
  causa_rotulo: string
  ultima_queda: string | null
}

export interface ItemRecorrente extends ItemBase {
  dias_com_queda: number
  quedas: number
  quedas_por_dia: number
  tipos: Record<string, number>
  noturno: boolean
  hora_tipica: number | null
  duracao_mediana_min: number | null
}

export interface ItemOffline extends ItemBase {
  admin_state: string | null
  dias_offline: number
  dias_minimo: boolean
  /** Serial cadastrado em mais de uma posição da OLT: quantas (0 = não é duplicado). */
  posicoes_duplicadas: number
  ultimo_online: string | null
  /** 'coleta' = visto online numa coleta; 'log' = evento "ONT voltou" do syslog. */
  ultimo_online_origem: 'coleta' | 'log' | null
  ultima_queda_tipo: string | null
}

export interface Recorrentes {
  gerado_em: string
  janela: number
  min_dias: number
  historico_dias: number
  historico_curto: boolean
  total: number
  contagem: Record<string, number>
  itens: ItemRecorrente[]
}

export interface OfflineAtivos {
  gerado_em: string
  dias_offline: number
  incluir_sem_contrato: boolean
  historico_desde: string | null
  onus_offline_total: number
  total: number
  contagem: Record<string, number>
  itens: ItemOffline[]
}

/** ONU que caiu numa queda em massa e ainda não tem sinal de retorno (syslog ou coleta). */
export interface ItemMassiva extends Omit<ItemBase, 'ultima_queda'> {
  slot: number | null
  port: number | null
  position: number
  admin_state: string | null
  cadastrada_na_olt: boolean
  caiu_em: string
  minutos_offline: number
}

export interface IncidenteMassivo {
  id: string
  inicio: string
  fim: string
  duracao_queda_min: number
  onus: number
  dying_gasp: number
  causa: Causa
  causa_rotulo: string
  voltaram: number
  pendentes: number
  retorno_mediano_min: number | null
  pons: { olt_id: number | null; olt_nome: string; pon: string; caidas: number; total_na_pon: number }[]
  itens: ItemMassiva[]
}

export interface Massivas {
  gerado_em: string
  horas: number
  janela_min: number
  min_onus: number
  historico_desde: string | null
  total: number
  incidentes: IncidenteMassivo[]
}
