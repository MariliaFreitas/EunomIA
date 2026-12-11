// EV-11: a EunomIA abre no painel lateral do Chrome em qualquer aba, inclusive em páginas
// onde extensões não podem injetar scripts (chrome://, Chrome Web Store). Nada é injetado
// nas páginas: o painel é uma página da própria extensão e continua aberto ao trocar de aba.
const CAPTURE_MENU = "eunomia-capture";
const CAPTURE_KEY = "eunomia.capture";
const CAPTURE_LIMIT = 3500;

function setup() {
    void chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true });
    // MEL-12: só o texto selecionado é lido, e apenas quando o usuário escolhe a ação no menu.
    chrome.contextMenus.removeAll(() => {
        chrome.contextMenus.create({ id: CAPTURE_MENU, title: "Enviar para EunomIA", contexts: ["selection"] });
    });
}

chrome.runtime.onInstalled.addListener(setup);
chrome.runtime.onStartup.addListener(setup);

chrome.contextMenus.onClicked.addListener((info, tab) => {
    if (info.menuItemId !== CAPTURE_MENU || !info.selectionText) return;
    let page = "";
    try {
        page = info.pageUrl ? new URL(info.pageUrl).hostname : "";
    } catch {
        page = "";
    }
    // O painel precisa abrir dentro do gesto do usuário; o texto é gravado em paralelo.
    if (tab?.windowId !== undefined) void chrome.sidePanel.open({ windowId: tab.windowId });
    void chrome.storage.session.set({
        [CAPTURE_KEY]: { text: info.selectionText.trim().slice(0, CAPTURE_LIMIT), page, at: Date.now() },
    });
});
