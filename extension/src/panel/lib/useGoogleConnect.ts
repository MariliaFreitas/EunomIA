import { useEffect, useEffectEvent, useState } from "react";
import { api } from "./api";
import { useDashboard } from "./queries";

// OAuth runs in a popup window; the backend stores the token and we poll until the Calendar and Tasks scopes show up.
export function useGoogleConnect(onConnected: () => void) {
    const [windowId, setWindowId] = useState<number | null>(null);
    const [originalConnection, setOriginalConnection] = useState<string | undefined>(undefined);
    const connecting = windowId !== null;
    const { data } = useDashboard(connecting ? 2_500 : undefined);
    const googleReady =
        Boolean(data?.google.calendar_connected) && Boolean(data?.google.tasks_connected) &&
        Boolean(data?.google.agenda_connected);
    const handleConnected = useEffectEvent(onConnected);

    useEffect(() => {
        if (windowId === null || !googleReady || data?.google.connection_id === originalConnection) return;
        chrome.windows.remove(windowId).catch(() => undefined);
        setWindowId(null);
        handleConnected();
    }, [windowId, googleReady, data?.google.connection_id, originalConnection]);

    useEffect(() => {
        if (windowId === null) return;
        const listener = (closedId: number) => {
            if (closedId === windowId) setWindowId(null);
        };
        chrome.windows.onRemoved.addListener(listener);
        return () => chrome.windows.onRemoved.removeListener(listener);
    }, [windowId]);

    /** account sugere a conta na tela do Google (reconectar a conta de origem); a escolha final é do usuário. */
    async function connect(account?: string) {
        setOriginalConnection(data?.google.connection_id);
        const url = account ? `${api.googleAuthUrl}?account=${encodeURIComponent(account)}` : api.googleAuthUrl;
        if (typeof chrome === "undefined" || !chrome.windows?.create) {
            window.open(url, "_blank", "noopener");
            return;
        }
        const created = await chrome.windows.create({
            url,
            type: "popup",
            width: 520,
            height: 720,
            focused: true,
        });
        if (created?.id !== undefined) setWindowId(created.id);
    }

    return { connect, connecting };
}
