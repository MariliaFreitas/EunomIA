// O painel roda apenas no painel lateral do Chrome (BUG-04): sem iframe injetado nas páginas.

export function notifyPendingCount(count: number) {
    if (typeof chrome !== "undefined" && chrome.action?.setBadgeText) {
        void chrome.action.setBadgeText({ text: count > 0 ? (count > 99 ? "99+" : String(count)) : "" });
        void chrome.action.setBadgeBackgroundColor?.({ color: "#1a6fe0" });
    }
}

/** Atualiza os dados quando o painel volta a ficar visível (troca de janela ou reabertura). */
export function onPanelVisible(handler: () => void) {
    const listener = () => {
        if (document.visibilityState === "visible") handler();
    };
    document.addEventListener("visibilitychange", listener);
    return () => document.removeEventListener("visibilitychange", listener);
}

export const CAPTURE_KEY = "eunomia.capture";

export interface Capture {
    text: string;
    page: string;
    at: number;
}

/** MEL-12: lê (e consome) o trecho enviado pelo menu de contexto do navegador. */
export async function takeCapture(): Promise<Capture | null> {
    const area = typeof chrome !== "undefined" ? chrome.storage?.session : undefined;
    if (!area) return null;
    const stored = (await area.get(CAPTURE_KEY))[CAPTURE_KEY] as Capture | undefined;
    if (!stored?.text) return null;
    await area.remove(CAPTURE_KEY);
    return stored;
}

export function onCapture(handler: () => void) {
    const area = typeof chrome !== "undefined" ? chrome.storage?.session : undefined;
    if (!area) return () => undefined;
    const listener = (changes: Record<string, chrome.storage.StorageChange>) => {
        if (changes[CAPTURE_KEY]?.newValue) handler();
    };
    area.onChanged.addListener(listener);
    return () => area.onChanged.removeListener(listener);
}
