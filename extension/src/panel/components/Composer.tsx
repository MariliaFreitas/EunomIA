import { MicrophoneIcon, PaperPlaneRightIcon, StopIcon } from "@phosphor-icons/react";
import { motion } from "motion/react";
import { useRef, type FormEvent, type KeyboardEvent, type Ref } from "react";
import { openMicrophonePermission, useVoiceInput } from "../lib/voice";
import { cn } from "./ui";

export function Composer({
    value,
    onChange,
    onSend,
    busy,
    inputRef,
}: {
    value: string;
    onChange: (value: string) => void;
    onSend: (text: string) => void;
    busy: boolean;
    inputRef: Ref<HTMLTextAreaElement>;
}) {
    const canSend = Boolean(value.trim()) && !busy;
    const base = useRef("");
    const voice = useVoiceInput((text, final) => {
        // O ditado entra depois do que já estava escrito; o usuário revisa e decide enviar.
        onChange(base.current ? `${base.current} ${text}` : text);
        if (final) base.current = base.current ? `${base.current} ${text}` : text;
    });

    function toggleVoice() {
        if (voice.state === "listening") {
            voice.stop();
            return;
        }
        base.current = value.trim();
        voice.start();
    }

    function send() {
        if (canSend) onSend(value.trim());
    }

    function onSubmit(event: FormEvent) {
        event.preventDefault();
        send();
    }

    function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
        if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault();
            send();
        }
    }

    return (
        <form
            onSubmit={onSubmit}
            className="relative z-10 border-t border-line bg-surface px-3 pt-2.5 pb-3"
        >
            <label htmlFor="composer" className="sr-only">
                Mensagem para a EunomIA
            </label>
            <div className="flex items-end gap-2 rounded-card border border-line-strong bg-surface py-1.5 pr-1.5 pl-3.5 transition-[border-color,box-shadow] focus-within:border-accent focus-within:ring-3 focus-within:ring-accent-soft">
                <textarea
                    id="composer"
                    ref={inputRef}
                    rows={1}
                    value={value}
                    onChange={(event) => onChange(event.target.value)}
                    onKeyDown={onKeyDown}
                    placeholder="Peça para marcar uma reunião ou um prazo"
                    className="field-sizing-content max-h-28 min-h-9 flex-1 resize-none bg-transparent py-2 text-[13.5px] leading-snug outline-none placeholder:text-ink-3 focus-visible:outline-none"
                />
                {voice.state !== "unsupported" && (
                    <button
                        type="button"
                        onClick={toggleVoice}
                        disabled={busy}
                        aria-pressed={voice.state === "listening"}
                        aria-label={voice.state === "listening" ? "Parar de ouvir" : "Ditar mensagem"}
                        className={cn(
                            "grid size-9 shrink-0 place-items-center rounded-control transition-colors disabled:opacity-35",
                            voice.state === "listening" ? "bg-danger-soft text-danger motion-safe:animate-pulse" : "text-ink-2 hover:bg-sunken",
                        )}
                    >
                        {voice.state === "listening" ? <StopIcon size={17} weight="fill" /> : <MicrophoneIcon size={18} />}
                    </button>
                )}
                <motion.button
                    type="submit"
                    whileTap={canSend ? { scale: 0.92 } : undefined}
                    disabled={!canSend}
                    aria-label="Enviar mensagem"
                    className="grid size-9 shrink-0 place-items-center rounded-control bg-accent text-on-accent transition-opacity disabled:opacity-35"
                >
                    <PaperPlaneRightIcon size={17} weight="fill" />
                </motion.button>
            </div>
            {voice.state === "listening" && (
                <p className="mt-1.5 px-1 text-[11.5px] text-ink-3" role="status">
                    Ouvindo… O texto aparece no campo; nada é enviado sem você tocar em Enviar.
                </p>
            )}
            {voice.error && (
                <p className="mt-1.5 flex flex-wrap items-center gap-x-2 px-1 text-[11.5px] text-danger" role="alert">
                    {voice.error.message}
                    {(voice.error.code === "not-allowed" || voice.error.code === "service-not-allowed") && (
                        <button type="button" className="font-medium underline" onClick={() => { voice.clearError(); openMicrophonePermission(); }}>
                            Permitir microfone
                        </button>
                    )}
                </p>
            )}
        </form>
    );
}
