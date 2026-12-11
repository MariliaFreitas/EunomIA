import { ArrowsClockwiseIcon, CheckIcon, WarningIcon, XIcon } from "@phosphor-icons/react";
import { motion } from "motion/react";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import type { TaskAccountDetail } from "../lib/api";
import type { ConfirmOptions } from "../lib/queries";
import { Button } from "./ui";

/**
 * A tarefa não é criada em outra conta sem decisão explícita: mostra a conta de origem, permite reconectá-la e,
 * só com confirmação, criar em outra conta autorizada.
 */
export function TaskAccountDialog({
    title,
    detail,
    busy,
    error,
    onReconnect,
    onBack,
    onConfirm,
}: {
    title: string;
    detail: TaskAccountDetail;
    busy: boolean;
    error: string | null;
    onReconnect: (account: string) => void;
    onBack: () => void;
    onConfirm: (options: ConfirmOptions) => void;
}) {
    const origin = detail.origin_accounts;
    const [target, setTarget] = useState(detail.options[0] ?? "");
    const [agreed, setAgreed] = useState(false);
    const [remember, setRemember] = useState(false);
    const dialog = useRef<HTMLDivElement>(null);
    const fromEmail = origin.length > 0;
    const needsAgreement = fromEmail;

    useEffect(() => {
        dialog.current?.querySelector<HTMLElement>("select, button[data-back]")?.focus();
    }, []);

    function onKeyDown(event: KeyboardEvent) {
        if (event.key === "Escape" && !busy) {
            event.stopPropagation();
            onBack();
        }
    }

    const heading = detail.code === "tasks_account_required" ? "Escolha a conta da tarefa" : "Conta da tarefa";

    return createPortal(
        <div className="fixed inset-0 z-[60] grid place-items-center bg-scrim p-3" onKeyDown={onKeyDown}>
            <motion.div
                ref={dialog}
                role="dialog"
                aria-modal="true"
                aria-labelledby="task-account-title"
                initial={{ opacity: 0, y: 10, scale: 0.98 }}
                animate={{ opacity: 1, y: 0, scale: 1 }}
                transition={{ type: "spring", stiffness: 420, damping: 34 }}
                className="flex max-h-[92vh] w-full max-w-md flex-col overflow-hidden rounded-card border border-line bg-surface shadow-card"
            >
                <div className="flex items-start justify-between gap-2 border-b border-line px-4 pt-4 pb-3">
                    <div className="min-w-0">
                        <h2 id="task-account-title" className="text-[16px] font-semibold">{heading}</h2>
                        <p className="mt-1 text-[14px] leading-snug font-semibold">{title}</p>
                    </div>
                    <button type="button" aria-label="Voltar sem criar" onClick={onBack} disabled={busy}
                        className="grid size-8 shrink-0 place-items-center rounded-control text-ink-3 hover:bg-sunken">
                        <XIcon size={16} />
                    </button>
                </div>

                <div className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-3 text-[13px]">
                    {fromEmail && (
                        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
                            <dt className="text-ink-3">Origem</dt>
                            <dd className="min-w-0 break-words font-medium">{origin.join(", ")}</dd>
                            <dt className="text-ink-3">Destino</dt>
                            <dd className="min-w-0 break-words font-medium">{target || "nenhuma conta autorizada"}</dd>
                        </dl>
                    )}
                    <p className="flex gap-2 rounded-control bg-warn-soft p-2.5 text-[12.5px] text-warn" role="status">
                        <WarningIcon size={15} className="mt-px shrink-0" />
                        <span>{detail.message} Nada foi criado.</span>
                    </p>

                    {fromEmail && (
                        <Button className="w-full" disabled={busy} onClick={() => onReconnect(origin[0])}>
                            <ArrowsClockwiseIcon size={15} />
                            {detail.origin_connected.length ? `Reconectar ${origin[0]}` : `Conectar ${origin[0]}`}
                        </Button>
                    )}

                    {detail.options.length > 0 && (
                        <label className="block">
                            <span className="text-[12px] font-semibold text-ink-2">
                                {fromEmail ? "Ou criar em outra conta" : "Criar no Google Tasks de"}
                            </span>
                            <select
                                value={target}
                                onChange={(event) => { setTarget(event.target.value); setAgreed(false); }}
                                disabled={busy}
                                className="mt-1 h-9 w-full rounded-control border border-line-strong bg-surface px-2 text-[13px]"
                            >
                                {detail.options.map((email) => <option key={email} value={email}>{email}</option>)}
                            </select>
                        </label>
                    )}

                    {needsAgreement && target && (
                        <label className="flex cursor-pointer items-start gap-2.5">
                            <input type="checkbox" checked={agreed} onChange={() => setAgreed(!agreed)} disabled={busy}
                                className="mt-0.5 size-4 accent-[var(--color-accent)]" />
                            <span className="text-[12.5px] leading-snug">
                                Entendo que a tarefa e o link da conversa de {origin.join(", ")} ficarão no Google Tasks de {target}.
                            </span>
                        </label>
                    )}
                    {!fromEmail && target && (
                        <label className="flex cursor-pointer items-start gap-2.5">
                            <input type="checkbox" checked={remember} onChange={() => setRemember(!remember)} disabled={busy}
                                className="mt-0.5 size-4 accent-[var(--color-accent)]" />
                            <span className="text-[12.5px] leading-snug">Usar esta conta nas próximas tarefas criadas sem e-mail de origem</span>
                        </label>
                    )}
                    {error && <p role="alert" className="text-[12.5px] text-danger">{error}</p>}
                </div>

                <div className="flex gap-2 border-t border-line px-4 py-3">
                    <Button data-back variant="secondary" className="flex-1" onClick={onBack} disabled={busy}>Voltar</Button>
                    {target && (
                        <Button
                            variant="primary"
                            className="flex-[1.6]"
                            disabled={busy || (needsAgreement && !agreed)}
                            onClick={() => onConfirm({
                                target_account: target,
                                ...(needsAgreement ? { confirm_other_account: true } : {}),
                                ...(remember ? { remember_account: true } : {}),
                            })}
                        >
                            <CheckIcon size={16} weight="bold" />
                            {busy ? "Criando…" : `Criar em ${target}`}
                        </Button>
                    )}
                </div>
            </motion.div>
        </div>,
        document.body,
    );
}
