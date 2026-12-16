import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Eraser, RefreshCw, RotateCw, Search, X } from "lucide-react";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import { useToast } from "@/lib/toast";
import { ConfirmDialog } from "@/components/ConfirmDialog";
import { Button } from "@/components/ui/button";
import { motivoDoErro } from "@/hooks/useOnuActions";
import { useResetLote } from "@/hooks/useResetLote";
import type { AnaliseCliente, NivelAchado } from "@/types/pppoe";

// Segunda análise de um login PPPoE (olt/pppoe_analise.py) com as ações do técnico:
// ler o sinal na OLT agora, atualizar do IXC agora, reiniciar a ONU e zerar o MAC do login no IXC.
const COR: Record<NivelAchado, string> = {
  critico: "border-red-500/50 bg-red-500/10 text-red-700 dark:text-red-300",
  aviso:
    "border-amber-500/50 bg-amber-500/10 text-amber-800 dark:text-amber-300",
  info: "border-border bg-muted/40 text-foreground",
  ok: "border-emerald-500/40 bg-emerald-500/5 text-emerald-700 dark:text-emerald-300",
};

const ICONE: Record<NivelAchado, string> = {
  critico: "⛔",
  aviso: "⚠️",
  info: "ℹ️",
  ok: "✅",
};

function quando(iso: string | null) {
  if (!iso) return "sem horário registrado";
  const d = new Date(iso);
  const min = Math.round((Date.now() - d.getTime()) / 60000);
  const idade =
    min < 60
      ? `há ${Math.max(min, 0)} min`
      : min < 2880
        ? `há ${Math.round(min / 60)} h`
        : `há ${Math.round(min / 1440)} dias`;
  const hoje = d.toDateString() === new Date().toDateString();
  const hora = d.toLocaleString(
    "pt-BR",
    hoje
      ? { hour: "2-digit", minute: "2-digit" }
      : {
          day: "2-digit",
          month: "2-digit",
          hour: "2-digit",
          minute: "2-digit",
        },
  );
  return `${hora} (${idade})`;
}

const ANTIGA_MS = 60 * 60 * 1000;

function leituraAntiga(iso: string | null) {
  return !iso || Date.now() - new Date(iso).getTime() > ANTIGA_MS;
}

function sessao(s: number | null) {
  if (s == null) return "-";
  return s < 3600
    ? `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s`
    : `${Math.floor(s / 3600)}h`;
}

export function AnaliseClienteDrawer({
  login,
  onClose,
  onFiltrar,
}: {
  login: string;
  onClose: () => void;
  onFiltrar: (login: string) => void;
}) {
  const toast = useToast();
  const qc = useQueryClient();
  const [confirmarReset, setConfirmarReset] = useState(false);
  const [confirmarZerarMac, setConfirmarZerarMac] = useState(false);
  const lote = useResetLote();

  const analise = useQuery({
    queryKey: ["pppoe-cliente", login],
    queryFn: async () =>
      (
        await api.get<AnaliseCliente>(
          `/pppoe/cliente/${encodeURIComponent(login)}/`,
        )
      ).data,
  });
  const a = analise.data;

  const base = `/pppoe/cliente/${encodeURIComponent(login)}`;
  // Endpoints do próprio painel (sem a trava de rede interna do onus/<id>/atualizar/, que barrava
  // quem usa o sistema pelo subdomínio).
  const consultarIxc = useMutation({
    mutationFn: async () =>
      (await api.post<AnaliseCliente>(`${base}/consultar-ixc/`)).data,
    onSuccess: (d) => {
      qc.setQueryData(["pppoe-cliente", login], d);
      toast.success("IXC consultado agora", d.cliente?.situacao ?? "");
    },
    onError: (err) =>
      toast.error("Não foi possível consultar o IXC", motivoDoErro(err)),
  });
  const lerSinal = useMutation({
    mutationFn: async () =>
      (
        await api.post<{ mensagens: string[]; analise: AnaliseCliente }>(
          `${base}/ler-sinal/`,
        )
      ).data,
    onSuccess: (d) => {
      qc.setQueryData(["pppoe-cliente", login], d.analise);
      toast.success("Sinal lido na OLT", d.mensagens.join(" "));
    },
    onError: (err) =>
      toast.error("Não foi possível ler a OLT", motivoDoErro(err)),
  });

  const zerarMac = useMutation({
    mutationFn: async () =>
      (
        await api.post<{
          status: "ok" | "alerta" | "erro";
          mensagem: string;
          mac_antes: string;
        }>(`/pppoe/cliente/${encodeURIComponent(login)}/zerar-mac/`)
      ).data,
    onSuccess: (d) => {
      if (d.status === "ok") toast.success("MAC zerado no IXC", d.mensagem);
      else toast.error("MAC zerado, mas confira no IXC", d.mensagem);
    },
    onError: (err) => {
      const data = (err as { response?: { data?: { mensagem?: string } } })
        ?.response?.data;
      toast.error(
        "Não foi possível zerar o MAC",
        data?.mensagem ?? motivoDoErro(err),
      );
    },
    onSettled: () => setConfirmarZerarMac(false),
  });

  const resultadoReset = lote.status?.resultados[0];

  return (
    <div className="fixed inset-0 z-[80] flex justify-end">
      <div className="absolute inset-0 bg-black/40" onClick={onClose} />
      <aside className="relative flex h-full w-full max-w-xl flex-col overflow-y-auto border-l border-border bg-background p-5 shadow-xl">
        <div className="mb-4 flex items-start justify-between gap-3">
          <div>
            <p className="text-xs uppercase tracking-wide text-muted-foreground">
              Análise do login
            </p>
            <h2 className="font-data text-lg font-semibold">{login}</h2>
            {a?.cliente && (
              <p className="text-sm text-muted-foreground">
                {a.cliente.nome} · contrato {a.cliente.id_contrato || "-"} ·{" "}
                {a.cliente.situacao}
              </p>
            )}
          </div>
          <button
            onClick={onClose}
            className="rounded p-1 hover:bg-accent"
            aria-label="Fechar"
          >
            <X className="size-5" />
          </button>
        </div>

        {analise.isLoading && (
          <p className="text-sm text-muted-foreground">Analisando…</p>
        )}
        {analise.isError && (
          <p className="text-sm text-destructive">
            Não foi possível carregar a análise.
          </p>
        )}

        {a && (
          <div className="flex flex-col gap-4 text-sm">
            <div>
              <p className="text-xs text-muted-foreground">
                Últimos {a.minutos} min: {a.quedas.desconexoes} quedas ·{" "}
                {a.quedas.conexoes} conexões · {a.quedas.falhas} falhas de login
                · sessão típica {sessao(a.quedas.sessao_mediana_s)}
                {a.reincidente && (
                  <span className="ml-1 font-medium text-amber-600">
                    (reincidente)
                  </span>
                )}
              </p>
              <p className="mt-1 text-base font-semibold">
                Provável causa: {a.conclusao}
              </p>
            </div>

            <ul className="flex flex-col gap-2">
              {a.achados.map((x, i) => (
                <li
                  key={i}
                  className={cn("rounded-md border px-3 py-2", COR[x.nivel])}
                >
                  <p className="font-medium">
                    {ICONE[x.nivel]} {x.titulo}
                  </p>
                  {x.detalhe && (
                    <p className="mt-0.5 text-xs opacity-90">{x.detalhe}</p>
                  )}
                </li>
              ))}
            </ul>

            {a.quedas.por_motivo.length > 0 && (
              <div className="flex flex-wrap gap-1.5 text-xs">
                {a.quedas.por_motivo.map((m) => (
                  <span
                    key={m.categoria}
                    className="rounded-full border border-border px-2 py-0.5"
                  >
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
                  <dt className="text-muted-foreground">Sinal na ONU</dt>
                  <dd>
                    <span className="font-data">
                      {a.onu.sinal_onu ?? "-"} dBm
                    </span>
                    <span
                      className={cn(
                        "block text-[11px]",
                        leituraAntiga(a.onu.sinal_onu_lido_em)
                          ? "text-amber-600"
                          : "text-muted-foreground",
                      )}
                    >
                      lido {quando(a.onu.sinal_onu_lido_em)}
                    </span>
                  </dd>
                  <dt className="text-muted-foreground">Sinal na OLT</dt>
                  <dd>
                    <span className="font-data">
                      {a.onu.sinal_olt ?? "-"} dBm
                    </span>
                    <span className="block text-[11px] text-muted-foreground">
                      lido {quando(a.onu.sinal_olt_lido_em)}
                    </span>
                  </dd>
                  <dt className="text-muted-foreground">Na janela</dt>
                  <dd>
                    {a.onu.eventos.los} LOS · {a.onu.eventos.dying_gasp} dying
                    gasp
                  </dd>
                </dl>
              </div>
            ) : (
              <p className="text-xs text-muted-foreground">
                Sem ONU vinculada: as ações na OLT ficam indisponíveis.
              </p>
            )}

            {lote.status && (
              <p
                className={cn(
                  "rounded-md border px-3 py-2 text-xs",
                  resultadoReset?.sem_confirmacao
                    ? "border-amber-500/50 text-amber-700 dark:text-amber-300"
                    : resultadoReset?.ok === false
                      ? "border-red-500/50 text-destructive"
                      : "border-border",
                )}
              >
                {!lote.concluido
                  ? "Reiniciando a ONU…"
                  : resultadoReset?.ok
                    ? "Reset enviado à OLT. A ONU volta em cerca de 1–2 min."
                    : resultadoReset?.sem_confirmacao
                      ? `⚠️ ${resultadoReset.erro}`
                      : `O reset falhou: ${resultadoReset?.erro ?? lote.status.erro_job ?? "erro"}`}
              </p>
            )}

            <div className="flex flex-wrap gap-2 border-t border-border pt-4">
              <Button
                size="sm"
                variant="outline"
                disabled={!a.onu || lerSinal.isPending}
                onClick={() => lerSinal.mutate()}
                title="Lê agora na OLT o sinal e o estado desta ONU"
              >
                <RefreshCw
                  className={cn("size-4", lerSinal.isPending && "animate-spin")}
                />{" "}
                Ler sinal na OLT
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={consultarIxc.isPending}
                onClick={() => consultarIxc.mutate()}
                title="Consulta agora no IXC o login, o contrato e o status da internet (bloqueios)"
              >
                <RefreshCw
                  className={cn(
                    "size-4",
                    consultarIxc.isPending && "animate-spin",
                  )}
                />{" "}
                Consultar IXC agora
              </Button>
              <Button
                size="sm"
                disabled={!a.onu?.olt_id || lote.emAndamento}
                onClick={() => setConfirmarReset(true)}
              >
                <RotateCw className="size-4" /> Reiniciar ONU
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={zerarMac.isPending}
                onClick={() => setConfirmarZerarMac(true)}
                title="Apaga o MAC vinculado a este login no IXC (troca de roteador)"
              >
                <Eraser className="size-4" /> Zerar MAC no IXC
              </Button>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => onFiltrar(login)}
              >
                <Search className="size-4" /> Ver no log
              </Button>
            </div>
          </div>
        )}
      </aside>

      <ConfirmDialog
        open={confirmarZerarMac}
        title={`Zerar o MAC do login ${login} no IXC?`}
        description={
          <>
            Apaga o MAC vinculado ao login (o mesmo que o botão "zerar MAC" do
            IXC). O próximo equipamento que conectar com esse login fica
            vinculado - use quando o cliente trocou de roteador.
            {a?.quedas.ultimo_mac && (
              <span className="mt-1 block">
                Último MAC visto no NE8000:{" "}
                <span className="font-data">{a.quedas.ultimo_mac}</span>
              </span>
            )}
          </>
        }
        confirmLabel="Zerar MAC"
        isLoading={zerarMac.isPending}
        onCancel={() => setConfirmarZerarMac(false)}
        onConfirm={() => zerarMac.mutate()}
      />

      <ConfirmDialog
        open={confirmarReset}
        title={`Reiniciar a ONU de ${login}?`}
        description={
          a?.onu
            ? `${a.onu.olt} · PON ${a.onu.pon}/${a.onu.position} · ${a.onu.serial}. O cliente fica sem conexão por 1–2 minutos.`
            : ""
        }
        confirmLabel="Reiniciar"
        isLoading={lote.iniciar.isPending}
        onCancel={() => setConfirmarReset(false)}
        onConfirm={() => {
          if (!a?.onu?.olt_id) return;
          lote.iniciar.mutate(
            [
              {
                olt_id: a.onu.olt_id,
                pon: a.onu.pon,
                position: a.onu.position,
              },
            ],
            {
              onSettled: () => setConfirmarReset(false),
            },
          );
        }}
      />
    </div>
  );
}
