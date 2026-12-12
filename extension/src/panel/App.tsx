import { useMutation, useQueryClient } from "@tanstack/react-query";
import { AnimatePresence, motion } from "motion/react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { CalendarAgenda } from "./components/CalendarAgenda";
import { AccountsSheet } from "./components/AccountsSheet";
import { ApiErrorState } from "./components/ApiErrorState";
import { ApprovalsView, type ApprovalFilter } from "./components/Approvals";
import { Composer } from "./components/Composer";
import { ConversationView } from "./components/Conversation";
import { DetailSheet } from "./components/DetailSheet";
import { Header } from "./components/Header";
import { OverviewView, skippedAccounts } from "./components/Overview";
import { ScanSheet } from "./components/ScanSheet";
import { Tabs, type TabId } from "./components/Tabs";
import { ToastProvider, useToast } from "./components/Toast";
import { plural } from "./lib/format";
import { notifyPendingCount, onAutoScanResult, onCapture, onPanelVisible, takeCapture } from "./lib/host";
import { PlanSheet } from "./components/Productivity";
import { useProductivitySummary } from "./lib/productivity";
import { useCalendarReconcile, useDashboard, useSyncEmails, useWorkspace } from "./lib/queries";
import { api } from "./lib/api";
import { PlusIcon } from "@phosphor-icons/react";
import { Button } from "./components/ui";
import type { ApprovalItem, ChatEventRef, Meeting, SyncRange, SyncResult } from "./lib/types";
import { useChatSession } from "./lib/useChatSession";
import { useGoogleConnect } from "./lib/useGoogleConnect";

export function App() {
    return (
        <div className="relative h-full overflow-hidden bg-surface">
            <ToastProvider>
                <AccountPanel />
            </ToastProvider>
        </div>
    );
}

function AccountPanel() {
    const { data } = useDashboard();
    const toast = useToast();
    const google = useGoogleConnect(() => toast("ok", "Conta Google conectada."));
    return <Panel key={data?.google.connection_id ?? "loading"} google={google} />;
}

function Panel({ google }: { google: ReturnType<typeof useGoogleConnect> }) {
    const workspace = useWorkspace();
    const toast = useToast();
    const client = useQueryClient();
    const chat = useChatSession(workspace.google?.connection_id ?? "loading");
    const sync = useSyncEmails();
    useCalendarReconcile(Boolean(workspace.google?.calendar_connected), (updated, cancelled) => {
        const parts = [];
        if (updated) parts.push(plural(updated, "reunião atualizada", "reuniões atualizadas"));
        if (cancelled) parts.push(plural(cancelled, "reunião excluída", "reuniões excluídas"));
        toast("info", `Sincronizado com o Google Agenda: ${parts.join(" e ")}.`);
    });


    const [tab, setTab] = useState<TabId>("overview");
    const [approvalFilter, setApprovalFilter] = useState<ApprovalFilter>("pending");
    const [detail, setDetail] = useState<{ item: ApprovalItem; editing: boolean } | null>(null);
    const [scanOpen, setScanOpen] = useState(false);
    const [planOpen, setPlanOpen] = useState(false);
    const [accountsOpen, setAccountsOpen] = useState(false);
    const [lastSync, setLastSync] = useState<SyncResult | null>(null);
    const [draft, setDraft] = useState("");
    const composerRef = useRef<HTMLTextAreaElement>(null);
    const mainRef = useRef<HTMLElement>(null);

    const disconnect = useMutation({
        mutationFn: (email: string) => api.disconnectGoogle(email),
        onSuccess: async (result) => {
            await client.invalidateQueries();
            setAccountsOpen(false);
            toast("ok", result.connected ? "Conta Google desconectada." : "Todas as contas Google foram desconectadas.");
        },
    });

    const pendingCount = workspace.approvals.length;
    const summary = useProductivitySummary(!workspace.isLoading);
    // O selo soma aprovações, lembretes vencidos e pedidos a terceiros com prazo vencido.
    const attentionCount = pendingCount + (summary.data?.reminders_due ?? 0) + (summary.data?.followups_overdue ?? 0);

    useEffect(() => {
        if (!workspace.isLoading) notifyPendingCount(attentionCount);
    }, [attentionCount, workspace.isLoading]);

    useEffect(() => onPanelVisible(() => void client.invalidateQueries()), [client]);
    useEffect(() => onAutoScanResult(() => void client.invalidateQueries()), [client]);

    // MEL-12: o trecho selecionado numa página chega para revisão no campo da conversa; nada é enviado sozinho.
    useEffect(() => {
        const consume = () =>
            void takeCapture().then((capture) => {
                if (!capture) return;
                const origin = capture.page ? `Trecho de ${capture.page}:\n` : "";
                setDraft(`${origin}${capture.text}`);
                setTab("chat");
                requestAnimationFrame(() => composerRef.current?.focus());
            });
        consume();
        return onCapture(consume);
    }, []);

    useEffect(() => {
        mainRef.current?.scrollTo({ top: 0 });
    }, [tab]);

    // Keep the open sheet in sync with refetched data; fall back to the snapshot once the item leaves the lists.
    const liveDetail = useMemo<ApprovalItem | null>(() => {
        if (!detail) return null;
        const { item } = detail;
        if (item.kind === "meeting") {
            const fresh = workspace.meetings.find((meeting) => meeting.id === item.record.id);
            return fresh ? { kind: "meeting", record: fresh } : item;
        }
        return (
            workspace.approvals.find(
                (entry) => entry.kind === "deadline" && entry.record.id === item.record.id,
            ) ?? item
        );
    }, [detail, workspace.meetings, workspace.approvals]);

    const openItem = (item: ApprovalItem, editing = false) => setDetail({ item, editing });
    const openMeeting = (meeting: Meeting) => openItem({ kind: "meeting", record: meeting });

    /** MEL-03: abre o registro citado pelo chat por cima da conversa, que continua preservada. */
    function openReference(ref: ChatEventRef) {
        if (ref.source === "google") {
            if (ref.url?.startsWith("https://")) window.open(ref.url, "_blank", "noopener,noreferrer");
            else toast("info", "Este evento foi criado direto no Google; abra-o pela aba Agenda.");
            return;
        }
        if (ref.ref.startsWith("task:")) {
            const id = ref.ref.slice(5);
            const task = [...workspace.approvals, ...workspace.history].find(
                (entry) => entry.kind === "deadline" && entry.record.id === id,
            );
            if (task) openItem(task);
            else toast("info", "Esta tarefa não está mais disponível na EunomIA.");
            return;
        }
        const meeting = workspace.meetings.find((item) => item.id === ref.ref);
        if (meeting) {
            openMeeting(meeting);
            return;
        }
        void workspace.refetch();
        toast("info", "Este compromisso não está mais disponível. Ele pode ter sido removido ou alterado no Google.");
    }

    function openLocalMeeting(id: string) {
        const meeting = workspace.meetings.find((item) => item.id === id);
        if (meeting) openMeeting(meeting);
        else toast("info", "Os detalhes deste compromisso não estão disponíveis na EunomIA.");
    }

    function startScan(range: SyncRange) {
        sync.mutate(range, {
            onSuccess: (result) => {
                setLastSync(result);
                setScanOpen(false);
                const skipped = skippedAccounts(result);
                if (result.pending_items > 0) {
                    setApprovalFilter("pending");
                    setTab("approvals");
                    toast(
                        skipped ? "danger" : "ok",
                        `Varredura concluída: ${plural(result.pending_items, "item aguardando", "itens aguardando")} aprovação.${skipped}`,
                    );
                } else {
                    toast(
                        skipped ? "danger" : "info",
                        `Varredura concluída: ${plural(result.emails, "e-mail analisado", "e-mails analisados")} e nenhum compromisso novo.${skipped}`,
                    );
                }
            },
            onError: () => setScanOpen(true),
        });
    }

    function sendMessage(text: string) {
        chat.send(text);
        setDraft("");
        setTab("chat");
    }

    const blockingError = workspace.error && !workspace.hasData ? workspace.error : null;

    let view: ReactNode;
    if (tab === "overview") {
        view = (
            <OverviewView
                google={workspace.google}
                approvals={workspace.approvals}
                conflicts={workspace.conflicts}
                upcoming={workspace.upcoming}
                loading={workspace.isLoading}
                syncing={sync.isPending}
                lastSync={lastSync}
                connecting={google.connecting}
                onConnect={google.connect}
                onScan={() => setScanOpen(true)}
                onReview={() => { setApprovalFilter("pending"); setTab("approvals"); }}
                onConflicts={() => {
                    setApprovalFilter("conflicts");
                    setTab("approvals");
                }}
                onAgenda={() => setTab("agenda")}
                onOpenMeeting={openMeeting}
                onPlan={() => setPlanOpen(true)}
            />
        );
    } else if (tab === "approvals") {
        view = (
            <ApprovalsView
                filter={approvalFilter}
                onFilter={setApprovalFilter}
                conflicts={workspace.conflicts}
                history={workspace.history}
                items={workspace.approvals}
                snoozed={workspace.snoozed}
                google={workspace.google}
                loading={workspace.isLoading}
                connecting={google.connecting}
                onConnect={google.connect}
                onScan={() => setScanOpen(true)}
                onOpen={(item) => openItem(item)}
                onEdit={(item) => openItem(item, true)}
            />
        );
    } else if (tab === "agenda") {
        view = (
            <CalendarAgenda
                google={workspace.google}
                connecting={google.connecting}
                onConnect={google.connect}
                onOpenLocal={openLocalMeeting}
            />
        );
    } else {
        view = (
            <ConversationView
                messages={chat.messages}
                thinking={chat.thinking}
                restoring={chat.restoring}
                onDraftState={chat.setDraftState}
                onCancelState={chat.setCancelState}
                onNote={chat.note}
                onOpen={openReference}
                onReview={() => { setApprovalFilter("pending"); setTab("approvals"); }}
                onSuggestion={(text) => {
                    setDraft(text);
                    composerRef.current?.focus();
                }}
                onSend={sendMessage}
            />
        );
    }

    return (
        <div className="flex h-full min-h-0 flex-col">
            <Header
                onAccounts={() => { disconnect.reset(); setAccountsOpen(true); }}
                google={workspace.google}
                syncing={sync.isPending}
                onScan={() => setScanOpen(true)}
            />
            <Tabs
                value={tab}
                onChange={setTab}
                approvals={pendingCount}
            />

            {tab === "chat" && chat.messages.length > 0 && (
                // MEL-02: fora da área rolável, sempre visível independentemente do tamanho da conversa.
                <div className="flex shrink-0 justify-end border-b border-line bg-surface px-3 py-1">
                    <Button variant="ghost" className="h-7 px-2 text-[12px]" onClick={() => void chat.reset()} disabled={chat.thinking}>
                        <PlusIcon size={13} weight="bold" /> Nova conversa
                    </Button>
                </div>
            )}

            <main
                ref={mainRef}
                id="panel-view"
                role="tabpanel"
                aria-labelledby={`tab-${tab}`}
                className="relative min-h-0 flex-1 overflow-y-auto bg-canvas"
            >
                {blockingError ? (
                    <ApiErrorState
                        error={blockingError}
                        retrying={workspace.isFetching}
                        onRetry={() => void workspace.refetch()}
                    />
                ) : (
                    <AnimatePresence mode="wait" initial={false}>
                        <motion.div
                            key={tab}
                            initial={{ opacity: 0, y: 6 }}
                            animate={{ opacity: 1, y: 0 }}
                            exit={{ opacity: 0, y: -4 }}
                            transition={{ duration: 0.18, ease: [0.16, 1, 0.3, 1] }}
                        >
                            {view}
                        </motion.div>
                    </AnimatePresence>
                )}
            </main>

            <Composer
                value={draft}
                onChange={setDraft}
                onSend={sendMessage}
                busy={chat.thinking}
                inputRef={composerRef}
            />

            <AnimatePresence>
                {liveDetail && detail && (
                    <DetailSheet
                        key={liveDetail.record.id}
                        item={liveDetail}
                        startEditing={detail.editing}
                        calendarConnected={Boolean(workspace.google?.calendar_connected)}
                        tasksConnected={Boolean(workspace.google?.tasks_connected)}
                        onClose={() => setDetail(null)}
                    />
                )}
            </AnimatePresence>

            <AnimatePresence>{planOpen && <PlanSheet onClose={() => setPlanOpen(false)} />}</AnimatePresence>

            <AnimatePresence>
                {accountsOpen && <AccountsSheet
                    google={workspace.google}
                    pending={disconnect.isPending}
                    error={disconnect.error?.message ?? null}
                    onDisconnect={(email) => disconnect.mutate(email)}
                    onConnect={() => { setAccountsOpen(false); void google.connect(); }}
                    onClose={() => setAccountsOpen(false)}
                />}
            </AnimatePresence>

            <AnimatePresence>
                {scanOpen && (
                    <ScanSheet
                        syncing={sync.isPending}
                        error={sync.error?.message ?? null}
                        onSubmit={startScan}
                        onClose={() => setScanOpen(false)}
                    />
                )}
            </AnimatePresence>
        </div>
    );
}
