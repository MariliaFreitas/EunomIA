// Pede a permissão do microfone numa aba da extensão; o painel lateral não exibe esse pedido.
const statusLine = document.getElementById("status")!;
export {};
document.getElementById("allow")!.addEventListener("click", async () => {
    try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        stream.getTracks().forEach((track) => track.stop());
        statusLine.textContent = "Pronto. Volte ao painel da EunomIA e toque no microfone. Você pode fechar esta aba.";
    } catch {
        statusLine.textContent = "A permissão foi negada. Para liberar, use o ícone de cadeado na barra de endereço desta página.";
    }
});
