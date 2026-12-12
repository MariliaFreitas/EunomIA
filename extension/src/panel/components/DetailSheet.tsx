import {
    ArrowLeftIcon,
    CalendarBlankIcon,
    CalendarCheckIcon,
    EnvelopeSimpleIcon,
    FlagIcon,
    MapPinIcon,
    NotePencilIcon,
    PencilSimpleIcon,
    UserIcon,
    UsersIcon,
    WarningIcon,
    type Icon,
} from "@phosphor-icons/react";
import { OriginSection } from "./OriginSection";
import { motion } from "motion/react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
    cleanDescription,
    dayLabel,
    formatDuration,
    formatTime,
    initials,
    isOpenStatus,
    meetingEnd,
    meetingMinutes,
    parseSenders,
    sourceLabel,
    STATUS_LABEL,
} from "../lib/format";
import { useRestoreMeeting } from "../lib/queries";
import type { ApprovalItem, TaskHistory } from "../lib/types";
import { BriefingSection } from "./Productivity";
import { EditForm } from "./EditForm";
import { ActionBar, Assumptions, ConflictNote, useItemActions } from "./item-parts";
import { Button, Pill, type Tone } from "./ui";

function Row({ icon: Glyph, label, children }: { icon: Icon; label: string; children: ReactNode }) {
    return (
        // dt e dd ficam diretamente no grupo do <dl>; o ícone faz parte do termo.
        <div className="grid grid-cols-[18px_minmax(0,1fr)] gap-x-3 py-2.5">
            <dt className="contents">
                <Glyph size={18} aria-hidden className="col-start-1 row-span-2 row-start-1 mt-px text-ink-3" />
                <span className="col-start-2 row-start-1 text-[11.5px] font-medium text-ink-3">{label}</span>
            </dt>
            <dd className="col-start-2 row-start-2 mt-0.5 min-w-0 text-[13.5px] text-ink">{children}</dd>
        </div>
    );
}

function statusTone(status: ApprovalItem["record"]["status"]): Tone {
    if (isOpenStatus(status)) return "accent";
    if (status === "confirmed" || status === "done") return "ok";
    return "muted";
}

export function DetailSheet({
    item,
    startEditing,
    calendarConnected,
    tasksConnected,
    onClose,
}: {
    item: ApprovalItem;
    startEditing: boolean;
    calendarConnected: boolean;
    tasksConnected: boolean;
    onClose: () => void;
}) {
    const open = isOpenStatus(item.record.status);
    // MEL-04: reunião confirmada e ainda futura pode ser cancelada daqui, sem passar pelo chat.
    const cancellable = item.kind === "meeting" && item.record.status === "confirmed" &&
        !item.record.pending_action && meetingEnd(item.record).getTime() > Date.now();
    const [editing, setEditing] = useState(startEditing && open);
    const actions = useItemActions(item, onClose);
    const restore = useRestoreMeeting();
    const back = useRef<HTMLButtonElement>(null);
    const people = parseSenders(item.record.sender);
    const description = cleanDescription(item.record.description);
    const canRestore = item.kind === "meeting" &&
        (item.record.status === "cancelled" || item.record.status === "rejected");
    const canRestoreDirect = item.kind === "meeting" &&
        meetingEnd(item.record).getTime() > Date.now();

    function restoreForAgenda() {
        if (item.kind !== "meeting") return;
        // Volta para as pendências; a criação no Google passa pela revisão de convidados (EV-03).
        restore.mutate(item.record.id);
    }

    function restoreForEditing() {
        if (item.kind !== "meeting") return;
        restore.mutate(item.record.id, { onSuccess: () => setEditing(true) });
    }

    useEffect(() => {
        back.current?.focus();
    }, []);

    return (
        <motion.section
            role="dialog"
            aria-modal="true"
            aria-labelledby="detail-title"
            initial={{ x: "100%" }}
            animate={{ x: 0 }}
            exit={{ x: "100%" }}
            transition={{ type: "spring", stiffness: 380, damping: 40 }}
            onKeyDown={(event) => {
                if (event.key !== "Escape") return;
                event.stopPropagation();
                if (editing) setEditing(false);
                else onClose();
            }}
            className="absolute inset-0 z-20 flex flex-col bg-surface"
        >
            <div className="flex items-center gap-2 border-b border-line px-2 py-2">
                <button
                    ref={back}
                    type="button"
                    onClick={editing ? () => setEditing(false) : onClose}
                    className="inline-flex h-9 items-center gap-1.5 rounded-control px-2.5 text-[13px] font-medium text-ink-2 hover:bg-sunken hover:text-ink"
                >
                    <ArrowLeftIcon size={16} weight="bold" />
                    {editing ? "Detalhes" : "Voltar"}
                </button>
                <span className="flex-1" />
                <Pill tone={statusTone(item.record.status)} className="mr-2">
                    {STATUS_LABEL[item.record.status]}
                </Pill>
            </div>

            <div className="px-4 pt-4">
                <p className="text-[12px] font-semibold text-accent-ink">
                    {editing
                        ? `Editar ${item.kind === "meeting" ? "reunião" : "prazo"}`
                        : item.kind === "meeting"
                          ? "Reunião"
                          : "Prazo"}
                </p>
                <h2
                    id="detail-title"
                    className="mt-0.5 text-[18px] leading-snug font-semibold tracking-[-0.01em]"
                >
                    {item.record.title}
                </h2>
            </div>

            {editing ? (
                <EditForm item={item} onDone={() => setEditing(false)} />
            ) : (
                <>
                    <div className="min-h-0 flex-1 overflow-y-auto px-4 pb-4">
                        <dl className="mt-2 divide-y divide-line">
                            {item.kind === "meeting" ? (
                                <>
                                    <Row icon={CalendarBlankIcon} label="Quando">
                                        {dayLabel(item.record.starts_at)},{" "}
                                        {item.record.all_day ? "Dia inteiro" : `${formatTime(item.record.starts_at)} - ${formatTime(meetingEnd(item.record).toISOString())}`}
                                        <span className="text-ink-3">
                                            {" "}
                                            {!item.record.all_day && `(${formatDuration(meetingMinutes(item.record))})`}
                                        </span>
                                    </Row>
                                    <Row icon={MapPinIcon} label="Local">
                                        {item.record.location || (
                                            <span className="text-ink-3">Não informado</span>
                                        )}
                                    </Row>
                                </>
                            ) : (
                                <>
                                    <Row icon={FlagIcon} label="Prazo">
                                        {item.record.due_at ? (
                                            `${dayLabel(item.record.due_at)}, ${formatTime(item.record.due_at)}`
                                        ) : (
                                            <span className="text-ink-3">Sem data definida</span>
                                        )}
                                        {item.record.deadline_reference && (
                                            <span className="block text-[12.5px] text-ink-3">
                                                {item.record.deadline_reference}
                                            </span>
                                        )}
                                    </Row>
                                    <Row icon={UserIcon} label="Responsável">
                                        {item.record.responsible || (
                                            <span className="text-ink-3">Não informado</span>
                                        )}
                                    </Row>
                                </>
                            )}
                            {item.kind === "meeting" && item.record.status === "confirmed" && (
                                <>
                                    {item.record.calendar_account && (
                                        <Row icon={CalendarCheckIcon} label="Criado na agenda de">
                                            {item.record.calendar_account}
                                        </Row>
                                    )}
                                    <Row icon={UsersIcon} label="Convidados">
                                        {item.record.attendees?.length
                                            ? item.record.attendees.join(", ")
                                            : <span className="text-ink-3">Nenhum convidado</span>}
                                    </Row>
                                </>
                            )}
                            {item.kind === "deadline" && "provider_account" in item.record && (item.record as TaskHistory).provider_account && (
                                <Row icon={CalendarCheckIcon} label="Criada no Google Tasks de">
                                    {(item.record as TaskHistory).provider_account}
                                </Row>
                            )}
                            {item.kind === "deadline" && (item.record as TaskHistory).google_link_unverified && (
                                <Row icon={WarningIcon} label="Vínculo com o Google">
                                    <span className="text-warn">
                                        Não verificado: não foi possível confirmar em qual conta Google esta tarefa foi criada.
                                        Conclusões e exclusões feitas no Google só serão refletidas quando a conta original estiver conectada.
                                    </span>
                                </Row>
                            )}
                            {item.record.inbox_email && (
                                <Row icon={EnvelopeSimpleIcon} label="Caixa de entrada">
                                    {item.record.inbox_email.split(",").join(", ")}
                                </Row>
                            )}
                            <Row
                                icon={EnvelopeSimpleIcon}
                                label={people.length > 1 ? "Remetentes" : "Origem"}
                            >
                                {people.length ? (
                                    <ul className="space-y-2 pt-1">
                                        {people.map((person) => (
                                            <li
                                                key={person.email}
                                                className="flex items-center gap-2.5"
                                            >
                                                <span className="grid size-7 shrink-0 place-items-center rounded-full bg-sunken text-[10.5px] font-semibold text-ink-2">
                                                    {initials(person.name)}
                                                </span>
                                                <span className="min-w-0">
                                                    <span className="block truncate text-[13px]">
                                                        {person.name}
                                                    </span>
                                                    <span className="block truncate text-[12px] text-ink-3">
                                                        {person.email}
                                                    </span>
                                                </span>
                                            </li>
                                        ))}
                                    </ul>
                                ) : (
                                    sourceLabel(item.record.source)
                                )}
                            </Row>
                            {description && (
                                <Row icon={NotePencilIcon} label="Descrição">
                                    <span className="block whitespace-pre-wrap text-ink-2">
                                        {description}
                                    </span>
                                </Row>
                            )}
                        </dl>

                        {item.kind === "meeting" && (
                            <ConflictNote meeting={item.record} className="mt-2" />
                        )}
                        <Assumptions items={item.record.inferred_fields} className="mt-3" />
                        <OriginSection item={item} />
                        {item.kind === "meeting" && !["cancelled", "rejected", "expired"].includes(item.record.status) && (
                            <BriefingSection meetingId={item.record.id} />
                        )}
                    </div>

                    {(open || cancellable) && (
                        <div className="border-t border-line bg-surface px-4 py-3">
                            <ActionBar
                                item={item}
                                actions={actions}
                                calendarConnected={calendarConnected}
                                tasksConnected={tasksConnected}
                                onEdit={() => setEditing(true)}
                                showSnooze
                            />
                        </div>
                    )}
                    {canRestore && (
                        <div className="border-t border-line bg-surface px-4 py-3">
                            <p className="mb-3 text-[12.5px] leading-relaxed text-ink-3">
                                {canRestoreDirect
                                    ? "Este evento foi descartado. Você pode restaurá-lo para revisar os convidados e aprovar, ou ajustar os detalhes antes."
                                    : "Este evento já passou. Ajuste a data antes de aprová-lo para a agenda."}
                            </p>
                            <div className="flex gap-2">
                                {canRestoreDirect && (
                                    <Button
                                        variant="primary"
                                        className="flex-1"
                                        onClick={restoreForAgenda}
                                        disabled={restore.isPending || actions.busy !== null}
                                    >
                                        <CalendarCheckIcon size={16} weight="bold" />
                                        {restore.isPending ? "Restaurando..." : "Restaurar e revisar"}
                                    </Button>
                                )}
                                <Button
                                    variant="secondary"
                                    className="flex-1"
                                    onClick={restoreForEditing}
                                    disabled={restore.isPending || actions.busy !== null}
                                >
                                    <PencilSimpleIcon size={16} />
                                    {restore.isPending ? "Preparando..." : "Editar e aprovar"}
                                </Button>
                            </div>
                            {(restore.error || actions.error) && (
                                <p role="alert" className="mt-2 text-[12.5px] leading-snug text-danger">
                                    {restore.error?.message ?? actions.error}
                                </p>
                            )}
                        </div>
                    )}
                </>
            )}
        </motion.section>
    );
}
